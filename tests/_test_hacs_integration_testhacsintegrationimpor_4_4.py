from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_hacs_integration', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestHacsIntegrationImportAndFlowSplitMixin4:
    __slots__ = ()

    async def test_network_id_mismatch_error_details_and_proxy_sensor_attrs(self) -> None:
        cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        crypto = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
        ha_ce = sys.modules["homeassistant.config_entries"]

        net_key = "00112233445566778899aabbccddeeff"
        app_key = "ffeeddccbbaa99887766554433221100"
        other_eng = crypto.MeshEngine()
        other_eng.configure(
            net_key_hex="11223344556677889900aabbccddeeff",
            app_key_hex="aabbccddeeff00112233445566778899",
            iv_index=0,
            unicast_address=1,
        )
        hass = _FakeHass(asyncio.get_running_loop())
        entry = ha_ce.ConfigEntry(
            "entry_nid_diag",
            {
                "net_key": net_key,
                "app_key": app_key,
                "iv_index": 0,
                "unicast_address": 0x7E88,
                "devices": [
                    {
                        "did": "900001",
                        "name": "安想开关",
                        "mac": "AA:BB:CC:DD:EE:01",
                        "pri_address": 0x0010,
                        "ele_num": 3,
                        "category": "switch",
                    }
                ],
                "mibeacon_devices": [],
                "proxies": [],
                "auto_discover": True,
            },
        )
        coord = coord_mod.XiaomiMeshCoordinator(hass, entry)
        own_nid = coord.mesh.network_id.hex()
        other_nid = other_eng.network_id.hex()

        # Neighbor 0x1828 advertisement (unknown MAC) with rx_adv_pdus == 0 shows BOTH IDs
        svc_1828 = b"\x00" + other_eng.network_id
        coord._handle_bt_adv(
            SimpleNamespace(
                address="DE:AD:BE:EF:00:99",
                rssi=-62,
                service_data={"00001828-0000-1000-8000-00805f9b34fb": svc_1828},
                service_uuids=[],
                connectable=True,
                device=object(),
            ),
            None,
        )
        ok, msg = await coord._send_any_mesh_pdus([b"\x01\x02"])
        self.assertFalse(ok)
        self.assertIn(own_nid, msg)
        self.assertIn(other_nid, msg)

        # When 0x2A RX already works, error clarifies configured NetKey works & nearby 0x1828 is neighbor/other network
        coord.mesh.rx_adv_pdus = 3
        ok2, msg2 = await coord._send_any_mesh_pdus([b"\x01\x02"])
        self.assertFalse(ok2)
        self.assertIn("already decrypts 0x2A", msg2)
        self.assertIn("xiaomi_mesh_adv", msg2)

        # When mismatched 0x1828 MAC belongs to user's saved device, explicitly diagnose own-device mismatch
        coord.mesh.rx_adv_pdus = 0
        coord._handle_bt_adv(
            SimpleNamespace(
                address="AA:BB:CC:DD:EE:01",
                rssi=-55,
                service_data={"00001828-0000-1000-8000-00805f9b34fb": svc_1828},
                service_uuids=[],
                connectable=True,
                device=object(),
            ),
            None,
        )
        ok3, msg3 = await coord._send_any_mesh_pdus([b"\x01\x02"])
        self.assertFalse(ok3)
        self.assertIn("own device 0x1828 NetworkID mismatch", msg3)
        self.assertIn("安想开关", msg3)

        proxy_sensor = sn_mod.XiaomiMeshProxyStatusSensor(coord, entry.entry_id)
        attrs = proxy_sensor.extra_state_attributes
        self.assertEqual(attrs["network_id"], own_nid)
        self.assertEqual(attrs["mismatched_network_ids"], [other_nid])
        self.assertEqual(attrs["rx_adv_pdus"], 0)
        self.assertTrue(callable(cf_mod._handle_qr_step))
    async def test_plug_centiwatt_scaling_and_mibeacon_door_lock_entities(self) -> None:
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        bs_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.binary_sensor")
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        crypto = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
        spec_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._miot_spec")
        ha_ce = sys.modules["homeassistant.config_entries"]
        hass = _FakeHass(asyncio.get_running_loop())

        # Verify Bleak seen_devices trim helper
        from xiaomi_mesh.ble_bleak import _trim_seen_devices

        fake_scanner = SimpleNamespace(
            _backend=SimpleNamespace(seen_devices={f"m{i}": i for i in range(300)})
        )
        self.assertEqual(_trim_seen_devices(fake_scanner), 300)
        self.assertEqual(fake_scanner._backend.seen_devices, {})

        entry = ha_ce.ConfigEntry(
            "entry_lock_plug",
            {
                "devices": [
                    {
                        "did": "plug1",
                        "name": "电饭煲插座",
                        "mac": "EC:4D:3E:CE:81:BF",
                        "pri_address": 0x0010,
                        "category": "plug",
                        "model": "zimi.plug.zncz01",
                    }
                ],
                "mibeacon_devices": [
                    {
                        "mac": "AA:11:22:33:44:55",
                        "name": "前门锁",
                        "beaconkey": "00112233445566778899aabbccddeeff",
                    }
                ],
            },
            options={},
        )
        coord = coord_mod.XiaomiMeshCoordinator(hass, entry)
        entry.runtime_data = coord
        hass.register_entry(entry)
        spec = spec_mod.build_device_spec(
            {
                "s": [
                    {"i": 2, "t": "outlet", "p": [{"i": 1, "t": "on", "f": "bool", "a": "rwn"}]},
                    {
                        "i": 3,
                        "t": "power-consumption",
                        "p": [
                            {
                                "i": 1,
                                "t": "electric-power",
                                "f": "uint32",
                                "a": "rn",
                                "u": "watt",
                                "vr": [0, 350000, 1],
                            }
                        ],
                    },
                ]
            },
            model="zimi.plug.zncz01",
        )
        dev = coord.mesh.devices_by_did["plug1"]
        dev.spec = spec
        prop = spec.get_property(3, 1)
        assert prop is not None
        psensor = sn_mod.XiaomiMeshSpecSensor(coord, dev, prop)
        psensor.hass = hass
        psensor.entity_id = "sensor.plug1_electric_power"
        psensor._mock_last_state = SimpleNamespace(state="4.65", attributes={})
        await psensor.async_added_to_hass()
        # Restored state must NOT be double-scaled
        self.assertEqual(psensor.native_value, 4.65)
        # Live raw wire value 229 -> 2.29 (not 229 or 0.0229)
        dev.last_values[(3, 1)] = 229
        self.assertEqual(psensor.native_value, 2.29)

        # Verify dynamic MiBeacon door lock entities (sensors + binary_sensors) are registered & exposed
        sensor_keys = {d.key for d, _ in sn_mod._DYNAMIC_MIBEACON_SENSOR_DESCRIPTIONS}
        binary_keys = {d.key for d, _, _ in bs_mod._DYNAMIC_MIBEACON_BINARY_DESCRIPTIONS}
        self.assertTrue({"lock_action", "lock_method", "lock_key_id"}.issubset(sensor_keys))
        self.assertTrue({"locked", "tamper", "door_left_open", "door_stuck", "knock"}.issubset(binary_keys))

        # Populate coordinator MiBeacon state as if 0x000B & 0x0007 decoded and check entity instantiation
        mac = "AA:11:22:33:44:55"
        coord.mibeacon_states[mac] = {
            "locked": "ON",
            "lock_action": 1,
            "lock_method": 2,
            "lock_key_id": 42,
            "door_left_open": "ON",
            "door_stuck": "OFF",
            "knock": "ON",
            "tamper": "OFF",
        }
        added_sensors = []
        await sn_mod.async_setup_entry(hass, entry, added_sensors.extend)
        added_bins = []
        await bs_mod.async_setup_entry(hass, entry, added_bins.extend)
        dyn_sensor_vals = {
            getattr(getattr(e, "entity_description", None), "key", ""): e.native_value
            for e in added_sensors
            if getattr(getattr(e, "entity_description", None), "key", "") in ("lock_action", "lock_method", "lock_key_id")
        }
        dyn_bin_vals = {
            getattr(getattr(e, "entity_description", None), "key", ""): e.is_on
            for e in added_bins
            if getattr(getattr(e, "entity_description", None), "key", "") in ("locked", "door_left_open", "door_stuck", "knock")
        }
        self.assertEqual(dyn_sensor_vals, {"lock_action": 1, "lock_method": 2, "lock_key_id": 42})
        # "locked"="ON" has invert=True on HA LOCK device class -> is_on=False (locked!)
        self.assertEqual(
            dyn_bin_vals,
            {"locked": False, "door_left_open": True, "door_stuck": False, "knock": True},
        )
        self.assertIsNotNone(crypto.MeshDevice)
    async def test_placeholder_beaconkey_and_runtime_lock_discovery(self) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM

        cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
        bundle_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core._bundle")
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        bs_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.binary_sensor")
        ha_ce = sys.modules["homeassistant.config_entries"]
        hass = _FakeHass(asyncio.get_running_loop())

        mac = "F6:19:6F:8C:61:DB"
        real_hex = "0123456789abcdef0123456789abcdef"

        # 1. Bundle parser strips all-f placeholder and merge preserves any existing real key
        parsed = bundle_mod.parse_bundle_dict(
            {
                "mibeacon": {
                    "devices": [
                        {
                            "mac": mac,
                            "name": "门锁",
                            "model": "lumi.lock.bacn01",
                            "beaconkey": "f" * 32,
                        }
                    ]
                }
            }
        )
        self.assertEqual(parsed["mibeacon"][0]["beaconkey"], "")
        merged = bundle_mod.merge_parsed_bundle(
            {
                "mibeacon_devices": [
                    {"mac": mac, "did": "ble_f6196f8c61db", "name": "门锁", "beaconkey": real_hex}
                ]
            },
            parsed,
        )
        self.assertEqual(merged["mibeacon_devices"][0]["beaconkey"], real_hex)
        self.assertEqual(merged["mibeacon_devices"][0]["model"], "lumi.lock.bacn01")

        # 2. Coordinator ignores legacy all-f key on load and reports placeholder in diagnostics
        entry_ph = ha_ce.ConfigEntry(
            "entry_ph",
            {
                "mibeacon_devices": [
                    {"mac": mac, "name": "门锁", "model": "lumi.lock.bacn01", "beaconkey": "f" * 32}
                ]
            },
            options={},
        )
        coord_ph = coord_mod.XiaomiMeshCoordinator(hass, entry_ph)
        self.assertNotIn(mac, coord_ph._mibeacon_key_bytes)
        self.assertIn(mac, coord_ph._mibeacon_placeholder_macs)
        snap = coord_ph.get_diagnostics_snapshot(mibeacon_mac=mac)
        self.assertFalse(snap["mibeacon_device"]["has_beaconkey"])
        self.assertTrue(snap["mibeacon_device"]["placeholder_beaconkey"])

        # 3. OptionsFlow add_mibeacon rejects placeholder key input with specific error
        entry_ph.runtime_data = coord_ph
        hass.register_entry(entry_ph)
        opt = cf_mod.EspHomeXiaomiMeshConfigFlow.async_get_options_flow(entry_ph)
        opt.hass = hass
        opt.handler = entry_ph.entry_id
        res_err = await opt.async_step_add_mibeacon({"mac": mac, "device_name": "门锁", "beaconkey": "f" * 32})
        self.assertEqual(res_err["type"], "form")
        self.assertEqual(res_err["errors"]["base"], "placeholder_beaconkey")

        # 4. Runtime _handle_mibeacon receiving 0x000B + 0x0008 + 0x0007 triggers dynamic discovery
        entry_dyn = ha_ce.ConfigEntry(
            "entry_lock_dyn",
            {
                "mibeacon_devices": [
                    {"mac": mac, "name": "门锁", "model": "lumi.lock.bacn01", "beaconkey": real_hex}
                ]
            },
            options={},
        )
        coord_dyn = coord_mod.XiaomiMeshCoordinator(hass, entry_dyn)
        entry_dyn.runtime_data = coord_dyn
        hass.register_entry(entry_dyn)

        dyn_sensors: list[Any] = []
        dyn_bins: list[Any] = []
        await sn_mod.async_setup_entry(hass, entry_dyn, dyn_sensors.extend)
        await bs_mod.async_setup_entry(hass, entry_dyn, dyn_bins.extend)

        mac_le = bytes(int(x, 16) for x in mac.split(":"))[::-1]
        pdid = 1890
        fcnt = 1
        ext_cnt = b"\x00\x00\x00"
        plain = (
            struct.pack("<HB", 0x000B, 9) + bytes([0x10]) + struct.pack("<II", 3, 1700000100)
            + struct.pack("<HBB", 0x0008, 1, 0)
            + struct.pack("<HBB", 0x0007, 1, 2)
        )
        nonce = mac_le + struct.pack("<HB", pdid, fcnt) + ext_cnt
        ct_mic = AESCCM(bytes.fromhex(real_hex), tag_length=4).encrypt(nonce, plain, b"\x11")
        raw_svc = struct.pack("<HHB", 0x5058, pdid, fcnt) + mac_le + ct_mic[:-4] + ext_cnt + ct_mic[-4:]
        coord_dyn._handle_mibeacon(mac, -52, raw_svc, time.monotonic())

        s_keys = {getattr(getattr(e, "entity_description", None), "key", "") for e in dyn_sensors}
        b_keys = {getattr(getattr(e, "entity_description", None), "key", "") for e in dyn_bins}
        self.assertTrue({"lock_action", "lock_method", "lock_key_id"}.issubset(s_keys))
        self.assertTrue({"locked", "armed", "door_left_open"}.issubset(b_keys))
        armed_ent = next(e for e in dyn_bins if getattr(getattr(e, "entity_description", None), "key", "") == "armed")
        self.assertTrue(armed_ent.is_on)
    async def test_v097_on_demand_mibeacon_entities_persistence_and_migration(self) -> None:
        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        bs_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.binary_sensor")
        ev_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.event")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_er = sys.modules["homeassistant.helpers.entity_registry"]
        ha_rs = sys.modules["homeassistant.helpers.restore_state"]

        hass = _FakeHass(asyncio.get_running_loop())
        mac = "A4:C1:38:11:22:33"
        mac_flat = mac.replace(":", "").lower()

        # 1. Fresh MiBeacon HT sensor creates 0 MiBeacon entities before any packet arrives
        entry_fresh = ha_ce.ConfigEntry(
            "entry_ht_fresh",
            {
                const.CONF_MIBEACON_DEVICES: [
                    {"mac": mac, "name": "温湿度计", "model": "miaomiaoce.sensor_ht.t2", "beaconkey": ""}
                ]
            },
            options={},
        )
        self.assertTrue(await cc.async_setup_entry(hass, entry_fresh))
        sensors: list[Any] = []
        bins: list[Any] = []
        events: list[Any] = []
        await sn_mod.async_setup_entry(hass, entry_fresh, sensors.extend)
        await bs_mod.async_setup_entry(hass, entry_fresh, bins.extend)
        await ev_mod.async_setup_entry(hass, entry_fresh, events.extend)
        self.assertEqual([e for e in sensors if getattr(e, "_mac", None) == mac], [])
        self.assertEqual(bins, [])
        self.assertEqual(events, [])

        # 2. Receiving plaintext 0x100D (temp+hum) creates ONLY temperature & humidity with legacy UIDs & model
        mac_le = bytes(int(x, 16) for x in mac.split(":"))[::-1]
        plain_ht = struct.pack("<HBhH", 0x100D, 4, 157, 557)
        raw_ht = struct.pack("<HHB", 0x5050, 0x055B, 1) + mac_le + plain_ht
        entry_fresh.runtime_data._handle_mibeacon(mac, -48, raw_ht, time.monotonic())

        ht_sensors = [e for e in sensors if getattr(e, "_mac", None) == mac]
        self.assertEqual(
            {e._attr_unique_id for e in ht_sensors},
            {
                f"{const.DOMAIN}_{entry_fresh.entry_id}_{mac_flat}_temperature",
                f"{const.DOMAIN}_{entry_fresh.entry_id}_{mac_flat}_humidity",
            },
        )
        self.assertEqual(ht_sensors[0]._attr_device_info["model"], "miaomiaoce.sensor_ht.t2")
        self.assertEqual(bins, [])
        self.assertEqual(events, [])

        # 3. Unload + reload recreates temperature & humidity from Store mibeacon_seen_keys without waiting for frames
        await cc.async_unload_entry(hass, entry_fresh)
        hass_reloaded = _FakeHass(asyncio.get_running_loop())
        entry_reloaded = ha_ce.ConfigEntry("entry_ht_fresh", entry_fresh.data, options=entry_fresh.options)
        self.assertTrue(await cc.async_setup_entry(hass_reloaded, entry_reloaded))
        sensors_rel: list[Any] = []
        bins_rel: list[Any] = []
        await sn_mod.async_setup_entry(hass_reloaded, entry_reloaded, sensors_rel.extend)
        await bs_mod.async_setup_entry(hass_reloaded, entry_reloaded, bins_rel.extend)
        self.assertEqual(
            {e._attr_unique_id for e in sensors_rel if getattr(e, "_mac", None) == mac},
            {
                f"{const.DOMAIN}_{entry_reloaded.entry_id}_{mac_flat}_temperature",
                f"{const.DOMAIN}_{entry_reloaded.entry_id}_{mac_flat}_humidity",
            },
        )
        self.assertEqual(bins_rel, [])

        # 4. One-time upgrade migration prunes unused legacy "unknown" entities while keeping real & customized ones
        ent_reg = ha_er.async_get(hass)
        ent_reg.entries.clear()
        ha_rs._stored_states.clear()
        mac2 = "A4:C1:38:44:55:66"
        mac2_flat = mac2.replace(":", "").lower()
        eid_legacy = "entry_ht_legacy"
        hass_mig = _FakeHass(asyncio.get_running_loop())
        hass_mig.states.set("sensor.ht_humidity", SimpleNamespace(state="55.7"))
        ha_rs._stored_states["sensor.ht_temperature"] = SimpleNamespace(state=SimpleNamespace(state="15.7"))

        for eid, key in (
            ("sensor.ht_temperature", "temperature"),
            ("sensor.ht_humidity", "humidity"),
            ("sensor.ht_battery", "battery"),
            ("binary_sensor.ht_gas", "gas"),
            ("binary_sensor.ht_smoke", "smoke"),
            ("sensor.ht_action", "action"),
        ):
            ent_reg.entries.append(
                SimpleNamespace(
                    entity_id=eid,
                    unique_id=f"{const.DOMAIN}_{mac2_flat}_{key}",
                    config_entry_id=eid_legacy,
                    name=None,
                    icon=None,
                )
            )
        ent_reg.entries.append(
            SimpleNamespace(
                entity_id="binary_sensor.ht_occ_custom",
                unique_id=f"{const.DOMAIN}_{mac2_flat}_occupancy",
                config_entry_id=eid_legacy,
                name="Custom Occ",
                icon=None,
            )
        )

        entry_mig = ha_ce.ConfigEntry(
            eid_legacy,
            {
                const.CONF_MIBEACON_DEVICES: [
                    {"mac": mac2, "name": "客厅温湿度", "model": "miaomiaoce.sensor_ht.t2", "beaconkey": ""}
                ]
            },
            options={},
        )
        self.assertTrue(await cc.async_setup_entry(hass_mig, entry_mig))
        remaining_eids = {e.entity_id for e in ent_reg.entries}
        self.assertEqual(remaining_eids, {"sensor.ht_temperature", "sensor.ht_humidity", "binary_sensor.ht_occ_custom"})
        self.assertEqual(entry_mig.runtime_data.mibeacon_seen_keys[mac2], {"temperature", "humidity", "occupancy"})
        # Surviving legacy entities are migrated in place to entry-scoped unique_ids
        migrated_uids = {e.entity_id: e.unique_id for e in ent_reg.entries}
        self.assertEqual(
            migrated_uids,
            {
                "sensor.ht_temperature": f"{const.DOMAIN}_{eid_legacy}_{mac2_flat}_temperature",
                "sensor.ht_humidity": f"{const.DOMAIN}_{eid_legacy}_{mac2_flat}_humidity",
                "binary_sensor.ht_occ_custom": f"{const.DOMAIN}_{eid_legacy}_{mac2_flat}_occupancy",
            },
        )

        # Newly arriving battery packet after upgrade dynamically creates battery entity with entry-scoped UID
        mig_sensors: list[Any] = []
        await sn_mod.async_setup_entry(hass_mig, entry_mig, mig_sensors.extend)
        mac2_le = bytes(int(x, 16) for x in mac2.split(":"))[::-1]
        raw_bat = struct.pack("<HHB", 0x5050, 0x055B, 2) + mac2_le + struct.pack("<HBB", 0x100A, 1, 88)
        entry_mig.runtime_data._handle_mibeacon(mac2, -51, raw_bat, time.monotonic())
        self.assertIn(f"{const.DOMAIN}_{eid_legacy}_{mac2_flat}_battery", {e._attr_unique_id for e in mig_sensors})
    async def test_v0101_mibeacon_ht_48xx_4c08_and_unhandled_eid_diagnostics(self) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM

        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        diag_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.diagnostics")
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        ha_ce = sys.modules["homeassistant.config_entries"]
        hass = _FakeHass(asyncio.get_running_loop())

        mac_mj = "A4:C1:38:80:15:07"
        bk_mj = "4d8f1373fb4d3bab557d0ebd1c78f8c4"
        mac_xm = "2C:11:65:25:70:04"
        bk_xm = "b2cf9a553d53571b5657defd582d676e"

        entry = ha_ce.ConfigEntry(
            "entry_ht_v5",
            {
                const.CONF_MIBEACON_DEVICES: [
                    {"mac": mac_mj, "name": "卧室温湿度计", "model": "miaomiaoce.sensor_ht.t9", "beaconkey": bk_mj},
                    {"mac": mac_xm, "name": "客厅温湿度计", "model": "miaomiaoce.sensor_ht.t6", "beaconkey": bk_xm},
                ]
            },
            options={},
        )
        self.assertTrue(await cc.async_setup_entry(hass, entry))
        sensors: list[Any] = []
        await sn_mod.async_setup_entry(hass, entry, sensors.extend)
        coord = entry.runtime_data

        # 1. MJWSD06MMC: encrypted 0x4803 battery (100%) creates only battery entity first
        mac_mj_le = bytes(int(x, 16) for x in mac_mj.split(":"))[::-1]
        nonce_bat = mac_mj_le + struct.pack("<HB", 0x55B5, 1) + b"\x00\x00\x00"
        ct_bat = AESCCM(bytes.fromhex(bk_mj), tag_length=4).encrypt(
            nonce_bat, struct.pack("<HBB", 0x4803, 1, 100), b"\x11"
        )
        raw_bat = struct.pack("<HHB", 0x5858, 0x55B5, 1) + mac_mj_le + ct_bat[:-4] + b"\x00\x00\x00" + ct_bat[-4:]
        coord._handle_mibeacon(mac_mj, -55, raw_bat, time.monotonic())
        mj_keys = {e.entity_description.key for e in sensors if getattr(e, "_mac", None) == mac_mj}
        self.assertEqual(mj_keys, {"battery"})

        # 2. Feeding real MJWSD06MMC encrypted 0x4802 hum (39%, cnt=3636) + 0x4801 temp (25.2°C, cnt=4666) creates both
        raw_mj_hum = b"XY\xb5U4\x07\x15\x808\xc1\xa4\xbc\xc72\x98\x0e\x00\x00f\x96\x0f\x10"
        raw_mj_temp = b"HY\xb5U:\x86\x99\xbd\xa0SD\x8f\x12\x00\x00[\x04mj"
        coord._handle_mibeacon(mac_mj, -53, raw_mj_hum, time.monotonic())
        coord._handle_mibeacon(mac_mj, -54, raw_mj_temp, time.monotonic())
        mj_ents = {e.entity_description.key: e for e in sensors if getattr(e, "_mac", None) == mac_mj}
        self.assertEqual(set(mj_ents), {"battery", "temperature", "humidity"})
        self.assertEqual(mj_ents["temperature"].native_value, 25.2)
        self.assertEqual(mj_ents["humidity"].native_value, 39.0)
        self.assertEqual(coord.mibeacon_seen_keys[mac_mj], {"battery", "temperature", "humidity"})

        # 3. XMWSDJ04MMC: real encrypted 0x4C08 hum (45.0%) dynamically creates humidity entity
        raw_xm_hum = b"HY\x03\x12\xa4\x1bwn|\x96\xad\xd7\x00\x00\x00\xf2\xbfT["
        coord._handle_mibeacon(mac_xm, -50, raw_xm_hum, time.monotonic())
        xm_ents = {e.entity_description.key: e for e in sensors if getattr(e, "_mac", None) == mac_xm}
        self.assertEqual(set(xm_ents), {"humidity"})
        self.assertEqual(xm_ents["humidity"].native_value, 45.0)

        # 4. Unknown EID (0x4C99) is recorded in diagnostics snapshot & survives redaction
        mac_xm_le = bytes(int(x, 16) for x in mac_xm.split(":"))[::-1]
        nonce_unk = mac_xm_le + struct.pack("<HB", 0x1203, 1) + b"\x01\x00\x00"
        ct_unk = AESCCM(bytes.fromhex(bk_xm), tag_length=4).encrypt(
            nonce_unk, struct.pack("<HB", 0x4C99, 2) + b"\x01\x02", b"\x11"
        )
        raw_unk = struct.pack("<HHB", 0x5848, 0x1203, 1) + ct_unk[:-4] + b"\x01\x00\x00" + ct_unk[-4:]
        coord._handle_mibeacon(mac_xm, -50, raw_unk, time.monotonic())
        snap = coord.get_diagnostics_snapshot(mibeacon_mac=mac_xm)
        self.assertEqual(snap["mibeacon_device"]["unhandled_eids"], {"0x4C99": "0102"})
        redacted = diag_mod._redact_layered(snap)
        self.assertEqual(redacted["mibeacon_device"]["unhandled_eids"], {"0x4C99": "0102"})
        entry_snap = coord.get_diagnostics_snapshot()
        xm_item = next(d for d in entry_snap["mibeacon_devices"] if d["mac"] == mac_xm)
        self.assertEqual(xm_item["unhandled_eids"], ["0x4C99"])
