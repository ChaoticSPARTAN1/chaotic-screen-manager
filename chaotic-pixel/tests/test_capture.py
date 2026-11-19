# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""tools/stock_capture.py against a real strace of our own transport writing to the virtual panel."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import _util
from chaotic_pixel.devtools.virtual_panel import VirtualPanel
from chaotic_pixel.gfx.canvas import Canvas
from chaotic_pixel.gfx.gif import GifFrame, encode_gif
from chaotic_pixel.gfx.quantize import quantize

spec = importlib.util.spec_from_file_location("stock_capture", _util.ROOT / "tools/stock_capture.py")
stock_capture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stock_capture)

WRITER = r'''
import os, sys
sys.path.insert(0, sys.argv[1])
from chaotic_pixel.protocol.transport import UsbSerialTransport
from chaotic_pixel.protocol import dy_frame
gif = open(sys.argv[3], "rb").read()
t = UsbSerialTransport(port=sys.argv[2], inter_packet_delay_s=0.0)
t.set_brightness(5)
t.upload_gif(gif)
# a second upload written with writev (as some Qt builds do) must be captured too
transfer = dy_frame.encode_gif_upload(gif[:-1] + b";")
fd = t._serial.fd
os.writev(fd, [transfer.preamble[:5], transfer.preamble[5:]])
t.close()
'''


@unittest.skipUnless(_util.have("strace"), "strace missing")
class CaptureTests(unittest.TestCase):
    def test_reconstructs_gif_from_strace(self):
        tmp = _util.mkdtemp(self)
        c = Canvas()
        c.rect(5, 5, 30, 20, (200, 50, 0))
        frames, pal = quantize([c])
        gif = encode_gif([GifFrame(frames[0])], pal)
        (tmp / "in.gif").write_bytes(gif)
        (tmp / "w.py").write_text(WRITER)
        vp = VirtualPanel()
        try:
            trace = tmp / "t.strace"
            subprocess.run(["strace", "-f", "-y", "-e", "trace=write,writev,pwrite64,pwritev,ioctl", "-xx", "-s", "70000",
                            "-o", str(trace), sys.executable, str(tmp / "w.py"), str(_util.SRC), vp.slave_path,
                            str(tmp / "in.gif")], check=True, timeout=60, capture_output=True)
        finally:
            vp.close()
        tty = os.path.basename(vp.slave_path)   # e.g. "5" of /dev/pts/5
        rep = stock_capture.analyse(trace, tmp / "out", tty=f"/dev/pts/{tty}")
        self.assertIn("writev", rep["call_kinds"])
        self.assertEqual(rep["uploads"][0]["reassembled_bytes"], len(gif))
        self.assertTrue(rep["uploads"][0]["crc32_ok"])
        self.assertTrue((tmp / "out/upload-000/frame-00.png").exists())
        self.assertEqual([c["name"] for c in rep["commands"]][:1], ["brightness"])
        # remove one chunk from the recording -> byte-count mismatch is reported
        lines = trace.read_text().splitlines()
        idx = next(i for i, l in enumerate(lines) if "\\x44\\x59\\x02\\x02" in l)
        trace2 = tmp / "cut.strace"
        trace2.write_text("\n".join(lines[:idx] + lines[idx + 1:]) + "\n")
        rep2 = stock_capture.analyse(trace2, None, tty=f"/dev/pts/{tty}")
        self.assertFalse(rep2["uploads"][0]["size_ok"])
        self.assertFalse(rep2["ok"])


if __name__ == "__main__":
    unittest.main()
