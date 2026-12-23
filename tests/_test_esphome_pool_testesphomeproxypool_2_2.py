from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_esphome_pool', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestEspHomeProxyPoolSplitMixin2:
    __slots__ = ()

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
