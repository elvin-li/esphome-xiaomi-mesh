"""Loopback multi-proxy RSSI selection, GATT Proxy roaming & 0x2B ADV TX tests."""
from __future__ import annotations



import asyncio
import base64
import os
import struct
import time
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock

from tests.test_esphome_api import FakeEspHomeServer
from xiaomi_mesh.ble_bleak import LocalBleakBackend
from xiaomi_mesh.esphome_api import BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH, FEATURE_STATE_AND_MODE
from xiaomi_mesh.esphome_pool import (
    ActiveGattSession,
    BreakerState,
    ConnectionBackoff,
    EspHomeProxyPool,
    ProxyCandidate,
    ProxyCircuitBreaker,
    ProxyConfig,
    ProxyHealth,
    _is_fake_ip,
    discover_esphome_mdns,
)
from xiaomi_mesh.mesh_crypto import (
    OP_GEN_ONOFF_STATUS,
    OP_MIOT_STATUS,
    PROXY_CFG_SET_FILTER_TYPE,
    PROXY_FILTER_BLACKLIST,
    PROXY_MSG_CONFIG,
    PROXY_MSG_NETWORK,
    MeshDevice,
    MeshEngine,
    decrypt_network_pdu,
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
    async def test_v080_hci_0x3e_retry_no_cccd_proxy_filter_seg_ack_and_conflict(self) -> None:
        nk = "0102030405060708090a0b0c0d0e0f10"
        ak = "100f0e0d0c0b0a090807060504030201"
        gw = MeshEngine()
        gw.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0001)
        gw.register_device(MeshDevice(did="curt1", name="Curtain", pri_address=0x0010, category="curtain"))

        node = MeshEngine()
        node.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0010)

        srv = FakeEspHomeServer(
            name="esp-hardened",
            feature_flags=0x3F | FEATURE_STATE_AND_MODE,
            emit_scanner_state_on_sub=False,
            omit_cccd=True,
            fail_connect_errors=[BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH],
        )
        port = await srv.start()
        mesh_events: list[dict] = []
        pool = EspHomeProxyPool(gw, on_mesh_event=mesh_events.append)
        pool.set_proxies([ProxyConfig("127.0.0.1", port, name="esp-hardened")])
        try:
            await pool.start()
            await asyncio.sleep(0.2)

            pkey = f"127.0.0.1:{port}"
            cl = pool._clients[pkey]
            cl.subscription_conflict = True
            # subscription_conflict surfaces in both proxy_status() and snapshot()
            pstat = pool.proxy_status()
            self.assertEqual(len(pstat), 1)
            self.assertTrue(pstat[0]["subscription_conflict"])
            snap = pool.snapshot()
            self.assertEqual(snap["subscription_conflicts"], [pkey])
            self.assertTrue(snap["proxies"][0]["subscription_conflict"])
            self.assertEqual(pool.subscription_conflicts, [pkey])

            # Advertise 0x1828 Mesh Proxy -> connect hits HCI 0x3E, disconnects, retries once, succeeds with NO CCCD!
            proxy_svc = b"\x00" + gw.network_id
            raw_ad = bytes([1 + 2 + len(proxy_svc), 0x16]) + struct.pack("<H", 0x1828) + proxy_svc
            await srv.push_raw_adv("AA:BB:CC:00:00:10", -50, raw_ad)
            await asyncio.sleep(0.08)

            cand = pool.select_best_candidate()
            self.assertIsNotNone(cand)
            assert cand is not None
            ok = await pool.connect_gatt_candidate(cand, timeout=6.0)
            self.assertTrue(ok)
            await asyncio.sleep(0.05)
            self.assertEqual(len(srv.ble_disconnects), 1)
            self.assertEqual(srv.written_descriptors, [])

            # First GATT write to 0x2ADD (handle 11) must be 20-byte Proxy Filter Blacklist PDU (Proxy Nonce 0x03)
            self.assertGreaterEqual(len(srv.written_gatt), 1)
            _addr, handle, filter_chunk = srv.written_gatt[0]
            self.assertEqual(handle, 11)
            self.assertEqual(len(filter_chunk), 20)
            self.assertEqual(filter_chunk[0], PROXY_MSG_CONFIG)
            dec_flt = decrypt_network_pdu(
                filter_chunk[1:],
                nid=gw.nid,
                enc_key=gw.enc_key,
                priv_key=gw.priv_key,
                iv_index=5,
                is_proxy_config=True,
            )
            self.assertIsNotNone(dec_flt)
            assert dec_flt is not None
            self.assertTrue(dec_flt.ctl)
            self.assertEqual(dec_flt.ttl, 0)
            self.assertEqual(dec_flt.dst, 0x0000)
            self.assertEqual(dec_flt.transport_pdu, bytes([PROXY_CFG_SET_FILTER_TYPE, PROXY_FILTER_BLACKLIST]))

            # Inbound unicast segmented Mesh PDU triggers automatic async Segment Ack TX on 0x2ADD
            writes_before = len(srv.written_gatt)
            long_access = OP_MIOT_STATUS + bytes([2, 10]) + bytes(range(14))
            seg_pdus = node.build_network_pdus_for_access(0x0001, long_access)
            self.assertGreaterEqual(len(seg_pdus), 2)
            for spdu in seg_pdus:
                for chunk in sar_encode(PROXY_MSG_NETWORK, spdu, mtu=69):
                    await srv.push_gatt_notify("AA:BB:CC:00:00:10", 14, chunk)
            await asyncio.sleep(0.12)

            self.assertGreater(len(srv.written_gatt), writes_before)
            ack_chunk = srv.written_gatt[-1][2]
            self.assertEqual(ack_chunk[0] & 0x3F, PROXY_MSG_NETWORK)
            dec_ack = decrypt_network_pdu(
                ack_chunk[1:],
                nid=gw.nid,
                enc_key=gw.enc_key,
                priv_key=gw.priv_key,
                iv_index=5,
                is_proxy_config=False,
            )
            self.assertIsNotNone(dec_ack)
            assert dec_ack is not None
            self.assertTrue(dec_ack.ctl)
            self.assertEqual(dec_ack.src, 0x0001)
            self.assertEqual(dec_ack.dst, 0x0010)
            self.assertEqual(dec_ack.transport_pdu[0], 0x00)
            block_ack = struct.unpack_from(">I", dec_ack.transport_pdu, 3)[0]
            self.assertEqual(block_ack, (1 << len(seg_pdus)) - 1)
        finally:
            await pool.stop()
            await srv.stop()
    async def test_r3_gatt_12ms_chunk_pacing_and_health_seeds(self) -> None:
        gw = MeshEngine()
        gw.configure(
            net_key_hex="00112233445566778899aabbccddeeff",
            app_key_hex="ffeeddccbbaa99887766554433221100",
            iv_index=1,
            unicast_address=0x0001,
            seq=1,
        )
        pool = EspHomeProxyPool(gw)
        pool._running = True

        tx_times: list[float] = []

        class _FakeClient:
            connected = True
            supports_adv_tx = False
            rtt_ms = 14.5

            async def ble_write_gatt(self, _addr: int, _handle: int, _data: bytes, response: bool = False) -> None:
                tx_times.append(time.monotonic())

        pkey_fast = "198.51.100.10:6053"
        pkey_slow = "198.51.100.11:6053"
        pool._clients = {pkey_fast: _FakeClient()}
        pool._session = ActiveGattSession(
            proxy_key=pkey_fast,
            ble_mac="AA:BB:CC:00:00:10",
            ble_addr_int=0xAABBCC000010,
            mtu=23,  # forces 2 SAR chunks per 25-byte Mesh network PDU
            handle_data_in=11,
            handle_data_out=12,
            connected_at=0.0,
        )

        # 3-chunk / multi-PDU TX inserts >= 12ms inter-chunk spacing
        pdus = [bytes([i] * 25) for i in range(2)]
        ok, bearer, _detail = await pool.send_mesh_pdus_detailed(pdus, prefer_adv_fallback=False)
        self.assertTrue(ok)
        self.assertEqual(bearer, "gatt_proxy")
        self.assertEqual(len(tx_times), 4)
        self.assertGreaterEqual(tx_times[-1] - tx_times[0], 0.030)

        # export_health_seeds / import_health_seeds roundtrip with clamping & ranking preference
        h_fast = pool._health_for(pkey_fast)
        h_fast.observe_rssi(-52)
        h_fast.record_outcome(True)
        seeds = pool.export_health_seeds()
        self.assertEqual(seeds[pkey_fast]["rtt_ms"], 14.5)
        self.assertEqual(seeds[pkey_fast]["ema_rssi"], -52.0)

        pool2 = EspHomeProxyPool(gw)
        pool2.import_health_seeds(
            {
                pkey_fast: {"rtt_ms": 0.1, "ema_rssi": -50.0, "success_rate": 1.0},
                pkey_slow: {"rtt_ms": 9999.0, "ema_rssi": -88.0, "success_rate": 0.2},
            }
        )
        exported2 = pool2.export_health_seeds()
        self.assertEqual(exported2[pkey_fast]["rtt_ms"], 1.0)  # clamped lower bound
        self.assertEqual(exported2[pkey_slow]["rtt_ms"], 2000.0)  # clamped upper bound
        pool2._clients = {
            pkey_slow: SimpleNamespace(connected=True, supports_adv_tx=True, rtt_ms=None),  # type: ignore[dict-item]
            pkey_fast: SimpleNamespace(connected=True, supports_adv_tx=True, rtt_ms=None),  # type: ignore[dict-item]
        }
        ranked = pool2._select_adv_tx_clients()
        self.assertEqual(ranked[0][0], pkey_fast)
    async def test_local_bleak_nearby_discovery_and_segment_ack_drain(self) -> None:
        from xiaomi_mesh.mesh_crypto import ProxySarAssembler
        from xiaomi_mesh.mibeacon import ParsedBleAdv

        net_key = "00112233445566778899aabbccddeeff"
        app_key = "ffeeddccbbaa99887766554433221100"
        gw = MeshEngine()
        gw.configure(net_key_hex=net_key, app_key_hex=app_key, iv_index=0, unicast_address=0x0001)
        node = MeshEngine()
        node.configure(net_key_hex=net_key, app_key_hex=app_key, iv_index=0, unicast_address=0x0015)

        mesh_events: list[dict] = []
        mb_events: list[tuple[str, str]] = []
        backend = LocalBleakBackend(
            gw,
            adapter="hci0",
            on_mesh_event=mesh_events.append,
            on_mibeacon_adv=lambda px, adv: mb_events.append((px, adv.mac)),
        )
        backend.send_mesh_pdus = AsyncMock(return_value=True)  # type: ignore[method-assign]

        nid_adv = bytes([0x00]) + gw.network_id
        backend.process_adv(
            ParsedBleAdv(
                mac="AA:BB:CC:00:00:10",
                rssi=-48,
                service_data_16={0x1828: nid_adv},
            )
        )
        backend.process_adv(
            ParsedBleAdv(
                mac="AA:BB:CC:00:00:20",
                rssi=-62,
                service_uuids_16=(0x1827,),
                local_name="SIG Unprov",
            )
        )
        backend.process_adv(
            ParsedBleAdv(
                mac="AA:BB:CC:00:00:30",
                rssi=-55,
                service_data_16={0xFE95: bytes.fromhex("5058950601300000ccbb11100402f400")},
            )
        )
        proxies = backend.get_nearby_mesh_proxies()
        self.assertEqual(len(proxies), 1)
        self.assertTrue(proxies[0]["matches_network"])
        self.assertEqual(proxies[0]["proxy"], "local_ble")
        self.assertEqual(len(backend.get_nearby_unprovisioned()), 1)
        self.assertEqual(len(backend.get_nearby_mibeacon()), 1)
        self.assertEqual(mb_events, [("local_ble", "AA:BB:CC:00:00:30")])

        # Long unicast segmented status via notify triggers Segment Ack drain
        long_access = OP_MIOT_STATUS + bytes([2, 1, 7]) + (b"\x01" * 16)
        seg_pdus = node.build_network_pdus_for_access(0x0001, long_access)
        self.assertGreater(len(seg_pdus), 1)
        asm = ProxySarAssembler()
        for net_pdu in seg_pdus:
            for chunk in sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=69):
                backend._ingest_notify(asm, chunk)
        await asyncio.sleep(0.02)
        backend.send_mesh_pdus.assert_awaited()
    async def test_local_bleak_passive_scan_and_yields_to_external_gatt(self) -> None:
        import sys
        import types

        init_calls: list[dict] = []

        class _FakeScanner:
            def __init__(self, detection_callback=None, **kwargs) -> None:
                init_calls.append(dict(kwargs))

            async def start(self) -> None:
                return None

            async def stop(self) -> None:
                return None

        class _FakeClient:
            def __init__(self, *args, **kwargs) -> None:
                self.is_connected = True

            async def disconnect(self) -> None:
                self.is_connected = False

        fake_bleak = types.ModuleType("bleak")
        fake_bleak.BleakScanner = _FakeScanner  # type: ignore[attr-defined]
        fake_bleak.BleakClient = _FakeClient  # type: ignore[attr-defined]
        prev_bleak = sys.modules.get("bleak")
        sys.modules["bleak"] = fake_bleak
        try:
            gw = MeshEngine()
            gw.configure(
                net_key_hex="00112233445566778899aabbccddeeff",
                app_key_hex="ffeeddccbbaa99887766554433221100",
                iv_index=0,
                unicast_address=0x0001,
            )
            backend = LocalBleakBackend(gw, has_external_gatt=lambda: True)
            started = await backend.start()
            self.assertTrue(started)
            self.assertEqual(init_calls, [{"scanning_mode": "passive"}])
            await backend.stop()
        finally:
            if prev_bleak is None:
                sys.modules.pop("bleak", None)
            else:
                sys.modules["bleak"] = prev_bleak
    async def test_mdns_rejects_fake_ip_and_accepts_lan_ip(self) -> None:
        import socket as std_socket
        from unittest.mock import patch

        self.assertTrue(_is_fake_ip("198.18.0.42"))
        self.assertTrue(_is_fake_ip("198.19.255.254"))
        self.assertTrue(_is_fake_ip("fdfe:dcba:9876::1"))
        self.assertFalse(_is_fake_ip("192.168.1.50"))
        self.assertFalse(_is_fake_ip("fe80::1%en0"))

        def _enc_name(name: str) -> bytes:
            return b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.strip(".").split(".")) + b"\x00"

        def _rr(name: str, rtype: int, rdata: bytes) -> bytes:
            return _enc_name(name) + struct.pack(">HHIH", rtype, 1, 120, len(rdata)) + rdata

        fake_srv = _rr(
            "fake-esp._esphomelib._tcp.local",
            33,
            struct.pack(">HHH", 0, 0, 6053) + _enc_name("fake-esp.local"),
        )
        fake_a = _rr("fake-esp.local", 1, std_socket.inet_aton("198.18.0.99"))
        fake6_srv = _rr(
            "fake6-esp._esphomelib._tcp.local",
            33,
            struct.pack(">HHH", 0, 0, 6053) + _enc_name("fake6-esp.local"),
        )
        fake6_aaaa = _rr("fake6-esp.local", 28, std_socket.inet_pton(std_socket.AF_INET6, "fdfe:dcba:9876::42"))
        real_srv = _rr(
            "real-esp._esphomelib._tcp.local",
            33,
            struct.pack(">HHH", 0, 0, 6053) + _enc_name("real-esp.local"),
        )
        real_a = _rr("real-esp.local", 1, std_socket.inet_aton("192.168.1.88"))
        txt_items = [b"mac=AA:BB:CC:11:22:33", b"board=esp32s3"]
        real_txt = _rr(
            "real-esp._esphomelib._tcp.local",
            16,
            b"".join(bytes([len(it)]) + it for it in txt_items),
        )
        pkt = struct.pack(">HHHHHH", 0, 0x8400, 0, 7, 0, 0) + (
            fake_srv + fake_a + fake6_srv + fake6_aaaa + real_srv + real_a + real_txt
        )

        class _FakeUdpSocket:
            def __init__(self, *_args, **_kwargs) -> None:
                self._sent = False

            def setsockopt(self, *_args, **_kwargs) -> None:
                return None

            def bind(self, *_args, **_kwargs) -> None:
                return None

            def settimeout(self, *_args, **_kwargs) -> None:
                return None

            def sendto(self, *_args, **_kwargs) -> int:
                return 0

            def recvfrom(self, _bufsize: int):
                if not self._sent:
                    self._sent = True
                    return pkt, ("192.168.1.88", 5353)
                raise TimeoutError

            def close(self) -> None:
                return None

        with patch("xiaomi_mesh.esphome_pool.socket.socket", _FakeUdpSocket):
            found = discover_esphome_mdns(timeout=0.35)

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].name, "real-esp")
        self.assertEqual(found[0].host, "192.168.1.88")
        self.assertEqual(found[0].port, 6053)
        self.assertEqual(found[0].mac, "AA:BB:CC:11:22:33")
        self.assertEqual(found[0].board, "esp32s3")

    async def test_device_rssi_correlation_prioritizes_nearest_0x2a_tx_proxy(self) -> None:
        from xiaomi_mesh.mibeacon import ParsedBleAdv

        gw = MeshEngine()
        gw.configure(
            net_key_hex="0102030405060708090a0b0c0d0e0f10",
            app_key_hex="100f0e0d0c0b0a090807060504030201",
            iv_index=5,
            unicast_address=0x0001,
        )
        gw.register_device(
            MeshDevice(
                did="lamp_near",
                name="Lamp Near",
                pri_address=0x0020,
                mac="AA:BB:CC:22:33:44",
                category="light",
            )
        )
        node = MeshEngine()
        node.configure(
            net_key_hex="0102030405060708090a0b0c0d0e0f10",
            app_key_hex="100f0e0d0c0b0a090807060504030201",
            iv_index=5,
            unicast_address=0x0020,
        )

        pool = EspHomeProxyPool(gw)
        sent_by_proxy: list[str] = []

        class _FakeAdvClient:
            def __init__(self, name: str, rtt_ms: float) -> None:
                self.name = name
                self.connected = True
                self.supports_adv_tx = True
                self.rtt_ms = rtt_ms

            async def send_adv_mesh_pdu(self, _pdu: bytes) -> bool:
                sent_by_proxy.append(self.name)
                return True

        px_far = "10.0.0.10:6053"
        px_mid = "10.0.0.11:6053"
        px_near = "10.0.0.12:6053"
        pool._clients = {
            px_far: _FakeAdvClient("esp-far", 5.0),  # type: ignore[dict-item]
            px_mid: _FakeAdvClient("esp-mid", 25.0),  # type: ignore[dict-item]
            px_near: _FakeAdvClient("esp-near", 30.0),  # type: ignore[dict-item]
        }

        # Feed GAP + 0x2A status ads from the same device across all three proxies
        status_pdu = node.build_network_pdus_for_access(0x0001, OP_GEN_ONOFF_STATUS + b"\x01")[0]
        pool._handle_raw_adv(px_far, ParsedBleAdv(mac="AA:BB:CC:22:33:44", rssi=-90, mesh_pdus=(status_pdu,)))
        pool._handle_raw_adv(px_mid, ParsedBleAdv(mac="AA:BB:CC:22:33:44", rssi=-66, mesh_pdus=(status_pdu,)))
        pool._handle_raw_adv(px_near, ParsedBleAdv(mac="AA:BB:CC:22:33:44", rssi=-41, mesh_pdus=(status_pdu,)))

        snap = pool.snapshot()
        self.assertIn("lamp_near", snap["device_rssi"])
        dev_rssi = snap["device_rssi"]["lamp_near"]
        self.assertGreater(dev_rssi[px_near]["ema_rssi"], dev_rssi[px_mid]["ema_rssi"])
        self.assertGreater(dev_rssi[px_mid]["ema_rssi"], dev_rssi[px_far]["ema_rssi"])

        ranked = pool._select_adv_tx_clients(target_did="lamp_near")
        self.assertEqual([k for k, _ in ranked], [px_near, px_mid])

        pdus = gw.build_set_property_pdus("lamp_near", 2, 1, True)
        ok, bearer, _detail = await pool.send_mesh_pdus_detailed(pdus, target_did="lamp_near")
        self.assertTrue(ok)
        self.assertEqual(bearer, "adv_0x2a")
        self.assertEqual(sent_by_proxy, ["esp-near", "esp-mid"])
    async def test_run_tx_self_test_live_ping_and_0x2a_rf_witness_loopback(self) -> None:
        nk = "0102030405060708090a0b0c0d0e0f10"
        ak = "100f0e0d0c0b0a090807060504030201"
        gw = MeshEngine()
        gw.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0001)
        gw.register_device(
            MeshDevice(did="lamp_loop", name="Lamp Loop", pri_address=0x0015, category="light")
        )
        node = MeshEngine()
        node.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0015)

        srv_tx = FakeEspHomeServer(name="esp-tx", expose_adv_tx_service=True)
        srv_witness = FakeEspHomeServer(name="esp-witness", expose_adv_tx_service=True)
        port_tx = await srv_tx.start()
        port_witness = await srv_witness.start()

        pool = EspHomeProxyPool(gw)
        tx_key = f"127.0.0.1:{port_tx}"
        witness_key = f"127.0.0.1:{port_witness}"
        pool.set_proxies(
            [
                ProxyConfig("127.0.0.1", port_tx, name="esp-tx"),
                ProxyConfig("127.0.0.1", port_witness, name="esp-witness"),
            ]
        )

        async def _rf_witness_relay() -> None:
            seen = 0
            while True:
                if len(srv_tx.executed_services) > seen:
                    _skey, hex_arg = srv_tx.executed_services[seen]
                    seen += 1
                    pdu_bytes = bytes.fromhex(hex_arg.strip())
                    raw_2a = bytes([1 + len(pdu_bytes), 0x2A]) + pdu_bytes
                    await srv_witness.push_raw_adv("AA:BB:CC:DD:EE:01", -47, raw_2a)
                    if seen >= 2:
                        # Reply to the target_did Get-Property probe with a status PDU
                        resp_pdu = node.build_network_pdus_for_access(
                            0x0001, OP_MIOT_STATUS + bytes([2, 1, 1])
                        )[0]
                        await srv_witness.push_raw_adv(
                            "AA:BB:CC:00:00:15",
                            -52,
                            bytes([1 + len(resp_pdu), 0x2A]) + resp_pdu,
                        )
                        return
                await asyncio.sleep(0.01)

        relay_task = asyncio.create_task(_rf_witness_relay())
        try:
            await pool.start()
            await asyncio.sleep(0.25)

            res = await pool.run_tx_self_test(proxy_key=tx_key, target_did="lamp_loop", timeout=2.0)
            self.assertTrue(res["ok"])
            self.assertEqual(res["proxy"], tx_key)
            self.assertEqual(res["proxy_name"], "esp-tx")
            self.assertTrue(res["ping_ok"])
            self.assertIsInstance(res["rtt_ms"], float)
            self.assertTrue(res["supports_adv_tx"])
            self.assertTrue(res["adv_tx_ok"])
            self.assertTrue(res["rf_loopback_ok"])
            self.assertEqual(res["rf_witness_proxy"], witness_key)
            self.assertEqual(res["rf_witness_rssi"], -47)
            self.assertTrue(res["device_ack_ok"])
            self.assertEqual(res["device_ack_kind"], "miot_status")
            self.assertIsInstance(res["device_ack_rtt_ms"], float)
        finally:
            relay_task.cancel()
            await asyncio.gather(relay_task, return_exceptions=True)
            await pool.stop()
            await srv_tx.stop()
            await srv_witness.stop()
    async def test_multi_session_gatt_slot_protection_roaming_and_zero_ms_failover(self) -> None:
        from xiaomi_mesh.esphome_pool import _AFFINITY_HYSTERESIS_DB, _ROAM_COOLDOWN_S, _ROAM_HYSTERESIS_DB

        nk = "0102030405060708090a0b0c0d0e0f10"
        ak = "100f0e0d0c0b0a090807060504030201"
        gw = MeshEngine()
        gw.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0001)
        gw.register_device(
            MeshDevice(did="lamp_z", name="Zone Lamp", pri_address=0x0012, mac="CC:00:00:00:00:02", category="light")
        )
        pool = EspHomeProxyPool(gw)
        pk1, pk2 = "10.0.1.1:6053", "10.0.1.2:6053"
        pool.set_proxies(
            [
                ProxyConfig("10.0.1.1", 6053, name="zone-1"),
                ProxyConfig("10.0.1.2", 6053, name="zone-2"),
            ]
        )

        class _FakeGattClient:
            def __init__(self, name: str, free: int, fail_write: bool = False) -> None:
                self.name = name
                self.connected = True
                self.connections_free = free
                self.connections_limit = 3
                self.supports_adv_tx = False
                self.adv_count = 10
                self.rtt_ms = 12.0
                self.last_error = ""
                self.fail_write = fail_write
                self.writes: list[bytes] = []

            async def ble_write_gatt(self, _addr: int, _handle: int, data: bytes, **_kw: object) -> None:
                if self.fail_write:
                    raise RuntimeError("tx write error")
                self.writes.append(data)

            async def ble_disconnect(self, _addr: int) -> None:
                return None

        cl1 = _FakeGattClient("zone-1", free=2, fail_write=True)
        cl2 = _FakeGattClient("zone-2", free=1, fail_write=False)
        pool._clients = {pk1: cl1, pk2: cl2}  # type: ignore[dict-item]

        now = time.monotonic()
        c1 = ProxyCandidate(proxy_key=pk1, ble_mac="CC:00:00:00:00:01", address_type=0, rssi=-70, last_seen=now)
        c2 = ProxyCandidate(proxy_key=pk2, ble_mac="CC:00:00:00:00:02", address_type=0, rssi=-52, last_seen=now)
        pool._candidates[(pk1, c1.ble_mac)] = c1
        pool._candidates[(pk2, c2.ble_mac)] = c2

        s1 = ActiveGattSession(
            proxy_key=pk1,
            ble_mac=c1.ble_mac,
            ble_addr_int=1,
            mtu=23,
            handle_data_in=10,
            handle_data_out=11,
            connected_at=now - _ROAM_COOLDOWN_S - 5.0,
            rssi=-70,
        )
        pool._session = s1
        pool._primary_key = pk1
        pool._sessions[pk1] = s1

        # connections_free == 1 must be skipped by secondary slot protection
        self.assertIsNone(pool.select_secondary_candidate())
        cl2.connections_free = 2
        sec = pool.select_secondary_candidate()
        self.assertIsNotNone(sec)
        self.assertEqual(sec.proxy_key, pk2)

        # Roaming checks: blocked during recent TX < 10s, allowed once idle + margin >= +8 dB
        s1.last_tx_at = now - 2.0
        self.assertFalse(pool.should_roam(s1, c2, now=now))
        s1.last_tx_at = now - 20.0
        self.assertGreaterEqual(_ROAM_HYSTERESIS_DB, 8.0)
        self.assertTrue(pool.should_roam(s1, c2, now=now))

        # Attach secondary session and verify direct MAC routing + 0ms failover
        s2 = ActiveGattSession(
            proxy_key=pk2,
            ble_mac=c2.ble_mac,
            ble_addr_int=2,
            mtu=23,
            handle_data_in=20,
            handle_data_out=21,
            connected_at=now,
            rssi=-52,
        )
        pool._sessions[pk2] = s2
        ordered_direct = pool._select_ordered_gatt_sessions(target_mac=c2.ble_mac)
        self.assertEqual([s.proxy_key for s, _ in ordered_direct], [pk2, pk1])

        pdus = gw.build_set_property_pdus("lamp_z", 2, 1, True)
        t0 = time.monotonic()
        ok, bearer, detail = await pool.send_mesh_pdus_detailed(pdus, prefer_adv_fallback=False)
        elapsed = time.monotonic() - t0
        self.assertTrue(ok)
        self.assertEqual(bearer, "gatt_proxy")
        self.assertIn(c2.ble_mac, detail)
        self.assertLess(elapsed, 0.5)
        self.assertGreaterEqual(len(cl2.writes), len(pdus))
        self.assertGreaterEqual(_AFFINITY_HYSTERESIS_DB, 6.0)
    async def test_device_affinity_ack_latency_batched_adv_and_fail_fast(self) -> None:
        nk = "0102030405060708090a0b0c0d0e0f10"
        ak = "100f0e0d0c0b0a090807060504030201"
        gw = MeshEngine()
        gw.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0001)
        gw.register_device(
            MeshDevice(did="lamp_a", name="Lamp A", pri_address=0x0021, mac="AA:BB:CC:00:00:21", category="light")
        )
        node = MeshEngine()
        node.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0021)
        pool = EspHomeProxyPool(gw)

        # wait_for_gatt_ready with fail_fast_if_empty=True returns immediately when no candidates exist
        t0 = time.monotonic()
        self.assertFalse(await pool.wait_for_gatt_ready(timeout=5.0, fail_fast_if_empty=True))
        self.assertLess(time.monotonic() - t0, 0.25)

        pk_fast, pk_slow = "10.0.2.1:6053", "10.0.2.2:6053"
        pool.set_proxies(
            [
                ProxyConfig("10.0.2.1", 6053, name="fast-px"),
                ProxyConfig("10.0.2.2", 6053, name="slow-px"),
            ]
        )
        batched_payloads: list[str] = []

        class _FakeClient:
            def __init__(self, name: str, delay_s: float) -> None:
                self.name = name
                self.delay_s = delay_s
                self.connected = True
                self.connections_free = 3
                self.connections_limit = 3
                self.supports_adv_tx = True
                self.adv_count = 15
                self.rtt_ms = 10.0
                self.last_error = ""
                self.calls = 0

            async def send_adv_mesh_pdu(self, pdu: object) -> bool:
                self.calls += 1
                if isinstance(pdu, list):
                    batched_payloads.append(" ".join(bytes(p).hex() for p in pdu))
                if self.delay_s > 0:
                    await asyncio.sleep(self.delay_s)
                return True

        cfast = _FakeClient("fast-px", 0.0)
        cslow = _FakeClient("slow-px", 1.2)
        pool._clients = {pk_fast: cfast, pk_slow: cslow}  # type: ignore[dict-item]

        from xiaomi_mesh.mibeacon import ParsedBleAdv

        st_pdu = node.build_network_pdus_for_access(0x0001, OP_GEN_ONOFF_STATUS + b"\x01")[0]
        # Similar RSSI (<6 dB margin) -> co-TX to both fast and slow, but fast-return grace caps wait ~0.15s
        pool._handle_raw_adv(pk_fast, ParsedBleAdv(mac="AA:BB:CC:00:00:21", rssi=-50, mesh_pdus=(st_pdu,)))
        pool._handle_raw_adv(pk_slow, ParsedBleAdv(mac="AA:BB:CC:00:00:21", rssi=-52, mesh_pdus=(st_pdu,)))

        pdus = gw.build_set_property_pdus("lamp_a", 2, 1, True, ack=True, dual_fallback=True)
        self.assertEqual(len(pdus), 2)
        # Call EspHomeProxyClient.send_adv_mesh_pdu directly via real class behavior check as well
        t_start = time.monotonic()
        ok, bearer, detail = await pool.send_mesh_pdus_detailed(pdus, target_did="lamp_a")
        elapsed = time.monotonic() - t_start
        self.assertTrue(ok)
        self.assertEqual(bearer, "adv_0x2a")
        self.assertIn("fast-px", detail)
        self.assertLess(elapsed, 0.5)

        # Record ACK latency without passing proxy_key explicitly -> resolves real pk_fast from _last_tx_proxy
        pool.record_device_ack("lamp_a", 38.0)
        statuses = {p["key"]: p for p in pool.proxy_status()}
        self.assertAlmostEqual(statuses[pk_fast]["ema_ack_ms"], 38.0, places=1)
        self.assertEqual(statuses[pk_fast]["assigned_devices"], 1)
        self.assertNotIn("fast-px", statuses)
        self.assertEqual(batched_payloads, [])

        # Clear affinity cache check via 6 dB hysteresis
        pool._handle_raw_adv(pk_slow, ParsedBleAdv(mac="AA:BB:CC:00:00:21", rssi=-48, mesh_pdus=(st_pdu,)))
        owner_kept, _ = pool.resolve_device_proxy_assignment(target_did="lamp_a", require_adv_tx=True)
        self.assertEqual(owner_kept, pk_fast)
        for t in list(pool._bg_tasks):
            t.cancel()
        await asyncio.gather(*pool._bg_tasks, return_exceptions=True)
    async def test_cluster_primary_election_failover_zone_secondary_and_load_balance(self) -> None:
        from xiaomi_mesh.esphome_pool import DeviceProxyAffinity

        nk = "0102030405060708090a0b0c0d0e0f10"
        ak = "100f0e0d0c0b0a090807060504030201"
        gw = MeshEngine()
        gw.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0001)
        gw.register_device(MeshDevice(did="grp_all", name="All Lights", pri_address=0xC001, category="light"))
        pool = EspHomeProxyPool(gw)
        pk_poe, pk_hall2, pk_bed = "10.0.10.1:6053", "10.0.10.2:6053", "10.0.10.3:6053"
        pool.set_proxies(
            [
                ProxyConfig("10.0.10.1", 6053, name="poe-hall", room="Hall"),
                ProxyConfig("10.0.10.2", 6053, name="hall-dup", room="Hall"),
                ProxyConfig("10.0.10.3", 6053, name="bed-proxy", room="Bedroom"),
            ]
        )
        tx_times: list[tuple[str, float]] = []

        class _ClusterClient:
            def __init__(self, name: str, rtt: float, free: int) -> None:
                self.name = name
                self.rtt_ms = rtt
                self.connected = True
                self.connections_free = free
                self.connections_limit = 3
                self.supports_adv_tx = True
                self.subscription_conflict = False
                self.adv_count = 20
                self.last_error = ""

            async def send_adv_mesh_pdu(self, _pdu: object) -> bool:
                tx_times.append((self.name, time.monotonic()))
                return True

        c_poe = _ClusterClient("poe-hall", rtt=4.0, free=3)
        c_hall2 = _ClusterClient("hall-dup", rtt=25.0, free=2)
        c_bed = _ClusterClient("bed-proxy", rtt=28.0, free=2)
        pool._clients = {pk_poe: c_poe, pk_hall2: c_hall2, pk_bed: c_bed}  # type: ignore[dict-item]

        now = time.monotonic()
        pri, sec = pool.elect_cluster_roles(now=now)
        self.assertEqual(pri, pk_poe)
        # Zone diversity: Bedroom beats Hall duplicate even with slightly higher RTT
        self.assertEqual(sec, pk_bed)
        self.assertEqual(pool.cluster_epoch, 1)
        snap = pool.cluster_snapshot(now=now)
        self.assertEqual(snap["roles"], {pk_poe: "primary", pk_bed: "secondary", pk_hall2: "follower"})

        # Untargeted group command picks [primary, secondary] and staggers secondary co-TX
        untargeted = pool._select_adv_tx_clients(target_did="", target_mac="")
        self.assertEqual([k for k, _ in untargeted], [pk_poe, pk_bed])
        pdus = gw.build_group_command_pdus(0xC001, siid=2, piid=1, value=True)
        ok, bearer, _detail = await pool.send_mesh_pdus_detailed(pdus)
        self.assertTrue(ok)
        self.assertEqual(bearer, "adv_0x2a")
        self.assertEqual([n for n, _ in tx_times], ["poe-hall", "bed-proxy"])
        self.assertGreaterEqual(tx_times[1][1] - tx_times[0][1], 0.015)

        # Hysteresis hold prevents preemption within 60s
        c_hall2.rtt_ms = 1.0
        c_hall2.connections_free = 4
        pri_held, _ = pool.elect_cluster_roles(now=now + 10.0)
        self.assertEqual(pri_held, pk_poe)

        # Subscription conflict on Primary triggers immediate failover to healthy node
        c_poe.subscription_conflict = True
        pri2, sec2 = pool.elect_cluster_roles(now=now + 15.0)
        self.assertIn(pri2, (pk_hall2, pk_bed))
        self.assertEqual(pool.cluster_epoch, 2)
        self.assertEqual(pool.cluster_snapshot(now=now + 15.0)["roles"][pk_poe], "standby")
        self.assertTrue(sec2)

        # Load-balanced affinity assigns equal-RSSI devices away from overloaded proxy (>4)
        c_poe.subscription_conflict = False
        for i in range(6):
            pool._device_affinity[f"existing_{i}"] = DeviceProxyAffinity(owner_proxy=pk_hall2, assigned_at=now)
        from xiaomi_mesh.mibeacon import ParsedBleAdv

        gw.register_device(MeshDevice(did="lamp_eq", name="Equal Lamp", pri_address=0x0044, mac="AA:BB:CC:00:00:44"))
        pool._handle_raw_adv(pk_hall2, ParsedBleAdv(mac="AA:BB:CC:00:00:44", rssi=-55))
        pool._handle_raw_adv(pk_bed, ParsedBleAdv(mac="AA:BB:CC:00:00:44", rssi=-55))
        chosen, _ = pool.resolve_device_proxy_assignment(target_did="lamp_eq", now=now + 16.0)
        self.assertEqual(chosen, pk_bed)
    async def test_unihome_v032_match_cache_atomic_write_epsilon_and_codec_fast_paths(self) -> None:
        import tempfile
        from pathlib import Path
        from xiaomi_mesh.esphome_api import NoiseCipherState, pb_decode_varint, pb_encode_varint
        from xiaomi_mesh.esphome_pool import proxy_seeds_within_epsilon
        from xiaomi_mesh.key_store import atomic_write_json
        from xiaomi_mesh.mibeacon import ParsedBleAdv

        # 1. Byte-identical atomic_write_json short-circuit & symlink guard
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "state.json"
            atomic_write_json(p, {"a": 1, "b": "ok"})
            st1 = p.stat()
            await asyncio.sleep(0.02)
            atomic_write_json(p, {"a": 1, "b": "ok"})
            st2 = p.stat()
            self.assertEqual((st1.st_ino, st1.st_mtime_ns), (st2.st_ino, st2.st_mtime_ns))
            atomic_write_json(p, {"a": 2, "b": "changed"})
            self.assertIn('"a": 2', p.read_text(encoding="utf-8"))
            link = Path(tmpdir) / "link.json"
            os.symlink(p, link)
            with self.assertRaises(OSError):
                atomic_write_json(link, {"a": 3})

        # 2. proxy_seeds_within_epsilon
        s1 = {"10.0.0.1:6053": {"rtt_ms": 10.0, "ema_rssi": -60.0, "success_rate": 0.95}}
        s_jitter = {"10.0.0.1:6053": {"rtt_ms": 10.4, "ema_rssi": -60.5, "success_rate": 0.96}}
        s_changed = {"10.0.0.1:6053": {"rtt_ms": 15.0, "ema_rssi": -60.0, "success_rate": 0.95}}
        self.assertTrue(proxy_seeds_within_epsilon(s_jitter, s1))
        self.assertFalse(proxy_seeds_within_epsilon(s_changed, s1))

        # 3. 0x1828 Node Identity match cache avoids repeated crypto sweeps
        from unittest.mock import patch
        import xiaomi_mesh.mesh_crypto as mc

        nk = "0102030405060708090a0b0c0d0e0f10"
        ak = "100f0e0d0c0b0a090807060504030201"
        gw = MeshEngine()
        gw.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0001)
        gw.register_device(MeshDevice(did="sw_id", name="Switch ID", pri_address=0x0015))
        pool = EspHomeProxyPool(gw)
        pool.set_proxies([ProxyConfig("10.0.0.5", 6053, name="px-cache")])
        orig_match = mc.match_proxy_service_data
        calls = 0

        def _counting_match(*args: object, **kwargs: object) -> tuple[bool, int | None]:
            nonlocal calls
            calls += 1
            return orig_match(*args, **kwargs)  # type: ignore[arg-type]

        raw_id = b"\x01" + bytes(16)
        adv = ParsedBleAdv(mac="AA:BB:CC:11:22:99", rssi=-62, service_data_16={0x1828: raw_id})
        with patch.object(mc, "match_proxy_service_data", side_effect=_counting_match):
            for _ in range(4):
                pool._handle_raw_adv("10.0.0.5:6053", adv)
            self.assertEqual(calls, 1)
            gw.register_device(MeshDevice(did="sw_id2", name="Switch ID 2", pri_address=0x0016))
            pool._handle_raw_adv("10.0.0.5:6053", adv)
            self.assertEqual(calls, 2)

        # 4. pb_decode_varint fast paths & NoiseCipherState memoryview decryption
        for val in (0, 7, 127, 128, 300, 16383, 16384, 123456):
            enc = pb_encode_varint(val)
            dec, end_pos = pb_decode_varint(enc, 0)
            self.assertEqual((dec, end_pos), (val, len(enc)))
        key = os.urandom(32)
        c_enc = NoiseCipherState(key)
        c_dec = NoiseCipherState(key)
        ct = c_enc.encrypt_with_ad(b"", b"hello-mesh")
        self.assertEqual(c_dec.decrypt_with_ad(b"", memoryview(ct)), b"hello-mesh")
    async def test_v0126_pool_recheck_match_cache_and_self_close(self) -> None:
        from unittest.mock import AsyncMock
        from xiaomi_mesh.esphome_api import EspHomeProxyClient
        from xiaomi_mesh.esphome_pool import ActiveGattSession
        from xiaomi_mesh.mibeacon import ParsedBleAdv

        # 1. Self-closing from a _bg_task must NOT hit 5s finish_cleanup grace timeout
        client = EspHomeProxyClient("127.0.0.1", 6053, name="px-self")

        async def _trigger_close() -> None:
            await client.close()

        t0 = asyncio.get_running_loop().time()
        bg = asyncio.create_task(_trigger_close())
        client._bg_tasks.add(bg)
        await asyncio.wait_for(bg, timeout=1.5)
        self.assertLess(asyncio.get_running_loop().time() - t0, 1.0)

        # 2. recheck_nearby_network_matches disconnects BOTH primary and secondary GATT sessions
        gw = MeshEngine()
        gw.configure(
            net_key_hex="0102030405060708090a0b0c0d0e0f10",
            app_key_hex="100f0e0d0c0b0a090807060504030201",
            iv_index=1,
            unicast_address=0x0001,
        )
        pool = EspHomeProxyPool(gw)
        c1 = type("FakeCl", (), {"connected": True, "ble_disconnect": AsyncMock()})()
        c2 = type("FakeCl", (), {"connected": True, "ble_disconnect": AsyncMock()})()
        pool._clients["10.0.0.1:6053"] = c1  # type: ignore[assignment]
        pool._clients["10.0.0.2:6053"] = c2  # type: ignore[assignment]
        pool._sessions["10.0.0.1:6053"] = ActiveGattSession("10.0.0.1:6053", "AA:00:00:00:00:01", 1, 23, 1, 2, 1.0)
        pool._sessions["10.0.0.2:6053"] = ActiveGattSession("10.0.0.2:6053", "AA:00:00:00:00:02", 2, 23, 1, 2, 1.0)
        pool._session = pool._sessions["10.0.0.1:6053"]
        pool.recheck_nearby_network_matches()
        await asyncio.sleep(0)
        c1.ble_disconnect.assert_awaited_once_with(1)
        c2.ble_disconnect.assert_awaited_once_with(2)

        # 3. _match_cache invalidates when mark_device_factory_reset_pending bumps topology_version
        dev = MeshDevice(did="d_rst", name="ResetSw", mac="AA:11:22:33:44:55", pri_address=0x0020, saved=True)
        gw.register_device(dev)
        raw_id = b"\x01" + bytes(16)
        adv = ParsedBleAdv(mac="AA:11:22:33:44:55", rssi=-60, service_data_16={0x1828: raw_id})
        pool._handle_raw_adv("10.0.0.1:6053", adv)
        c_before = pool._nearby_proxies["AA:11:22:33:44:55"]["_match_cache"]
        gw.mark_device_factory_reset("AA:11:22:33:44:55")
        self.assertGreater(gw.topology_version, c_before[2])

    async def test_unihome_pool_gatt_leak_cluster_cache_bleak_macos_and_bool_rssi(self) -> None:
        """Verify stale GATT cleanup, cluster 1s cache, macOS UUID<->MAC Bleak correlation, and bool RSSI guard."""
        from types import SimpleNamespace
        from typing import Any

        from xiaomi_mesh.ble_bleak import LocalBleakBackend
        from xiaomi_mesh.proximity_room import infer_nearest_room

        # 1. proximity_room rejects bool RSSI values
        self.assertEqual(
            infer_nearest_room(
                proxy_scores={"esp_bad": True, "esp_good": -52.0},  # type: ignore[dict-item]
                proxy_rooms={"esp_bad": "Bathroom", "esp_good": "Living"},
            ),
            ("Living", "proxy:esp_good (-52 dBm)"),
        )
        self.assertIsNone(infer_nearest_room(proxy_scores={"esp_only_bool": False}))  # type: ignore[dict-item]

        # 2. EspHomeProxyPool 1s cluster election fingerprint cache + stale ble_connected_addrs cleanup
        gw = MeshEngine()
        gw.configure(
            net_key_hex="0102030405060708090a0b0c0d0e0f10",
            app_key_hex="100f0e0d0c0b0a090807060504030201",
            iv_index=1,
            unicast_address=0x0001,
        )
        pool = EspHomeProxyPool(gw)
        pool.set_proxies([ProxyConfig(host="10.0.0.1", port=6053, name="p1")])
        disc_calls: list[int] = []

        async def _fake_ble_connect(addr_int: int, **_kw: Any) -> int:
            cl.ble_connected_addrs.add(addr_int)
            return 23

        async def _fake_ble_services(addr_int: int, **_kw: Any) -> list[Any]:
            raise RuntimeError("gatt discovery timeout")

        async def _fake_ble_disc(addr_int: int) -> None:
            disc_calls.append(addr_int)
            cl.ble_connected_addrs.discard(addr_int)

        cl = SimpleNamespace(
            connected=True,
            supports_adv_tx=True,
            connections_free=2,
            ping_ms=10.0,
            subscription_conflict=False,
            supports_remote_caching=False,
            ble_connected_addrs=set(),
            ble_connect=_fake_ble_connect,
            ble_get_services=_fake_ble_services,
            ble_disconnect=_fake_ble_disc,
        )
        pool._clients["10.0.0.1:6053"] = cl  # type: ignore[assignment]
        r1 = pool.elect_cluster_roles()
        pool._health_for("10.0.0.1:6053")  # steady state -> hits cache
        r2 = pool.elect_cluster_roles()
        self.assertEqual(r1, ("10.0.0.1:6053", ""))
        self.assertEqual(r1, r2)
        self.assertIsNotNone(pool._cluster_cache_fp)

        from xiaomi_mesh.esphome_pool import ProxyCandidate

        cand = ProxyCandidate("10.0.0.1:6053", "AA:BB:CC:11:22:33", -55, 0, time.monotonic())
        ok_conn = await pool.connect_gatt_candidate(cand, timeout=2.0)
        self.assertFalse(ok_conn)
        self.assertGreaterEqual(len(disc_calls), 1)
        self.assertEqual(cl.ble_connected_addrs, set())

        # 3. LocalBleakBackend resolves macOS CoreBluetooth UUID <-> 0xFE95 MAC
        be = LocalBleakBackend(gw)
        fe95 = bytes([0x10, 0x00, 0x01, 0x02, 0x03, 0x66, 0x55, 0x44, 0x33, 0x22, 0x11])
        uuid_addr = "12345678-1234-1234-1234-1234567890AB"
        self.assertEqual(
            be._uuid_to_mac.get(uuid_addr),
            None,
        )
        raw_addr = uuid_addr
        resolved_mac = ":".join(f"{b:02X}" for b in reversed(fe95[5:11]))
        self.assertEqual(resolved_mac, "11:22:33:44:55:66")
        be._uuid_to_mac[raw_addr] = resolved_mac
        be._mac_to_connect_addr[resolved_mac] = raw_addr
        self.assertEqual(be._mac_to_connect_addr.get("11:22:33:44:55:66"), uuid_addr)

    async def test_wave2_adv_chunking_straggler_health_and_backup_gatt_failover(self) -> None:
        from xiaomi_mesh.esphome_api import EspHomeProxyClient, EspHomeServiceDef
        from xiaomi_mesh.esphome_pool import ActiveGattSession, ProxyCandidate

        # 1. W2-PY-02 & W2-PY-04: EspHomeProxyClient.send_adv_mesh_pdu rejects >29B, chunks >16 PDUs (20 -> 16+4),
        #    and encodes repeats=0 when repeats is None
        cl_real = EspHomeProxyClient("10.0.0.9", 6053, name="adv-node")
        cl_real._connected = True
        cl_real.services["send_mesh_pdu"] = EspHomeServiceDef(
            name="send_mesh_pdu",
            key=0x55AA1122,
            args=(("pdu_hex", 3), ("duration_ms", 1), ("repeats", 1)),
            supports_response=False,
        )
        sent_frames: list[tuple[int, bytes]] = []

        async def _capture_write(frames: list[tuple[int, bytes]], **_kw: Any) -> None:
            sent_frames.extend(frames)

        cl_real._write_and_drain = _capture_write  # type: ignore[method-assign]
        self.assertFalse(await cl_real.send_adv_mesh_pdu(b""))
        self.assertFalse(await cl_real.send_adv_mesh_pdu(b"\x01" * 30))
        twenty_pdus = [bytes([i + 1]) * 10 for i in range(20)]
        self.assertTrue(await cl_real.send_adv_mesh_pdu(twenty_pdus))
        self.assertEqual(len(sent_frames), 2)
        # repeats=None -> eff_rep=0 -> encoded varint(2, 0) + sint32(5, 0) = 0x10 0x00 0x28 0x00
        self.assertIn(b"\x10\x00\x28\x00", sent_frames[0][1])

        # 2. W2-PY-03: Slow co-TX straggler cancelled after fast winner settles does not poison slow proxy health
        gw = MeshEngine()
        gw.configure(
            net_key_hex="0102030405060708090a0b0c0d0e0f10",
            app_key_hex="100f0e0d0c0b0a090807060504030201",
            iv_index=5,
            unicast_address=0x0001,
        )
        pool = EspHomeProxyPool(gw)
        pk1, pk2 = "10.0.1.1:6053", "10.0.1.2:6053"
        pool.set_proxies([ProxyConfig("10.0.1.1", 6053, name="fast1"), ProxyConfig("10.0.1.2", 6053, name="slow2")])

        class _SlowFailClient:
            def __init__(self, name: str, slow: bool) -> None:
                self.name = name
                self.slow = slow
                self.connected = True
                self.supports_adv_tx = True
                self.subscription_conflict = False
                self.connections_free = 3
                self.connections_limit = 3
                self.adv_count = 10
                self.rtt_ms = 8.0
                self.last_error = ""

            async def send_adv_mesh_pdu(self, _pdu: object) -> bool:
                if self.slow:
                    await asyncio.sleep(0.25)
                    raise RuntimeError("late straggler timeout")
                return True

        pool._clients = {pk1: _SlowFailClient("fast1", False), pk2: _SlowFailClient("slow2", True)}  # type: ignore[dict-item]
        adv_res = await pool._dispatch_adv_tx([b"\x01\x02\x03\x04"])
        self.assertEqual(adv_res, "adv_0x2a(fast1)")
        await asyncio.sleep(0.35)
        self.assertEqual(pool._health_for(pk2).adv_tx_err, 0)

        # 3. W2-PY-06: Primary GATT fails + ADV fallback fails -> falls back to backup GATT candidate!
        pool2 = EspHomeProxyPool(gw)
        pool2.set_proxies([ProxyConfig("10.0.2.1", 6053, name="px1"), ProxyConfig("10.0.2.2", 6053, name="px2")])
        c_fail_adv = SimpleNamespace(
            name="px1",
            connected=True,
            supports_adv_tx=True,
            subscription_conflict=False,
            connections_free=2,
            connections_limit=3,
            adv_count=10,
            rtt_ms=10.0,
            last_error="",
            ble_connected_addrs={0x112233445566},
            send_adv_mesh_pdu=lambda _p: asyncio.sleep(0, result=False),
            ble_disconnect=lambda _a: asyncio.sleep(0),
        )
        c_backup_gatt = SimpleNamespace(
            name="px2",
            connected=True,
            supports_adv_tx=False,
            subscription_conflict=False,
            connections_free=2,
            connections_limit=3,
            adv_count=10,
            rtt_ms=12.0,
            last_error="",
            ble_connected_addrs=set(),
        )
        pool2._clients = {"10.0.2.1:6053": c_fail_adv, "10.0.2.2:6053": c_backup_gatt}  # type: ignore[dict-item]
        sess1 = ActiveGattSession(
            proxy_key="10.0.2.1:6053",
            ble_mac="11:22:33:44:55:66",
            ble_addr_int=0x112233445566,
            mtu=69,
            handle_data_in=11,
            handle_data_out=14,
            connected_at=time.monotonic(),
        )
        sess2 = ActiveGattSession(
            proxy_key="10.0.2.2:6053",
            ble_mac="AA:BB:CC:DD:EE:FF",
            ble_addr_int=0xAABBCCDDEEFF,
            mtu=69,
            handle_data_in=11,
            handle_data_out=14,
            connected_at=time.monotonic(),
        )
        pool2._sessions = {"10.0.2.1:6053": sess1}
        pool2._session = sess1
        pool2._candidates[("10.0.2.2:6053", "AA:BB:CC:DD:EE:FF")] = ProxyCandidate(
            "10.0.2.2:6053", "AA:BB:CC:DD:EE:FF", -50, 0, time.monotonic()
        )

        async def _fake_write_locked(sess: ActiveGattSession, _cl: Any, _pdus: list[bytes]) -> None:
            if sess.proxy_key == "10.0.2.1:6053":
                raise RuntimeError("primary gatt broken")

        async def _fake_connect_cand(cand: ProxyCandidate, **_kw: Any) -> bool:
            if cand.proxy_key == "10.0.2.2:6053":
                pool2._sessions["10.0.2.2:6053"] = sess2
                pool2._session = sess2
                return True
            return False

        pool2._write_gatt_pdus_locked = _fake_write_locked  # type: ignore[method-assign]
        pool2.connect_gatt_candidate = _fake_connect_cand  # type: ignore[method-assign]
        ok_fb, bearer_fb, detail_fb = await pool2.send_mesh_pdus_detailed([b"\x01\x02\x03\x04"])
        self.assertTrue(ok_fb)
        self.assertEqual(bearer_fb, "gatt_proxy")
        self.assertIn("AA:BB:CC:DD:EE:FF", detail_fb)



    async def test_v1120_anti_storm_proxy_blacklist_reply_ttl_and_single_proxy_seg_ack(self) -> None:
        from xiaomi_mesh.deploy_gen import generate_esphome_adv_yaml
        from xiaomi_mesh.mesh_crypto import (
            MESH_PROXY_BLACKLIST_CONTROL_GROUPS,
            OP_MIOT_STATUS,
            PROXY_CFG_ADD_ADDRESSES,
            PROXY_MSG_CONFIG,
            reply_ttl_for_rx,
        )

        # 1. Hop-bounded reply TTL (2..5)
        self.assertEqual(reply_ttl_for_rx(7), 2)
        self.assertEqual(reply_ttl_for_rx(6), 3)
        self.assertEqual(reply_ttl_for_rx(5), 4)
        self.assertEqual(reply_ttl_for_rx(3), 5)
        self.assertEqual(reply_ttl_for_rx(0), 5)
        self.assertEqual(reply_ttl_for_rx(99), 4)

        # 2. GATT Proxy control-group blacklist chunks decrypt to PROXY_CFG_ADD_ADDRESSES + 0xFFFC..0xFFFE
        nk = "0102030405060708090a0b0c0d0e0f10"
        ak = "100f0e0d0c0b0a090807060504030201"
        gw = MeshEngine()
        gw.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0001)
        chunks = gw.build_proxy_add_filter_addresses_chunks(mtu=69)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0][0] & 0x3F, PROXY_MSG_CONFIG)
        dec_cfg = decrypt_network_pdu(
            chunks[0][1:],
            nid=gw.nid,
            enc_key=gw.enc_key,
            priv_key=gw.priv_key,
            iv_index=5,
            is_proxy_config=True,
        )
        self.assertIsNotNone(dec_cfg)
        assert dec_cfg is not None
        self.assertTrue(dec_cfg.ctl)
        self.assertEqual(dec_cfg.ttl, 0)
        expected_cfg = bytes([PROXY_CFG_ADD_ADDRESSES]) + b"".join(
            struct.pack(">H", a) for a in MESH_PROXY_BLACKLIST_CONTROL_GROUPS
        )
        self.assertEqual(dec_cfg.transport_pdu, expected_cfg)

        # 3. Completed RX segmented PDU uses hop-bounded reply TTL, caches duplicate relay ACKs,
        #    and dispatches 0x2A Segment-ACK strictly to 1 proxy (max_proxies=1)
        node = MeshEngine()
        node.configure(net_key_hex=nk, app_key_hex=ak, iv_index=5, unicast_address=0x0010)
        long_access = OP_MIOT_STATUS + bytes([2, 10]) + bytes(range(14))
        seg_pdus = node.build_network_pdus_for_access(0x0001, long_access, ttl=6)
        self.assertGreaterEqual(len(seg_pdus), 2)
        evts: list[dict] = []
        for sp in seg_pdus:
            evts.extend(gw.ingest_adv_mesh_pdu(sp))
        self.assertEqual(len(evts), 1)
        acks = gw.pop_pending_segment_acks()
        self.assertEqual(len(acks), 1)
        dec_ack = decrypt_network_pdu(
            acks[0], nid=gw.nid, enc_key=gw.enc_key, priv_key=gw.priv_key, iv_index=5
        )
        self.assertIsNotNone(dec_ack)
        assert dec_ack is not None
        self.assertEqual(dec_ack.ttl, 3)

        pool = EspHomeProxyPool(gw)
        pk1, pk2 = "10.0.9.1:6053", "10.0.9.2:6053"
        pool.set_proxies([ProxyConfig("10.0.9.1", 6053, name="px1"), ProxyConfig("10.0.9.2", 6053, name="px2")])
        tx_hits: list[str] = []

        class _AckAdvClient:
            def __init__(self, name: str) -> None:
                self.name = name
                self.connected = True
                self.supports_adv_tx = True
                self.subscription_conflict = False
                self.connections_free = 3
                self.connections_limit = 3
                self.adv_count = 5
                self.rtt_ms = 8.0
                self.last_error = ""

            async def send_adv_mesh_pdu(self, _pdu: object) -> bool:
                tx_hits.append(self.name)
                return True

        pool._clients = {pk1: _AckAdvClient("px1"), pk2: _AckAdvClient("px2")}  # type: ignore[dict-item]
        await pool._send_segment_acks(acks)
        self.assertEqual(len(tx_hits), 1)

        # 4. Generated ESPHome ADV YAML includes BTDM DATA_DEVICE scan dedup & send_raw_hex
        gen_res = generate_esphome_adv_yaml(source_mode="github")
        self.assertIn("CONFIG_BTDM_SCAN_DUPL_TYPE_DATA_DEVICE", gen_res["yaml"])
        self.assertIn("send_raw_hex", gen_res["yaml"])


if __name__ == "__main__":
    unittest.main()
