"""Loopback multi-proxy RSSI selection, GATT Proxy roaming & 0x2B ADV TX tests."""
from __future__ import annotations

import asyncio
import base64
import os
import struct
from types import SimpleNamespace
import unittest

from tests.test_esphome_api import FakeEspHomeServer
from xiaomi_mesh.esphome_pool import (
    ActiveGattSession,
    BreakerState,
    ConnectionBackoff,
    EspHomeProxyPool,
    ProxyCandidate,
    ProxyCircuitBreaker,
    ProxyConfig,
    ProxyHealth,
)
from xiaomi_mesh.mesh_crypto import (
    OP_GEN_ONOFF_STATUS,
    PROXY_MSG_NETWORK,
    MeshDevice,
    MeshEngine,
    sar_encode,
)


class TestEspHomeProxyPool(unittest.IsolatedAsyncioTestCase):
    async def test_multi_proxy_rssi_selection_and_bidirectional_mesh(self) -> None:
        nk = "0102030405060708090a0b0c0d0e0f10"
        ak = "100f0e0d0c0b0a090807060504030201"
        gw = MeshEngine()
        gw.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0001)
        gw.register_device(MeshDevice(did="lamp1", name="Lamp", pri_address=0x0010, category="light"))

        node = MeshEngine()
        node.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0010)

        psk1 = os.urandom(32)
        srv1 = FakeEspHomeServer(noise_psk=psk1, name="esp-weak")
        srv2 = FakeEspHomeServer(noise_psk=None, name="esp-strong")
        p1 = await srv1.start()
        p2 = await srv2.start()

        mesh_events = []
        pool = EspHomeProxyPool(gw, on_mesh_event=lambda e: mesh_events.append(e))
        pool.set_proxies(
            [
                ProxyConfig("127.0.0.1", p1, noise_psk=base64.b64encode(psk1).decode(), name="esp-weak"),
                ProxyConfig("127.0.0.1", p2, name="esp-strong"),
            ]
        )
        try:
            await pool.start()
            await asyncio.sleep(0.25)

            # Both proxies report the same 0x1828 Mesh Proxy node; srv2 has much stronger RSSI
            proxy_svc = b"\x00" + gw.network_id
            raw_ad = bytes([1 + 2 + len(proxy_svc), 0x16]) + struct.pack("<H", 0x1828) + proxy_svc
            await srv1.push_raw_adv("AA:BB:CC:00:00:10", -82, raw_ad)
            await srv2.push_raw_adv("AA:BB:CC:00:00:10", -48, raw_ad)
            await asyncio.sleep(0.1)

            best = pool.select_best_candidate()
            self.assertIsNotNone(best)
            assert best is not None
            self.assertEqual(best.proxy_key, f"127.0.0.1:{p2}")

            connected = await pool.connect_gatt_candidate(best)
            self.assertTrue(connected)
            self.assertIsNotNone(pool.active_session)
            await asyncio.sleep(0.05)
            # CCCD 0x2902 (handle 15) must have been enabled with 0x0100 AND Proxy Filter written to handle 11
            self.assertGreaterEqual(len(srv2.written_descriptors), 1)
            self.assertEqual(srv2.written_descriptors[0][1:], (15, b"\x01\x00"))
            self.assertGreaterEqual(len(srv2.written_gatt), 1)

            # Send Mesh command -> should write to srv2 GATT Data In (handle 11)
            pdus = gw.build_set_property_pdus("lamp1", 2, 1, True)
            ok, bearer, _detail = await pool.send_mesh_pdus_detailed(pdus)
            self.assertTrue(ok)
            self.assertEqual(bearer, "gatt_proxy")
            await asyncio.sleep(0.05)
            self.assertGreaterEqual(len(srv2.written_gatt), 2)

            # Simulate Mesh node replying via GATT Proxy notify on handle 14
            resp_pdus = node.build_network_pdus_for_access(0x0001, OP_GEN_ONOFF_STATUS + b"\x01")
            for chunk in sar_encode(PROXY_MSG_NETWORK, resp_pdus[0], mtu=69):
                await srv2.push_gatt_notify("AA:BB:CC:00:00:10", 14, chunk)
            await asyncio.sleep(0.1)
            self.assertTrue(any(e.get("kind") == "gen_onoff_status" for e in mesh_events))

            # Simulate passive 0x2A Mesh Message broadcast received by BOTH proxies -> decrypted once (dedup!)
            mesh_events.clear()
            adv_pdus = node.build_network_pdus_for_access(0x0001, OP_GEN_ONOFF_STATUS + b"\x00")
            raw_2a = bytes([1 + len(adv_pdus[0]), 0x2A]) + adv_pdus[0]
            await srv1.push_raw_adv("AA:BB:CC:00:00:10", -80, raw_2a)
            await srv2.push_raw_adv("AA:BB:CC:00:00:10", -50, raw_2a)
            await asyncio.sleep(0.1)
            onoff_evts = [e for e in mesh_events if e.get("kind") == "gen_onoff_status"]
            self.assertEqual(len(onoff_evts), 1)
            self.assertEqual(onoff_evts[0]["present_onoff"], 0)
            self.assertEqual(onoff_evts[0]["bearer"], "adv_0x2a")

            # Fallback to 0x2A ADV TX when GATT session drops
            pool._session = None
            tx_pdus = gw.build_set_property_pdus("lamp1", 2, 1, False)
            ok_adv, bearer_adv, _detail_adv = await pool.send_mesh_pdus_detailed(tx_pdus, prefer_adv_fallback=True)
            self.assertTrue(ok_adv)
            self.assertEqual(bearer_adv, "adv_0x2a")
            await asyncio.sleep(0.05)
            self.assertTrue(len(srv1.executed_services) > 0 or len(srv2.executed_services) > 0)
        finally:
            await pool.stop()
            await srv1.stop()
            await srv2.stop()

    async def test_backoff_circuit_breaker_health_ranking_stale_disconnect_and_zero_slots(self) -> None:
        # 1. ConnectionBackoff short-session storm guard vs stable reset
        bo = ConnectionBackoff(min_s=2.0, max_s=20.0, factor=2.0, spread=0.0, stable_s=15.0, settle_s=1.0)
        d0 = bo.after_session(1.0)  # flapping short session escalates
        d1 = bo.after_session(2.0)
        self.assertEqual(d0, 2.0)
        self.assertEqual(d1, 4.0)
        self.assertEqual(bo.attempt, 2)
        d_reset = bo.after_session(20.0)  # stable session resets
        self.assertEqual(d_reset, 1.0)
        self.assertEqual(bo.attempt, 0)

        # 2. ProxyCircuitBreaker: CLOSED -> OPEN -> HALF_OPEN -> cooldown doubling -> CLOSED & force_open
        now_box = [100.0]
        br = ProxyCircuitBreaker(failures=2, cooldown=10.0, max_cooldown=60.0, clock=lambda: now_box[0])
        self.assertEqual(br.state, BreakerState.CLOSED)
        br.record_failure()
        self.assertEqual(br.state, BreakerState.CLOSED)
        br.record_failure()
        self.assertEqual(br.state, BreakerState.OPEN)
        self.assertFalse(br.acquire())

        now_box[0] += 10.0
        self.assertEqual(br.state, BreakerState.HALF_OPEN)
        self.assertTrue(br.acquire())
        self.assertFalse(br.acquire())  # single probe in flight
        br.record_failure()  # half-open failure doubles cooldown to 20s
        self.assertEqual(br.state, BreakerState.OPEN)
        now_box[0] += 15.0
        self.assertEqual(br.state, BreakerState.OPEN)
        now_box[0] += 5.0
        self.assertEqual(br.state, BreakerState.HALF_OPEN)
        self.assertTrue(br.acquire())
        br.record_success()
        self.assertEqual(br.state, BreakerState.CLOSED)
        br.force_open()
        self.assertEqual(br.state, BreakerState.OPEN)

        # 3. ProxyHealth EWMA + composite ranking + stale disconnect + 0-free-slots error
        gw = MeshEngine()
        gw.configure(
            net_key_hex="0102030405060708090a0b0c0d0e0f10",
            app_key_hex="100f0e0d0c0b0a090807060504030201",
            iv_index=0,
            unicast_address=0x0001,
        )
        disc_calls = 0

        def _on_disc() -> None:
            nonlocal disc_calls
            disc_calls += 1

        pool = EspHomeProxyPool(gw, on_gatt_disconnected=_on_disc)
        px_good = "192.0.2.10:6053"
        px_bad = "192.0.2.11:6053"
        pool._clients = {
            px_good: SimpleNamespace(connected=True, connections_free=3, connections_reported=True, supports_active_ble=True, rtt_ms=12.0),
            px_bad: SimpleNamespace(connected=True, connections_free=1, connections_reported=True, supports_active_ble=True, rtt_ms=180.0),
        }
        h_good = ProxyHealth()
        h_good.observe_rssi(-58)
        h_good.record_outcome(True)
        h_good.record_outcome(True)
        h_bad = ProxyHealth()
        h_bad.observe_rssi(-56)
        for _ in range(5):
            h_bad.record_outcome(False)
        pool._proxy_health = {px_good: h_good, px_bad: h_bad}
        self.assertGreater(h_good.success_rate, h_bad.success_rate)

        t = 1000.0
        pool._candidates = {
            (px_good, "AA:BB:CC:00:00:01"): ProxyCandidate(px_good, "AA:BB:CC:00:00:01", 0, -58, t, ema_rssi=-58.0),
            (px_bad, "AA:BB:CC:00:00:01"): ProxyCandidate(px_bad, "AA:BB:CC:00:00:01", 0, -56, t, ema_rssi=-56.0),
        }
        best = pool.select_best_candidate(now=t)
        self.assertIsNotNone(best)
        assert best is not None
        self.assertEqual(best.proxy_key, px_good)

        # Stale GATT disconnect clears session & fires callback once
        pool._session = ActiveGattSession(
            proxy_key=px_good,
            ble_mac="AA:BB:CC:00:00:01",
            ble_addr_int=0xAABBCC000001,
            mtu=69,
            handle_data_in=11,
            handle_data_out=14,
            connected_at=t,
        )
        pool._handle_proxy_disconnect(px_good, "eof")
        self.assertIsNone(pool.active_session)
        self.assertEqual(disc_calls, 1)
        self.assertEqual(pool._breaker_for(px_good).state, BreakerState.OPEN)

        # 0-free-slots produces descriptive last_gatt_error
        pool._breakers.clear()
        for cl in pool._clients.values():
            cl.connections_free = 0
        self.assertIsNone(pool.select_best_candidate(now=t))
        self.assertIn("connections_free=0", pool.last_gatt_error)


if __name__ == "__main__":
    unittest.main()
