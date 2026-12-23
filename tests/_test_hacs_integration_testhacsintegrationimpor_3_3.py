from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_hacs_integration', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestHacsIntegrationImportAndFlowSplitMixin3:
    __slots__ = ()

    async def test_v080_cover_outlet_group_service_and_dynamic_mibeacon(self) -> None:
        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        bundle_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core._bundle")
        cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
        cv_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.cover")
        sw_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.switch")
        lt_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.light")
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        bs_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.binary_sensor")
        diag_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.diagnostics")
        spec_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._miot_spec")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_cv = sys.modules["homeassistant.components.cover"]
        ha_sw = sys.modules["homeassistant.components.switch"]
        ha_sn = sys.modules["homeassistant.components.sensor"]
        ha_bs = sys.modules["homeassistant.components.binary_sensor"]
        ha_const = sys.modules["homeassistant.const"]
        ha_exc = sys.modules["homeassistant.exceptions"]

        # 1. Group address validation in core/_bundle.py
        self.assertTrue(bundle_mod.is_group_address(0xC001))
        self.assertFalse(bundle_mod.is_group_address(0x0010))
        self.assertEqual(bundle_mod.parse_unicast("0xC001", allow_group=True), 0xC001)
        self.assertEqual(bundle_mod.parse_mesh_address("0xFEFF"), 0xFEFF)
        with self.assertRaises(ValueError):
            bundle_mod.parse_unicast("0xC001")
        parsed_bundle = bundle_mod.parse_bundle_dict(
            {
                "mesh": {
                    "net_key": "00112233445566778899aabbccddeeff",
                    "app_key": "ffeeddccbbaa99887766554433221100",
                    "devices": [
                        {"did": "grp_l", "name": "All Lights", "pri_address": "0xC001", "ele_num": 4, "category": "light"},
                    ],
                }
            }
        )
        self.assertEqual(parsed_bundle[const.CONF_DEVICES][0]["pri_address"], 0xC001)
        self.assertEqual(parsed_bundle[const.CONF_DEVICES][0]["ele_num"], 1)

        hass = _FakeHass(asyncio.get_running_loop())
        mb_mac = "A4:C1:38:77:88:99"
        entry = ha_ce.ConfigEntry(
            "entry_v08",
            {
                const.CONF_NET_KEY: "00112233445566778899aabbccddeeff",
                const.CONF_APP_KEY: "ffeeddccbbaa99887766554433221100",
                const.CONF_IV_INDEX: 0,
                const.CONF_UNICAST_ADDRESS: 0x7E88,
                const.CONF_DEVICES: [
                    {"did": "curt_1", "name": "Living Curtain", "pri_address": 0x0010, "category": "curtain"},
                    {"did": "win_1", "name": "Balcony Window", "pri_address": 0x0011, "category": "curtain"},
                    {"did": "curt_pos", "name": "Pos Only Curtain", "pri_address": 0x0012, "category": "curtain"},
                    {"did": "plug_1", "name": "Smart Plug", "pri_address": 0x0013, "category": "switch"},
                    {"did": "sw_1", "name": "Wall Switch", "pri_address": 0x0014, "category": "switch"},
                    {"did": "grp_l", "name": "Group Lights", "pri_address": 0xC001, "category": "light"},
                    {"did": "grp_c", "name": "Group Curtains", "pri_address": 0xC002, "category": "curtain"},
                    {"did": "grp_s", "name": "Group Switches", "pri_address": 0xC003, "category": "switch"},
                ],
                const.CONF_MIBEACON_DEVICES: [
                    {"mac": mb_mac, "did": "ble_a4c138778899", "name": "ES3 Multi", "beaconkey": ""},
                ],
            },
        )
        self.assertTrue(await cc.async_setup_entry(hass, entry))
        coord = entry.runtime_data

        # Attach rich specs for window-opener, position-only curtain, and outlet
        win_spec = spec_mod.build_device_spec(
            {
                "s": [
                    {
                        "i": 2,
                        "t": "window-opener",
                        "p": [
                            {"i": 1, "t": "motor-control", "f": "uint8", "a": "w", "vl": [[0, "Pause"], [1, "Open"], [2, "Close"]]},
                            {"i": 2, "t": "target-position", "f": "uint8", "a": "rwn", "vr": [0, 100, 1]},
                            {"i": 3, "t": "current-position", "f": "uint8", "a": "rn", "vr": [0, 100, 1]},
                            {"i": 4, "t": "status", "f": "uint8", "a": "rn", "vl": [[0, "Stopped"], [1, "Opening"], [2, "Closing"]]},
                        ],
                    }
                ]
            },
            urn="urn:miot-spec-v2:device:window-opener:0000A0A1:demo-w1:1",
            model="demo.wopener.w1",
        )
        pos_only_spec = spec_mod.build_device_spec(
            {
                "s": [
                    {
                        "i": 2,
                        "t": "curtain",
                        "p": [
                            {"i": 2, "t": "target-position", "f": "uint8", "a": "rwn", "vr": [0, 100, 1]},
                            {"i": 3, "t": "current-position", "f": "uint8", "a": "rn", "vr": [0, 100, 1]},
                        ],
                    }
                ]
            },
            urn="urn:miot-spec-v2:device:curtain:0000A00C:demo-p1:1",
            model="demo.curtain.posonly",
        )
        outlet_spec = spec_mod.build_device_spec(
            {"s": [{"i": 2, "t": "outlet", "p": [{"i": 1, "t": "on", "f": "bool", "a": "rwn"}]}]},
            urn="urn:miot-spec-v2:device:outlet:0000A002:demo-o1:1",
            model="demo.plug.p1",
        )
        coord.mesh.devices_by_did["win_1"].spec = win_spec
        coord.mesh.devices_by_did["curt_pos"].spec = pos_only_spec
        coord.mesh.devices_by_did["plug_1"].model = "demo.plug.p1"
        coord.mesh.devices_by_did["plug_1"].spec = outlet_spec

        # 2. Cover platform: open/close/stop/set_position/restore/assumed_state & switch exclusion
        miot_calls: list[tuple[str, int, int, object]] = []

        async def _mock_miot_set(did: str, siid: int, piid: int, val: object) -> tuple[bool, str]:
            miot_calls.append((did, siid, piid, val))
            coord.mesh.devices_by_did[did].last_values[(siid, piid)] = val
            return True, "mock"

        coord.async_send_miot_set = _mock_miot_set  # type: ignore[method-assign]

        covers: list[Any] = []
        await cv_mod.async_setup_entry(hass, entry, covers.extend)
        by_did = {c._did: c for c in covers}
        self.assertEqual(set(by_did.keys()), {"curt_1", "win_1", "curt_pos", "grp_c"})
        self.assertEqual(by_did["curt_1"]._attr_device_class, ha_cv.CoverDeviceClass.CURTAIN)
        self.assertEqual(by_did["win_1"]._attr_device_class, ha_cv.CoverDeviceClass.WINDOW)
        self.assertTrue(getattr(by_did["grp_c"], "_attr_assumed_state", False))
        self.assertFalse(getattr(by_did["curt_1"], "_attr_assumed_state", False))
        self.assertFalse(bool(by_did["curt_pos"]._attr_supported_features & ha_cv.CoverEntityFeature.STOP))

        # RestoreEntity position restoration
        by_did["curt_1"]._mock_last_state = SimpleNamespace(state="open", attributes={"current_position": 62})
        await by_did["curt_1"].async_added_to_hass()
        self.assertEqual(by_did["curt_1"].current_cover_position, 62)
        self.assertIs(by_did["curt_1"].is_closed, False)

        await by_did["win_1"].async_open_cover()
        await by_did["win_1"].async_close_cover()
        await by_did["win_1"].async_stop_cover()
        await by_did["win_1"].async_set_cover_position(position=35)
        await by_did["curt_pos"].async_open_cover()
        await by_did["curt_pos"].async_close_cover()
        self.assertEqual(
            miot_calls,
            [
                ("win_1", 2, 1, 1),
                ("win_1", 2, 1, 2),
                ("win_1", 2, 1, 0),
                ("win_1", 2, 2, 35),
                ("curt_pos", 2, 2, 100),
                ("curt_pos", 2, 2, 0),
            ],
        )
        coord.mesh.devices_by_did["win_1"].last_values[(2, 3)] = 0
        coord.mesh.devices_by_did["win_1"].last_values[(2, 4)] = 1
        self.assertEqual(by_did["win_1"].current_cover_position, 0)
        self.assertIs(by_did["win_1"].is_closed, True)
        self.assertIs(by_did["win_1"].is_opening, True)
        self.assertIs(by_did["win_1"].is_closing, False)

        # 3. Switch OUTLET device_class, curtain exclusion, and group assumed_state on switch & light
        switches: list[Any] = []
        await sw_mod.async_setup_entry(hass, entry, switches.extend)
        sw_by_did = {s._did: s for s in switches}
        self.assertNotIn("curt_1", sw_by_did)
        self.assertEqual(sw_by_did["plug_1"]._attr_device_class, ha_sw.SwitchDeviceClass.OUTLET)
        self.assertEqual(sw_by_did["sw_1"]._attr_device_class, ha_sw.SwitchDeviceClass.SWITCH)
        self.assertTrue(getattr(sw_by_did["grp_s"], "_attr_assumed_state", False))

        lights: list[Any] = []
        await lt_mod.async_setup_entry(hass, entry, lights.extend)
        self.assertEqual(len(lights), 1)
        self.assertTrue(getattr(lights[0], "_attr_assumed_state", False))

        # 4. send_group_command service registration, execution, error handling, multi-entry & unregister
        self.assertTrue(hass.services.has_service(const.DOMAIN, const.SERVICE_SEND_GROUP_COMMAND))
        grp_sent: list[dict[str, Any]] = []

        async def _mock_grp_cmd(group_addr: int, **kwargs: Any) -> bool:
            grp_sent.append({"group_addr": group_addr, **kwargs})
            return True

        coord.async_send_group_command = _mock_grp_cmd  # type: ignore[method-assign]
        await hass.services.async_call(
            const.DOMAIN,
            const.SERVICE_SEND_GROUP_COMMAND,
            {"group_address": "0xC001", "on": True, "brightness_pct": 80, "color_temp_k": 4000},
            blocking=True,
        )
        self.assertEqual(len(grp_sent), 1)
        self.assertEqual(grp_sent[0]["group_addr"], 0xC001)
        self.assertIs(grp_sent[0]["onoff"], True)
        self.assertEqual(grp_sent[0]["brightness_pct"], 80)
        self.assertEqual(grp_sent[0]["color_temp_k"], 4000)

        with self.assertRaises((ValueError, ha_exc.HomeAssistantError)):
            await hass.services.async_call(
                const.DOMAIN,
                const.SERVICE_SEND_GROUP_COMMAND,
                {"group_address": "0x0010", "on": True},
                blocking=True,
            )

        # Validate services.yaml contains send_group_command and expected fields
        svc_yaml = (
            Path(__file__).resolve().parent.parent / "custom_components" / "esphome_xiaomi_mesh" / "services.yaml"
        ).read_text(encoding="utf-8")
        for tok in ("send_group_command:", "group_address:", '"on":', "brightness_pct:", "color_temp_k:", "siid:", "piid:", "value:"):
            self.assertIn(tok, svc_yaml)

        # 5. OptionsFlow accepts group 0xC004 without MAC (ele_num forced to 1) & rejects group in controller rotate
        opt_flow = cf_mod.EspHomeXiaomiMeshConfigFlow.async_get_options_flow(entry)
        opt_flow.hass = hass
        opt_flow.handler = entry.entry_id
        add_grp = await opt_flow.async_step_add_mesh_device(
            {
                "device_name": "Kitchen Group",
                "mac": "",
                "pri_address": "0xC004",
                "category": "curtain",
                "ele_num": 3,
                "proto": "auto",
            }
        )
        self.assertEqual(add_grp["type"], "create_entry")
        added_rec = next(d for d in add_grp["data"][const.CONF_DEVICES] if d["pri_address"] == 0xC004)
        self.assertEqual(added_rec["ele_num"], 1)

        bad_rot = await opt_flow.async_step_rotate_controller_address({const.CONF_UNICAST_ADDRESS: "0xC001"})
        self.assertEqual(bad_rot["type"], "form")
        self.assertEqual(bad_rot["errors"].get("base"), "invalid_keys")

        # 6. Dynamic MiBeacon entities are NOT created until observed, then appear with exact metadata & polarity
        sensors: list[Any] = []
        bsensors: list[Any] = []
        await sn_mod.async_setup_entry(hass, entry, sensors.extend)
        await bs_mod.async_setup_entry(hass, entry, bsensors.extend)
        mac_flat = mb_mac.replace(":", "").lower()
        eid_pfx = f"{const.DOMAIN}_{entry.entry_id}_mb_{mac_flat}"
        dyn_uids = {
            f"{eid_pfx}_co2",
            f"{eid_pfx}_distance",
            f"{eid_pfx}_tamper",
            f"{eid_pfx}_lock",
            f"{eid_pfx}_close_range",
        }
        self.assertTrue(dyn_uids.isdisjoint({e._attr_unique_id for e in sensors + bsensors}))

        coord.mibeacon_states[mb_mac] = {
            "co2": 720,
            "occupancy_distance_m": 2.25,
            "tamper": "ON",
            "locked": "OFF",
            "occupancy_close_range": "ON",
        }
        coord._notify_listeners(mac=mb_mac)

        sn_by_uid = {e._attr_unique_id: e for e in sensors}
        bs_by_uid = {e._attr_unique_id: e for e in bsensors}
        co2_ent = sn_by_uid[f"{eid_pfx}_co2"]
        dist_ent = sn_by_uid[f"{eid_pfx}_distance"]
        self.assertEqual(co2_ent.entity_description.device_class, ha_sn.SensorDeviceClass.CO2)
        self.assertEqual(co2_ent.entity_description.native_unit_of_measurement, ha_const.UnitOfRatio.PARTS_PER_MILLION)
        self.assertEqual(co2_ent.native_value, 720)
        self.assertEqual(dist_ent.entity_description.device_class, ha_sn.SensorDeviceClass.DISTANCE)
        self.assertEqual(dist_ent.entity_description.native_unit_of_measurement, ha_const.UnitOfLength.METERS)
        self.assertEqual(dist_ent.native_value, 2.25)

        tamper_ent = bs_by_uid[f"{eid_pfx}_tamper"]
        lock_ent = bs_by_uid[f"{eid_pfx}_lock"]
        cr_ent = bs_by_uid[f"{eid_pfx}_close_range"]
        self.assertEqual(tamper_ent.entity_description.device_class, ha_bs.BinarySensorDeviceClass.TAMPER)
        self.assertIs(tamper_ent.is_on, True)
        self.assertEqual(lock_ent.entity_description.device_class, ha_bs.BinarySensorDeviceClass.LOCK)
        self.assertIs(lock_ent.is_on, True)  # locked="OFF" -> HA LOCK ON (Unlocked)
        coord.mibeacon_states[mb_mac]["locked"] = "ON"
        self.assertIs(lock_ent.is_on, False)  # locked="ON" -> HA LOCK OFF (Locked)
        self.assertEqual(cr_ent.entity_description.device_class, ha_bs.BinarySensorDeviceClass.OCCUPANCY)
        self.assertIs(cr_ent.is_on, True)

        # 7. Diagnostics & Proxy status sensor surface is_group & subscription_conflicts
        dev_grp_diag = await diag_mod.async_get_device_diagnostics(
            hass,
            entry,
            SimpleNamespace(id="dg", name="Group Lights", manufacturer="Xiaomi", model="light", identifiers={(const.DOMAIN, "grp_l")}),
        )
        self.assertTrue(dev_grp_diag["mesh_device"]["is_group"])
        proxy_sensor = next(e for e in sensors if isinstance(e, sn_mod.XiaomiMeshProxyStatusSensor))
        self.assertIn("subscription_conflicts", proxy_sensor.extra_state_attributes)

        # 8. Service stays registered while a second entry (distinct controller address) is loaded, then unregisters when last entry unloads
        entry2 = ha_ce.ConfigEntry("entry_v08_b", {**dict(entry.data), const.CONF_UNICAST_ADDRESS: 0x7E89})
        self.assertTrue(await cc.async_setup_entry(hass, entry2))
        await cc.async_unload_entry(hass, entry)
        self.assertTrue(hass.services.has_service(const.DOMAIN, const.SERVICE_SEND_GROUP_COMMAND))
        await cc.async_unload_entry(hass, entry2)
        self.assertFalse(hass.services.has_service(const.DOMAIN, const.SERVICE_SEND_GROUP_COMMAND))
    async def test_r3_climate_rgb_multichannel_repairs_flows_triggers_and_seeds(self) -> None:
        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        lt_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.light")
        cv_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.cover")
        cl_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.climate")
        dt_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.device_trigger")
        diag_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.diagnostics")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_cl = sys.modules["homeassistant.components.climate"]
        ha_lt = sys.modules["homeassistant.components.light"]
        ha_ir = sys.modules["homeassistant.helpers.issue_registry"]
        ha_er = sys.modules["homeassistant.helpers.entity_registry"]
        ha_hev = sys.modules["homeassistant.helpers.event"]

        net_key = "00112233445566778899aabbccddeeff"
        app_key = "ffeeddccbbaa99887766554433221100"
        hass = _FakeHass(asyncio.get_running_loop())
        entry = ha_ce.ConfigEntry(
            "entry_r3",
            {
                const.CONF_NET_KEY: net_key,
                const.CONF_APP_KEY: app_key,
                const.CONF_IV_INDEX: 0,
                const.CONF_UNICAST_ADDRESS: 0x7E40,
                const.CONF_PROXIES: [{"host": "198.51.100.30", "port": 6053, "noise_psk": "", "name": "p1", "enabled": True}],
                const.CONF_DEVICES: [
                    {"did": "panel_68", "name": "Panel 68", "mac": "AA:BB:CC:00:68:01", "pri_address": 0x0010, "ele_num": 3, "model": "090615.switch.akstft", "category": "switch"},
                    {"did": "panel_168", "name": "Panel 168", "mac": "AA:BB:CC:00:68:02", "pri_address": 0x0020, "ele_num": 3, "model": "lemesh.switch.sw2d02", "category": "switch"},
                    {"did": "ac_fb", "name": "Fallback AC", "mac": "AA:BB:CC:00:68:03", "pri_address": 0x0030, "ele_num": 1, "category": "climate"},
                    {"did": "grp_rgb", "name": "RGB Group", "mac": "", "pri_address": 0xC006, "ele_num": 1, "category": "light"},
                ],
                const.CONF_MIBEACON_DEVICES: [],
            },
        )
        hass.register_entry(entry)
        self.assertTrue(await cc.async_setup_entry(hass, entry))
        coord = entry.runtime_data

        # 1. Light platform: Template 68 (siid=10 RGB+Effect), Template 168 (3 RGB+CCT lights), ColorMode exclusivity
        lights: list[Any] = []
        await lt_mod.async_setup_entry(hass, entry, lights.extend)
        l68 = [x for x in lights if x._did == "panel_68"]
        l168 = [x for x in lights if x._did == "panel_168"]
        self.assertEqual([x._siid for x in l68], [8, 9, 10])
        self.assertEqual([x._siid for x in l168], [11, 12, 13])

        # Verify ColorMode exclusivity across all created lights
        for lt in lights:
            modes = lt._attr_supported_color_modes
            if ha_lt.ColorMode.RGB in modes or ha_lt.ColorMode.COLOR_TEMP in modes:
                self.assertNotIn(ha_lt.ColorMode.BRIGHTNESS, modes)
                self.assertNotIn(ha_lt.ColorMode.ONOFF, modes)

        rgb_68 = next(x for x in l68 if x._siid == 10)
        self.assertEqual(rgb_68._attr_supported_color_modes, {ha_lt.ColorMode.RGB})
        self.assertTrue(bool(rgb_68._attr_supported_features & ha_lt.LightEntityFeature.EFFECT))

        rgb_cct_168 = l168[0]
        self.assertEqual(rgb_cct_168._attr_supported_color_modes, {ha_lt.ColorMode.RGB, ha_lt.ColorMode.COLOR_TEMP})

        sent_props: list[tuple[str, int, int, object]] = []

        async def _mock_set_prop(did: str, siid: int, piid: int, val: object) -> tuple[bool, str]:
            sent_props.append((did, siid, piid, val))
            coord.mesh.devices_by_did[did].last_values[(siid, piid)] = val
            return True, "mock"

        coord.async_set_property_detailed = _mock_set_prop  # type: ignore[method-assign]
        coord.async_send_miot_set = _mock_set_prop  # type: ignore[method-assign]

        await rgb_68.async_turn_on(rgb_color=(0x12, 0x34, 0x56), effect="温馨篝火")
        self.assertEqual(rgb_68.rgb_color, (0x12, 0x34, 0x56))
        self.assertEqual(rgb_68.effect, "温馨篝火")
        self.assertIn(("panel_68", 10, 4, 0x123456), sent_props)
        self.assertIn(("panel_68", 10, 2, 2), sent_props)

        # 2. Multi-channel Cover discovery (_cover + _cover_s{siid})
        covers: list[Any] = []
        await cv_mod.async_setup_entry(hass, entry, covers.extend)
        c168 = [c for c in covers if c._did == "panel_168"]
        self.assertEqual([c._siid for c in c168], [14, 15])
        self.assertTrue(c168[0]._attr_unique_id.endswith("_cover"))
        self.assertTrue(c168[1]._attr_unique_id.endswith("_cover_s15"))

        # 3. Climate platform (Template 168 + fallback without spec + RestoreEntity + controls)
        climates: list[Any] = []
        await cl_mod.async_setup_entry(hass, entry, climates.extend)
        cl_168 = next(c for c in climates if c._did == "panel_168")
        cl_fb = next(c for c in climates if c._did == "ac_fb")
        self.assertEqual(cl_168._siid, 16)
        self.assertIn(ha_cl.HVACMode.COOL, cl_168._attr_hvac_modes)
        self.assertIn(ha_cl.HVACMode.OFF, cl_168._attr_hvac_modes)
        self.assertTrue(bool(cl_168._attr_supported_features & ha_cl.ClimateEntityFeature.TARGET_TEMPERATURE))
        self.assertTrue(bool(cl_168._attr_supported_features & ha_cl.ClimateEntityFeature.FAN_MODE))

        cl_fb._mock_last_state = SimpleNamespace(
            state="cool",
            attributes={"temperature": 23.0, "current_temperature": 25.5, "fan_mode": "low"},
        )
        await cl_fb.async_added_to_hass()
        self.assertEqual(cl_fb.hvac_mode, ha_cl.HVACMode.COOL)
        self.assertEqual(cl_fb.native_target_temperature, 23.0)

        sent_props.clear()
        await cl_168.async_set_hvac_mode(ha_cl.HVACMode.COOL)
        await cl_168.async_set_temperature(temperature=24)
        await cl_168.async_set_fan_mode("high")
        await cl_168.async_set_hvac_mode(ha_cl.HVACMode.OFF)
        self.assertIn(("panel_168", 16, 1, True), sent_props)
        self.assertIn(("panel_168", 16, 2, 1), sent_props)
        self.assertIn(("panel_168", 16, 4, 24), sent_props)
        self.assertIn(("panel_168", 17, 1, 4), sent_props)
        self.assertIn(("panel_168", 16, 1, False), sent_props)

        # 4. Repairs issue_registry lifecycle + proxy_seeds persistence + async_update_mesh_device
        coord.pool._clients["198.51.100.30:6053"] = SimpleNamespace(subscription_conflict=True, rtt_ms=12.0)  # type: ignore[assignment]
        coord.pool._health_seeds["198.51.100.30:6053"] = {"rtt_ms": 12.0, "ema_rssi": -55.0, "success_rate": 0.95}
        coord._sync_repair_issues()
        self.assertIn((const.DOMAIN, "subscription_conflict_198.51.100.30:6053"), ha_ir._issues)
        coord.pool._clients["198.51.100.30:6053"].subscription_conflict = False
        coord._sync_repair_issues()
        self.assertNotIn((const.DOMAIN, "subscription_conflict_198.51.100.30:6053"), ha_ir._issues)

        await coord._store.async_save(coord._serialize_runtime_state())
        stored_rt = await coord._store.async_load()
        self.assertIn("proxy_seeds", stored_rt)
        self.assertEqual(stored_rt["proxy_seeds"]["198.51.100.30:6053"]["rtt_ms"], 12.0)

        self.assertTrue(
            await coord.async_update_mesh_device("ac_fb", {"name": "Living AC", "pri_address": "0x0035", "proto": "miot"})
        )
        self.assertEqual(coord.mesh.devices_by_did["ac_fb"].name, "Living AC")
        self.assertEqual(coord.mesh.devices_by_did["ac_fb"].pri_address, 0x0035)

        # 5. ConfigFlow reconfigure + OptionsFlow edit_mesh_device
        flow = cf_mod.EspHomeXiaomiMeshConfigFlow()
        flow.hass = hass
        flow._reconfigure_entry_id = entry.entry_id
        reconf_res = await flow.async_step_reconfigure(
            {const.CONF_AUTO_DISCOVER: False, "esphome_proxy": "198.51.100.31:6053", "noise_psk": "", "remove_proxy": ""}
        )
        self.assertEqual(reconf_res["type"], "abort")
        self.assertFalse(entry.data[const.CONF_AUTO_DISCOVER])
        self.assertEqual(len(entry.data[const.CONF_PROXIES]), 2)

        opt = cf_mod.EspHomeXiaomiMeshConfigFlow.async_get_options_flow(entry)
        opt.hass = hass
        opt.handler = entry.entry_id
        sel_form = await opt.async_step_edit_mesh_device(None)
        self.assertEqual(sel_form["step_id"], "edit_mesh_device")
        edit_res = await opt.async_step_edit_mesh_device(
            {"did": "ac_fb", "device_name": "Master AC", "category": "climate", "ele_num": 1, "pri_address": "0x0036", "proto": "miot"}
        )
        self.assertEqual(edit_res["type"], "create_entry")
        self.assertEqual(coord.mesh.devices_by_did["ac_fb"].name, "Master AC")

        # 6. device_trigger.py (async_get_triggers & async_attach_trigger)
        ev_reg = ha_er.async_get(hass)
        ev_reg.entries.append(
            SimpleNamespace(
                id="ent_uuid_1",
                entity_id="event.panel_68_btn1",
                device_id="ha_dev_1",
                domain="event",
                platform=const.DOMAIN,
                device_class="button",
                original_device_class="button",
                capabilities={"event_types": ["click", "double_click", "long_press"]},
            )
        )
        triggers = await dt_mod.async_get_triggers(hass, "ha_dev_1")
        self.assertEqual([t["type"] for t in triggers], ["event_triggered", "click", "double_click", "long_press"])
        fired: list[dict[str, Any]] = []
        unsub = await dt_mod.async_attach_trigger(
            hass,
            {"platform": "device", "domain": const.DOMAIN, "device_id": "ha_dev_1", "entity_id": "ent_uuid_1", "type": "click"},
            lambda data, _ctx=None: fired.append(data),
            {"trigger_data": {"id": "t0"}},
        )
        cb = ha_hev._listeners["event.panel_68_btn1"][0]
        cb(
            SimpleNamespace(
                data={
                    "entity_id": "event.panel_68_btn1",
                    "old_state": SimpleNamespace(state="2026-01-01T00:00:00", attributes={}),
                    "new_state": SimpleNamespace(state="2026-01-01T00:00:01", attributes={"event_type": "click"}),
                },
                context=None,
            )
        )
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0]["trigger"]["event_type"], "click")
        unsub()

        # 7. Group rgb_color service & diagnostics counts
        grp_sent: list[dict[str, Any]] = []

        async def _mock_grp(group_addr: int, **kwargs: Any) -> bool:
            grp_sent.append({"group_addr": group_addr, **kwargs})
            return True

        coord.async_send_group_command = _mock_grp  # type: ignore[method-assign]
        await hass.services.async_call(
            const.DOMAIN,
            const.SERVICE_SEND_GROUP_COMMAND,
            {"group_address": "0xC006", "siid": 10, "rgb_color": [255, 160, 64]},
            blocking=True,
        )
        self.assertEqual(grp_sent[0]["rgb_color"], (255, 160, 64))
        svc_yaml = (
            Path(__file__).resolve().parent.parent / "custom_components" / "esphome_xiaomi_mesh" / "services.yaml"
        ).read_text(encoding="utf-8")
        self.assertIn("rgb_color:", svc_yaml)

        d_diag = await diag_mod.async_get_device_diagnostics(
            hass,
            entry,
            SimpleNamespace(id="d168", name="Panel 168", manufacturer="Xiaomi", model="lemesh.switch.sw2d02", identifiers={(const.DOMAIN, "panel_168")}),
        )
        self.assertEqual(d_diag["mesh_device"]["spec"]["light_count"], 3)
        self.assertEqual(d_diag["mesh_device"]["spec"]["curtain_count"], 2)
        self.assertEqual(d_diag["mesh_device"]["spec"]["climate_count"], 1)

        # 8. MiBeacon wireless switch dynamic EventEntity triggers repeated identical clicks
        from xiaomi_mesh.mibeacon import _ST_TLV_HDR

        ev_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.event")
        added_ev: list[Any] = []
        await ev_mod.async_setup_entry(hass, entry, lambda ents: added_ev.extend(ents))
        btn_mac = "AA:BB:CC:DD:EE:77"
        coord._mibeacon_keys[btn_mac] = {"mac": btn_mac, "name": "PTX Switch"}
        coord.mibeacon_states[btn_mac] = {"action": "single"}
        coord._notify_listeners()
        mb_btn = next((e for e in added_ev if getattr(e, "_attr_unique_id", "").endswith("_aabbccddee77_button")), None)
        self.assertIsNotNone(mb_btn)
        await mb_btn.async_added_to_hass()
        for cnt in (10, 11):
            raw_mb = bytearray([0x40, 0x30, 0x8F, 0x03, cnt]) + _ST_TLV_HDR.pack(0x4E0C, 1) + b"\x00"
            coord._handle_mibeacon(btn_mac, -45, bytes(raw_mb), 1000.0 + cnt)
        single_triggers = [t for t in mb_btn.triggered_events if t[0] == "single"]
        self.assertGreaterEqual(len(single_triggers), 3)

        await cc.async_unload_entry(hass, entry)
