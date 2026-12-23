from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_hacs_integration', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestHacsIntegrationImportAndFlowSplitMixin5:
    __slots__ = ()

    async def test_v0102_command_verify_retry_fallback_query_and_options(self) -> None:
        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        crypto = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
        sw_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.switch")
        ha_ce = sys.modules["homeassistant.config_entries"]
        hass = _FakeHass(asyncio.get_running_loop())

        nk = "00112233445566778899aabbccddeeff"
        ak = "ffeeddccbbaa99887766554433221100"
        entry = ha_ce.ConfigEntry(
            "entry_cmd_verify",
            {
                const.CONF_NET_KEY: nk,
                const.CONF_APP_KEY: ak,
                const.CONF_UNICAST_ADDRESS: 1,
                const.CONF_DEVICES: [
                    {
                        "did": "sw_v102",
                        "name": "走廊灯",
                        "pri_address": 0x0022,
                        "ele_num": 1,
                        "category": "switch",
                        "proto": "sig",
                    }
                ],
            },
            options={},
        )
        self.assertTrue(await cc.async_setup_entry(hass, entry))
        coord = entry.runtime_data
        coord._cmd_verify_wait_s = 0.03
        coord._cmd_verify_get_wait_s = 0.03
        switches: list[Any] = []
        await sw_mod.async_setup_entry(hass, entry, switches.extend)
        sw = switches[0]
        sw.hass = hass
        await sw.async_added_to_hass()
        dev = coord.mesh.devices_by_did["sw_v102"]

        node_eng = crypto.MeshEngine()
        node_eng.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0022)
        sent_ops: list[tuple[str, object]] = []
        scenario = "immediate_ack"
        set_call_num = 0
        physical_state = True

        def _emit_status(onoff: bool) -> None:
            status_pdu = node_eng.build_network_pdus_for_access(
                0xFFFF, crypto.OP_GEN_ONOFF_STATUS + bytes([1 if onoff else 0])
            )[0]
            for evt in coord.mesh.ingest_proxy_pdu(crypto.PROXY_MSG_NETWORK, status_pdu):
                ok_e, did_e, disc_e = coord._apply_resolved_event_did_info(evt, time.monotonic())
                if ok_e and did_e:
                    coord._notify_listeners(did=did_e, discover=disc_e)

        async def _mock_send(pdus: list[bytes], *, prefer_mac: str = "", allow_on_demand: bool = True):
            nonlocal set_call_num, physical_state
            for pdu in pdus:
                dec = crypto.decrypt_network_pdu(
                    pdu,
                    nid=node_eng.nid,
                    enc_key=node_eng.enc_key,
                    priv_key=node_eng.priv_key,
                    iv_index=node_eng.iv_index,
                )
                self.assertIsNotNone(dec)
                assert dec is not None
                acc = crypto.decrypt_access_payload(
                    app_key=node_eng.app_key,
                    iv_index=dec.iv_index,
                    seq=dec.seq,
                    src=dec.src,
                    dst=dec.dst,
                    enc_access=dec.transport_pdu[1:],
                    aszmic=0,
                    is_dev_key=False,
                )
                assert acc is not None
                if acc[:2] == crypto.OP_GEN_ONOFF_SET:
                    target = bool(acc[2])
                    sent_ops.append(("SET", target))
                    set_call_num += 1
                    if scenario == "immediate_ack" or (scenario == "recover_on_retry" and set_call_num >= 2):
                        physical_state = target
                        _emit_status(physical_state)
                elif acc[:2] == crypto.OP_GEN_ONOFF_GET:
                    sent_ops.append(("GET", None))
                    if scenario == "persistent_drop":
                        _emit_status(physical_state)
            return True, "mock_gatt"

        coord._send_any_mesh_pdus = _mock_send  # type: ignore[method-assign]

        # 1. Happy path: immediate ACK -> 0 retries, 0 GETs
        dev.last_values[(2, 1)] = True
        await sw.async_turn_off()
        await asyncio.sleep(0.05)
        self.assertEqual(sent_ops, [("SET", False)])
        self.assertFalse(sw.is_on)
        self.assertEqual(coord._cmd_verify_stats["retries"], 0)
        self.assertEqual(coord._cmd_verify_stats["queries"], 0)
        self.assertEqual(coord._cmd_verify_stats["confirmed"], 1)

        # 2. Dropped SET recovers cleanly on retry #1 without GET
        sent_ops.clear()
        set_call_num = 0
        physical_state = True
        dev.last_values[(2, 1)] = True
        scenario = "recover_on_retry"
        await sw.async_turn_off()
        self.assertFalse(sw.is_on)  # non-blocking UI update
        await asyncio.sleep(0.12)
        self.assertEqual(sent_ops, [("SET", False), ("SET", False)])
        self.assertEqual(coord._cmd_verify_stats["retries"], 1)
        self.assertEqual(coord._cmd_verify_stats["recovered"], 1)
        self.assertEqual(coord._cmd_verify_stats["queries"], 0)

        # 3. Persistent drop -> 2 retries + fallback GET syncs HA UI back to real ON state
        sent_ops.clear()
        set_call_num = 0
        physical_state = True
        dev.last_values[(2, 1)] = True
        scenario = "persistent_drop"
        await sw.async_turn_off()
        self.assertFalse(sw.is_on)
        await asyncio.sleep(0.22)
        self.assertEqual(sent_ops, [("SET", False), ("SET", False), ("SET", False), ("GET", None)])
        self.assertTrue(sw.is_on)
        self.assertEqual(dev.last_values[(2, 1)], True)
        self.assertEqual(coord._cmd_verify_stats["retries"], 3)
        self.assertEqual(coord._cmd_verify_stats["queries"], 1)
        self.assertEqual(coord._cmd_verify_stats["mismatches"], 1)

        # 4. Superseded user toggle cancels prior verify so no stale retry fires
        sent_ops.clear()
        set_call_num = 0
        scenario = "drop_all"
        await sw.async_turn_off()
        scenario = "immediate_ack"
        await sw.async_turn_on()
        await asyncio.sleep(0.12)
        self.assertEqual(sent_ops, [("SET", False), ("SET", True)])
        self.assertTrue(sw.is_on)

        # 5. OptionsFlow & reconfigure persist CONF_COMMAND_VERIFY / CONF_COMMAND_RETRIES cleanly
        entry.runtime_data = coord
        hass.register_entry(entry)
        opt = cf_mod.EspHomeXiaomiMeshConfigFlow.async_get_options_flow(entry)
        opt.hass = hass
        opt.handler = entry.entry_id
        res_opt = await opt.async_step_manage_proxies(
            {const.CONF_AUTO_DISCOVER: True, const.CONF_COMMAND_VERIFY: False, const.CONF_COMMAND_RETRIES: 1}
        )
        self.assertEqual(res_opt["type"], "create_entry")
        self.assertFalse(res_opt["data"][const.CONF_COMMAND_VERIFY])
        self.assertEqual(res_opt["data"][const.CONF_COMMAND_RETRIES], 1)

        flow = cf_mod.EspHomeXiaomiMeshConfigFlow()
        flow.hass = hass
        flow._reconfigure_entry_id = entry.entry_id
        res_reconf = await flow.async_step_reconfigure(
            {const.CONF_AUTO_DISCOVER: True, const.CONF_COMMAND_VERIFY: True, const.CONF_COMMAND_RETRIES: 3}
        )
        self.assertEqual(res_reconf["type"], "abort")
        self.assertTrue(entry.data[const.CONF_COMMAND_VERIFY])
        self.assertEqual(entry.data[const.CONF_COMMAND_RETRIES], 3)
        snap = coord.get_diagnostics_snapshot()
        self.assertTrue(snap["mesh_stats"]["command_verify"])
        self.assertIn("mismatches", snap["mesh_stats"]["command_verify_stats"])
        await cc.async_unload_entry(hass, entry)
    async def test_rgb_light_sig_hsl_and_multi_brand_passive_ble_sensors(self) -> None:
        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        crypto = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
        lt_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.light")
        sen_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_lt = sys.modules["homeassistant.components.light"]
        hass = _FakeHass(asyncio.get_running_loop())

        nk = "00112233445566778899aabbccddeeff"
        ak = "ffeeddccbbaa99887766554433221100"
        qp_mac = "58:2D:34:AA:BB:CC"
        pvvx_mac = "A4:C1:38:DD:EE:FF"
        entry = ha_ce.ConfigEntry(
            "entry_multibrand",
            {
                const.CONF_NET_KEY: nk,
                const.CONF_APP_KEY: ak,
                const.CONF_UNICAST_ADDRESS: 1,
                const.CONF_COMMAND_VERIFY: False,
                const.CONF_DEVICES: [
                    {
                        "did": "yeelight_rgb",
                        "name": "Yeelight Strip",
                        "model": "yeelink.light.strip6",
                        "pri_address": 0x0041,
                        "ele_num": 1,
                        "category": "rgb_light",
                        "proto": "sig",
                    },
                    {
                        "did": "rgb_grp",
                        "name": "RGB Group",
                        "pri_address": 0xC003,
                        "ele_num": 1,
                        "category": "rgb_light",
                        "proto": "sig",
                    },
                ],
                const.CONF_MIBEACON_DEVICES: [
                    {"mac": qp_mac, "did": "ble_qp", "name": "Qingping Air", "model": "CGDN1", "beaconkey": ""},
                    {"mac": pvvx_mac, "did": "ble_pvvx", "name": "PVVX TH", "model": "LYWSD03MMC", "beaconkey": ""},
                ],
            },
            options={},
        )
        self.assertTrue(await cc.async_setup_entry(hass, entry))
        coord = entry.runtime_data
        lights: list[Any] = []
        sensors: list[Any] = []
        await lt_mod.async_setup_entry(hass, entry, lights.extend)
        await sen_mod.async_setup_entry(hass, entry, sensors.extend)

        rgb_ent = next(e for e in lights if e._did == "yeelight_rgb")
        self.assertIn(ha_lt.ColorMode.RGB, rgb_ent._attr_supported_color_modes)
        self.assertEqual(rgb_ent._attr_device_info["manufacturer"], "Yeelight")

        node = crypto.MeshEngine()
        node.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0041)
        seen_opcodes: list[str] = []

        async def _mock_send(pdus: list[bytes], **_kw: Any) -> tuple[bool, str]:
            for pdu in pdus:
                dec = node.ingest_adv_mesh_pdu(pdu)
                if dec:
                    seen_opcodes.append(dec[0]["opcode"])
            return True, "mock"

        coord._send_any_mesh_pdus = _mock_send  # type: ignore[method-assign]
        await rgb_ent.async_turn_on(**{ha_lt.ATTR_RGB_COLOR: (255, 128, 0)})
        self.assertIn(crypto.OP_LIGHT_HSL_SET.hex(), seen_opcodes)

        seen_opcodes.clear()
        await coord.async_send_group_command_detailed(0xC003, rgb_color=(0, 255, 128))
        self.assertIn(crypto.OP_LIGHT_HSL_SET_UNACK.hex(), seen_opcodes)

        # Multi-brand passive BLE (Qingping 0xFDCD + PVVX 0x181A) creates dynamic pressure/pm25/pm10/voltage sensors
        qp_raw = (
            bytes([0x00, 0x0E])
            + bytes.fromhex(qp_mac.replace(":", ""))[::-1]
            + bytes([0x01, 4])
            + struct.pack("<hH", 224, 480)
            + bytes([0x07, 2])
            + struct.pack("<H", 10125)
            + bytes([0x12, 4])
            + struct.pack("<HH", 14, 21)
        )
        coord._ingest_ha_service_info(
            SimpleNamespace(
                address=qp_mac,
                rssi=-58,
                connectable=False,
                device=None,
                service_data={"0000fdcd-0000-1000-8000-00805f9b34fb": qp_raw},
                service_uuids=[],
                manufacturer_data={},
                name="Qingping",
                raw=b"",
            ),
            include_raw=False,
        )
        pvvx_raw = bytes.fromhex(pvvx_mac.replace(":", ""))[::-1] + struct.pack("<hHHBBB", 2400, 5000, 2950, 88, 1, 0x04)
        coord._ingest_ha_service_info(
            SimpleNamespace(
                address=pvvx_mac,
                rssi=-60,
                connectable=False,
                device=None,
                service_data={"0000181a-0000-1000-8000-00805f9b34fb": pvvx_raw},
                service_uuids=[],
                manufacturer_data={},
                name="ATC",
                raw=b"",
            ),
            include_raw=False,
        )
        by_uid = {s._attr_unique_id: s for s in sensors}
        qp_id = f"{entry.entry_id}_mb_{qp_mac.replace(':', '').lower()}"
        pvvx_id = f"{entry.entry_id}_mb_{pvvx_mac.replace(':', '').lower()}"
        self.assertEqual(by_uid[f"{const.DOMAIN}_{qp_id}_pressure"].native_value, 1012.5)
        self.assertEqual(by_uid[f"{const.DOMAIN}_{qp_id}_pm25"].native_value, 14)
        self.assertEqual(by_uid[f"{const.DOMAIN}_{qp_id}_pm10"].native_value, 21)
        self.assertEqual(by_uid[f"{const.DOMAIN}_{pvvx_id}_voltage"].native_value, 2.95)
        await cc.async_unload_entry(hass, entry)
    async def test_yeelink_light3_brightness_scale_and_subelement_ctl_temp_hacs(self) -> None:
        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        crypto = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
        mspec = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._miot_spec")
        lt_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.light")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_lt = sys.modules["homeassistant.components.light"]
        hass = _FakeHass(asyncio.get_running_loop())

        nk = "00112233445566778899aabbccddeeff"
        ak = "ffeeddccbbaa99887766554433221100"
        spec = mspec.build_device_spec(
            {
                "s": [
                    {
                        "i": 2,
                        "t": "light",
                        "p": [
                            {"i": 1, "t": "on", "f": "bool", "a": "rwn"},
                            {"i": 2, "t": "brightness", "f": "uint16", "u": "percentage", "a": "rwn", "vr": [1, 65535, 1]},
                            {"i": 3, "t": "color-temperature", "f": "uint16", "u": "kelvin", "a": "rwn", "vr": [2700, 6500, 1]},
                        ],
                    }
                ]
            },
            urn="urn:miot-spec-v2:device:light:0000A001:yeelink-light3:1:0000C802",
            model="yeelink.light.light3",
        )
        assert spec is not None

        entry = ha_ce.ConfigEntry(
            "entry_light3",
            {
                const.CONF_NET_KEY: nk,
                const.CONF_APP_KEY: ak,
                const.CONF_UNICAST_ADDRESS: 1,
                const.CONF_DEVICES: [
                    {
                        "did": "light3_did",
                        "name": "米家LED筒灯",
                        "pri_address": 0x0060,
                        "ele_num": 2,
                        "category": "cct_light",
                        "proto": "auto",
                        "model": "yeelink.light.light3",
                    },
                    {
                        "did": "light3_grp",
                        "name": "筒灯分组",
                        "pri_address": 0xC000,
                        "ele_num": 1,
                        "category": "cct_light",
                        "proto": "auto",
                        "model": "yeelink.light.light3",
                    },
                ],
            },
            options={},
        )
        self.assertTrue(await cc.async_setup_entry(hass, entry))
        coord = entry.runtime_data
        coord._cmd_verify_wait_s = 0.03
        coord._cmd_verify_get_wait_s = 0.03
        dev = coord.mesh.devices_by_did["light3_did"]
        dev.spec = spec
        dev.learned_proto = "sig"
        grp_dev = coord.mesh.devices_by_did["light3_grp"]
        grp_dev.spec = spec
        # Legacy persisted 3:3 rule self-heals on _restore_learned_rules
        from custom_components.esphome_xiaomi_mesh.core.coordinator import _restore_learned_rules

        _restore_learned_rules(
            dev,
            {
                "2:2": {"siid": 2, "piid": 2, "fmt": "uint8", "index": 0, "notify": "824E", "name": "brightness"},
                "3:3": {"siid": 3, "piid": 3, "fmt": "uint16", "index": 1, "notify": "8266", "name": "color_temperature"},
            },
        )
        self.assertNotIn((3, 3), dev.learned_rules)
        self.assertIn((2, 3), dev.learned_rules)

        lights: list[Any] = []
        await lt_mod.async_setup_entry(hass, entry, lights.extend)
        lamp = lights[0]
        lamp.hass = hass
        await lamp.async_added_to_hass()

        elem0 = crypto.MeshEngine()
        elem1 = crypto.MeshEngine()
        elem0.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0060)
        elem1.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0061)
        sent_lightness: list[int] = []

        async def _mock_send(pdus: list[bytes], **_kw: Any) -> tuple[bool, str]:
            for pdu in pdus:
                dec = crypto.decrypt_network_pdu(
                    pdu, nid=elem0.nid, enc_key=elem0.enc_key, priv_key=elem0.priv_key, iv_index=0
                )
                assert dec is not None
                acc = crypto.decrypt_access_payload(
                    app_key=elem0.app_key,
                    iv_index=0,
                    seq=dec.seq,
                    src=dec.src,
                    dst=dec.dst,
                    enc_access=dec.transport_pdu[1:],
                )
                assert acc is not None
                if acc[:2] == crypto.OP_LIGHTNESS_SET:
                    u16 = struct.unpack_from("<H", acc, 2)[0]
                    sent_lightness.append(u16)
                    st = elem0.build_network_pdus_for_access(
                        0xFFFF, crypto.OP_LIGHTNESS_STATUS + struct.pack("<H", u16)
                    )[0]
                    for evt in coord.mesh.ingest_proxy_pdu(crypto.PROXY_MSG_NETWORK, st):
                        coord._apply_resolved_event_did_info(evt, time.monotonic())
                elif acc[:2] == crypto.OP_CTL_TEMP_SET:
                    k_val = struct.unpack_from("<H", acc, 2)[0]
                    st = elem1.build_network_pdus_for_access(
                        0xFFFF, crypto.OP_CTL_TEMP_STATUS + struct.pack("<HH", k_val, 0)
                    )[0]
                    for evt in coord.mesh.ingest_proxy_pdu(crypto.PROXY_MSG_NETWORK, st):
                        coord._apply_resolved_event_did_info(evt, time.monotonic())
            return True, "mock"

        coord._send_any_mesh_pdus = _mock_send  # type: ignore[method-assign]
        dev.last_values[(2, 1)] = True

        # 25% -> HA 64; 50% -> HA 128; 100% -> HA 255 (never 1 or 65535 mismatch)
        await lamp.async_turn_on(**{ha_lt.ATTR_BRIGHTNESS: 64})
        self.assertAlmostEqual(sent_lightness[-1], 16384, delta=700)
        self.assertEqual(dev.last_values[(2, 2)], 25)
        self.assertEqual(lamp.brightness, 64)

        await lamp.async_turn_on(**{ha_lt.ATTR_BRIGHTNESS: 128})
        self.assertAlmostEqual(sent_lightness[-1], 32768, delta=700)
        self.assertEqual(dev.last_values[(2, 2)], 50)
        self.assertEqual(lamp.brightness, 128)

        # Element 1 CTL Temp status updates lamp color_temp_kelvin & confirms verifier
        await lamp.async_turn_on(**{ha_lt.ATTR_COLOR_TEMP_KELVIN: 4000})
        await asyncio.sleep(0.05)
        self.assertEqual(lamp.color_temp_kelvin, 4000)
        self.assertEqual(coord._cmd_verify_stats["retries"], 0)
        self.assertEqual(coord._cmd_verify_stats["mismatches"], 0)

        # Dynamic runtime switch to MIoT uses spec range (1, 65535) without recreating entity
        dev.learned_rules.pop((2, 2), None)
        dev.learned_proto = "miot"
        dev.last_values[(2, 2)] = 32768
        self.assertAlmostEqual(lamp.brightness or 0, 128, delta=1)

        # Group light (0xC000, unlearned proto=auto) sends ~32768 SIG + 32437 MIoT at 50% and keeps brightness=128
        grp_lamp = next(e for e in lights if e._did == "light3_grp")
        grp_lamp.hass = hass
        await grp_lamp.async_added_to_hass()
        sent_grp_pdus: list[bytes] = []

        async def _mock_grp_send(pdus: list[bytes], **_kw: Any) -> tuple[bool, str]:
            sent_grp_pdus.extend(pdus)
            return True, "mock_grp"

        coord._send_any_mesh_pdus = _mock_grp_send  # type: ignore[method-assign]
        grp_dev.last_values[(2, 1)] = True
        await grp_lamp.async_turn_on(**{ha_lt.ATTR_BRIGHTNESS: 128})
        self.assertEqual(grp_dev.last_values[(2, 2)], 50)
        self.assertEqual(grp_lamp.brightness, 128)
        grp_accs = []
        for pdu in sent_grp_pdus:
            dec = crypto.decrypt_network_pdu(
                pdu, nid=elem0.nid, enc_key=elem0.enc_key, priv_key=elem0.priv_key, iv_index=0
            )
            assert dec is not None
            acc = crypto.decrypt_access_payload(
                app_key=elem0.app_key,
                iv_index=0,
                seq=dec.seq,
                src=dec.src,
                dst=dec.dst,
                enc_access=dec.transport_pdu[1:],
            )
            assert acc is not None
            grp_accs.append(acc)
        self.assertTrue(grp_accs[0].startswith(crypto.OP_LIGHTNESS_SET_UNACK))
        self.assertAlmostEqual(struct.unpack_from("<H", grp_accs[0], 2)[0], 32768, delta=700)
        self.assertTrue(grp_accs[1].startswith(crypto.OP_MIOT_SET_UNACK))
        self.assertEqual(struct.unpack_from("<I", grp_accs[1], 5)[0], 32437)
        await cc.async_unload_entry(hass, entry)
