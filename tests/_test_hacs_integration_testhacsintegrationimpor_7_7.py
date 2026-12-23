from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_hacs_integration', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestHacsIntegrationImportAndFlowSplitMixin7:
    __slots__ = ()

    def test_no_entity_attr_in_slots(self) -> None:
        platforms = (
            "binary_sensor",
            "climate",
            "cover",
            "event",
            "light",
            "number",
            "select",
            "sensor",
            "switch",
        )
        for plat in platforms:
            mod = importlib.import_module(f"custom_components.esphome_xiaomi_mesh.{plat}")
            for cls_name, cls in vars(mod).items():
                if not isinstance(cls, type):
                    continue
                slots = cls.__dict__.get("__slots__")
                if slots is None:
                    continue
                slot_names = (slots,) if isinstance(slots, str) else tuple(slots)
                bad = [s for s in slot_names if str(s).startswith("_attr_")]
                self.assertEqual(bad, [], f"{plat}.{cls_name} declares _attr_* in __slots__: {bad}")
    async def test_v012_unihome_coalescing_digest_dedup_and_ha_cluster_election(self) -> None:
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        ha_ce = sys.modules["homeassistant.config_entries"]

        hass = _FakeHass(asyncio.get_running_loop())
        entry = ha_ce.ConfigEntry(
            "entry_v012_unihome",
            {
                const.CONF_NET_KEY: "00112233445566778899aabbccddeeff",
                const.CONF_APP_KEY: "ffeeddccbbaa99887766554433221100",
                const.CONF_IV_INDEX: 5,
                const.CONF_UNICAST_ADDRESS: 0x0001,
                const.CONF_DEVICES: [
                    {
                        "did": "did_sens",
                        "name": "Env Sensor",
                        "mac": "AA:BB:CC:00:22:11",
                        "pri_address": 0x0041,
                        "category": "sensor",
                    }
                ],
                const.CONF_MIBEACON_DEVICES: [
                    {
                        "mac": "DD:EE:FF:00:11:22",
                        "did": "ble_ddeeff001122",
                        "name": "Temp Meter",
                        "beaconkey": "",
                    }
                ],
            },
        )
        coord = coord_mod.XiaomiMeshCoordinator(hass, entry)
        save_calls: list[dict[str, Any]] = []

        async def _fake_save(data: dict[str, Any]) -> None:
            save_calls.append(data)

        coord._store.async_save = _fake_save  # type: ignore[method-assign]

        # 1. Runtime store digest dedup & seed epsilon skip
        await coord.async_save_runtime_state()
        self.assertEqual(len(save_calls), 1)
        await coord.async_save_runtime_state()
        self.assertEqual(len(save_calls), 1, "unchanged runtime state must skip Store write")
        coord.pool._health_seeds["10.0.0.1:6053"] = {"rtt_ms": 10.0}
        await coord.async_save_runtime_state()
        self.assertEqual(len(save_calls), 2)
        coord.pool._health_seeds["10.0.0.1:6053"] = {"rtt_ms": 10.2}
        await coord.async_save_runtime_state()
        self.assertEqual(len(save_calls), 2, "seed jitter within epsilon must skip Store write")
        coord.mesh.seq += 1
        await coord.async_save_runtime_state()
        self.assertEqual(len(save_calls), 3)

        # 2. Sensor 2.0s numeric coalescing + MiBeacon action immediate emit
        temp_desc = sn_mod._MIBEACON_SENSOR_DESCRIPTIONS[0]
        act_desc = next(d for d in sn_mod._MIBEACON_SENSOR_DESCRIPTIONS if d.key == "action")
        temp_ent = sn_mod.XiaomiMiBeaconSensor(coord, "DD:EE:FF:00:11:22", "Temp Meter", temp_desc)
        act_ent = sn_mod.XiaomiMiBeaconSensor(coord, "DD:EE:FF:00:11:22", "Temp Meter", act_desc)
        temp_ent.hass = hass  # type: ignore[assignment]
        act_ent.hass = hass  # type: ignore[assignment]
        temp_writes: list[Any] = []
        act_writes: list[Any] = []
        temp_ent.async_write_ha_state = lambda: temp_writes.append(temp_ent.native_value)  # type: ignore[method-assign]
        act_ent.async_write_ha_state = lambda: act_writes.append(act_ent.native_value)  # type: ignore[method-assign]

        async def _no_last_state() -> None:
            return None

        temp_ent.async_get_last_state = _no_last_state  # type: ignore[method-assign]
        act_ent.async_get_last_state = _no_last_state  # type: ignore[method-assign]
        await temp_ent.async_added_to_hass()
        await act_ent.async_added_to_hass()

        coord.mibeacon_states["DD:EE:FF:00:11:22"] = {"temperature": 21.0, "action": "click"}
        temp_ent._handle_coordinator_update()
        act_ent._handle_coordinator_update()
        self.assertEqual(temp_writes, [21.0])
        self.assertEqual(act_writes, ["click"])
        # Repeat button press still emits immediately
        act_ent._handle_coordinator_update()
        self.assertEqual(len(act_writes), 2)
        # Rapid numeric churn within 2.0s coalesces via pending TimerHandle
        coord.mibeacon_states["DD:EE:FF:00:11:22"]["temperature"] = 21.5
        temp_ent._handle_coordinator_update()
        coord.mibeacon_states["DD:EE:FF:00:11:22"]["temperature"] = 22.0
        temp_ent._handle_coordinator_update()
        self.assertEqual(len(temp_writes), 1)
        self.assertIsNotNone(temp_ent._coalesce_handle)
        temp_ent._flush_coalesced_write()
        self.assertEqual(temp_writes, [21.0, 22.0])
        # Cancel timer cleanly on remove
        coord.mibeacon_states["DD:EE:FF:00:11:22"]["temperature"] = 22.5
        temp_ent._handle_coordinator_update()
        self.assertIsNotNone(temp_ent._coalesce_handle)
        temp_ent._cancel_coalesce()
        self.assertIsNone(temp_ent._coalesce_handle)

        # 3. HA-native cluster election + XiaomiMeshProxyStatusSensor volatile coalescing
        hass.services.registered["esphome"] = {
            "alpha_proxy_send_mesh_pdu": object(),
            "beta_proxy_send_mesh_pdu": object(),
        }
        coord._ha_adv_health["alpha_proxy_send_mesh_pdu"] = {"ok": 10.0, "err": 0.0, "ema_ack_ms": 25.0}
        coord._ha_adv_health["beta_proxy_send_mesh_pdu"] = {"ok": 2.0, "err": 3.0, "ema_ack_ms": 300.0}
        ps_ent = sn_mod.XiaomiMeshProxyStatusSensor(coord, entry.entry_id)
        ps_ent.hass = hass  # type: ignore[assignment]
        ps_writes: list[Any] = []
        ps_ent.async_write_ha_state = lambda: ps_writes.append(ps_ent.extra_state_attributes["avg_ack_ms"])  # type: ignore[method-assign]
        await ps_ent.async_added_to_hass()
        self.assertEqual(ps_ent.extra_state_attributes["cluster_primary"], "alpha_proxy_send_mesh_pdu")
        self.assertEqual(ps_ent.extra_state_attributes["cluster_secondary"], "beta_proxy_send_mesh_pdu")
        self.assertEqual(ps_ent.extra_state_attributes["cluster_epoch"], 1)

        # Volatile avg_ack_ms change writes immediately on first update, then coalesces within 5.0s
        coord.avg_ack_ms = 30.0
        ps_ent._on_update()
        self.assertEqual(ps_writes, [30.0])
        coord.avg_ack_ms = 31.0
        ps_ent._on_update()
        self.assertEqual(ps_writes, [30.0])
        self.assertIsNotNone(ps_ent._coalesce_handle)
        ps_ent._flush_coalesced_write()
        self.assertEqual(ps_writes, [30.0, 31.0])

        # Removing primary HA service triggers immediate failover (epoch=2) and immediate state flush
        del hass.services.registered["esphome"]["alpha_proxy_send_mesh_pdu"]
        ps_ent._on_update()
        self.assertEqual(ps_ent.extra_state_attributes["cluster_primary"], "beta_proxy_send_mesh_pdu")
        self.assertEqual(ps_ent.extra_state_attributes["cluster_epoch"], 2)
        self.assertEqual(len(ps_writes), 3)
    async def test_v0126_ha_leak_perf_and_trigger_fixes(self) -> None:
        import inspect
        cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        dt_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.device_trigger")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_er = sys.modules["homeassistant.helpers.entity_registry"]
        ha_hev = sys.modules["homeassistant.helpers.event"]

        # 1. ConfigFlow & OptionsFlow async_remove must be synchronous @callback (never return coroutine)
        self.assertFalse(inspect.iscoroutinefunction(cf_mod.EspHomeXiaomiMeshConfigFlow.async_remove))
        self.assertFalse(inspect.iscoroutinefunction(cf_mod.EspHomeXiaomiMeshOptionsFlow.async_remove))
        cf_inst = cf_mod.EspHomeXiaomiMeshConfigFlow()
        self.assertIsNone(cf_inst.async_remove())
        of_inst = cf_mod.EspHomeXiaomiMeshOptionsFlow()
        self.assertIsNone(of_inst.async_remove())

        # 2. Scheduled save timer cancelled when digest short-circuits (no private Store attrs); _elect_ha_adv_roles memoizes slugs
        hass = _FakeHass(asyncio.get_running_loop())
        entry = ha_ce.ConfigEntry("entry_v0126", {const.CONF_NET_KEY: "00" * 16, const.CONF_APP_KEY: "11" * 16})
        coord = coord_mod.XiaomiMeshCoordinator(hass, entry)
        coord._running = True
        coord._runtime_dirty = True
        coord._schedule_runtime_save()
        self.assertIsNotNone(coord._runtime_save_timer)
        await coord.async_save_runtime_state()
        self.assertIsNone(coord._runtime_save_timer)
        coord._schedule_runtime_save(force=True)
        self.assertIsNotNone(coord._runtime_save_timer)
        await coord.async_save_runtime_state()  # digest matches -> early return + timer cleanup
        self.assertIsNone(coord._runtime_save_timer)
        coord_src = Path(coord_mod.__file__).read_text(encoding="utf-8")
        self.assertNotIn("_async_cleanup_delay_listener", coord_src)
        self.assertNotIn("_async_cleanup_final_write_listener", coord_src)
        self.assertNotIn("._data", coord_src)

        # Memoization inside _elect_ha_adv_roles calls _ha_source_slugs once per unique ha_src
        hass.services.registered["esphome"] = {
            "p1_send_mesh_pdu": object(),
            "p2_send_mesh_pdu": object(),
        }
        for i in range(10):
            coord._record_ha_source_rssi(f"AA:BB:CC:00:00:{i:02X}", "src_a", -60)
            coord._record_ha_source_rssi(f"AA:BB:CC:00:00:{i:02X}", "src_b", -70)
        slug_calls: list[str] = []
        orig_slugs = coord._ha_source_slugs

        def _spy_slugs(ha_src: str) -> set[str]:
            slug_calls.append(ha_src)
            return orig_slugs(ha_src)

        coord._ha_source_slugs = _spy_slugs  # type: ignore[method-assign]
        coord._elect_ha_adv_roles(["p1_send_mesh_pdu", "p2_send_mesh_pdu"], now=100.0)
        self.assertEqual(sorted(slug_calls), ["src_a", "src_b"])

        # 3. auto_discover_ble cap (_MAX_AUTO_MIBEACON)
        coord.auto_discover_ble = True
        for i in range(coord_mod._MAX_AUTO_MIBEACON + 5):
            coord._auto_register_passive_ble(f"DE:AD:00:00:{i >> 8:02X}:{i & 0xFF:02X}", name=f"S{i}", model="ATC", rssi=-55)
        self.assertEqual(len(coord._auto_mibeacon_macs), coord_mod._MAX_AUTO_MIBEACON)

        # 4. device_trigger ignores None/unavailable -> state (reload/startup) while firing unknown/normal -> click
        ev_reg = ha_er.async_get(hass)
        ev_reg.entries.append(
            SimpleNamespace(
                id="ent_v0126_btn",
                entity_id="event.v0126_btn",
                device_id="ha_dev_v0126",
                domain="event",
                platform=const.DOMAIN,
                device_class="button",
                original_device_class="button",
                capabilities={"event_types": ["click"]},
            )
        )
        fired: list[dict[str, Any]] = []
        unsub = await dt_mod.async_attach_trigger(
            hass,
            {"platform": "device", "domain": const.DOMAIN, "device_id": "ha_dev_v0126", "entity_id": "ent_v0126_btn", "type": "click"},
            lambda data, _ctx=None: fired.append(data),
            {"trigger_data": {"id": "t_reload"}},
        )
        cb = ha_hev._listeners["event.v0126_btn"][0]
        cb(SimpleNamespace(data={"entity_id": "event.v0126_btn", "old_state": None, "new_state": SimpleNamespace(state="2026-01-01", attributes={"event_type": "click"})}, context=None))
        cb(SimpleNamespace(data={"entity_id": "event.v0126_btn", "old_state": SimpleNamespace(state="unavailable", attributes={}), "new_state": SimpleNamespace(state="2026-01-01", attributes={"event_type": "click"})}, context=None))
        self.assertEqual(len(fired), 0)
        cb(SimpleNamespace(data={"entity_id": "event.v0126_btn", "old_state": SimpleNamespace(state="unknown", attributes={}), "new_state": SimpleNamespace(state="2026-01-02", attributes={"event_type": "click"})}, context=None))
        self.assertEqual(len(fired), 1)
        unsub()
    async def test_unihome_seq_reserve_entity_guards_q16_reset_block_and_reload_lock(self) -> None:
        """Verify 256-SEQ block reserve, entity lifecycle guards, Q16 number round-trip, reset blocking, and reload lock."""
        import tempfile

        from xiaomi_mesh.app import BridgeApp
        from xiaomi_mesh.miot_spec import build_device_spec

        saved, store_backend = _install_ha_stubs()
        try:
            cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
            const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
            coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
            num_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.number")
            sw_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.switch")
            eb_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core._entity_base")
            ha_ce = sys.modules["homeassistant.config_entries"]

            hass = _FakeHass(asyncio.get_running_loop())
            entry_data = {
                const.CONF_NET_KEY: "00112233445566778899aabbccddeeff",
                const.CONF_APP_KEY: "ffeeddccbbaa99887766554433221100",
                const.CONF_IV_INDEX: 0,
                const.CONF_UNICAST_ADDRESS: 0x7E88,
                const.CONF_SEQ: 100,
                const.CONF_DEVICES: [
                    {
                        "did": "plug_zimi",
                        "name": "Zimi Plug",
                        "mac": "AA:BB:CC:00:11:22",
                        "pri_address": 0x0015,
                        "ele_num": 1,
                        "category": "plug",
                        "model": "zimi.plug.zncz01",
                    }
                ],
            }
            entry = ha_ce.ConfigEntry("entry_uni", entry_data)
            self.assertTrue(await cc.async_setup_entry(hass, entry))
            try:
                coord = entry.runtime_data
                # 1. SEQ pre-reserves 256 block while running; stays quiet inside block & advances when exhausted
                initial_reserved = coord._reserved_seq
                self.assertEqual(initial_reserved, coord.mesh.seq + coord_mod._SEQ_BLOCK_RESERVE)
                stored_initial = coord._serialize_runtime_state()
                self.assertEqual(stored_initial["seq"], initial_reserved)

                coord._pending_store_flush = False
                coord._runtime_dirty = False
                coord._cancel_pending_store_save()
                coord.mesh.seq += 10
                coord._schedule_runtime_save()
                self.assertIsNone(coord._runtime_save_timer)
                self.assertFalse(coord._pending_store_flush)

                coord.mesh.seq = initial_reserved + 1
                coord._schedule_runtime_save()
                self.assertIsNotNone(coord._runtime_save_timer)
                self.assertTrue(coord._pending_store_flush)
                # Confirmed _reserved_seq advances only after confirmed async_save_runtime_state
                await coord.async_save_runtime_state()
                self.assertEqual(coord._reserved_seq, coord.mesh.seq + coord_mod._SEQ_BLOCK_RESERVE)

                # 2. Q16.16 Number entity round-trip + PowerStrip outlet detection
                dev = coord.mesh.devices_by_did["plug_zimi"]
                dev.spec = build_device_spec(
                    {
                        "s": [
                            {"i": 2, "t": "switch", "p": [{"i": 1, "t": "on", "f": "bool", "a": "rwn"}]},
                            {
                                "i": 5,
                                "t": "power-protect",
                                "p": [{"i": 2, "t": "power-value", "f": "uint32", "a": "rwn", "vr": [0, 163840000, 1]}],
                            },
                        ]
                    },
                    urn="urn:miot-spec-v2:device:outlet:0000A002:zimi-zncz01:1",
                    model="zimi.plug.zncz01",
                )
                prop = dev.spec.get_property(5, 2)
                assert prop is not None
                num_ent = num_mod.XiaomiMeshSpecNumber(coord, dev, prop)
                self.assertEqual(num_ent._attr_native_min_value, 0.0)
                self.assertEqual(num_ent._attr_native_max_value, 2500.0)
                dev.last_values[(5, 2)] = 131072000
                self.assertEqual(num_ent.native_value, 2000.0)

                written_props: list[tuple[str, int, int, Any]] = []

                async def _fake_set_prop(d: str, s: int, p: int, v: Any) -> tuple[bool, str]:
                    written_props.append((d, s, p, v))
                    return True, "ok"

                coord.async_set_property_detailed = _fake_set_prop  # type: ignore[method-assign]
                await num_ent.async_set_native_value(1800.0)
                self.assertEqual(written_props[-1], ("plug_zimi", 5, 2, 117964800))

                # 3. Reset-pending marks device unavailable and blocks non-restore writes
                sw_ent = sw_mod.XiaomiMeshSwitch(coord, dev, 0, siid=2)
                self.assertTrue(sw_ent.available)
                dev.factory_reset_pending = True
                self.assertFalse(sw_ent.available)
                coord.async_set_property_detailed = coord_mod.XiaomiMeshCoordinator.async_set_property_detailed.__get__(coord, coord_mod.XiaomiMeshCoordinator)  # type: ignore[method-assign]
                ok_blk, reason_blk = await coord.async_set_property_detailed("plug_zimi", 2, 1, True)
                self.assertFalse(ok_blk)
                self.assertIn("pending factory-reset", reason_blk)
                dev.factory_reset_pending = False

                # 4. Entity lifecycle guards stop writes after removal / abort / disable
                writes = 0
                sw_ent.hass = hass  # type: ignore[assignment]

                def _count_write() -> None:
                    nonlocal writes
                    writes += 1

                sw_ent.async_write_ha_state = _count_write  # type: ignore[method-assign]
                await sw_ent.async_added_to_hass()
                dev.last_values[(2, 1)] = True
                sw_ent._handle_coordinator_update()
                self.assertEqual(writes, 1)
                await sw_ent.async_will_remove_from_hass()
                dev.last_values[(2, 1)] = False
                sw_ent._handle_coordinator_update()
                self.assertEqual(writes, 1)
                self.assertIsInstance(eb_mod, types.ModuleType)

                # 5. Concurrent reload serialization lock without hass.data
                self.assertNotIn(const.DOMAIN, hass.data)
                reload_calls: list[str] = []

                async def _track_reload(eid: str) -> None:
                    reload_calls.append(eid)
                    await asyncio.sleep(0.01)

                hass.config_entries.async_reload = _track_reload  # type: ignore[attr-defined]
                await asyncio.gather(
                    cc._async_update_listener(hass, entry),
                    cc._async_update_listener(hass, entry),
                )
                self.assertEqual(reload_calls, ["entry_uni", "entry_uni"])
            finally:
                await cc.async_unload_entry(hass, entry)
        finally:
            _restore_modules(saved)

        # 6. Standalone BridgeApp 256-SEQ block reserve skips disk writes within reserved block
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg.json"
            app = BridgeApp(cfg)
            app.store.set_mesh_keys(
                net_key="00112233445566778899aabbccddeeff",
                app_key="ffeeddccbbaa99887766554433221100",
                iv_index=0,
                unicast_address=0x0001,
                seq=10,
            )
            app._reserved_seq = 0
            app.reload_mesh_config()
            reserved = app._reserved_seq
            self.assertEqual(reserved, app.mesh.seq + 4096)
            app.mesh.seq += 5
            prev_raw = cfg.read_bytes()
            app._maybe_persist_mesh_state()
            self.assertEqual(cfg.read_bytes(), prev_raw)  # zero disk writes inside reserved block
    async def test_pr7_miot_lock_and_es5b_dynamic_sensor_entities(self) -> None:
        saved, _ = _install_ha_stubs()
        try:
            import struct
            from cryptography.hazmat.primitives.ciphers.aead import AESCCM

            cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
            const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
            sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
            ha_ce = sys.modules["homeassistant.config_entries"]

            lock_mac = "AA:BB:CC:22:33:44"
            es5b_mac = "AA:BB:CC:22:33:55"
            bkey_hex = "00112233445566778899aabbccddeeff"
            hass = _FakeHass(asyncio.get_running_loop())
            entry = ha_ce.ConfigEntry(
                "entry_pr7",
                {
                    const.CONF_NET_KEY: "00" * 16,
                    const.CONF_APP_KEY: "11" * 16,
                    const.CONF_MIBEACON_DEVICES: [
                        {
                            "mac": lock_mac,
                            "did": "ble_lock_s20pro",
                            "name": "Front Lock",
                            "model": "xiaomi.lock.s20pro",
                            "beaconkey": bkey_hex,
                        },
                        {
                            "mac": es5b_mac,
                            "did": "ble_es5b",
                            "name": "Study Presence",
                            "model": "linp.sensor_occupy.es5b",
                            "beaconkey": "",
                        },
                    ],
                },
            )
            hass.register_entry(entry)
            self.assertTrue(await cc.async_setup_entry(hass, entry))
            coord = entry.runtime_data
            try:
                # 1. Dynamic sensor descriptions registered in sensor.py for PR #7 keys
                dyn_keys = {desc.key for desc, _ in sn_mod._DYNAMIC_MIBEACON_SENSOR_DESCRIPTIONS}
                self.assertTrue({"has_someone_seconds", "lock_position", "lock_error"}.issubset(dyn_keys))

                # 2. Coordinator passes device model into decode_mibeacon_eid for Xiaomi V2 lock
                mac_le = bytes(int(x, 16) for x in lock_mac.split(":"))[::-1]
                plain = struct.pack("<HB", 0x4A14, 9) + struct.pack("<BHIBB", 5, 9, 1_750_000_000, 1, 7)
                nonce = mac_le + struct.pack("<HB", 0x1111, 1) + b"\x00\x00\x00"
                ct_mic = AESCCM(bytes.fromhex(bkey_hex), tag_length=4).encrypt(nonce, plain, b"\x11")
                raw_svc = struct.pack("<HHB", 0x5058, 0x1111, 1) + mac_le + ct_mic[:-4] + b"\x00\x00\x00" + ct_mic[-4:]
                coord._handle_mibeacon(lock_mac, -50, raw_svc, time.monotonic())
                st_lock = coord.mibeacon_states[lock_mac]
                self.assertEqual(st_lock["lock_action"], "away_mode_on")
                self.assertEqual(st_lock["lock_position"], "indoor")
                self.assertEqual(st_lock["armed"], "ON")

                # 3. ES5B has_someone_seconds instantiates dynamic HA Sensor entity cleanly
                plain_es5b = struct.pack("<HBB", 0x4851, 1, 4)
                raw_es5b = (
                    struct.pack("<HHB", 0x5050, 0x2222, 2)
                    + bytes(int(x, 16) for x in es5b_mac.split(":"))[::-1]
                    + plain_es5b
                )
                coord._handle_mibeacon(es5b_mac, -55, raw_es5b, time.monotonic())
                self.assertEqual(coord.mibeacon_states[es5b_mac]["has_someone_seconds"], 240)
                added: list[Any] = []
                await sn_mod.async_setup_entry(hass, entry, lambda ents: added.extend(ents))
                keys_by_uid = {
                    e.entity_description.key: e
                    for e in added
                    if getattr(e, "entity_description", None) is not None
                }
                self.assertIn("has_someone_seconds", keys_by_uid)
                self.assertEqual(keys_by_uid["has_someone_seconds"].native_value, 240)
            finally:
                await cc.async_unload_entry(hass, entry)
        finally:
            _restore_modules(saved)
    async def test_v1112_mixins_telemetry_gate_jitter_and_sync_script(self) -> None:
        from scripts.sync_shared_modules import sync_shared_modules
        from xiaomi_mesh._native_loader import load_native
        from xiaomi_mesh.ha_mqtt.bridge import HaMqttBridge

        self.assertEqual(sync_shared_modules(check_only=True), [])
        native = load_native()
        self.assertIsNotNone(native)
        self.assertTrue(hasattr(native, "EsphomeStreamCodec"))
        self.assertTrue(hasattr(native, "TelemetryGate"))
        self.assertTrue(hasattr(native, "atomic_write_if_changed"))
        self.assertTrue(native.is_mains_occupancy_model("linp.sensor_occupy.es4b"))
        self.assertTrue(native.is_mains_occupancy_model("linp.sensor_occupy.hb01"))
        self.assertFalse(native.is_mains_occupancy_model("linp.sensor_occupy.es2"))
        self.assertFalse(native.is_mains_occupancy_model("linp.sensor_occupy.es5b"))
        import tempfile as _tf
        with _tf.TemporaryDirectory() as _td:
            _tp = Path(_td) / "pathlike_test.json"
            self.assertTrue(native.atomic_write_if_changed(_tp, b'{"ok":1}', 0o600, False))
            self.assertFalse(native.atomic_write_if_changed(_tp, b'{"ok":1}', 0o600, False))

        # Coordinator domain mixin decomposition verification
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        self.assertEqual(coord_mod._SEQ_BLOCK_RESERVE, 4096)
        mro_names = {cls.__name__ for cls in coord_mod.XiaomiMeshCoordinator.__mro__}
        self.assertTrue(
            {
                "CoordinatorPersistenceMixin",
                "CoordinatorRoomProximityMixin",
                "CoordinatorClusterHealthMixin",
                "CoordinatorProvisioningSelfHealMixin",
            }.issubset(mro_names)
        )

        # HaMqttBridge TelemetryGate suppresses 60s sub-threshold jitter while emitting real shifts
        bridge = HaMqttBridge({"enabled": True, "host": "127.0.0.1", "port": 1883})
        bridge.publish_mibeacon_reading("ble_jitter", "TH", "temperature", 24.50, "sensor", {})
        self.assertEqual(len(bridge._queue), 1)
        bridge.publish_mibeacon_reading("ble_jitter", "TH", "temperature", 24.52, "sensor", {})
        self.assertEqual(len(bridge._queue), 1)
        bridge.publish_mibeacon_reading("ble_jitter", "TH", "temperature", 24.65, "sensor", {})
        self.assertEqual(len(bridge._queue), 2)

        # HA Sensor 60s sub-threshold jitter suppression
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        ha_ce = sys.modules["homeassistant.config_entries"]
        hass = _FakeHass(asyncio.get_running_loop())
        mac = "DD:EE:FF:11:22:33"
        entry = ha_ce.ConfigEntry(
            "entry_v1112_jitter",
            {const.CONF_MIBEACON_DEVICES: [{"mac": mac, "did": "ble_jitter_ha", "name": "TH", "beaconkey": ""}]},
        )
        coord = coord_mod.XiaomiMeshCoordinator(hass, entry)
        temp_desc = sn_mod._MIBEACON_SENSOR_DESCRIPTIONS[0]
        temp_ent = sn_mod.XiaomiMiBeaconSensor(coord, mac, "TH", temp_desc)
        temp_ent.hass = hass  # type: ignore[assignment]
        writes: list[Any] = []
        temp_ent.async_write_ha_state = lambda: writes.append(temp_ent.native_value)  # type: ignore[method-assign]
        temp_ent.async_get_last_state = lambda: asyncio.sleep(0, result=None)  # type: ignore[method-assign]
        await temp_ent.async_added_to_hass()
        coord.mibeacon_states[mac] = {"temperature": 23.0}
        temp_ent._handle_coordinator_update()
        self.assertEqual(writes, [23.0])
        coord.mibeacon_states[mac]["temperature"] = 23.02
        temp_ent._handle_coordinator_update()
        self.assertIsNone(temp_ent._coalesce_handle)
        self.assertEqual(writes, [23.0])
        coord.mibeacon_states[mac]["temperature"] = 23.15
        temp_ent._handle_coordinator_update()
        self.assertIsNotNone(temp_ent._coalesce_handle)
        temp_ent._cancel_coalesce()
