# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Persistent BLE link (ConnectionPool): reuse while healthy, real disconnect on failure,
idle close.  Pure asyncio with a fake bleak client; no radio."""
from __future__ import annotations

import asyncio
import types
import unittest

from chaotic_eink import transport as T


class FakeClient:
    instances = []

    def __init__(self, target, timeout=15.0):
        self.target, self.connected = target, False
        self.connects = self.disconnects = 0
        self.fail_write = False
        FakeClient.instances.append(self)

    @property
    def is_connected(self):
        return self.connected

    async def connect(self):
        self.connects += 1
        self.connected = True

    async def disconnect(self):
        self.disconnects += 1
        self.connected = False

    async def write_gatt_char(self, uuid, data, response=None):
        if self.fail_write:
            raise RuntimeError("radio hiccup")
        return True


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class PoolTests(unittest.TestCase):
    def setUp(self):
        FakeClient.instances = []
        self.pool = T.ConnectionPool(idle_sec=0.3)
        self.pool.enabled = True          # off by default in production (firmware applies on disconnect)
        self.cls = T.make_pooled_client(FakeClient, self.pool, settle_sec=0.0)

    async def _frame(self, fail=False):
        c = self.cls("AA:BB:CC:DD:EE:01", timeout=15.0)
        await c.connect()
        try:
            if fail:
                c._client.fail_write = True
            await c.write_gatt_char("x", b"\xac\x02")
        finally:
            c._client and setattr(c._client, "fail_write", False)
            await c.disconnect()

    def test_reuses_one_link_across_frames(self):
        async def go():
            for _ in range(5):
                await self._frame()
        run(go())
        self.assertEqual(len(FakeClient.instances), 1, "one real connection for five frames")
        self.assertEqual(FakeClient.instances[0].disconnects, 0, "kept open between frames")
        self.assertEqual((self.pool.opened, self.pool.reused), (1, 4))

    def test_failure_really_disconnects_and_next_frame_reconnects(self):
        async def go():
            await self._frame()
            with self.assertRaises(RuntimeError):
                await self._frame(fail=True)
            await self._frame()
        run(go())
        self.assertEqual(len(FakeClient.instances), 2, "fresh link after a failed transfer")
        self.assertEqual(FakeClient.instances[0].disconnects, 1)

    def test_idle_close(self):
        async def go():
            await self._frame()
            await asyncio.sleep(0.6)
        run(go())
        self.assertIsNone(self.pool.client)
        self.assertEqual(FakeClient.instances[0].disconnects, 1, "closed after idle_sec")

    def test_disabled_pool_behaves_like_upstream(self):
        self.pool.enabled = False
        async def go():
            await self._frame(); await self._frame()
        run(go())
        self.assertEqual(len(FakeClient.instances), 2)
        self.assertTrue(all(c.disconnects == 1 for c in FakeClient.instances))

    def test_transport_installs_pool_only_in_real_mode(self):
        main = types.SimpleNamespace(BleakClient=FakeClient, BleakScanner=object,
                                     get_global_bluez_manager=lambda: None, BLE_DISCONNECT_SETTLE_SEC=0.8)
        tr = T.Transport(main, lambda d, m: None)
        tr.set_mode("real")
        self.assertEqual(main.BleakClient.__name__, "RecordingBleakClient", "pool is off by default")
        tr.configure_pool(True)
        self.assertEqual(main.BleakClient.__name__, "PooledBleakClient")
        self.assertEqual(main.BLE_DISCONNECT_SETTLE_SEC, 0.0)
        tr.set_mode("blocked")
        self.assertEqual(main.BLE_DISCONNECT_SETTLE_SEC, 0.8)
        tr.set_mode("real"); tr.configure_pool(False)
        self.assertEqual(main.BleakClient.__name__, "RecordingBleakClient")
        self.assertEqual(main.BLE_DISCONNECT_SETTLE_SEC, 0.8)


if __name__ == "__main__":
    unittest.main()


class FastSendTests(unittest.TestCase):
    def _client(self, send):
        calls = []

        class Base:
            def __init__(self, *a, **k): pass

            async def write_gatt_char(self, uuid, data, response=None):
                if getattr(Base, "boom", False):
                    raise RuntimeError("radio")
                calls.append((bytes(data)[:4], response))
                return True
        cls = T.make_recording_client(Base, T.FrameAssembler(lambda d, m: None), send)
        return cls(), calls, Base

    @staticmethod
    def _pkt(i):
        return bytes([T.HEADER_CMD, T.CMD_SEND_DATA, i >> 8, i & 0xFF]) + bytes(108) + bytes([T.FOOTER_CMD])

    def test_data_packets_go_without_response_and_last_drains(self):
        send = T.SendOptions(enabled=True, gap_ms=0, drain_sec=0.05)
        c, calls, _ = self._client(send)
        async def go():
            await c.write_gatt_char("w", bytes([T.HEADER_CMD, T.CMD_QUERY_INFO, 0, T.FOOTER_CMD]), response=True)
            for i in (0, 1, 359):
                await c.write_gatt_char("w", self._pkt(i), response=True)
        run(go())
        self.assertEqual(calls[0][1], True, "non-data commands keep their response flag")
        self.assertTrue(all(r is False for _, r in calls[1:]), "display data goes without response")
        self.assertEqual(send.fast_frames, 1, "packet 359 closes a frame")

    def test_failure_falls_back_to_acked_writes(self):
        send = T.SendOptions(enabled=True, gap_ms=0, fallback_sec=60)
        c, calls, Base = self._client(send)
        Base.boom = True
        with self.assertRaises(RuntimeError):
            run(c.write_gatt_char("w", self._pkt(0), response=True))
        Base.boom = False
        self.assertFalse(send.active)
        run(c.write_gatt_char("w", self._pkt(1), response=True))
        self.assertEqual(calls[-1][1], True, "after a failure the retry uses acknowledged writes")


class RefreshSettleTests(unittest.TestCase):
    def test_connect_waits_for_previous_redraw(self):
        import time as _t
        T._LINK["last_disconnect"] = _t.monotonic()
        waited = run(T.wait_for_panel_refresh(0.4))
        self.assertGreater(waited, 0.25, "a connect right after a disconnect must wait")
        T._LINK["last_disconnect"] = _t.monotonic() - 10
        self.assertEqual(run(T.wait_for_panel_refresh(0.4)), 0.0, "no wait once the redraw had time")

    def test_recording_client_stamps_disconnect(self):
        class Base:
            def __init__(self, *a, **k): pass
            async def connect(self, *a, **k): return True
            async def disconnect(self, *a, **k): return True
        T._LINK["last_disconnect"] = 0.0
        c = T.make_recording_client(Base, T.FrameAssembler(lambda d, m: None))()
        run(c.disconnect())
        self.assertGreater(T._LINK["last_disconnect"], 0.0)
        T._LINK["last_disconnect"] = 0.0
