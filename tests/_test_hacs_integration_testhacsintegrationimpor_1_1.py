from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_hacs_integration', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestHacsIntegrationImportAndFlowSplitMixin1:
    __slots__ = ()

    def setUp(self) -> None:
        self._saved_mods, self._store_backend = _install_ha_stubs()
    def tearDown(self) -> None:
        _restore_modules(self._saved_mods)
    async def test_all_hacs_modules_import_and_config_flow_works(self) -> None:
        # Importing every module ensures HA will never fail with "Invalid handler specified"
        for mod_name in (
            "custom_components.esphome_xiaomi_mesh",
            "custom_components.esphome_xiaomi_mesh.const",
            "custom_components.esphome_xiaomi_mesh.core",
            "custom_components.esphome_xiaomi_mesh.core.coordinator",
            "custom_components.esphome_xiaomi_mesh.mesh",
            "custom_components.esphome_xiaomi_mesh.esphome",
            "custom_components.esphome_xiaomi_mesh.cloud",
            "custom_components.esphome_xiaomi_mesh.config_flow",
            "custom_components.esphome_xiaomi_mesh.diagnostics",
            "custom_components.esphome_xiaomi_mesh.system_health",
            "custom_components.esphome_xiaomi_mesh.switch",
            "custom_components.esphome_xiaomi_mesh.light",
            "custom_components.esphome_xiaomi_mesh.cover",
            "custom_components.esphome_xiaomi_mesh.climate",
            "custom_components.esphome_xiaomi_mesh.sensor",
            "custom_components.esphome_xiaomi_mesh.binary_sensor",
            "custom_components.esphome_xiaomi_mesh.select",
            "custom_components.esphome_xiaomi_mesh.number",
            "custom_components.esphome_xiaomi_mesh.event",
            "custom_components.esphome_xiaomi_mesh.device_trigger",
        ):
            importlib.import_module(mod_name)

        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        crypto = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
        sw_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.switch")
        lt_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.light")
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        bs_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.binary_sensor")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_exc = sys.modules["homeassistant.exceptions"]

        # 1. ConfigFlow: empty NetKey/AppKey generates local offline keys & parses hex unicast address
        flow = cf_mod.EspHomeXiaomiMeshConfigFlow()
        form = await flow.async_step_user(None)
        self.assertEqual(form["type"], "form")
        created = await flow.async_step_user(
            {
                const.CONF_NET_KEY: "",
                const.CONF_APP_KEY: "",
                const.CONF_IV_INDEX: 0,
                const.CONF_UNICAST_ADDRESS: "0x7E88",
                const.CONF_IMPORT_JSON: "",
            }
        )
        self.assertEqual(created["type"], "create_entry")
        self.assertEqual(created["data"][const.CONF_UNICAST_ADDRESS], 0x7E88)
        self.assertEqual(len(created["data"][const.CONF_NET_KEY]), 32)

        # 2. Setup entry + Store serialization/restoration of MeshSpecRule & SEQ
        hass = _FakeHass(asyncio.get_running_loop())
        entry_data = {
            **created["data"],
            const.CONF_DEVICES: [
                {
                    "did": "sw_tri",
                    "name": "Hall 3-Gang",
                    "mac": "AA:BB:CC:11:22:33",
                    "pri_address": 0x0010,
                    "ele_num": 3,
                    "category": "switch",
                    "proto": "auto",
                },
                {
                    "did": "lamp_1",
                    "name": "Desk Lamp",
                    "pri_address": 0x0020,
                    "ele_num": 1,
                    "category": "light",
                },
                {
                    "did": "es1_1",
                    "name": "Living Presence",
                    "pri_address": 0x0030,
                    "ele_num": 1,
                    "category": "sensor",
                    "urn": "urn:miot-spec-v2:device:occupancy-sensor:0000A0BF:linp-es1:1",
                },
            ],
            const.CONF_MIBEACON_DEVICES: [
                {"mac": "11:22:33:44:55:66", "did": "ble_112233445566", "name": "ES3", "beaconkey": ""}
            ],
        }
        entry = ha_ce.ConfigEntry("entry_1", entry_data)
        self.assertTrue(await cc.async_setup_entry(hass, entry))
        coord = entry.runtime_data
        self.assertNotIn(const.DOMAIN, hass.data)

        # Simulate learned MeshSpecRule + SEQ advance -> stop -> reload and verify restoration!
        sw_dev = coord.mesh.devices_by_did["sw_tri"]
        sw_dev.learned_proto = "miot"
        sw_dev.learned_rules[(4, 1)] = crypto.MeshSpecRule(siid=4, piid=1, fmt="bool", index=0, notify="C5")
        coord.mesh.seq = 250
        await cc.async_unload_entry(hass, entry)

        entry2 = ha_ce.ConfigEntry("entry_1", entry_data)
        self.assertTrue(await cc.async_setup_entry(hass, entry2))
        coord2 = entry2.runtime_data
        # Restored SEQ jumps forward by startup stride (250 + 64 = 314)
        self.assertEqual(coord2.mesh.seq, 250 + 64)
        restored_sw = coord2.mesh.devices_by_did["sw_tri"]
        self.assertEqual(restored_sw.learned_proto, "miot")
        self.assertIn((4, 1), restored_sw.learned_rules)
        self.assertEqual(restored_sw.learned_rules[(4, 1)].notify, "C5")

        # 3. OptionsFlow menu, rotate_controller_address & CONF_SEQ exclusion
        entry2.options[const.CONF_SEQ] = 999999  # stale option value must be ignored
        opt_flow = cf_mod.EspHomeXiaomiMeshConfigFlow.async_get_options_flow(entry2)
        opt_flow.hass = hass
        opt_flow.handler = entry2.entry_id
        menu = await opt_flow.async_step_init()
        self.assertEqual(menu["type"], "menu")
        self.assertIn("rotate_controller_address", menu["menu_options"])
        self.assertIn("remove_mibeacon", menu["menu_options"])

        rot_res = await opt_flow.async_step_rotate_controller_address({const.CONF_UNICAST_ADDRESS: "0x7E99"})
        self.assertEqual(rot_res["type"], "create_entry")
        self.assertEqual(rot_res["data"][const.CONF_UNICAST_ADDRESS], 0x7E99)
        self.assertNotIn(const.CONF_SEQ, rot_res["data"])

        # 4. Entity platforms: switch / light / sensor / binary_sensor setup + HomeAssistantError on failed TX
        sw_entities: list[Any] = []
        await sw_mod.async_setup_entry(hass, entry2, sw_entities.extend)
        self.assertEqual(len(sw_entities), 3)
        self.assertTrue(all(e._attr_has_entity_name for e in sw_entities))
        with self.assertRaises(ha_exc.HomeAssistantError):
            await sw_entities[0].async_turn_on()

        lt_entities: list[Any] = []
        await lt_mod.async_setup_entry(hass, entry2, lt_entities.extend)
        self.assertEqual(len(lt_entities), 1)
        self.assertTrue(lt_entities[0]._attr_has_entity_name)
        self.assertIsNone(lt_entities[0].color_temp_kelvin)

        sn_entities: list[Any] = []
        await sn_mod.async_setup_entry(hass, entry2, sn_entities.extend)
        self.assertTrue(all(e._attr_has_entity_name for e in sn_entities))
        evt_sensors = [e for e in sn_entities if isinstance(e, sn_mod.XiaomiMeshEventSensor)]
        self.assertEqual(len(evt_sensors), 1)
        self.assertTrue(evt_sensors[0]._attr_force_update)

        bs_entities: list[Any] = []
        await bs_mod.async_setup_entry(hass, entry2, bs_entities.extend)
        self.assertTrue(all(e._attr_has_entity_name for e in bs_entities))
        self.assertTrue(any(isinstance(e, bs_mod.XiaomiMeshOccupancyBinarySensor) for e in bs_entities))

        # 5. Removing MiBeacon and saved Mesh device via Device Registry returns True cleanly
        self.assertTrue(
            await cc.async_remove_config_entry_device(
                hass, entry2, SimpleNamespace(identifiers={(const.DOMAIN, "ble_112233445566")})
            )
        )
        self.assertNotIn("11:22:33:44:55:66", coord2.mibeacon_keys)
        self.assertEqual(entry2.data[const.CONF_MIBEACON_DEVICES], [])

        await cc.async_unload_entry(hass, entry2)
        await cc.async_remove_entry(hass, entry2)
    async def test_shared_modules_and_versions_in_sync(self) -> None:
        root = Path(__file__).resolve().parent.parent
        cc_dir = root / "custom_components" / "esphome_xiaomi_mesh"
        xm_dir = root / "xiaomi_mesh"
        for src_name, dst_rel in (
            ("_native_loader.py", "core/_native_loader.py"),
            ("remote_catalog.py", "core/_remote_catalog.py"),
            ("protocol_core.py", "mesh/protocol_core.py"),
            ("mesh_crypto.py", "mesh/_mesh_crypto.py"),
            ("mesh_provisioner.py", "mesh/_mesh_provisioner.py"),
            ("mesh_self_heal.py", "mesh/_mesh_self_heal.py"),
            ("mibeacon.py", "mesh/_mibeacon.py"),
            ("miot_spec.py", "mesh/_miot_spec.py"),
            ("proximity_room.py", "mesh/_proximity_room.py"),
            ("esphome_api.py", "esphome/_esphome_api.py"),
            ("esphome_pool.py", "esphome/_esphome_pool.py"),
            ("deploy_gen.py", "esphome/_deploy_gen.py"),
            ("mi_cloud.py", "cloud/_mi_cloud.py"),
        ):
            from scripts.sync_shared_modules import render_shim
            self.assertTrue((xm_dir / src_name).is_file(), src_name)
            self.assertEqual(
                (cc_dir / dst_rel).read_bytes(),
                render_shim(src_name),
                f"{src_name} shim at {dst_rel} drifted out of sync",
            )
        flat_private = [p.name for p in cc_dir.glob("_*.py") if p.name != "__init__.py"]
        self.assertEqual(flat_private, [], f"Unexpected flat internal modules at component root: {flat_private}")
        for py_file in cc_dir.rglob("*.py"):
            self.assertNotIn("hass.data", py_file.read_text(encoding="utf-8"), f"Legacy hass.data in {py_file}")

        hacs_meta = json.loads((root / "hacs.json").read_text(encoding="utf-8"))
        self.assertEqual(hacs_meta["homeassistant"], "2026.9.0")
        self.assertTrue(hacs_meta["zip_release"])
        self.assertEqual(hacs_meta["filename"], "esphome_xiaomi_mesh.zip")
        self.assertIn("2026.9.0", (root / "README.md").read_text(encoding="utf-8"))

        manifest = json.loads((cc_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertNotIn("homeassistant", manifest)
        m_keys = list(manifest.keys())
        self.assertEqual(m_keys[:2], ["domain", "name"])
        self.assertEqual(m_keys[2:], sorted(m_keys[2:]), "manifest.json keys after domain/name must be sorted")
        self.assertEqual(manifest["version"], "1.1.16")
        self.assertEqual(manifest["dependencies"], [])
        self.assertIn("bluetooth", manifest["after_dependencies"])
        self.assertIn('version = "1.1.16"', (root / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn('__version__ = "1.1.16"', (xm_dir / "__init__.py").read_text(encoding="utf-8"))
        self.assertIn('version: "1.1.16"', (root / "addon" / "config.yaml").read_text(encoding="utf-8"))
        deploy_mod = importlib.import_module("xiaomi_mesh.deploy_gen")
        adv_dir = root / "esphome" / "components" / "xiaomi_mesh_adv"
        for fname, embedded in deploy_mod._EMBEDDED_COMPONENT_FILES.items():
            self.assertEqual(embedded, (adv_dir / fname).read_text(encoding="utf-8"), f"Embedded drift: {fname}")
        web_ui_mod = importlib.import_module("xiaomi_mesh.web_ui")
        self.assertIn(f"v{manifest['version']}", web_ui_mod._INDEX_HTML)
        self.assertIn(f"const APP_VER = '{manifest['version']}';", web_ui_mod._INDEX_HTML)

        def _key_tree(obj: Any) -> Any:
            if isinstance(obj, dict):
                return {k: _key_tree(v) for k, v in sorted(obj.items())}
            return None

        strings_tree = _key_tree(json.loads((cc_dir / "strings.json").read_text(encoding="utf-8")))
        en_tree = _key_tree(json.loads((cc_dir / "translations" / "en.json").read_text(encoding="utf-8")))
        zh_tree = _key_tree(json.loads((cc_dir / "translations" / "zh-Hans.json").read_text(encoding="utf-8")))
        self.assertEqual(strings_tree, en_tree)
        self.assertEqual(strings_tree, zh_tree)

        import struct as _struct

        brand_dir = cc_dir / "brand"
        expected_pngs = {
            brand_dir / "icon.png": (256, 256),
            brand_dir / "icon@2x.png": (512, 512),
            brand_dir / "dark_icon.png": (256, 256),
            brand_dir / "dark_icon@2x.png": (512, 512),
            brand_dir / "logo.png": (640, 200),
            brand_dir / "logo@2x.png": (1280, 400),
            brand_dir / "dark_logo.png": (640, 200),
            brand_dir / "dark_logo@2x.png": (1280, 400),
            root / "addon" / "icon.png": (256, 256),
            root / "addon" / "logo.png": (640, 200),
        }
        for png_path, dims in expected_pngs.items():
            raw = png_path.read_bytes()
            self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n", f"Invalid PNG header: {png_path}")
            self.assertEqual(raw[12:16], b"IHDR", f"Missing IHDR chunk: {png_path}")
            self.assertEqual(_struct.unpack(">II", raw[16:24]), dims, f"Unexpected dimensions for {png_path}")

        import tempfile as _tempfile
        import zipfile as _zipfile
        from scripts.build_release_zips import ARCH_SPECS, build_release_zips

        with _tempfile.TemporaryDirectory() as tmp_d:
            tmp_root = Path(tmp_d)
            dummy_native = tmp_root / "native"
            dummy_native.mkdir()
            for tag, _zip_name, _desc in ARCH_SPECS:
                (dummy_native / f"xiaomi_mesh_native.{tag}.abi3.so").write_bytes(f"dummy-{tag}".encode())
            out_dir = tmp_root / "dist"
            outs = build_release_zips(component_dir=cc_dir, native_dir=dummy_native, out_dir=out_dir)
            self.assertTrue(outs["universal"].is_file())
            self.assertTrue(outs["checksums"].is_file())
            self.assertTrue(outs["table"].is_file())
            with _zipfile.ZipFile(outs["universal"]) as zf:
                u_natives = {n for n in zf.namelist() if n.startswith("_native/")}
            self.assertEqual(len(u_natives), 6)
            for tag, zip_name, _desc in ARCH_SPECS:
                with _zipfile.ZipFile(outs[tag]) as zf:
                    s_natives = [n for n in zf.namelist() if n.startswith("_native/")]
                self.assertEqual(s_natives, [f"_native/xiaomi_mesh_native.{tag}.abi3.so"], zip_name)
