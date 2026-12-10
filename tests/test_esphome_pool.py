"""Loopback multi-proxy RSSI selection, GATT Proxy roaming & 0x2B ADV TX tests."""
from __future__ import annotations

import asyncio
import base64
import os
import struct
import time
from types import SimpleNamespace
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


if __name__ == "__main__":
    unittest.main()
