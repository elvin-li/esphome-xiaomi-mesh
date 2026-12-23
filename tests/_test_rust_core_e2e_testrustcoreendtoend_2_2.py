from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_rust_core_e2e', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestRustCoreEndToEndSplitMixin2:
    __slots__ = ()

    async def test_incremental_sync_rust_runtime(self) -> None:
        """Coordinator _sync_rust_runtime diffs net cfg, mesh devices, MiBeacon keys, and proxies."""
        from unittest.mock import MagicMock

        saved, _store_backend = _install_ha_stubs()
        try:
            cc_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
            mesh_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
            const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
            ha_ce = sys.modules["homeassistant.config_entries"]

            nk_hex = _GOLDEN["mesh"]["net_key"]
            ak_hex = _GOLDEN["mesh"]["app_key"]
            bkey16 = _GOLDEN["mibeacon"]["bkey16"]
            mb_mac = _GOLDEN["mibeacon"]["mac"].upper()

            hass = _FakeHass(asyncio.get_running_loop())
            entry = ha_ce.ConfigEntry(
                "entry_inc_sync",
                {
                    const.CONF_NET_KEY: nk_hex,
                    const.CONF_APP_KEY: ak_hex,
                    const.CONF_IV_INDEX: 2,
                    const.CONF_UNICAST_ADDRESS: 0x7E88,
                    const.CONF_SEQ: 50,
                    const.CONF_DEVICES: [
                        {
                            "did": "d1",
                            "name": "Switch 1",
                            "mac": "AA:BB:CC:11:22:01",
                            "pri_address": 0x0010,
                            "ele_num": 1,
                            "model": "090615.switch.09dh2",
                            "category": "switch",
                        }
                    ],
                    const.CONF_MIBEACON_DEVICES: [
                        {"mac": mb_mac, "name": "HT", "model": "miaomiaoce.sensor_ht.t2", "beaconkey": bkey16}
                    ],
                },
            )
            coord = cc_mod.XiaomiMeshCoordinator(hass, entry)

            # Wrap coordinator.runtime with a spy that forwards to real MeshRuntime
            real_rt = coord.runtime
            spy_rt = MagicMock(wraps=real_rt)
            coord.runtime = spy_rt

            # Initial sync registers everything once
            coord._rust_synced_net_cfg = None
            coord._rust_synced_seq_ceiling = 0
            coord._rust_synced_mesh_devs.clear()
            coord._rust_synced_mb_keys.clear()
            coord._sync_rust_runtime()

            self.assertEqual(spy_rt.configure.call_count, 1)
            self.assertEqual(spy_rt.register_mesh_device.call_count, 1)
            self.assertEqual(spy_rt.register_mibeacon_key.call_count, 1)
            self.assertEqual(spy_rt.unregister_mesh_device.call_count, 0)
            self.assertEqual(spy_rt.unregister_mibeacon_key.call_count, 0)

            # No-op repeat sync performs zero calls
            spy_rt.reset_mock()
            coord._sync_rust_runtime()
            self.assertEqual(spy_rt.configure.call_count, 0)
            self.assertEqual(spy_rt.register_mesh_device.call_count, 0)
            self.assertEqual(spy_rt.register_mibeacon_key.call_count, 0)
            self.assertEqual(spy_rt.unregister_mesh_device.call_count, 0)
            self.assertEqual(spy_rt.unregister_mibeacon_key.call_count, 0)

            # Increasing mesh.seq / ceiling calls configure only (no device re-registration)
            coord.mesh.seq = 200
            spy_rt.reset_mock()
            coord._sync_rust_runtime()
            self.assertEqual(spy_rt.configure.call_count, 1)
            self.assertEqual(spy_rt.configure.call_args.kwargs["committed_watermark"], 200)
            self.assertEqual(spy_rt.register_mesh_device.call_count, 0)
            self.assertEqual(spy_rt.register_mibeacon_key.call_count, 0)

            # Adding d2 and removing d1, removing mb_mac
            coord.mesh.devices_by_did.pop("d1")
            d2 = mesh_mod.MeshDevice(
                did="d2",
                name="Switch 2",
                mac="AA:BB:CC:11:22:02",
                pri_address=0x0011,
                model="090615.switch.09dh2",
                category="switch",
            )
            coord.mesh.register_device(d2)
            coord._mibeacon_key_bytes.pop(mb_mac, None)
            spy_rt.reset_mock()
            coord._sync_rust_runtime()
            spy_rt.unregister_mesh_device.assert_called_once_with("d1")
            spy_rt.register_mesh_device.assert_called_once()
            self.assertEqual(spy_rt.register_mesh_device.call_args.args[0], "d2")
            spy_rt.unregister_mibeacon_key.assert_called_once_with(mb_mac)
            self.assertEqual(spy_rt.register_mibeacon_key.call_count, 0)

            # Changing iv_index clears _rust_synced_mesh_devs and re-registers d2
            coord.mesh.iv_index = 3
            spy_rt.reset_mock()
            coord._sync_rust_runtime()
            self.assertEqual(spy_rt.configure.call_count, 1)
            self.assertEqual(spy_rt.register_mesh_device.call_count, 1)
            self.assertEqual(spy_rt.register_mesh_device.call_args.args[0], "d2")
            self.assertEqual(real_rt.network_generation(), 1)
        finally:
            _restore_modules(saved)
    async def test_wave3_bridge_coordinator_and_regression_fixes(self) -> None:
        """Wave 3 regressions: 0x2A ACK, last_event str, SAR/ind/RPL, remove sync, beaconkey, _seq_store, batch."""
        from types import SimpleNamespace
        from unittest.mock import patch

        native = load_native()
        nk = bytes.fromhex(_GOLDEN["mesh"]["net_key"])
        ak = bytes.fromhex(_GOLDEN["mesh"]["app_key"])
        mac = "AA:BB:CC:DD:EE:FF"
        key16 = bytes(range(16))

        # 1. ingest_ble_adv_batch: exact tuples, non-exact fallback (bytearray / __index__), generator, bad len
        class _CustomIndex:
            def __index__(self) -> int:
                return -55

        rt_bat = native.MeshRuntime()
        rt_bat.register_mibeacon_key(mac, key16, model="miaomiaoce.sensor_ht.t2")
        f1 = _build_mibeacon_v4(1, key16, temp_raw=231)
        f2 = _build_mibeacon_v4(2, key16, temp_raw=232)
        f3 = _build_mibeacon_v4(3, key16, temp_raw=233)
        muts_mix = rt_bat.ingest_ble_adv_batch([
            ("p0", mac, -55, 0xFE95, f1, 1000),
            ("p0", mac, _CustomIndex(), 0xFE95, bytearray(f2), 2000),
            ("p0", mac, -55, 0xFE95, f3, 3000),
        ])
        self.assertGreaterEqual(len(muts_mix), 4)
        muts_gen = rt_bat.ingest_ble_adv_batch(
            (x for x in [("p0", mac, -55, 0xFE95, _build_mibeacon_v4(4, key16, temp_raw=234), 4000)])
        )
        self.assertEqual(len(muts_gen), 1)
        with self.assertRaises(ValueError):
            rt_bat.ingest_ble_adv_batch([("p0", mac, -55, 0xFE95, f1)])  # 5-tuple rejected

        # 2. ingest_ble_adv_with_status + SAR intermediate status 5 + mesh_seg_ack + RPL replay protection
        rt_sar = native.MeshRuntime()
        rt_sar.configure(nk, ak, iv_index=int(_GOLDEN["mesh"]["iv_index"]), unicast_address=0x7E88, seq=10)
        sar = _GOLDEN["mesh"]["sar_pair"]
        st0, muts0 = rt_sar.ingest_ble_adv_with_status("p0", "11:22:33:44:55:66", -50, 0x002A, bytes.fromhex(sar["pdu0"]), 100)
        self.assertIn(st0, (4, 5))
        if st0 == 4:
            self.assertEqual(muts0[0]["kind"], "mesh_seg_ack")
            self.assertIsInstance(muts0[0]["value"], bytes)
        st1, muts1 = rt_sar.ingest_ble_adv_with_status("p0", "11:22:33:44:55:66", -50, 0x002A, bytes.fromhex(sar["pdu1"]), 110)
        self.assertEqual(st1, 4)
        self.assertTrue(any(m["kind"] == "prop" for m in muts1))
        # Replay of segment 1 is blocked by SIG Mesh RPL
        st_rep, muts_rep = rt_sar.ingest_ble_adv_with_status("p0", "11:22:33:44:55:66", -50, 0x002A, bytes.fromhex(sar["pdu1"]), 120)
        self.assertEqual((st_rep, muts_rep), (1, ()))

        # 3. decode_esphome_raw_advs filters irrelevant ads while preserving total_count
        def _varint(v: int) -> bytes:
            out = bytearray()
            while True:
                b = v & 0x7F
                v >>= 7
                if v:
                    out.append(b | 0x80)
                else:
                    out.append(b)
                    break
            return bytes(out)

        def _raw_adv_pb(mac_hex: str, rssi: int, ad_bytes: bytes) -> bytes:
            rssi_zz = ((rssi << 1) ^ (rssi >> 31)) & 0xFFFFFFFF
            item = (
                _varint(1 << 3) + _varint(int(mac_hex.replace(":", ""), 16))
                + _varint(2 << 3) + _varint(rssi_zz)
                + _varint((4 << 3) | 2) + _varint(len(ad_bytes)) + ad_bytes
            )
            return _varint((1 << 3) | 2) + _varint(len(item)) + item

        irrel_ad = bytes([4, 0xFF, 0x4C, 0x00, 0x02])  # Apple mfr ad -> filtered out
        mb_ad = bytes([len(f1) + 3, 0x16, 0x95, 0xFE]) + f1
        msg93 = _raw_adv_pb("11:22:33:44:55:66", -70, irrel_ad) + _raw_adv_pb(mac, -52, mb_ad)
        total_cnt, parsed_items = native.decode_esphome_raw_advs(msg93)
        self.assertEqual(total_cnt, 2)
        self.assertEqual(len(parsed_items), 1)
        self.assertEqual(parsed_items[0]["rssi"], -52)
        self.assertIn(0xFE95, parsed_items[0]["service_data_16"])

        # 4. Coordinator: "value" ACK on 0x2A fast path, dev.last_event str, mesh_seg_ack/ind_ack, remove sync, stop
        saved, _store_backend = _install_ha_stubs()
        try:
            cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
            cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
            const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
            seq_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core._seq_store")
            ha_ce = sys.modules["homeassistant.config_entries"]

            hass = _FakeHass(asyncio.get_running_loop())
            entry = ha_ce.ConfigEntry(
                "entry_wave3",
                {
                    const.CONF_NET_KEY: nk.hex(),
                    const.CONF_APP_KEY: ak.hex(),
                    const.CONF_IV_INDEX: int(_GOLDEN["mesh"]["iv_index"]),
                    const.CONF_UNICAST_ADDRESS: 0x7E88,
                    const.CONF_DEVICES: [
                        {
                            "did": "sw_w3",
                            "name": "Wave3 Switch",
                            "mac": "AA:BB:CC:11:22:99",
                            "pri_address": 0x0022,
                            "ele_num": 1,
                            "model": "090615.switch.09dh2",
                            "category": "switch",
                        }
                    ],
                    const.CONF_MIBEACON_DEVICES: [
                        {"mac": mac, "did": "ble_mb_w3", "name": "Wave3 HT", "model": "miaomiaoce.sensor_ht.t2", "beaconkey": key16.hex()}
                    ],
                },
            )
            entry.version = 1
            hass.register_entry(entry)
            self.assertTrue(await cc.async_setup_entry(hass, entry))
            coord = entry.runtime_data
            dev = coord.mesh.devices_by_did["sw_w3"]

            # 4a. "value" ACK on 0x2A fast path & observe_properties backwards compat for "val"
            pend = coord._cmd_verifier.prepare("sw_w3", 2, 1, category="switch", target=True, max_retries=1)
            coord._last_tx_meta["sw_w3"] = (100.0, "ha_esphome_adv_0x2a", "esp_w3_send_mesh_pdu")
            ok_ack = coord._apply_runtime_mesh_mutations(
                [{"kind": "prop", "did": "sw_w3", "siid": 2, "piid": 1, "value": True}],
                100.12,
                {},
            )
            self.assertTrue(ok_ack)
            self.assertTrue(pend.matched)
            self.assertNotIn("sw_w3", coord._last_tx_meta)
            self.assertIsNotNone(coord.avg_ack_ms)

            pend2 = coord._cmd_verifier.prepare("sw_w3", 2, 1, category="switch", target=False, max_retries=1)
            coord._cmd_verifier.observe_properties("sw_w3", [{"siid": 2, "piid": 1, "val": False}])
            self.assertTrue(pend2.matched)

            # 4b. dev.last_event must be truncated str, event listener gets full dict with spec metadata
            ev_calls: list[tuple[str, int, int, dict[str, Any]]] = []
            coord._event_listeners["sw_w3"] = [lambda d, s, e, p: ev_calls.append((d, s, e, p))]
            dev.spec = SimpleNamespace(
                get_event=lambda s, e: SimpleNamespace(
                    slug="click", name="Click", service_type="switch"
                )
                if (s, e) == (5, 1)
                else None
            )
            long_hex = "ab" * 200
            ok_ev = coord._apply_runtime_mesh_mutations(
                [{"kind": "event", "did": "sw_w3", "siid": 5, "eiid": 1, "value": long_hex}],
                101.0,
                {},
            )
            self.assertTrue(ok_ev)
            self.assertIsInstance(dev.last_event, str)
            self.assertLessEqual(len(dev.last_event), 255)
            self.assertTrue(dev.last_event.startswith("Click ("))
            self.assertEqual(len(ev_calls), 1)
            self.assertEqual(ev_calls[0][3]["event_slug"], "click")
            self.assertEqual(ev_calls[0][3]["event_name"], "Click")
            self.assertEqual(ev_calls[0][3]["service_type"], "switch")

            # 4c. mesh_seg_ack & mesh_ind_ack enqueue encrypted network PDUs
            coord._running = False  # Keep _pending_seg_acks queued for inspection
            ok_acks = coord._apply_runtime_mesh_mutations(
                [
                    {"kind": "mesh_seg_ack", "did": "sw_w3", "key": "0x0022", "value": b"\x00\x00\x04\x00\x00\x00\x01"},
                    {"kind": "mesh_ind_ack", "did": "sw_w3", "key": "0x0022", "value": b"\xc4\x8f\x03\x05\x01"},
                ],
                102.0,
                {},
            )
            self.assertTrue(ok_acks)
            self.assertEqual(len(coord.mesh._pending_seg_acks), 2)
            coord.mesh._pending_seg_acks.clear()

            # 4d. rt_status == 5 intermediate SAR does NOT double-buffer into coord.mesh._segs
            real_rt = coord.runtime
            coord._running = True
            coord.mesh._segs.clear()
            coord.runtime = SimpleNamespace(ingest_ble_adv_with_status=lambda *_a, **_kw: (5, ()))  # type: ignore[assignment]
            try:
                sar_ad = bytes([len(bytes.fromhex(sar["pdu0"])) + 1, 0x2A]) + bytes.fromhex(sar["pdu0"])
                coord._ingest_ha_service_info(
                    SimpleNamespace(
                        address="AA:BB:CC:11:22:99",
                        rssi=-55,
                        service_data={},
                        service_uuids=[],
                        manufacturer_data={},
                        raw=sar_ad,
                        source="scanner_01",
                        connectable=False,
                        name="",
                    ),
                    include_raw=True,
                )
                self.assertEqual(len(coord.mesh._segs), 0)

                # 4e. _handle_mibeacon skips 2nd AES-CCM decrypt on rt_status == 3 once unhandled EID cached, passes source
                seen_sources: list[str] = []

                def _fake_mb_ingest(src: str, *_args: Any) -> tuple[int, tuple]:
                    seen_sources.append(src)
                    return (3, ())

                coord.runtime = SimpleNamespace(ingest_ble_adv_with_status=_fake_mb_ingest)  # type: ignore[assignment]
                coord._mibeacon_unhandled_eids[mac] = {"0x4C99": "0102"}
                with patch("custom_components.esphome_xiaomi_mesh.core.coordinator.decrypt_mibeacon") as dec_mock:
                    coord._handle_mibeacon(mac, -52, f1, 200.0, source="esp_scanner_kitchen")
                    dec_mock.assert_not_called()
                self.assertEqual(seen_sources, ["esp_scanner_kitchen"])
            finally:
                coord.runtime = real_rt

            # 4f. beaconkey option flow preservation (before removing MiBeacon device from entry)
            opt_flow = cf_mod.EspHomeXiaomiMeshOptionsFlow()
            opt_flow.hass = hass
            opt_flow.handler = entry.entry_id
            captured_kb: dict[str, str] = {}

            async def _fake_qr_step(*_a: Any, **kw: Any):
                captured_kb.update(kw.get("known_bindkeys") or {})
                return None, "flow_1", "cn", None, {}, "", {}

            with patch.object(cf_mod, "_handle_qr_step", side_effect=_fake_qr_step):
                await opt_flow.async_step_cloud_qr_sync(None)
            self.assertEqual(captured_kb.get(mac), key16.hex())
            self.assertEqual(captured_kb.get("ble_mb_w3"), key16.hex())

            # 4g. async_remove_device_identifiers syncs Rust runtime & cleans per-device maps
            coord._adv_mac_unsubs["AA:BB:CC:11:22:99"] = lambda: None
            coord._adv_mac_unsubs[mac] = lambda: None
            coord._entry_pri_map["sw_w3"] = 0x0022
            coord._last_tx_meta["sw_w3"] = (1.0, "ha_adv_0x2a", "esp")
            await coord.async_remove_device_identifiers({"sw_w3", f"ble_{mac.replace(':', '').lower()}"})
            snap_after_rm = coord.runtime.diagnostics_snapshot()
            self.assertEqual(snap_after_rm["registered_mesh_devices"], 0)
            self.assertEqual(snap_after_rm["registered_mibeacon_devices"], 0)
            self.assertNotIn("sw_w3", coord._entry_pri_map)
            self.assertNotIn("sw_w3", coord._last_tx_meta)
            self.assertNotIn("AA:BB:CC:11:22:99", coord._adv_mac_unsubs)
            self.assertNotIn(mac, coord._adv_mac_unsubs)

            # 4h. _seq_store zero event-loop Path.exists() call
            import threading

            loop = asyncio.get_running_loop()
            with tempfile.TemporaryDirectory() as td:
                hass_tmp = SimpleNamespace(
                    config=SimpleNamespace(path=lambda *parts: str(Path(td).joinpath(*parts))),
                    async_add_executor_job=lambda fn, *a: loop.run_in_executor(None, fn, *a),
                )
                journal = seq_mod.MeshSeqJournal(hass_tmp, "test_seq_key")
                await journal.async_save(seq=12, iv_index=1, scope="scope1", fsync=False)
                ev_loop_tid = threading.get_ident()
                orig_exists = Path.exists
                exists_tids: list[int] = []

                def _spy_exists(p_self: Path) -> bool:
                    exists_tids.append(threading.get_ident())
                    return orig_exists(p_self)

                with patch.object(Path, "exists", _spy_exists):
                    await journal.async_save(seq=12, iv_index=1, scope="scope1", fsync=False)
                self.assertNotIn(ev_loop_tid, exists_tids)

            # 4i. Concurrent async_stop cancels waiters, probe hooks, and clears _ha_adv_health
            fut1: asyncio.Future[dict] = loop.create_future()
            fut2: asyncio.Future[dict] = loop.create_future()
            fut3: asyncio.Future[tuple[str, int, str]] = loop.create_future()
            coord._event_waiters.append(("miot_status", 0, fut1))
            coord.pool._event_waiters.add(("miot_status", 0, fut2))
            coord.pool._adv_probe_hook[b"\x01\x02"] = ("p0", fut3)
            coord._ha_adv_health["stale_svc"] = {"ok": 1.0, "err": 0.0}
            await asyncio.gather(coord.async_stop(), coord.async_stop())
            self.assertTrue(fut1.cancelled())
            self.assertTrue(fut2.cancelled())
            self.assertTrue(fut3.cancelled())
            self.assertEqual(coord._event_waiters, [])
            self.assertEqual(len(coord.pool._event_waiters), 0)
            self.assertEqual(len(coord.pool._adv_probe_hook), 0)
            self.assertEqual(coord._ha_adv_health, {})
        finally:
            _restore_modules(saved)
    async def test_sig_light_transition_and_rt_status2_recovery(self) -> None:
        """Issue #9: 0x2A ingest preserves transition targets and recovers diverged 8204 states."""
        from types import SimpleNamespace

        load_native()
        nk = bytes.fromhex(_GOLDEN["mesh"]["net_key"])
        ak = bytes.fromhex(_GOLDEN["mesh"]["app_key"])
        saved, _store_backend = _install_ha_stubs()
        try:
            cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
            const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
            mc = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
            ha_ce = sys.modules["homeassistant.config_entries"]

            hass = _FakeHass(asyncio.get_running_loop())
            entry = ha_ce.ConfigEntry(
                "entry_issue9_sig",
                {
                    const.CONF_NET_KEY: nk.hex(),
                    const.CONF_APP_KEY: ak.hex(),
                    const.CONF_IV_INDEX: 0,
                    const.CONF_UNICAST_ADDRESS: 0x7E88,
                    const.CONF_DEVICES: [
                        {
                            "did": "wy0c15_1",
                            "name": "Pendant Light",
                            "mac": "AA:BB:CC:22:33:55",
                            "pri_address": 0x0026,
                            "ele_num": 2,
                            "category": "cct_light",
                            "proto": "sig",
                        }
                    ],
                },
            )
            entry.version = 1
            hass.register_entry(entry)
            self.assertTrue(await cc.async_setup_entry(hass, entry))
            try:
                coord = entry.runtime_data
                dev = coord.mesh.devices_by_did["wy0c15_1"]

                elem0 = mc.MeshEngine()
                elem1 = mc.MeshEngine()
                elem0.configure(net_key_hex=nk.hex(), app_key_hex=ak.hex(), iv_index=0, unicast_address=0x0026)
                elem1.configure(net_key_hex=nk.hex(), app_key_hex=ak.hex(), iv_index=0, unicast_address=0x0027)

                def _feed_adv(net_pdu: bytes) -> None:
                    raw_ad = bytes([len(net_pdu) + 1, 0x2A]) + net_pdu
                    coord._ingest_ha_service_info(
                        SimpleNamespace(
                            address="AA:BB:CC:22:33:55",
                            rssi=-50,
                            service_data={},
                            service_uuids=[],
                            manufacturer_data={},
                            raw=raw_ad,
                            source="esp_proxy",
                            connectable=False,
                            name="",
                        ),
                        include_raw=True,
                    )

                # 1. 0x8260 CTL Status from elem0 (present=32768/4021K, target=65535/3000K, rem=5) -> stores target 100% & 3000K
                ctl_pdu = elem0.build_network_pdus_for_access(
                    0xC000, mc.OP_CTL_STATUS + struct.pack("<HHHHB", 32768, 4021, 65535, 3000, 5)
                )[0]
                _feed_adv(ctl_pdu)
                self.assertEqual(dev.last_values.get((2, 2)), 100)
                self.assertEqual(dev.last_values.get((2, 3)), 3000)

                # 2. 0x8266 CTL Temp Status from elem1 (present=3000K, target=5000K, rem=5) -> stores target 5000K
                ct_pdu = elem1.build_network_pdus_for_access(
                    0xC000, mc.OP_CTL_TEMP_STATUS + struct.pack("<HhHhB", 3000, 0, 5000, 0, 5)
                )[0]
                _feed_adv(ct_pdu)
                self.assertEqual(dev.last_values.get((2, 3)), 5000)

                # 3. 0x824E 0xFFFF -> 100%, followed by spurious 0x0064 -> stays 100%
                l_hi = elem0.build_network_pdus_for_access(0xC000, mc.OP_LIGHTNESS_STATUS + struct.pack("<H", 65535))[0]
                l_tiny = elem0.build_network_pdus_for_access(0xC000, mc.OP_LIGHTNESS_STATUS + struct.pack("<H", 100))[0]
                _feed_adv(l_hi)
                _feed_adv(l_tiny)
                self.assertEqual(dev.last_values.get((2, 2)), 100)

                # 4. 0x8204 transition-on (present=0, target=1, rem=5) while Rust & Python start False (rt_status == 2)
                on_false = elem0.build_network_pdus_for_access(0xC000, mc.OP_GEN_ONOFF_STATUS + b"\x00")[0]
                _feed_adv(on_false)
                self.assertIs(dev.last_values.get((2, 1)), False)
                on_fade = elem0.build_network_pdus_for_access(0xC000, mc.OP_GEN_ONOFF_STATUS + b"\x00\x01\x05")[0]
                _feed_adv(on_fade)
                self.assertIs(dev.last_values.get((2, 1)), True)

                # 5. Steady-state 8204 01 dedups redundant notify; diverged Python state recovers cleanly
                notifs: list[str] = []
                coord.async_add_listener(lambda: notifs.append("wy0c15_1"), did="wy0c15_1")

                on_pdu1 = elem0.build_network_pdus_for_access(0xC000, mc.OP_GEN_ONOFF_STATUS + b"\x01")[0]
                _feed_adv(on_pdu1)
                self.assertIs(dev.last_values.get((2, 1)), True)

                notifs.clear()
                on_pdu2 = elem0.build_network_pdus_for_access(0xC000, mc.OP_GEN_ONOFF_STATUS + b"\x01")[0]
                _feed_adv(on_pdu2)
                self.assertEqual(notifs, [])

                # Simulate Python rollback/optimistic mismatch while Rust keeps last_props[(2, 1)] == True
                dev.last_values[(2, 1)] = False
                notifs.clear()
                on_pdu3 = elem0.build_network_pdus_for_access(0xC000, mc.OP_GEN_ONOFF_STATUS + b"\x01")[0]
                _feed_adv(on_pdu3)
                self.assertIs(dev.last_values.get((2, 1)), True)
                self.assertEqual(notifs, ["wy0c15_1"])
            finally:
                await cc.async_unload_entry(hass, entry)
        finally:
            _restore_modules(saved)
