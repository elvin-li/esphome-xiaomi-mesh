from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_hacs_integration', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestHacsIntegrationImportAndFlowSplitMixin6:
    __slots__ = ()

    async def test_v012_ble_noise_guard_iv_persist_platform_guards_and_unrecorded_attrs(self) -> None:
        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        crypto = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
        mibeacon_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mibeacon")
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_bt = sys.modules["homeassistant.components.bluetooth"]
        ha_bt.async_register_callback = lambda *_a, **_kw: (lambda: None)
        ha_bt.async_register_advertisement_callback = lambda *_a, **_kw: (lambda: None)
        ha_bt.async_discovered_service_info = lambda *_a, **_kw: []
        ha_bt.async_ble_device_from_address = lambda *_a, **_kw: None

        # 1. PARALLEL_UPDATES == 0 across all 9 entity platforms
        for plat in (
            "binary_sensor",
            "climate",
            "cover",
            "event",
            "light",
            "number",
            "select",
            "sensor",
            "switch",
        ):
            mod = importlib.import_module(f"custom_components.esphome_xiaomi_mesh.{plat}")
            self.assertEqual(getattr(mod, "PARALLEL_UPDATES", None), 0, f"{plat}.PARALLEL_UPDATES must be 0")

        # 2. _unrecorded_attributes set on diagnostic & high-churn sensors
        self.assertEqual(
            sn_mod.XiaomiMeshProxyStatusSensor._unrecorded_attributes,
            frozenset(
                {
                    "rx_adv_pdus",
                    "nearby_unprov_xiaomi_macs",
                    "mismatched_network_ids",
                    "last_gatt_error",
                    "direct_proxies_online",
                    "subscription_conflicts",
                    "discovered_count",
                    "adv_tx_proxies",
                    "proxy_assignments_count",
                    "avg_ack_ms",
                    "gatt_sessions_count",
                    "cluster_epoch",
                }
            ),
        )
        expected_unrec = sn_mod.XiaomiMeshEntityMixin._unrecorded_attributes | frozenset({"full_value"})
        self.assertEqual(sn_mod.XiaomiMeshSpecSensor._unrecorded_attributes, expected_unrec)
        self.assertEqual(sn_mod.XiaomiMiBeaconSensor._unrecorded_attributes, expected_unrec)

        # 3. Unconfigured neighbor passive BLE ads do not flood mibeacon_states or trigger discover=True storms
        net_key_hex = "00112233445566778899aabbccddeeff"
        app_key_hex = "ffeeddccbbaa99887766554433221100"
        hass = _FakeHass(asyncio.get_running_loop())
        entry = ha_ce.ConfigEntry(
            "entry_v012_noise",
            {
                const.CONF_NET_KEY: net_key_hex,
                const.CONF_APP_KEY: app_key_hex,
                const.CONF_IV_INDEX: 5,
                const.CONF_UNICAST_ADDRESS: 0x0001,
                const.CONF_AUTO_DISCOVER: True,
                const.CONF_PROXIES: [],
                const.CONF_DEVICES: [],
                const.CONF_MIBEACON_DEVICES: [],
            },
        )
        self.assertTrue(await cc.async_setup_entry(hass, entry))
        coord = entry.runtime_data
        try:
            disc_wakeups = 0

            def _on_disc() -> None:
                nonlocal disc_wakeups
                disc_wakeups += 1

            unsub_disc = coord.async_add_discovery_listener(_on_disc)
            notify_calls: list[dict[str, Any]] = []
            orig_notify = coord._notify_listeners

            def _spy_notify(*, did: str | None = None, mac: str | None = None, discover: bool | None = None) -> None:
                notify_calls.append({"did": did, "mac": mac, "discover": discover})
                orig_notify(did=did, mac=mac, discover=discover)

            coord._notify_listeners = _spy_notify  # type: ignore[method-assign]

            # Plaintext neighbor MiBeacon frame with temperature object (0x1004)
            # Plaintext neighbor BTHome v2 frame (UUID 0xFCD2)
            neighbor_bthome = bytes.fromhex("4002ca0903bf13")
            for idx in range(5):
                nmac = f"AA:BB:CC:99:88:{idx:02X}"
                neighbor_mb_raw = bytes.fromhex(f"50585b0501{idx:02x}2211998877041002dc00")
                coord._ingest_ha_service_info(
                    SimpleNamespace(
                        address=nmac,
                        rssi=-74,
                        connectable=False,
                        service_data={"0000fe95-0000-1000-8000-00805f9b34fb": neighbor_mb_raw},
                        service_uuids=[],
                        manufacturer_data={},
                        name=f"Neighbor-{idx}",
                        raw=b"",
                    ),
                    include_raw=True,
                )
                coord._handle_pool_mibeacon(
                    "127.0.0.1:6053",
                    mibeacon_mod.ParsedBleAdv(
                        mac=f"DD:EE:FF:77:66:{idx:02X}",
                        rssi=-79,
                        local_name=f"BTHome-{idx}",
                        service_data_16={0xFCD2: neighbor_bthome},
                    ),
                )

            self.assertEqual(len(coord.mibeacon_states), 0)
            self.assertEqual(disc_wakeups, 0)
            self.assertFalse(any(c["discover"] is True for c in notify_calls))
            self.assertEqual(len(coord.nearby_mibeacon), 5)
            unsub_disc()

            # 4. mesh_beacon with unchanged iv_index does NOT force .storage disk write
            save_calls = 0
            orig_save = coord._store.async_save

            async def _spy_save(data: Any) -> None:
                nonlocal save_calls
                save_calls += 1
                await orig_save(data)

            coord._store.async_save = _spy_save  # type: ignore[method-assign]
            coord._pending_store_flush = False
            coord._runtime_dirty = False
            coord._cancel_pending_store_save()

            def _make_beacon(iv_val: int) -> bytes:
                body13 = bytes([0x00]) + coord.mesh.network_id + struct.pack(">I", iv_val)
                return b"\x01" + body13 + crypto.aes_cmac(coord.mesh.beacon_key, body13)[:8]

            same_beacon = _make_beacon(5)
            coord._handle_pool_mesh_event({"kind": "mesh_beacon", "iv_index": 5})
            coord._ingest_ha_service_info(
                SimpleNamespace(
                    address="AA:BB:CC:00:00:99",
                    rssi=-55,
                    connectable=False,
                    service_data={},
                    service_uuids=[],
                    manufacturer_data={},
                    name="",
                    raw=bytes([1 + len(same_beacon), 0x2B]) + same_beacon,
                ),
                include_raw=True,
            )
            coord._process_gatt_chunk(
                crypto.ProxySarAssembler(),
                crypto.sar_encode(crypto.PROXY_MSG_BEACON, same_beacon, mtu=69)[0],
            )

            self.assertEqual(coord.mesh.iv_index, 5)
            self.assertEqual(save_calls, 0)
            self.assertIsNone(coord._runtime_save_timer)
            self.assertFalse(coord._pending_store_flush)

            # Advancing iv_index to 6 schedules a save timer without prematurely claiming _persisted_iv == 6
            new_beacon = _make_beacon(6)
            coord._ingest_ha_service_info(
                SimpleNamespace(
                    address="AA:BB:CC:00:00:99",
                    rssi=-55,
                    connectable=False,
                    service_data={},
                    service_uuids=[],
                    manufacturer_data={},
                    name="",
                    raw=bytes([1 + len(new_beacon), 0x2B]) + new_beacon,
                ),
                include_raw=True,
            )
            self.assertEqual(coord.mesh.iv_index, 6)
            self.assertTrue(coord._pending_store_flush)
            self.assertIsNotNone(coord._runtime_save_timer)
            await coord.async_save_runtime_state()
            self.assertEqual(coord._persisted_iv, 6)
        finally:
            await cc.async_unload_entry(hass, entry)
    async def test_v012_options_flow_yaml_learn_batch_mibeacon_and_split_names(self) -> None:
        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        crypto = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
        sw_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.switch")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_bt = sys.modules["homeassistant.components.bluetooth"]
        ha_bt.async_register_callback = lambda *_a, **_kw: (lambda: None)
        ha_bt.async_register_advertisement_callback = lambda *_a, **_kw: (lambda: None)
        ha_bt.async_discovered_service_info = lambda *_a, **_kw: []
        ha_bt.async_ble_device_from_address = lambda *_a, **_kw: None

        net_key_hex = "00112233445566778899aabbccddeeff"
        app_key_hex = "ffeeddccbbaa99887766554433221100"
        hass = _FakeHass(asyncio.get_running_loop())
        entry = ha_ce.ConfigEntry(
            "entry_v012_opts",
            {
                const.CONF_NET_KEY: net_key_hex,
                const.CONF_APP_KEY: app_key_hex,
                const.CONF_IV_INDEX: 0,
                const.CONF_UNICAST_ADDRESS: 0x0001,
                const.CONF_AUTO_DISCOVER: True,
                const.CONF_PROXIES: [],
                const.CONF_DEVICES: [
                    {
                        "did": "sw_split_2gang",
                        "name": "Hall Wall Switch",
                        "mac": "AA:BB:CC:11:22:33",
                        "pri_address": 0x0010,
                        "ele_num": 2,
                        "category": "switch",
                        "proto": "miot",
                        "split_names": {"2": "Main Light", "3": "Desk Spot"},
                    },
                    {
                        "did": "sw_split_1based",
                        "name": "Bedside Switch",
                        "mac": "AA:BB:CC:11:22:44",
                        "pri_address": 0x0020,
                        "ele_num": 2,
                        "category": "switch",
                        "proto": "miot",
                        "split_names": {"1": "Top Lamp", "2": "Bottom Lamp"},
                    },
                ],
                const.CONF_MIBEACON_DEVICES: [],
            },
        )
        hass.register_entry(entry)
        self.assertTrue(await cc.async_setup_entry(hass, entry))
        coord = entry.runtime_data
        try:
            # 1. split_names switch naming (both SIID-keyed and 1-based fallback)
            sw_entities: list[Any] = []
            await sw_mod.async_setup_entry(hass, entry, sw_entities.extend)
            names_by_uid = {e._attr_unique_id: e._attr_name for e in sw_entities}
            self.assertEqual(names_by_uid[f"{const.DOMAIN}_{entry.entry_id}_sw_split_2gang_ch2"], "Main Light")
            self.assertEqual(names_by_uid[f"{const.DOMAIN}_{entry.entry_id}_sw_split_2gang_ch3"], "Desk Spot")
            self.assertEqual(names_by_uid[f"{const.DOMAIN}_{entry.entry_id}_sw_split_1based_ch2"], "Top Lamp")
            self.assertEqual(names_by_uid[f"{const.DOMAIN}_{entry.entry_id}_sw_split_1based_ch3"], "Bottom Lamp")

            opt_flow = cf_mod.EspHomeXiaomiMeshOptionsFlow()
            opt_flow.hass = hass
            opt_flow.handler = entry.entry_id

            # 2. OptionsFlow generate_esphome_yaml -> generate_esphome_yaml_result -> abort
            yaml_form = await opt_flow.async_step_generate_esphome_yaml(None)
            self.assertEqual(yaml_form["type"], "form")
            self.assertEqual(yaml_form["step_id"], "generate_esphome_yaml")
            yaml_res = await opt_flow.async_step_generate_esphome_yaml(
                {
                    "board_profile": "esp32s3",
                    "node_name": "study-proxy",
                    "friendly_name": "Study Proxy",
                    "mode": "full",
                    "source_mode": "offline_local",
                    "api_syntax": "actions",
                    "tx_duration_ms": 140,
                    "repeat_count": 2,
                    "active_scan": True,
                }
            )
            self.assertEqual(yaml_res["type"], "form")
            self.assertEqual(yaml_res["step_id"], "generate_esphome_yaml_result")
            self.assertEqual(yaml_res["description_placeholders"]["node_name"], "study-proxy")
            self.assertIn("type: esp-idf", opt_flow._generated_yaml["yaml"])
            self.assertIn("path: my_components", opt_flow._generated_yaml["yaml"])
            yaml_done = await opt_flow.async_step_generate_esphome_yaml_result({})
            self.assertEqual(yaml_done["type"], "abort")
            self.assertEqual(yaml_done["reason"], "esphome_yaml_generated")

            # 3. OptionsFlow learn_mesh_switch
            node = crypto.MeshEngine()
            node.configure(net_key_hex=net_key_hex, app_key_hex=app_key_hex, iv_index=0, unicast_address=0x0044)
            pdu_44 = node.build_network_pdus_for_access(
                0xFFFF, crypto.OP_MIOT_STATUS + bytes([2, 1, 1])
            )[0]
            for evt in coord.mesh.ingest_adv_mesh_pdu(pdu_44):
                coord._apply_resolved_event_did_info(evt, time.monotonic())

            learn_form = await opt_flow.async_step_learn_mesh_switch(None)
            self.assertEqual(learn_form["type"], "form")
            self.assertEqual(learn_form["step_id"], "learn_mesh_switch")
            self.assertEqual(learn_form["description_placeholders"]["count"], "1")
            learned = await opt_flow.async_step_learn_mesh_switch(
                {
                    "pick_candidate": str(0x0044),
                    "device_name": "Learned Dining Switch",
                    "category": "switch",
                    "ele_num": 2,
                    "pri_address": "0x0044",
                    "proto": "miot",
                }
            )
            self.assertEqual(learned["type"], "create_entry")
            learned_devs = {d["did"]: d for d in learned["data"][const.CONF_DEVICES]}
            self.assertIn("mesh_0044", learned_devs)
            self.assertEqual(learned_devs["mesh_0044"]["name"], "Learned Dining Switch")
            self.assertEqual(learned_devs["mesh_0044"]["ele_num"], 2)

            # 4. OptionsFlow batch add_mibeacon (pick_nearby)
            now = time.monotonic()
            coord.nearby_mibeacon["AA:BB:CC:00:11:01"] = {
                "mac": "AA:BB:CC:00:11:01",
                "pdid": 0x055B,
                "rssi": -54,
                "encrypted": False,
                "protocol": "mibeacon",
                "brand": "Xiaomi",
                "local_name": "Room TH",
                "last_seen": now,
            }
            coord.nearby_mibeacon["AA:BB:CC:00:11:02"] = {
                "mac": "AA:BB:CC:00:11:02",
                "pdid": 0x055B,
                "rssi": -61,
                "encrypted": False,
                "protocol": "bthome",
                "brand": "BTHome",
                "local_name": "Bath TH",
                "last_seen": now,
            }
            mb_form = await opt_flow.async_step_add_mibeacon(None)
            self.assertEqual(mb_form["type"], "form")
            self.assertEqual(mb_form["step_id"], "add_mibeacon")
            mb_created = await opt_flow.async_step_add_mibeacon(
                {
                    "pick_nearby": ["AA:BB:CC:00:11:01", "AA:BB:CC:00:11:02"],
                    "mac": "",
                    "device_name": "",
                    "beaconkey": "",
                }
            )
            self.assertEqual(mb_created["type"], "create_entry")
            saved_mb = {d["mac"]: d for d in mb_created["data"][const.CONF_MIBEACON_DEVICES]}
            self.assertIn("AA:BB:CC:00:11:01", saved_mb)
            self.assertIn("AA:BB:CC:00:11:02", saved_mb)
            self.assertEqual(saved_mb["AA:BB:CC:00:11:01"]["name"], "Room TH")
            self.assertEqual(saved_mb["AA:BB:CC:00:11:02"]["name"], "Bath TH")
        finally:
            await cc.async_unload_entry(hass, entry)
    async def test_v0122_proximity_room_and_auto_discover_ble(self) -> None:
        """Verify suggested_area, AreaRegistry RSSI room assignment, and optional auto_discover_ble."""
        import time

        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        ha_ce = sys.modules["homeassistant.config_entries"]
        dr_mod = sys.modules["homeassistant.helpers.device_registry"]
        ar_mod = sys.modules["homeassistant.helpers.area_registry"]
        hass = _FakeHass(asyncio.get_running_loop())
        dev_reg = dr_mod.async_get(hass)
        area_reg = ar_mod.async_get(hass)
        area_lr = area_reg.async_get_or_create("Living Room")
        area_br = area_reg.async_get_or_create("Bedroom")
        area_keep = area_reg.async_get_or_create("Kitchen")

        # Register HA ESPHome scanner devices in different HA areas
        dev_reg.register(
            "scanner_lr",
            connections={("bluetooth", "10:20:30:40:50:01")},
            name="proxy_living",
            area_id=area_lr.id,
        )
        dev_reg.register(
            "scanner_br",
            connections={("bluetooth", "10:20:30:40:50:02")},
            name="proxy_bed",
            area_id=area_br.id,
        )

        # Mesh devices: d_room (suggested_area from bundle), d_manual (existing HA area), d_auto (roomless)
        entry = ha_ce.ConfigEntry(
            "entry_v0122_room",
            {
                const.CONF_NET_KEY: "00112233445566778899aabbccddeeff",
                const.CONF_APP_KEY: "ffeeddccbbaa99887766554433221100",
                const.CONF_IV_INDEX: 0,
                const.CONF_UNICAST_ADDRESS: 0x7E88,
                const.CONF_AUTO_ASSIGN_ROOM: True,
                const.CONF_AUTO_DISCOVER_BLE: False,
                const.CONF_DEVICES: [
                    {"did": "d_room", "name": "Hall Light", "mac": "AA:00:00:00:00:01", "pri_address": 0x0010, "category": "light", "room": "Living Room"},
                    {"did": "d_manual", "name": "Kitchen Plug", "mac": "AA:00:00:00:00:02", "pri_address": 0x0011, "category": "plug"},
                    {"did": "d_auto", "name": "Bed Switch", "mac": "AA:00:00:00:00:03", "pri_address": 0x0012, "category": "switch"},
                ],
                const.CONF_MIBEACON_DEVICES: [
                    {"mac": "BB:00:00:00:00:01", "name": "Study TH", "room": "Study", "beaconkey": ""},
                ],
            },
        )
        dev_reg.register("dev_d_room", identifiers={(const.DOMAIN, "d_room")}, area_id=None)
        dev_reg.register("dev_d_manual", identifiers={(const.DOMAIN, "d_manual")}, area_id=area_keep.id)
        dev_reg.register("dev_d_auto", identifiers={(const.DOMAIN, "d_auto")}, area_id=None)
        dev_reg.register("dev_mb_study", identifiers={(const.DOMAIN, "ble_bb0000000001")}, area_id=None)

        hass.register_entry(entry)
        ok = await cc.async_setup_entry(hass, entry)
        self.assertTrue(ok)
        try:
            coord = entry.runtime_data
            # 1. DeviceInfo suggested_area propagates from MeshDevice.room and MiBeacon room
            from custom_components.esphome_xiaomi_mesh.core._entity_base import mesh_device_info, mibeacon_device_info

            dinfo_m = mesh_device_info(coord.mesh.devices_by_did["d_room"])
            self.assertEqual(dinfo_m["suggested_area"], "Living Room")
            dinfo_mb = mibeacon_device_info("BB:00:00:00:00:01", "Study TH", suggested_area="Study")
            self.assertEqual(dinfo_mb["suggested_area"], "Study")

            # 2. RSSI from Bedroom scanner assigns d_auto -> Bedroom, creates Study area, preserves d_manual=Kitchen
            coord._record_ha_source_rssi("AA:00:00:00:00:03", "10:20:30:40:50:02", -54)
            coord._record_ha_source_rssi("AA:00:00:00:00:03", "10:20:30:40:50:01", -84)
            coord._record_ha_source_rssi("AA:00:00:00:00:02", "10:20:30:40:50:01", -45)
            assigned = await coord.async_assign_device_rooms()
            self.assertGreaterEqual(assigned, 3)
            self.assertEqual(dev_reg.devices["dev_d_auto"].area_id, area_br.id)
            self.assertEqual(dev_reg.devices["dev_d_manual"].area_id, area_keep.id)
            self.assertEqual(dev_reg.devices["dev_d_room"].area_id, area_lr.id)
            self.assertIsNotNone(area_reg.async_get_area_by_name("Study"))

            # 3. auto_discover_ble=False ignores unknown passive BLE; True hot-joins decoded rssi>=-75 only
            from custom_components.esphome_xiaomi_mesh.mesh import ParsedBleAdv

            bthome_ok = ParsedBleAdv(
                mac="CC:11:22:33:44:55",
                rssi=-62,
                local_name="Bed TH",
                service_data_16={0xFCD2: bytes([0x40, 0x02, 0x64, 0x09])},
            )
            bthome_weak = ParsedBleAdv(
                mac="CC:11:22:33:44:66",
                rssi=-82,
                local_name="Far Neighbor",
                service_data_16={0xFCD2: bytes([0x40, 0x02, 0x64, 0x09])},
            )
            bthome_enc = ParsedBleAdv(
                mac="CC:11:22:33:44:77",
                rssi=-55,
                local_name="Enc Sensor",
                service_data_16={0xFCD2: bytes([0x41, 0x01, 0x02, 0x03, 0x04])},
            )
            coord._handle_passive_ble_adv(bthome_ok, time.monotonic())
            self.assertNotIn("CC:11:22:33:44:55", coord.mibeacon_keys)

            coord.auto_discover_ble = True
            coord._record_ha_source_rssi("CC:11:22:33:44:55", "10:20:30:40:50:02", -62)
            coord._handle_passive_ble_adv(bthome_ok, time.monotonic())
            coord._handle_passive_ble_adv(bthome_weak, time.monotonic())
            coord._handle_passive_ble_adv(bthome_enc, time.monotonic())
            self.assertIn("CC:11:22:33:44:55", coord.mibeacon_keys)
            self.assertEqual(coord.mibeacon_keys["CC:11:22:33:44:55"].get("room"), "Bedroom")
            self.assertNotIn("CC:11:22:33:44:66", coord.mibeacon_keys)
            self.assertNotIn("CC:11:22:33:44:77", coord.mibeacon_keys)

            # 4. Deleting a hot-joined MiBeacon sensor suppresses re-discovery
            await coord.async_remove_device_identifiers({"ble_cc1122334455"})
            self.assertNotIn("CC:11:22:33:44:55", coord.mibeacon_keys)
            self.assertIn("CC:11:22:33:44:55", coord.suppressed_mibeacon_macs)
            coord._handle_passive_ble_adv(bthome_ok, time.monotonic())
            self.assertNotIn("CC:11:22:33:44:55", coord.mibeacon_keys)
        finally:
            await cc.async_unload_entry(hass, entry)
    async def test_v012_coordination_adv_fast_path_affinity_and_proxy_status_sensor(self) -> None:
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        sh_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.system_health")
        ha_ce = sys.modules["homeassistant.config_entries"]

        hass = _FakeHass(asyncio.get_running_loop())
        entry = ha_ce.ConfigEntry(
            "entry_v012_coord",
            {
                const.CONF_NET_KEY: "00112233445566778899aabbccddeeff",
                const.CONF_APP_KEY: "ffeeddccbbaa99887766554433221100",
                const.CONF_IV_INDEX: 5,
                const.CONF_UNICAST_ADDRESS: 0x0001,
                const.CONF_DEVICES: [
                    {
                        "did": "did_bath",
                        "name": "Bath Light",
                        "mac": "AA:BB:CC:00:11:22",
                        "pri_address": 0x0033,
                        "category": "light",
                    }
                ],
            },
        )
        coord = coord_mod.XiaomiMeshCoordinator(hass, entry)
        entry.runtime_data = coord
        hass.register_entry(entry)

        # 1. Proxy status sensor shows disconnected when neither GATT nor 0x2A TX exists
        sensor = sn_mod.XiaomiMeshProxyStatusSensor(coord, entry.entry_id)
        self.assertEqual(sensor.native_value, "disconnected")
        self.assertEqual(sensor.extra_state_attributes["tx_mode"], "none")

        # 2. Register two HA ESPHome 0x2A TX services and verify MAC->slug resolution, affinity & batched fast path
        hass.services.registered["esphome"] = {
            "bedroom_proxy_send_mesh_pdu": object(),
            "hall_proxy_send_mesh_pdu": object(),
        }
        self.assertEqual(sensor.native_value, "adv_0x2a_ready")
        attrs = sensor.extra_state_attributes
        self.assertEqual(attrs["tx_mode"], "adv_0x2a")
        self.assertEqual(attrs["adv_tx_proxies"], ["bedroom_proxy_send_mesh_pdu", "hall_proxy_send_mesh_pdu"])
        sh = await sh_mod.system_health_info(hass)
        self.assertEqual(sh["gatt_link"], "adv_0x2a_ready")

        # Map MAC-based HA bluetooth sources -> ESPHome proxy slugs via pool metadata
        from custom_components.esphome_xiaomi_mesh.esphome._esphome_pool import ProxyConfig

        coord.pool.set_proxies(
            [
                ProxyConfig("10.0.5.1", 6053, name="bedroom_proxy"),
                ProxyConfig("10.0.5.2", 6053, name="hall_proxy"),
            ]
        )
        coord.pool._clients = {
            "10.0.5.1:6053": SimpleNamespace(
                connected=True,
                name="bedroom_proxy",
                connections_free=3,
                connections_limit=3,
                supports_adv_tx=True,
                adv_count=5,
                device_info=SimpleNamespace(esphome_version="2026.2.0", mac_address="11:22:33:44:55:01", bluetooth_mac_address="11:22:33:44:55:01"),
                rtt_ms=10.0,
                last_error="",
            ),
            "10.0.5.2:6053": SimpleNamespace(
                connected=True,
                name="hall_proxy",
                connections_free=3,
                connections_limit=3,
                supports_adv_tx=True,
                adv_count=5,
                device_info=SimpleNamespace(esphome_version="2026.2.0", mac_address="11:22:33:44:55:02", bluetooth_mac_address="11:22:33:44:55:02"),
                rtt_ms=12.0,
                last_error="",
            ),
        }
        coord._record_ha_source_rssi("AA:BB:CC:00:11:22", "11:22:33:44:55:01", -45)
        coord._record_ha_source_rssi("AA:BB:CC:00:11:22", "11:22:33:44:55:02", -72)

        async def _must_not_stall(*_a: Any, **_kw: Any) -> bool:
            raise AssertionError("async_ensure_gatt_connected must be skipped by zero-stall 0x2A fast path")

        coord.async_ensure_gatt_connected = _must_not_stall  # type: ignore[method-assign]
        pdus = coord.mesh.build_set_property_pdus("did_bath", 2, 1, True, ack=True, dual_fallback=True)
        self.assertEqual(len(pdus), 2)

        ok, detail = await coord._send_any_mesh_pdus_targeted(
            pdus, prefer_mac="AA:BB:CC:00:11:22", target_did="did_bath", allow_on_demand=True
        )
        self.assertTrue(ok)
        self.assertIn("bedroom_proxy_send_mesh_pdu", detail)
        # Batched into 1 RPC call targeting only the dominant owner proxy
        self.assertEqual(len(hass.services.calls), 1)
        dom0, svc0, data0, _blk0 = hass.services.calls[0]
        self.assertEqual((dom0, svc0), ("esphome", "bedroom_proxy_send_mesh_pdu"))
        self.assertEqual(data0["pdu_hex"], " ".join(p.hex() for p in pdus))

        # Retry rotates away from the first proxy to hall_proxy_send_mesh_pdu
        hass.services.calls.clear()
        ok_r, _detail_r = await coord._send_any_mesh_pdus_targeted(
            pdus,
            prefer_mac="AA:BB:CC:00:11:22",
            target_did="did_bath",
            allow_on_demand=True,
            retry_attempt=1,
        )
        self.assertTrue(ok_r)
        self.assertEqual(hass.services.calls[0][1], "hall_proxy_send_mesh_pdu")

        # ACK observation records latency onto avg_ack_ms
        coord._record_ack_latency("did_bath", 44.0, bearer="ha_esphome_adv_0x2a", proxy_key="bedroom_proxy_send_mesh_pdu")
        self.assertEqual(sensor.extra_state_attributes["avg_ack_ms"], 44.0)
        self.assertGreaterEqual(sensor.extra_state_attributes["proxy_assignments_count"], 1)
