from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_miot_spec', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestMiotSpecCatalogAndEngineSplitMixin1:
    __slots__ = ()

    def test_bundled_catalog_covers_linptech_xiaomi_zimi_models(self) -> None:
        reg = MiotSpecRegistry()
        self.assertGreaterEqual(reg.catalog_model_count, 4400)
        self.assertGreaterEqual(reg.bundled_spec_count, 330)

        q33 = reg.get_cached_spec(model="linp.switch.q33")
        self.assertIsNotNone(q33)
        assert q33 is not None
        self.assertEqual(q33.switch_siids, (2, 3, 4))
        ind = q33.get_property(5, 1)
        self.assertIsNotNone(ind)
        assert ind is not None
        self.assertEqual(ind.entity_kind, "switch")
        self.assertTrue(ind.is_config)
        mode_l = q33.get_property(2, 3)
        self.assertIsNotNone(mode_l)
        assert mode_l is not None
        self.assertEqual(mode_l.entity_kind, "select")
        self.assertEqual(mode_l.value_for_label("无线开关"), 1)
        self.assertEqual(mode_l.label_for_value(0), "有线和无线开关")
        ind_br = q33.get_property(5, 3)
        self.assertIsNotNone(ind_br)
        assert ind_br is not None
        self.assertEqual(ind_br.entity_kind, "number")
        self.assertEqual(ind_br.value_range, (1.0, 100.0, 1.0))

        qh1 = reg.get_cached_spec(model="linp.switch.qh1db3")
        self.assertIsNotNone(qh1)
        assert qh1 is not None
        self.assertEqual(qh1.switch_siids, (2, 3, 4))
        ev_click = qh1.get_event(9, 1)
        self.assertIsNotNone(ev_click)
        assert ev_click is not None
        self.assertEqual(ev_click.slug, "click")
        self.assertEqual(len(qh1.event_groups), 4)

        e2 = reg.get_cached_spec(model="linp.switch.e2db3")
        self.assertIsNotNone(e2)
        assert e2 is not None
        occ = e2.get_property(10, 13)
        self.assertIsNotNone(occ)
        assert occ is not None
        self.assertEqual(occ.entity_kind, "binary_sensor")

        zimi = reg.get_cached_spec(model="zimi.switch.dhkg02")
        self.assertIsNotNone(zimi)
        assert zimi is not None
        self.assertEqual(zimi.switch_siids, (2, 3))
        z_ind = zimi.get_property(10, 1)
        self.assertIsNotNone(z_ind)
        assert z_ind is not None
        self.assertEqual(z_ind.entity_kind, "switch")

        hb01 = reg.get_cached_spec(model="linp.sensor_occupy.hb01")
        self.assertIsNotNone(hb01)
        assert hb01 is not None
        self.assertEqual(hb01.switch_siids, ())
        lux = hb01.get_property(2, 5)
        self.assertIsNotNone(lux)
        assert lux is not None
        self.assertEqual(lux.entity_kind, "sensor")
        self.assertEqual(lux.fmt, "float")
    def test_mesh_engine_uses_spec_for_channels_tx_rx_and_events(self) -> None:
        reg = MiotSpecRegistry()
        spec = reg.get_cached_spec(model="linp.switch.qh1db3")
        assert spec is not None

        net_key = "00112233445566778899aabbccddeeff"
        app_key = "ffeeddccbbaa99887766554433221100"
        ctrl = MeshEngine()
        ctrl.configure(net_key_hex=net_key, app_key_hex=app_key, iv_index=0, unicast_address=0x7E01, seq=10)
        dev = MeshDevice(
            did="qh1_1",
            name="Living QH1",
            mac="AA:BB:CC:DD:EE:10",
            pri_address=0x0020,
            ele_num=1,
            model="linp.switch.qh1db3",
            category="switch",
            proto="auto",
            spec=spec,
        )
        ctrl.register_device(dev)

        # switch_siids uses spec (2, 3, 4) and excludes indicator-light (5, 1)
        self.assertEqual(dev.switch_siids(), [2, 3, 4])

        # Extended spec property TX uses ONLY Xiaomi 0x038F C3 (no SIG fallback)
        node = MeshEngine()
        node.configure(net_key_hex=net_key, app_key_hex=app_key, iv_index=0, unicast_address=0x0020, seq=1)
        pdus = ctrl.build_set_property_pdus("qh1_1", 2, 3, 1, ack=True, dual_fallback=True)
        self.assertEqual(len(pdus), 1)
        dec_evts = node.ingest_adv_mesh_pdu(pdus[0])
        self.assertEqual(len(dec_evts), 1)
        self.assertEqual(dec_evts[0]["kind"], "miot_vendor")
        self.assertEqual(dec_evts[0]["opcode"], OP_MIOT_SET.hex())
        # siid(2) + piid(3) + uint8(1) + tid
        self.assertTrue(dec_evts[0]["data_hex"].startswith("020301"))

        # Extended spec property RX decodes exact fmt without poisoning learned_proto
        status_access = OP_MIOT_STATUS + bytes([7, 7, 30])  # Led Time (7,7) uint8 = 30
        status_pdu = node.build_network_pdus_for_access(0x7E01, status_access)[0]
        rx_evts = ctrl.ingest_adv_mesh_pdu(status_pdu)
        self.assertEqual(len(rx_evts), 1)
        res_dev, props_out, ev_out = ctrl.resolve_decoded_event(rx_evts[0], 100.0)
        self.assertIs(res_dev, dev)
        self.assertIsNone(ev_out)
        self.assertEqual(props_out, [{"did": "qh1_1", "siid": 7, "piid": 7, "value": 30, "src": 0x0020}])
        self.assertEqual(dev.last_values[(7, 7)], 30)
        self.assertEqual(dev.learned_proto, "")

        # Incoming MIoT event 0xC8 resolves named button slug & event_name
        ev_access = OP_MIOT_EVENT + bytes([9, 2])  # First Switch Sensor: double-click
        ev_pdu = node.build_network_pdus_for_access(0xFFFF, ev_access)[0]
        ev_msgs = ctrl.ingest_adv_mesh_pdu(ev_pdu)
        self.assertEqual(len(ev_msgs), 1)
        res_dev2, props_out2, ev_out2 = ctrl.resolve_decoded_event(ev_msgs[0], 101.0)
        self.assertIs(res_dev2, dev)
        self.assertEqual(props_out2, [])
        self.assertIsNotNone(ev_out2)
        assert ev_out2 is not None
        self.assertEqual(ev_out2["event_slug"], "double_click")
        self.assertIn("First Switch Sensor", ev_out2["event_name"])
        self.assertIn("double-click", dev.last_event)

        # to_dict includes UI spec summary
        d_dict = dev.to_dict()
        self.assertEqual(d_dict["model"], "linp.switch.qh1db3")
        self.assertIsNotNone(d_dict["spec"])
        self.assertGreaterEqual(len(d_dict["spec"]["props"]), 10)
        self.assertEqual(len(d_dict["spec"]["events"]), 4)
    def test_loopback_http_fetch_and_disk_cache_persistence(self) -> None:
        custom_urn = "urn:miot-spec-v2:device:switch:0000A003:demo-sw1:1:0000C808"
        raw_instance = {
            "type": custom_urn,
            "description": "Demo Switch",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:switch:0000780C:demo-sw1:1",
                    "description": "Switch",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:demo-sw1:1",
                            "description": "Switch Status",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        },
                        {
                            "iid": 2,
                            "type": "urn:miot-spec-v2:property:mode:00000008:demo-sw1:1",
                            "description": "Switch Mode",
                            "format": "uint8",
                            "access": ["read", "write", "notify"],
                            "value-list": [
                                {"value": 0, "description": "Wired"},
                                {"value": 1, "description": "Wireless"},
                            ],
                        },
                    ],
                },
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:service:indicator-light:00007803:demo-sw1:1",
                    "description": "Indicator Light",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:demo-sw1:1",
                            "description": "Indicator Light",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        }
                    ],
                },
                {
                    "iid": 4,
                    "type": "urn:miot-spec-v2:service:switch-sensor:00007828:demo-sw1:1",
                    "description": "Switch Sensor",
                    "events": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:event:click:00005007:demo-sw1:1",
                            "description": "Click",
                        }
                    ],
                },
            ],
        }
        hits: list[str] = []

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                hits.append(parsed.path)
                if parsed.path == "/instances":
                    body = json.dumps({"instances": [{"model": "demo.switch.sw1", "type": custom_urn}]}).encode()
                elif parsed.path == "/instance":
                    qs = parse_qs(parsed.query)
                    if qs.get("type") == [custom_urn]:
                        body = json.dumps(raw_instance).encode()
                    else:
                        self.send_response(404)
                        self.end_headers()
                        return
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cache_file = Path(tmp) / "miot_specs_cache.json"
                reg = MiotSpecRegistry(base_url=f"http://127.0.0.1:{port}")
                self.assertIsNone(reg.get_cached_spec(model="demo.switch.sw1"))
                sp = reg.fetch_spec(model="demo.switch.sw1", timeout=3.0)
                self.assertIsNotNone(sp)
                assert sp is not None
                self.assertEqual(sp.urn, custom_urn)
                self.assertEqual(sp.switch_siids, (2,))
                self.assertIsNotNone(sp.get_property(2, 2))
                self.assertIsNotNone(sp.get_property(3, 1))
                self.assertIsNotNone(sp.get_event(4, 1))
                reg.save_cache_file(cache_file)
                self.assertTrue(cache_file.exists())

                # Second registry instance loads directly from disk cache with zero HTTP hits
                hits.clear()
                reg2 = MiotSpecRegistry(base_url=f"http://127.0.0.1:{port}")
                reg2.load_cache_file(cache_file)
                sp2 = reg2.get_cached_spec(model="demo.switch.sw1")
                self.assertIsNotNone(sp2)
                assert sp2 is not None
                self.assertEqual(sp2.urn, custom_urn)
                self.assertEqual(hits, [])

                # compact_raw_spec + build_device_spec direct roundtrip check
                compact = compact_raw_spec(raw_instance)
                built = build_device_spec(compact, urn=custom_urn, model="demo.switch.sw1")
                self.assertEqual(built.switch_siids, (2,))
        finally:
            srv.shutdown()
            srv.server_close()
    def test_catalog_4498_models_337_specs_ha_compliance_and_helpers(self) -> None:
        reg = MiotSpecRegistry()
        reg.preload_catalog()
        self.assertEqual(reg.catalog_model_count, 4498)
        self.assertEqual(reg.bundled_spec_count, 337)

        # Verify lossless v2 compact catalog expansion across all 4,498 models
        for model, urn in reg._models_to_urn.items():
            self.assertTrue(urn.startswith("urn:miot-spec-v2:device:"), f"unexpanded URN for {model}: {urn}")
            self.assertNotIn(":~:", urn, f"unexpanded vendor token for {model}: {urn}")

        # Verify all 337 bundled specs have 0 DEVICE_CLASS_UNITS violations, proper energy & enum semantics
        energy_count = 0
        enum_count = 0
        for urn in reg._bundled_urn_tpl:
            spec = reg.get_cached_spec(urn=urn)
            self.assertIsNotNone(spec)
            assert spec is not None
            for p in spec.extended_properties:
                if p.entity_kind == "sensor" and p.value_list:
                    enum_count += 1
                    self.assertEqual(p.device_class, "enum", f"{urn} {p.siid}:{p.piid}")
                    self.assertEqual(p.unit, "", f"{urn} {p.siid}:{p.piid}")
                    self.assertEqual(p.state_class, "", f"{urn} {p.siid}:{p.piid}")
                    labels = p.option_labels()
                    self.assertEqual(len(labels), len(set(labels)), f"duplicate enum labels in {urn}")
                elif p.entity_kind in ("sensor", "number") and p.device_class:
                    if p.device_class in _CLASS_UNITS:
                        self.assertIn(p.unit, _CLASS_UNITS[p.device_class], f"{urn} {p.siid}:{p.piid} {p.device_class}/{p.unit}")
                    if p.entity_kind == "sensor" and p.device_class == "energy":
                        energy_count += 1
                        self.assertEqual(p.state_class, "total_increasing", f"{urn} {p.siid}:{p.piid}")
        self.assertGreaterEqual(energy_count, 20)
        self.assertGreaterEqual(enum_count, 80)

        # Disambiguated duplicate enum labels, clamp_value, clean_float, and light ranges
        spec = build_device_spec(
            {
                "s": [
                    {
                        "i": 2,
                        "t": "light",
                        "p": [
                            {"i": 1, "t": "on", "f": "bool", "a": "rwn"},
                            {"i": 2, "t": "brightness", "f": "uint16", "a": "rwn", "vr": [1, 65535, 1]},
                            {"i": 3, "t": "color-temperature", "f": "uint16", "a": "rwn", "u": "kelvin", "vr": [1700, 6500, 1]},
                        ],
                    },
                    {
                        "i": 3,
                        "t": "vendor",
                        "p": [
                            {"i": 1, "t": "mode", "f": "uint8", "a": "rwn", "vl": [[0, "Auto"], [1, "Auto"], [2, "Manual"]]},
                            {"i": 2, "t": "delay-time", "f": "uint16", "a": "rwn", "u": "s", "vr": [60, 10, 5]},
                            {"i": 3, "t": "power-consumption", "f": "float", "a": "rn", "u": "kWh", "vr": [0, 9999, 0.01]},
                        ],
                    },
                ]
            },
            urn="urn:miot-spec-v2:device:light:0000A001:test-l:1",
            model="test.light.l1",
        )
        self.assertEqual(spec.light_brightness_range(), (1, 65535))
        self.assertEqual(spec.light_color_temp_range(), (1700, 6500))

        p_mode = spec.get_property(3, 1)
        assert p_mode is not None
        self.assertEqual(p_mode.option_labels(), ["Auto", "Auto (1)", "Manual"])
        self.assertEqual(p_mode.value_for_label("Auto (1)"), 1)
        self.assertEqual(p_mode.label_for_value(1), "Auto (1)")

        p_delay = spec.get_property(3, 2)
        assert p_delay is not None
        self.assertEqual(p_delay.clamp_value(100), 60)
        self.assertEqual(p_delay.clamp_value(2), 10)
        self.assertEqual(p_delay.clamp_value(13), 15)  # snapped to step=5
        with self.assertRaises(ValueError):
            p_delay.clamp_value(float("nan"))

        p_energy = spec.get_property(3, 3)
        assert p_energy is not None
        self.assertEqual(p_energy.state_class, "total_increasing")
        self.assertEqual(clean_float(24.700001), 24.7)
        self.assertEqual(clean_float(1.23456, precision=0, device_class="energy"), 1.23)
    def test_v080_curtain_spec_outlet_and_query_props(self) -> None:
        reg = MiotSpecRegistry()
        reg.preload_catalog()
        # 1. Verify bundled catalog curtain & window-opener specs normalize cleanly & exclude primary props
        curtain_models = [
            m for m in reg._models_to_urn if ".curtain." in m or "wopener" in m or ".motor." in m
        ]
        self.assertGreater(len(curtain_models), 0)
        checked = 0
        for m in curtain_models:
            sp = reg.get_cached_spec(model=m)
            if sp is None:
                continue
            cs = sp.curtain_spec()
            if cs is None:
                continue
            checked += 1
            self.assertIsInstance(cs, MiotCurtainSpec)
            self.assertEqual(sp.infer_category(), "curtain")
            ext_keys = {(p.siid, p.piid) for p in sp.extended_properties}
            for piid in (cs.motor_control_piid, cs.target_position_piid, cs.current_position_piid, cs.status_piid):
                if piid is not None:
                    self.assertNotIn((cs.siid, piid), ext_keys)
        self.assertGreaterEqual(checked, 4)

        c2 = reg.get_cached_spec(model="linp.curtain.c2")
        assert c2 is not None and c2.curtain_spec() is not None
        self.assertEqual(c2.curtain_spec().device_class, "curtain")  # type: ignore[union-attr]
        wd1 = reg.get_cached_spec(model="linp.wopener.wd1lb")
        assert wd1 is not None and wd1.curtain_spec() is not None
        self.assertEqual(wd1.curtain_spec().device_class, "window")  # type: ignore[union-attr]
        self.assertEqual(wd1.curtain_spec().target_position_piid, 3)  # type: ignore[union-attr]
        self.assertEqual(wd1.curtain_spec().current_position_piid, 2)  # type: ignore[union-attr]

        # 2. Custom curtain & window-opener value_list resolution (skipping combo toggle labels)
        win_spec = build_device_spec(
            {
                "s": [
                    {
                        "i": 2,
                        "t": "window-opener",
                        "p": [
                            {
                                "i": 1,
                                "t": "motor-control",
                                "f": "uint8",
                                "a": "w",
                                "vl": [[0, "开窗/关窗/停"], [1, "Pause"], [2, "Open"], [3, "Close"]],
                            },
                            {"i": 2, "t": "target-position", "f": "uint8", "a": "rwn", "vr": [0, 100, 1]},
                            {"i": 3, "t": "current-position", "f": "uint8", "a": "rn", "vr": [0, 100, 1]},
                            {
                                "i": 4,
                                "t": "status",
                                "f": "uint8",
                                "a": "rn",
                                "vl": [[0, "Idle"], [1, "Opening"], [2, "Closing"]],
                            },
                            {"i": 5, "t": "motor-reverse", "f": "bool", "a": "rwn"},
                        ],
                    }
                ]
            },
            urn="urn:miot-spec-v2:device:window-opener:0000A0A1:demo-w1:1",
            model="demo.wopener.w1",
        )
        cs = win_spec.curtain_spec()
        assert cs is not None
        self.assertEqual(cs.device_class, "window")
        self.assertEqual((cs.open_val, cs.close_val, cs.stop_val), (2, 3, 1))
        self.assertEqual((cs.opening_val, cs.closing_val, cs.stopped_val), (1, 2, 0))
        self.assertEqual(win_spec.infer_category(), "curtain")
        self.assertEqual(infer_category(model="demo.wopener.w1", urn=win_spec.urn, spec=win_spec), "curtain")
        self.assertEqual(default_query_props("curtain", spec=win_spec)[:3], [(2, 3), (2, 2), (2, 4)])
        self.assertEqual(default_query_props("curtain"), [(2, 3), (2, 2)])
        ext_pairs = {(p.siid, p.piid) for p in win_spec.extended_properties}
        self.assertEqual(ext_pairs, {(2, 5)})
        self.assertEqual(win_spec.to_ui_summary({})["curtain"]["device_class"], "window")

        # 3. Outlet detection via URN or lowest primary service
        outlet_spec = build_device_spec(
            {"s": [{"i": 2, "t": "outlet", "p": [{"i": 1, "t": "on", "f": "bool", "a": "rwn"}]}]},
            urn="urn:miot-spec-v2:device:outlet:0000A002:demo-p1:1",
            model="demo.plug.p1",
        )
        self.assertTrue(outlet_spec.is_outlet)
        self.assertEqual(outlet_spec.infer_category(), "plug")
        switch_spec = build_device_spec(
            {"s": [{"i": 2, "t": "switch", "p": [{"i": 1, "t": "on", "f": "bool", "a": "rwn"}]}]},
            urn="urn:miot-spec-v2:device:switch:0000A003:demo-s1:1",
            model="demo.switch.s1",
        )
        self.assertFalse(switch_spec.is_outlet)
        self.assertEqual(switch_spec.infer_category(), "switch")
    def test_v0120_ui_scale_clean_label_lazy_mapping_trim_and_negative_cache(self) -> None:
        """Verify scaled to_ui_dict, clean_spec_label noise stripping, lazy Mapping, trim_idle_caches, and negative cache."""
        from collections.abc import Mapping

        from xiaomi_mesh.miot_spec import clean_spec_label

        # 1. MiotSpecProperty.to_ui_dict applies apply_scale
        plug_spec = build_device_spec(
            {
                "s": [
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
                                "k": 0.01,
                            }
                        ],
                    }
                ]
            },
            urn="urn:miot-spec-v2:device:outlet:0000A002:demo-scale:1",
            model="demo.plug.scale1",
        )
        p_watt = plug_spec.get_property(3, 1)
        assert p_watt is not None
        self.assertEqual(p_watt.to_ui_dict(465)["value"], 4.65)
        self.assertIsNone(p_watt.to_ui_dict()["value"])

        # 2. clean_spec_label strips engineering and bitmask noise while keeping clean labels
        self.assertEqual(clean_spec_label("P1a. 开关状态，bit0-左键，bit1-右键"), "开关状态")
        self.assertEqual(clean_spec_label("电功率（单位为0.01w，即上报值为实际功率的100倍）"), "电功率")
        self.assertEqual(clean_spec_label("模式 (bit0)"), "模式")
        self.assertEqual(clean_spec_label("故障状态：0:无故障，1-10:故障码"), "故障状态")
        self.assertEqual(clean_spec_label("遥控cmd"), "遥控指令")
        self.assertEqual(clean_spec_label("短标签 (左键)"), "短标签 (左键)")

        # 3. _models_to_urn lazy Mapping preserves .items() and trim_idle_caches preserves get_cached_spec
        reg = MiotSpecRegistry()
        reg.preload_catalog()
        self.assertIsInstance(reg._models_to_urn, Mapping)
        items_dict = dict(reg._models_to_urn.items())
        self.assertEqual(len(items_dict), reg.catalog_model_count)
        self.assertEqual(items_dict["linp.switch.q33"], reg._models_to_urn["linp.switch.q33"])
        reg._models_to_urn["custom.test.extra"] = "urn:miot-spec-v2:device:switch:0000A003:custom-extra:1"
        self.assertIn(("custom.test.extra", "urn:miot-spec-v2:device:switch:0000A003:custom-extra:1"), reg._models_to_urn.items())

        q33 = reg.get_cached_spec(model="linp.switch.q33")
        self.assertIsNotNone(q33)
        self.assertGreater(len(reg._compiled), 0)
        reg.trim_idle_caches()
        self.assertEqual(len(reg._template_lru), 0)
        self.assertEqual(len(reg._compiled), 0)
        q33_after = reg.get_cached_spec(model="linp.switch.q33")
        self.assertIsNotNone(q33_after)

        # 4. Negative missing-model caching prevents repeat remote lookups without breaking get_cached_spec
        hits: list[str] = []

        class _MissHandler(BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                hits.append(parsed.path)
                if parsed.path == "/instances":
                    body = json.dumps({"instances": []}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _MissHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            reg_miss = MiotSpecRegistry(base_url=f"http://127.0.0.1:{port}")
            self.assertIsNone(reg_miss.fetch_spec(model="unknown.missing.dev1", timeout=2.0))
            self.assertEqual(hits, ["/instances"])
            self.assertIn("unknown.missing.dev1", reg_miss._missing_models)
            # Second fetch returns None immediately from negative cache
            self.assertIsNone(reg_miss.fetch_spec(model="unknown.missing.dev1", timeout=2.0))
            self.assertEqual(hits, ["/instances"])
            # Bundled lookup continues working normally
            self.assertIsNotNone(reg_miss.get_cached_spec(model="linp.switch.q33"))
        finally:
            srv.shutdown()
            srv.server_close()
