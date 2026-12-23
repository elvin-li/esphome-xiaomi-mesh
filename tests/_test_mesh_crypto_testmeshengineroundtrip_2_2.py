from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_mesh_crypto', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestMeshEngineRoundtripSplitMixin2:
    __slots__ = ()

    def test_miot_vendor_set_uses_fixed_11b_wire_format_and_type(self) -> None:
        """0x038F C3/C4 must encode [siid, piid, value[4] LE, tid, type] as an 11-byte unsegmented Access PDU."""
        cases = [
            ("bool", True, b"\x01\x00\x00\x00", MIOT_TYPE_BOOL),
            ("bool", False, b"\x00\x00\x00\x00", MIOT_TYPE_BOOL),
            ("uint8", 7, struct.pack("<I", 7), MIOT_TYPE_NUMBER),
            ("int8", -5, struct.pack("<i", -5), MIOT_TYPE_NUMBER),
            ("uint16", 4000, struct.pack("<I", 4000), MIOT_TYPE_NUMBER),
            ("uint32", 0x12345678, struct.pack("<I", 0x12345678), MIOT_TYPE_NUMBER),
            ("float", 225.5, struct.pack("<f", 225.5), MIOT_TYPE_FLOAT),
        ]
        for fmt, val, expected_val4, expected_type in cases:
            rule = MeshSpecRule(siid=2, piid=1, fmt=fmt, index=0, notify="C5")
            access = encode_property_set(rule, 2, 1, val, tid=0x2A, ack=True)
            assert access is not None
            self.assertEqual(len(access), 11, f"{fmt} expected 11B Access PDU")
            self.assertEqual(access[:3], OP_MIOT_SET)
            self.assertEqual(access[3:5], bytes([2, 1]))
            self.assertEqual(access[5:9], expected_val4)
            self.assertEqual(access[9], 0x2A)
            self.assertEqual(access[10], expected_type)

        # Fits in one unsegmented 29B Mesh Network PDU on the wire
        engine = MeshEngine()
        self.assertTrue(engine.configure(net_key_hex=self.nk, app_key_hex=self.ak, iv_index=0x12345678, unicast_address=0x7E5E))
        engine.register_device(
            MeshDevice(did="plug1", name="Plug", mac="EC:4D:3E:CE:81:BF", pri_address=0x000A, category="plug", saved=True)
        )
        engine.add_rule(0, MeshSpecRule(siid=2, piid=1, fmt="bool", index=0, notify="C5"))
        net_pdus = engine.build_set_property_pdus("plug1", 2, 1, False, ack=True, dual_fallback=False)
        self.assertEqual(len(net_pdus), 1)
        self.assertLessEqual(len(net_pdus[0]), 29)
    def test_pure_miot_plug_status_indication_and_strict_firmware_validation(self) -> None:
        """Simulate a real 0x038F plug reporting 8-byte C5/CE payloads and enforcing miot_payload_t on TX."""
        ctrl = MeshEngine()
        plug = MeshEngine()
        self.assertTrue(ctrl.configure(net_key_hex=self.nk, app_key_hex=self.ak, iv_index=0x12345678, unicast_address=0x7E5E))
        self.assertTrue(plug.configure(net_key_hex=self.nk, app_key_hex=self.ak, iv_index=0x12345678, unicast_address=0x000A))

        dev = MeshDevice(
            did="rice_plug",
            name="Rice Cooker Plug",
            mac="EC:4D:3E:CE:81:BF",
            pri_address=0x000A,
            category="plug",
            proto="auto",
            saved=True,
        )
        ctrl.register_device(dev)

        # 1. Plug emits 8-byte C5 payloads ([siid, piid, value[4], tid, type]) and CE Indication
        raw_reports = [
            OP_MIOT_STATUS + bytes([2, 1]) + b"\x00\x00\x00\x00" + bytes([11, MIOT_TYPE_BOOL]),
            OP_MIOT_STATUS + bytes([3, 1]) + struct.pack("<I", 241) + bytes([12, MIOT_TYPE_NUMBER]),
            OP_MIOT_INDICATION + bytes([4, 1]) + b"\x01\x00\x00\x00" + bytes([13, MIOT_TYPE_BOOL]),
        ]
        for acc in raw_reports:
            npdu = plug.build_network_pdus_for_access(0x7E5E, acc)[0]
            for dec in ctrl.ingest_adv_mesh_pdu(npdu):
                ctrl.resolve_decoded_event(dec, 200.0)

        self.assertEqual(dev.last_values[(2, 1)], False)
        self.assertEqual(dev.last_values[(3, 1)], 241)
        self.assertEqual(dev.last_values[(4, 1)], True)
        self.assertEqual(dev.learned_proto, "miot")
        self.assertEqual(dev.learned_rules[(2, 1)].fmt, "bool")
        self.assertEqual(dev.learned_rules[(3, 1)].fmt, "uint32")

        # 0xCE Indication queues 0xCF Indication Ack back to plug
        acks = ctrl.pop_pending_segment_acks()
        self.assertEqual(len(acks), 1)
        ack_dec = plug.ingest_adv_mesh_pdu(acks[0])[0]
        self.assertEqual(ack_dec["opcode"], OP_MIOT_INDICATION_ACK.hex())
        self.assertEqual(bytes.fromhex(ack_dec["data_hex"]), bytes([4, 1]) + b"\x01\x00\x00\x00" + bytes([13, MIOT_TYPE_BOOL]))

        # 2. Strict firmware validator requires param_len in (6, 8) and type == MIOT_TYPE_BOOL for 2:1
        tx_pdus = ctrl.build_set_property_pdus("rice_plug", 2, 1, True, ack=True, dual_fallback=True)
        self.assertEqual(len(tx_pdus), 1)  # learned_proto='miot' skips SIG fallback
        fw_dec = plug.ingest_adv_mesh_pdu(tx_pdus[0])[0]
        self.assertEqual(fw_dec["opcode"], OP_MIOT_SET.hex())
        params = bytes.fromhex(fw_dec["data_hex"])
        self.assertEqual(len(params), 8)
        self.assertEqual(params[0:2], bytes([2, 1]))
        self.assertEqual(params[2:6], b"\x01\x00\x00\x00")
        self.assertEqual(params[7], MIOT_TYPE_BOOL)
    def test_v0102_mesh_values_match_and_gen_onoff_fade(self) -> None:
        # 1. mesh_values_match checks bool, brightness/Kelvin tolerances, enums & NaN/Inf
        self.assertTrue(mesh_values_match(True, True))
        self.assertTrue(mesh_values_match(0, False))
        self.assertTrue(mesh_values_match(1, True))
        self.assertFalse(mesh_values_match(True, False))
        self.assertFalse(mesh_values_match(None, False))

        self.assertTrue(mesh_values_match(99, 100, category="light", piid=2))
        self.assertFalse(mesh_values_match(95, 100, category="light", piid=2))
        self.assertTrue(mesh_values_match(4020, 4000, category="cct_light", piid=3))
        self.assertFalse(mesh_values_match(4200, 4000, category="cct_light", piid=3))
        self.assertTrue(mesh_values_match(24.05, 24.0, category="climate", piid=1))
        self.assertFalse(mesh_values_match(2, 1, category="switch", piid=1))
        self.assertFalse(mesh_values_match(float("nan"), 50.0, category="light", piid=2))
        self.assertFalse(mesh_values_match(float("inf"), 50.0, category="light", piid=2))

        # 2. 3-byte OP_GEN_ONOFF_STATUS (present=1, target=0, remaining_time=10 vs 0)
        ctrl = MeshEngine()
        node = MeshEngine()
        nk = "00112233445566778899aabbccddeeff"
        ak = "ffeeddccbbaa99887766554433221100"
        ctrl.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0001)
        node.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0022)
        dev = MeshDevice(did="fade_sw", name="Fade Light", pri_address=0x0022, ele_num=1, category="switch", saved=True)
        ctrl.register_device(dev)

        pdu_fading = node.build_network_pdus_for_access(0xFFFF, OP_GEN_ONOFF_STATUS + bytes([1, 0, 10]))[0]
        evt_fading = ctrl.ingest_adv_mesh_pdu(pdu_fading)[0]
        self.assertEqual(evt_fading["present_onoff"], 1)
        self.assertEqual(evt_fading["target_onoff"], 0)
        self.assertEqual(evt_fading["remaining_time"], 10)
        _, props_fading, _ = ctrl.resolve_decoded_event(evt_fading, 100.0)
        self.assertFalse(props_fading[0]["value"])
        self.assertFalse(dev.last_values[(2, 1)])

        # remaining_time == 0 means transition complete -> uses present_onoff (1 -> True)
        pdu_done = node.build_network_pdus_for_access(0xFFFF, OP_GEN_ONOFF_STATUS + bytes([1, 0, 0]))[0]
        evt_done = ctrl.ingest_adv_mesh_pdu(pdu_done)[0]
        _, props_done, _ = ctrl.resolve_decoded_event(evt_done, 101.0)
        self.assertTrue(props_done[0]["value"])
        self.assertTrue(dev.last_values[(2, 1)])
    def test_sig_light_hsl_encode_decode_and_group(self) -> None:
        from xiaomi_mesh.mesh_crypto import (
            OP_LIGHT_HSL_GET,
            OP_LIGHT_HSL_SET,
            OP_LIGHT_HSL_SET_UNACK,
            OP_LIGHT_HSL_STATUS,
            hsl16_to_rgb,
            rgb_to_hsl16,
        )

        # Pure green roundtrips accurately through 16-bit HSL
        h16, s16, l16 = rgb_to_hsl16(0, 255, 0)
        r, g, b = hsl16_to_rgb(h16, s16, l16)
        self.assertEqual((r, g, b), (0, 255, 0))

        ctrl = MeshEngine()
        node = MeshEngine()
        ctrl.configure(net_key_hex=self.nk, app_key_hex=self.ak, iv_index=0x12345678, unicast_address=0x0001)
        node.configure(net_key_hex=self.nk, app_key_hex=self.ak, iv_index=0x12345678, unicast_address=0x0030)
        dev = MeshDevice(
            did="sig_rgb",
            name="SIG RGB Strip",
            pri_address=0x0030,
            ele_num=1,
            category="rgb_light",
            proto="sig",
            saved=True,
        )
        ctrl.register_device(dev)

        get_pdus = ctrl.build_get_property_pdus("sig_rgb", 2, 4, dual_fallback=False)
        self.assertEqual(len(get_pdus), 1)
        get_dec = node.ingest_adv_mesh_pdu(get_pdus[0])[0]
        self.assertEqual(get_dec["opcode"], OP_LIGHT_HSL_GET.hex())

        set_pdus = ctrl.build_set_property_pdus("sig_rgb", 2, 4, 0xFF0000, ack=True, dual_fallback=False)
        self.assertEqual(len(set_pdus), 1)
        set_dec = node.ingest_adv_mesh_pdu(set_pdus[0])[0]
        self.assertEqual(set_dec["opcode"], OP_LIGHT_HSL_SET.hex())

        # Inbound 0x8278 Light HSL Status updates (2, 1), (2, 2), and (2, 4)
        status_params = struct.pack("<HHH", l16, h16, s16)
        status_pdu = node.build_network_pdus_for_access(0xFFFF, OP_LIGHT_HSL_STATUS + status_params)[0]
        evts = ctrl.ingest_adv_mesh_pdu(status_pdu)
        self.assertEqual(len(evts), 1)
        self.assertEqual(evts[0]["kind"], "light_hsl_status")
        _, props, _ = ctrl.resolve_decoded_event(evts[0], 500.0)
        by_piid = {p["piid"]: p["value"] for p in props}
        self.assertEqual(by_piid[2], 50)
        self.assertEqual(by_piid[4], 0x00FF00)
        self.assertEqual(dev.last_values[(2, 2)], 50)
        self.assertEqual(dev.last_values[(2, 4)], 0x00FF00)

        # Group multicast with sig_hsl=True includes 0x8277 UNACK
        grp_pdus = ctrl.build_group_command_pdus(0xC002, rgb_u32=0x0000FF, sig_hsl=True)
        self.assertGreaterEqual(len(grp_pdus), 1)
        grp_ops = [node.ingest_adv_mesh_pdu(p)[0]["opcode"] for p in grp_pdus]
        self.assertIn(OP_LIGHT_HSL_SET_UNACK.hex(), grp_ops)
    def test_v0120_node_identity_iv_recovery_and_onboarding_candidates(self) -> None:
        """Verify Node Identity matching under cryptography 50+, ADV counters, IV recovery, and onboarding clustering."""
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        # 1. Node Identity (id_type == 0x01) succeeds under cryptography 50+ without ValueError
        id_key = derive_identity_key(bytes.fromhex(self.nk))
        rand8 = b"\x11\x22\x33\x44\x55\x66\x77\x88"
        plain_blk = b"\x00" * 6 + rand8 + struct.pack(">H", 0x0020)
        enc = Cipher(algorithms.AES(id_key), modes.ECB()).encryptor()
        enc_blk = enc.update(plain_blk) + enc.finalize()
        svc_node_id = b"\x01" + enc_blk[8:16] + rand8

        matched, m_addr = match_proxy_service_data(
            svc_node_id,
            self.gw.network_id,
            identity_key=id_key,
            known_addresses=[0x0010, 0x0020],
        )
        self.assertTrue(matched)
        self.assertEqual(m_addr, 0x0020)
        self.assertEqual(
            match_proxy_service_data(
                svc_node_id,
                self.gw.network_id,
                identity_key=id_key,
                known_addresses=[0x0010, 0x0030],
            ),
            (False, None),
        )
        self.gw.register_device(MeshDevice(did="node_20", pri_address=0x0020, category="switch"))
        self.assertEqual(self.gw.match_proxy_adv(svc_node_id), (True, 0x0020))

        # 2. Split ADV counters (foreign NID vs MIC failed vs decrypted) and passive IV auto-recovery
        rx_eng = MeshEngine()
        self.assertTrue(rx_eng.configure(net_key_hex=self.nk, app_key_hex=self.ak, iv_index=0, unicast_address=0x0001))
        self.assertEqual(
            (rx_eng.rx_adv_foreign_nid, rx_eng.rx_adv_mic_failed, rx_eng.rx_adv_decrypted),
            (0, 0, 0),
        )

        # Foreign NID increments rx_adv_foreign_nid only
        foreign_pdu = bytes([(rx_eng.nid ^ 0x01) & 0x7F]) + b"\xaa" * 16
        self.assertEqual(rx_eng.ingest_adv_mesh_pdu(foreign_pdu), [])
        self.assertEqual(rx_eng.rx_adv_foreign_nid, 1)
        self.assertEqual(rx_eng.rx_adv_mic_failed, 0)
        self.assertEqual(rx_eng.rx_adv_decrypted, 0)

        # Real encrypted unsegmented OP_GEN_ONOFF_STATUS at iv_index=3 triggers forward IV auto-recovery
        tx_iv3 = MeshEngine()
        self.assertTrue(tx_iv3.configure(net_key_hex=self.nk, app_key_hex=self.ak, iv_index=3, unicast_address=0x0025))
        iv3_pdu = tx_iv3.build_network_pdus_for_access(0xFFFF, OP_GEN_ONOFF_STATUS + b"\x01")[0]
        rec_evts = rx_eng.ingest_adv_mesh_pdu(iv3_pdu)
        self.assertEqual(len(rec_evts), 1)
        self.assertEqual(rec_evts[0]["kind"], "gen_onoff_status")
        self.assertEqual(rec_evts[0]["present_onoff"], 1)
        self.assertEqual(rx_eng.iv_index, 3)
        self.assertEqual(rx_eng.detected_iv_index, 3)
        self.assertIsNone(rx_eng.suggested_iv_index)
        self.assertEqual(rx_eng.rx_adv_decrypted, 1)
        self.assertEqual(rx_eng.rx_adv_mic_failed, 0)

        # Matching NID with invalid MIC increments rx_adv_mic_failed only
        bad_mic_pdu = bytes([rx_eng.nid & 0x7F]) + b"\xbb" * 16
        self.assertEqual(rx_eng.ingest_adv_mesh_pdu(bad_mic_pdu), [])
        self.assertEqual(rx_eng.rx_adv_foreign_nid, 1)
        self.assertEqual(rx_eng.rx_adv_mic_failed, 1)
        self.assertEqual(rx_eng.rx_adv_decrypted, 1)

        # Lower peer iv_index populates suggested_iv_index without lowering engine iv_index
        rx_high = MeshEngine()
        self.assertTrue(rx_high.configure(net_key_hex=self.nk, app_key_hex=self.ak, iv_index=4, unicast_address=0x0001))
        tx_iv2 = MeshEngine()
        self.assertTrue(tx_iv2.configure(net_key_hex=self.nk, app_key_hex=self.ak, iv_index=2, unicast_address=0x0026))
        iv2_pdu = tx_iv2.build_network_pdus_for_access(0xFFFF, OP_GEN_ONOFF_STATUS + b"\x00")[0]
        self.assertEqual(rx_high.ingest_adv_mesh_pdu(iv2_pdu), [])
        self.assertEqual(rx_high.iv_index, 4)
        self.assertEqual(rx_high.suggested_iv_index, 2)
        self.assertEqual(rx_high.rx_adv_mic_failed, 1)

        # 3. Onboarding clustering (multi-gang, most-recent-first) and RSSI/bearer/proxy propagation
        ob = MeshEngine()
        self.assertTrue(ob.configure(net_key_hex=self.nk, app_key_hex=self.ak, iv_index=0, unicast_address=0x0001))
        saved_dev = MeshDevice(did="saved_10", name="Saved", pri_address=0x0010, category="switch", saved=True)
        ob.register_device(saved_dev)
        ob.resolve_decoded_event(
            {
                "kind": "gen_onoff_status",
                "src": 0x0010,
                "present_onoff": 1,
                "adv_rssi": -49,
                "bearer": "adv_0x2a",
                "proxy": "192.0.2.9:6053",
            },
            now=95.0,
        )
        self.assertEqual(saved_dev.last_rssi, -49)
        self.assertEqual(saved_dev.last_bearer, "adv_0x2a")
        self.assertEqual(saved_dev.last_proxy, "192.0.2.9:6053")

        # Stale hit outside window_s is excluded
        ob.resolve_decoded_event(
            {"kind": "gen_onoff_status", "src": 0x0020, "present_onoff": 1, "adv_rssi": -70},
            now=10.0,
        )
        # Cluster 1 (older): 2-gang switch hitting 0x0031 then 0x0030
        d31, _, _ = ob.resolve_decoded_event(
            {
                "kind": "gen_onoff_status",
                "src": 0x0031,
                "present_onoff": 1,
                "adv_mac": "AA:BB:CC:00:00:30",
                "adv_rssi": -61,
                "bearer": "adv_0x2a",
                "proxy": "192.0.2.10:6053",
            },
            now=100.0,
        )
        d30, _, _ = ob.resolve_decoded_event(
            {
                "kind": "gen_onoff_status",
                "src": 0x0030,
                "present_onoff": 0,
                "adv_mac": "AA:BB:CC:00:00:30",
                "adv_rssi": -57,
                "bearer": "adv_0x2a",
                "proxy": "192.0.2.10:6053",
            },
            now=102.0,
        )
        assert d31 is not None and d30 is not None
        self.assertEqual((d30.last_rssi, d30.last_bearer, d30.last_proxy), (-57, "adv_0x2a", "192.0.2.10:6053"))

        # Cluster 2 (newer): single light at 0x0050
        d50, _, _ = ob.resolve_decoded_event(
            {
                "kind": "lightness_status",
                "src": 0x0050,
                "present_lightness": 32768,
                "adv_rssi": -44,
                "bearer": "gatt_proxy",
                "proxy": "192.0.2.11:6053",
            },
            now=115.0,
        )
        assert d50 is not None
        self.assertEqual((d50.last_rssi, d50.last_bearer, d50.last_proxy), (-44, "gatt_proxy", "192.0.2.11:6053"))

        cands = ob.recent_onboarding_candidates(now=120.0, window_s=60.0)
        self.assertEqual(len(cands), 2)
        self.assertEqual(cands[0]["pri_address"], 0x0050)
        self.assertEqual(cands[0]["category"], "light")
        self.assertEqual(cands[0]["rssi"], -44)
        self.assertEqual(cands[0]["bearer"], "gatt_proxy")
        self.assertEqual(cands[0]["proxy"], "192.0.2.11:6053")

        self.assertEqual(cands[1]["pri_address"], 0x0030)
        self.assertEqual(cands[1]["ele_num"], 2)
        self.assertEqual(cands[1]["channels_seen"], ["0x0030", "0x0031"])
        self.assertEqual(cands[1]["mac"], "AA:BB:CC:00:00:30")
        self.assertEqual(cands[1]["rssi"], -57)
        self.assertEqual(cands[1]["bearer"], "adv_0x2a")
        self.assertEqual(cands[1]["proxy"], "192.0.2.10:6053")
