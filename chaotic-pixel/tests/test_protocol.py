# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Protocol fork: upstream vectors, POSIX serial on a pty, sysfs discovery, lock file."""

from __future__ import annotations

import errno
import os
import pty
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests import _util  # noqa: F401  (sys.path)
from chaotic_pixel.protocol import dy_frame, lockfile
from chaotic_pixel.protocol.discovery import enumerate_serial, list_allowlisted, supply_mode_for
from chaotic_pixel.protocol.dy_frame import (build_brightness, build_gif_begin, build_screen_power,
                                             build_standard_frame, crc16_kermit, crc32_ieee,
                                             encode_gif_upload, is_known_usb_ids, parse_frame)
from chaotic_pixel.protocol.serial_posix import PosixSerial, SerialError
from chaotic_pixel.protocol.transport import TransportError, UsbSerialTransport, list_candidate_ports

# a checkout of the public JSAUX-PIXEL repo (optional; the byte-for-byte test skips without it)
_MIRROR = os.environ.get("CHAOTIC_PIXEL_UPSTREAM_REPO")
UPSTREAM = Path(_MIRROR) / "protocols/usb/dy_frame.py" if _MIRROR else Path("/nonexistent/dy_frame.py")


class DyFrameTests(unittest.TestCase):
    def test_ack_header_can_span_two_reads(self):
        from chaotic_pixel.protocol.transport import _try_extract_frame
        ack = build_standard_frame(1, 11, b"\x01")
        buf = bytearray(b"noise" + ack[:1])
        self.assertIsNone(_try_extract_frame(buf, 1, 11))
        buf.extend(ack[1:])
        self.assertEqual(_try_extract_frame(buf, 1, 11).payload, b"\x01")

    def test_each_gif_phase_requires_a_status_byte(self):
        from unittest.mock import Mock
        for missing in range(3):
            with self.subTest(missing=missing):
                bus = UsbSerialTransport(auto_open=False, session_retries=1, inter_packet_delay_s=0)
                replies = [parse_frame(build_standard_frame(t, c, b"" if i == missing else b"\x01"))
                           for i, (t, c) in enumerate([(1, 4), (2, 2), (1, 11)])]
                bus.exchange = Mock(side_effect=replies)
                with self.assertRaises(TransportError):
                    bus.upload_gif(b"test")

    def test_crc16_reference_sample(self):
        self.assertEqual(crc16_kermit(bytes.fromhex("445901040008000004A46CEAA064")), 0x2CF6)

    def test_power_on_known_vector(self):
        frame = build_screen_power(True)
        body = bytes.fromhex("44590101000101")
        self.assertEqual(frame, body + crc16_kermit(body).to_bytes(2, "big"))

    def test_matches_upstream_byte_for_byte(self):
        if not UPSTREAM.exists():
            self.skipTest("set CHAOTIC_PIXEL_UPSTREAM_REPO to a JSAUX-PIXEL checkout")
        import importlib.util
        spec = importlib.util.spec_from_file_location("upstream_dy", UPSTREAM)
        up = importlib.util.module_from_spec(spec)
        sys.modules["upstream_dy"] = up
        spec.loader.exec_module(up)
        gif = bytes(range(256)) * 5
        for a, b in [(build_screen_power(True), up.build_screen_power(True)),
                     (build_brightness(30), up.build_brightness(30)),
                     (encode_gif_upload(gif).preamble, up.encode_gif_upload(gif).preamble),
                     (encode_gif_upload(gif).chunks, up.encode_gif_upload(gif).chunks)]:
            self.assertEqual(a, b)

    def test_session_layout(self):
        gif = b"GIF89a" + b"\x00" * 20
        t = encode_gif_upload(gif, chunk_size=8)
        begin = parse_frame(t.preamble)
        self.assertEqual(int.from_bytes(begin.payload[0:4], "big"), len(gif))
        self.assertEqual(int.from_bytes(begin.payload[4:8], "big"), crc32_ieee(gif))
        self.assertEqual(parse_frame(t.finish).command, 0x0B)
        self.assertTrue(build_gif_begin(0x04A4, 0x6CEAA064).endswith(bytes.fromhex("2CF6")))
        self.assertTrue(is_known_usb_ids(0x1A86, 0x7523))
        self.assertFalse(is_known_usb_ids(0x1234, 0x7523))

    def test_no_pyserial_dependency(self):
        src = (_util.SRC / "chaotic_pixel" / "protocol" / "transport.py").read_text()
        self.assertNotIn("import serial", src)


class PtyPair:
    def __init__(self):
        self.master, slave = pty.openpty()
        self.slave_path = os.ttyname(slave)
        os.close(slave)

    def close(self):
        os.close(self.master)


class PosixSerialTests(unittest.TestCase):
    def setUp(self):
        self.pair = PtyPair()

    def tearDown(self):
        self.pair.close()

    def test_tiocexcl_second_opener_gets_ebusy(self):
        port = PosixSerial(self.pair.slave_path)
        try:
            with self.assertRaises(OSError) as ctx:
                os.open(self.pair.slave_path, os.O_RDWR | os.O_NOCTTY)
            self.assertEqual(ctx.exception.errno, errno.EBUSY)
        finally:
            port.close()
        fd = os.open(self.pair.slave_path, os.O_RDWR | os.O_NOCTTY)  # free again after close
        os.close(fd)

    def test_roundtrip_through_pty(self):
        port = PosixSerial(self.pair.slave_path, timeout=0.5)
        try:
            port.write(b"hello")
            self.assertEqual(os.read(self.pair.master, 16), b"hello")
            os.write(self.pair.master, b"world")
            self.assertEqual(port.read(16), b"world")
            port.timeout = 0.05
            self.assertEqual(port.read(16), b"")
        finally:
            port.close()

    def test_transport_exchange_over_pty(self):
        import threading

        def device():
            buf = bytearray()
            while True:
                try:
                    chunk = os.read(self.pair.master, 512)
                except OSError:
                    return
                buf += chunk
                if len(buf) >= 9:
                    req = parse_frame(bytes(buf))
                    os.write(self.pair.master, build_standard_frame(req.transport_type, req.command, b"\x01"))
                    return

        # start the fake device only once the slave is open: reading a pty master whose
        # slave has no opener returns EIO on Linux
        with UsbSerialTransport(port=self.pair.slave_path, inter_packet_delay_s=0.0) as bus:
            t = threading.Thread(target=device, daemon=True)
            t.start()
            reply = bus.set_power(True)
        self.assertEqual(reply.payload, b"\x01")
        t.join(2)

    def test_transport_times_out_without_device(self):
        with UsbSerialTransport(port=self.pair.slave_path, inter_packet_delay_s=0.0,
                                reply_timeout_s=0.05, packet_retries=1) as bus:
            with self.assertRaises(TransportError):
                bus.set_power(True)


class DiscoveryTests(unittest.TestCase):
    def _fake_sysfs(self, root: Path):
        usb = root / "sys/devices/pci0000:00/usb1/1-4"
        iface = usb / "1-4:1.0/ttyUSB0"
        iface.mkdir(parents=True)
        (usb / "idVendor").write_text("1a86\n")
        (usb / "idProduct").write_text("7523\n")
        (usb / "product").write_text("USB Serial\n")
        acm_usb = root / "sys/devices/pci0000:00/usb3/3-1"
        acm = acm_usb / "3-1:1.0/tty/ttyACM0"
        acm.mkdir(parents=True)
        (acm_usb / "idVendor").write_text("28de\n")
        (acm_usb / "idProduct").write_text("1304\n")
        cls = root / "sys/class/tty"
        cls.mkdir(parents=True)
        for name, dev in (("ttyUSB0", iface), ("ttyACM0", acm), ("tty0", root / "sys/devices/virtual/tty0")):
            dev.mkdir(parents=True, exist_ok=True)
            (cls / name).mkdir()
            os.symlink(dev, cls / name / "device")
        byid = root / "dev/serial/by-id"
        byid.mkdir(parents=True)
        (root / "dev/ttyUSB0").touch()
        os.symlink(root / "dev/ttyUSB0", byid / "usb-1a86_USB_Serial-if00-port0")

    def test_fixture_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fake_sysfs(root)
            devs = enumerate_serial(root / "sys", root / "dev")
            self.assertEqual([d.name for d in devs], ["ttyACM0", "ttyUSB0"])
            allowed = list_allowlisted(root / "sys", root / "dev")
            self.assertEqual(len(allowed), 1)
            d = allowed[0].as_dict()
            self.assertEqual((d["usb_id"], d["bus_port"]), ("1a86:7523", "1-4"))
            self.assertTrue(d["by_id"].endswith("usb-1a86_USB_Serial-if00-port0"))
        self.assertEqual(supply_mode_for("1-4"), "weak")
        self.assertEqual(supply_mode_for("1-2"), "strong")
        self.assertEqual(supply_mode_for("1-2", "weak"), "weak")

    def test_real_sysfs_read_only(self):
        # Reads sysfs only; never opens /dev/ttyUSB*: enumerate_serial only touches /sys/class/tty
        # and /dev/serial/by-id symlinks (readlink, never open()).
        devs = list_allowlisted()
        for d in devs:
            self.assertTrue(d.allowlisted)
        ports = list_candidate_ports()
        self.assertEqual(len(ports), len(devs))


class LockFileTests(unittest.TestCase):
    def setUp(self):
        self.dir = str(_util.mkdtemp(self))
        self.ident = lockfile.HostIdentity()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def _write(self, pid, app, boot=None, age=0.0):
        path = os.path.join(self.dir, "LCK..ttyFAKE")
        Path(path).write_text(f"{pid}\n{app}\nhost\n{self.ident.machine_id()}\n{boot or self.ident.boot_id()}\n")
        if age:
            t = time.time() - age
            os.utime(path, (t, t))
        return path

    def test_our_lock_format_and_qt_view(self):
        lock = lockfile.SerialLock("/dev/ttyFAKE", self.dir, self.ident)
        lock.acquire()
        info = lockfile.read_lock(lock.path)
        self.assertEqual(info.pid, os.getpid())
        self.assertEqual(info.app, os.path.basename(os.readlink("/proc/self/exe")))
        self.assertEqual(info.boot_id, self.ident.boot_id())
        self.assertFalse(lockfile.qt_considers_stale(info, self.ident))
        # 35 s later Qt would call it stale; refresh fixes that
        old = time.time() - 35
        os.utime(lock.path, (old, old))
        self.assertTrue(lockfile.qt_considers_stale(lockfile.read_lock(lock.path), self.ident))
        self.assertIsNone(lock.refresh())
        self.assertFalse(lockfile.qt_considers_stale(lockfile.read_lock(lock.path), self.ident))
        os.unlink(lock.path)
        self.assertEqual(lock.refresh(), "lock file missing")
        self.assertTrue(lock.is_ours())
        lock.release()
        self.assertFalse(os.path.exists(lock.path))

    def test_live_foreign_lock_blocks(self):
        # PID 1 is alive; its exe may be unreadable (other uid) -> pid + boot rule applies
        self._write(1, "systemd")
        lock = lockfile.SerialLock("/dev/ttyFAKE", self.dir, self.ident)
        with self.assertRaises(lockfile.LockHeld):
            lock.acquire()

    def test_stale_foreign_locks_are_cleaned(self):
        for pid, app, boot in [(999999999, "jsaux-matrix-daemon", None),  # dead pid
                               (os.getppid(), "definitely-not-this-exe", None),  # reused pid
                               (1, "systemd", "00000000-0000-0000-0000-000000000000")]:  # previous boot
            self._write(pid, app, boot)
            lock = lockfile.SerialLock("/dev/ttyFAKE", self.dir, self.ident)
            lock.acquire()
            self.assertTrue(lock.is_ours(), (pid, app, boot, lock.events))
            lock.release()


if __name__ == "__main__":
    unittest.main()
