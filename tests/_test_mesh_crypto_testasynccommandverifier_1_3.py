from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_mesh_crypto', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestAsyncCommandVerifierSplitMixin1:
    __slots__ = ()

    async def test_verifier_confirm_retry_recovery_and_mismatch(self) -> None:
        import asyncio

        from xiaomi_mesh.mesh_crypto import AsyncCommandVerifier

        verifier = AsyncCommandVerifier()
        calls: list[str] = []

        # 1. Confirm via retry
        entry = verifier.prepare("dev1", 2, 1, category="switch", target=False, max_retries=2)

        async def _send_retry(_entry, attempt: int) -> bool:
            calls.append(f"retry_{attempt}")
            if attempt == 1:
                verifier.observe_property("dev1", 2, 1, False)
            return True

        async def _send_get(_entry) -> bool:
            calls.append("get")
            return True

        verifier.activate(
            entry,
            create_task=lambda c: asyncio.create_task(c),
            ack_timeout_s=0.02,
            get_wait_s=0.02,
            send_retry=_send_retry,
            send_get=_send_get,
        )
        await asyncio.sleep(0.06)
        self.assertEqual(calls, ["retry_1"])
        self.assertEqual(verifier.stats["confirmed"], 1)
        self.assertEqual(verifier.stats["retries"], 1)
        self.assertEqual(verifier.stats["recovered"], 1)

        # 2. Mismatch callback fires when GET returns conflicting state
        calls.clear()
        mismatches: list[object] = []
        entry2 = verifier.prepare("dev1", 2, 1, category="switch", target=False, max_retries=1)

        async def _send_retry_drop(_entry, attempt: int) -> bool:
            calls.append(f"retry_{attempt}")
            return True

        async def _send_get_mismatch(_entry) -> bool:
            calls.append("get")
            verifier.observe_property("dev1", 2, 1, True)
            return True

        verifier.activate(
            entry2,
            create_task=lambda c: asyncio.create_task(c),
            ack_timeout_s=0.02,
            get_wait_s=0.02,
            send_retry=_send_retry_drop,
            send_get=_send_get_mismatch,
            on_mismatch=lambda e: mismatches.append(e.last_reported),
        )
        await asyncio.sleep(0.08)
        self.assertEqual(calls, ["retry_1", "get"])
        self.assertEqual(mismatches, [True])
        self.assertEqual(verifier.stats["mismatches"], 1)
        verifier.clear()
    def test_yeelink_light3_scale_and_subelement_ctl_temp(self) -> None:
        from xiaomi_mesh.mesh_crypto import (
            OP_CTL_TEMP_STATUS,
            OP_LIGHTNESS_SET,
            OP_MIOT_SET,
            MeshDevice,
            MeshEngine,
            MeshSpecRule,
            decrypt_access_payload,
            decrypt_network_pdu,
            mesh_values_match,
            normalize_single_light_sig_rules,
        )
        from xiaomi_mesh.miot_spec import build_device_spec

        spec = build_device_spec(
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

        nk = "00112233445566778899aabbccddeeff"
        ak = "ffeeddccbbaa99887766554433221100"
        ctrl = MeshEngine()
        elem0 = MeshEngine()
        elem1 = MeshEngine()
        ctrl.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0001)
        elem0.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0050)
        elem1.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0051)

        dev = MeshDevice(
            did="light3",
            name="Yeelight Downlight",
            pri_address=0x0050,
            ele_num=2,
            category="cct_light",
            proto="auto",
            model="yeelink.light.light3",
            spec=spec,
            saved=True,
        )
        # Simulate legacy 3:3 rule persisted prior to migration
        dev.learned_rules[(3, 3)] = MeshSpecRule(siid=3, piid=3, fmt="uint16", index=1, notify="8266", name="color_temp")
        dev.last_values[(3, 3)] = 3500
        ctrl.register_device(dev)

        # Persisted 3:3 migrates onto 2:3 with last_values preserved
        self.assertNotIn((3, 3), dev.learned_rules)
        self.assertIn((2, 3), dev.learned_rules)
        self.assertEqual(dev.last_values[(2, 3)], 3500)

        # SIG 824E uint8 active -> effective brightness scale is (1, 100)
        self.assertEqual(ctrl.effective_brightness_range(dev, 2, 2, (1, 65535)), (1, 100))

        # Dual-fallback TX at 25% emits ~16384 for SIG 824E AND proportionally scaled C5 fallback
        pdus = ctrl.build_set_property_pdus("light3", 2, 2, 25, ack=True, dual_fallback=True)
        self.assertEqual(len(pdus), 2)
        ops = []
        for p in pdus:
            d = decrypt_network_pdu(p, nid=ctrl.nid, enc_key=ctrl.enc_key, priv_key=ctrl.priv_key, iv_index=0)
            assert d is not None
            ops.append(decrypt_access_payload(app_key=ctrl.app_key, iv_index=0, seq=d.seq, src=d.src, dst=d.dst, enc_access=d.transport_pdu[1:]))
        assert ops[0] is not None and ops[1] is not None
        self.assertTrue(ops[0].startswith(OP_LIGHTNESS_SET))
        self.assertEqual(struct.unpack_from("<H", ops[0], 2)[0], 16384)
        self.assertTrue(ops[1].startswith(OP_MIOT_SET))
        self.assertEqual(struct.unpack_from("<I", ops[1], 5)[0], 15888)

        # Inbound CTL Temp Status from element 1 (0x0051) updates (2, 3), never creates 3:3
        ct_pdu = elem1.build_network_pdus_for_access(0xFFFF, OP_CTL_TEMP_STATUS + struct.pack("<HH", 4100, 0))[0]
        evt = ctrl.ingest_adv_mesh_pdu(ct_pdu)[0]
        _, props, _ = ctrl.resolve_decoded_event(evt, 100.0)
        self.assertEqual(props[0]["siid"], 2)
        self.assertEqual(props[0]["piid"], 3)
        self.assertEqual(dev.last_values[(2, 3)], 4100)
        self.assertNotIn((3, 3), dev.learned_rules)
        self.assertEqual(dev.learned_rules[(2, 3)].index, 1)

        # Subsequent Element-0 CTL Status (0x8260) preserves Element-1 CTL Temperature index=1
        from xiaomi_mesh.mesh_crypto import OP_CTL_STATUS

        ctl_pdu = elem0.build_network_pdus_for_access(0xFFFF, OP_CTL_STATUS + struct.pack("<HH", 16384, 3800))[0]
        ctl_evt = ctrl.ingest_adv_mesh_pdu(ctl_pdu)[0]
        _, ctl_props, _ = ctrl.resolve_decoded_event(ctl_evt, 101.0)
        by_piid = {p["piid"]: p["value"] for p in ctl_props}
        self.assertEqual(by_piid[2], 25)
        self.assertEqual(by_piid[3], 3800)
        self.assertEqual(dev.learned_rules[(2, 3)].index, 1)

        # Runtime switch to MIoT restores spec range (1, 65535) and relative match tolerance works
        dev.learned_rules.pop((2, 2), None)
        dev.learned_proto = "miot"
        self.assertEqual(ctrl.effective_brightness_range(dev, 2, 2, (1, 65535)), (1, 65535))
        self.assertTrue(mesh_values_match(32768, 32896, category="cct_light", piid=2))
        self.assertFalse(normalize_single_light_sig_rules(dev))
    async def test_command_verifier_unacked_and_retry_recovery_stats(self) -> None:
        """Verify AsyncCommandVerifier records `unacked` + `on_unacked` and counts GET recovery after retries."""
        import asyncio
        from typing import Any

        from xiaomi_mesh.mesh_crypto import AsyncCommandVerifier

        verifier = AsyncCommandVerifier()
        unacked: list[str] = []

        # 1. Completely silent device -> unacked increments & fires on_unacked
        entry1 = verifier.prepare("dev_silent", 2, 1, category="switch", target=True, max_retries=1)

        async def _silent_retry(_e: Any, _a: int) -> bool:
            return True

        async def _silent_get(_e: Any) -> bool:
            return True

        verifier.activate(
            entry1,
            create_task=lambda c: asyncio.create_task(c),
            ack_timeout_s=0.015,
            get_wait_s=0.015,
            send_retry=_silent_retry,
            send_get=_silent_get,
            on_unacked=lambda e: unacked.append(e.did),
        )
        await asyncio.sleep(0.08)
        self.assertEqual(unacked, ["dev_silent"])
        self.assertEqual(verifier.stats["unacked"], 1)

        # 2. Matched asynchronously during retry attempt after GET or prior retry -> recovered increments
        entry2 = verifier.prepare("dev_rec", 2, 1, category="switch", target=True, max_retries=1)

        async def _send_get_ok(_e: Any) -> bool:
            verifier.observe_property("dev_rec", 2, 1, True)
            return True

        verifier.activate(
            entry2,
            create_task=lambda c: asyncio.create_task(c),
            ack_timeout_s=0.015,
            get_wait_s=0.02,
            send_retry=_silent_retry,
            send_get=_send_get_ok,
        )
        await asyncio.sleep(0.08)
        self.assertGreaterEqual(verifier.stats["recovered"], 1)
        verifier.clear()
    def test_sig_lightness_ignores_spurious_tiny_values_after_u16(self) -> None:
        """Issue #9: spurious 0x824E values 1..100 must not overwrite higher brightness on 16-bit SIG lights."""
        from xiaomi_mesh.mesh_crypto import OP_LIGHTNESS_STATUS

        nk = "00112233445566778899aabbccddeeff"
        ak = "ffeeddccbbaa99887766554433221100"
        ctrl = MeshEngine()
        elem = MeshEngine()
        ctrl.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x7E88)
        elem.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x001D)

        dev = MeshDevice(
            did="sig_u16_spot",
            name="Standard SIG Spot",
            pri_address=0x001D,
            ele_num=1,
            category="cct_light",
            proto="sig",
            model="yeelink.light.light3",
            saved=True,
        )
        dev.learned_rules[(2, 2)] = MeshSpecRule(
            siid=2, piid=2, fmt="uint8", index=0, notify="824E", name="brightness"
        )
        ctrl.register_device(dev)

        def _recv_824e(raw_u16: int, dst: int = 0xFFFF) -> list[dict]:
            pdu = elem.build_network_pdus_for_access(dst, OP_LIGHTNESS_STATUS + struct.pack("<H", raw_u16))[0]
            evt = ctrl.ingest_adv_mesh_pdu(pdu)[0]
            _, props, _ = ctrl.resolve_decoded_event(evt, 100.0)
            return props

        # Fresh device with no prior brightness initializes from 0x0064 (100 -> 1%)
        props_init = _recv_824e(100)
        self.assertEqual(dev.last_values[(2, 2)], 1)
        self.assertEqual(props_init[0]["value"], 1)

        # Standard 16-bit reply 0xFFFF (65535 -> 100%), then spurious 0x0064 (both group & unicast)
        _recv_824e(65535)
        self.assertEqual(dev.last_values[(2, 2)], 100)
        with self.assertLogs("xiaomi_mesh.mesh_crypto", level="DEBUG") as cm:
            self.assertEqual(_recv_824e(100, dst=0xFFFF), [])
        self.assertTrue(any("Ignoring spurious tiny 0x824E/0x8260 lightness=100" in m for m in cm.output))
        self.assertEqual(_recv_824e(100, dst=0x7E88), [])
        self.assertEqual(dev.last_values[(2, 2)], 100)

        # 50% (0x8000 = 32768), then spurious 0x0001 (1)
        _recv_824e(32768)
        self.assertEqual(dev.last_values[(2, 2)], 50)
        self.assertEqual(_recv_824e(1, dst=0xFFFF), [])
        self.assertEqual(_recv_824e(1, dst=0x7E88), [])
        self.assertEqual(dev.last_values[(2, 2)], 50)

        # Cold-start state restored to 50%: unsolicited broadcast 0x0001 is ignored
        ctrl._sig_lightness_u16_seen.clear()
        self.assertEqual(_recv_824e(1, dst=0xFFFF), [])
        self.assertEqual(dev.last_values[(2, 2)], 50)

        # Legitimate 1% (0x028F = 655 > 100) and off (0x0000 = 0) apply normally
        props_1pct = _recv_824e(655)
        self.assertEqual(dev.last_values[(2, 2)], 1)
        self.assertEqual(props_1pct[0]["value"], 1)
        props_off = _recv_824e(0)
        self.assertEqual(dev.last_values[(2, 2)], 0)
        self.assertEqual(props_off[0]["value"], 0)
    def test_sig_lightness_pct_scale_models_and_auto_detect(self) -> None:
        """Issue #9 follow-up: lemesh/trzn 0..100 SIG lights send & decode 0..100 directly."""
        from xiaomi_mesh.mesh_crypto import (
            OP_CTL_STATUS,
            OP_LIGHT_HSL_SET_UNACK,
            OP_LIGHT_HSL_STATUS,
            OP_LIGHTNESS_SET,
            OP_LIGHTNESS_SET_UNACK,
            OP_LIGHTNESS_STATUS,
            decrypt_access_payload,
            decrypt_network_pdu,
        )

        nk = "00112233445566778899aabbccddeeff"
        ak = "ffeeddccbbaa99887766554433221100"
        ctrl = MeshEngine()
        elem_lemesh = MeshEngine()
        elem_custom = MeshEngine()
        elem_other = MeshEngine()
        ctrl.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x7E88)
        elem_lemesh.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0026)
        elem_custom.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0030)
        elem_other.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x0031)

        def _decrypt_app_access(pdu: bytes) -> tuple[int, int, bytes]:
            d = decrypt_network_pdu(pdu, nid=ctrl.nid, enc_key=ctrl.enc_key, priv_key=ctrl.priv_key, iv_index=0)
            assert d is not None
            acc = decrypt_access_payload(
                app_key=ctrl.app_key,
                iv_index=0,
                seq=d.seq,
                src=d.src,
                dst=d.dst,
                enc_access=d.transport_pdu[1:],
            )
            assert acc is not None
            return d.src, d.dst, acc

        dev_wy0c15 = MeshDevice(
            did="wy0c15_1",
            name="Chandelier 1",
            pri_address=0x0026,
            ele_num=2,
            category="cct_light",
            proto="sig",
            model="lemesh.light.wy0c15",
            saved=True,
        )
        dev_wy0c15.learned_rules[(2, 2)] = MeshSpecRule(
            siid=2, piid=2, fmt="uint8", index=0, notify="824E", name="brightness"
        )
        dev_wy0a01 = MeshDevice(
            did="wy0a01_1",
            name="Spot 1",
            pri_address=0x001D,
            ele_num=1,
            category="cct_light",
            proto="sig",
            model="trzn.light.wy0a01",
            saved=True,
        )
        dev_wy0a01.learned_rules[(2, 2)] = MeshSpecRule(
            siid=2, piid=2, fmt="uint8", index=0, notify="824E", name="brightness"
        )
        grp_pct = MeshDevice(
            did="grp_pct",
            name="All Pct Lights",
            pri_address=0xC001,
            ele_num=1,
            category="cct_light",
            proto="sig",
            member_dids=("wy0c15_1", "wy0a01_1"),
            saved=True,
        )
        dev_custom = MeshDevice(
            did="custom_1",
            name="Unknown OEM Lamp",
            pri_address=0x0030,
            ele_num=1,
            category="cct_light",
            proto="sig",
            model="vendor.light.custom01",
            saved=True,
        )
        dev_custom.learned_rules[(2, 2)] = MeshSpecRule(
            siid=2, piid=2, fmt="uint8", index=0, notify="824E", name="brightness"
        )
        dev_unverified = MeshDevice(
            did="unverified_1",
            name="Unverified RGB Lamp",
            pri_address=0x0031,
            ele_num=1,
            category="rgb_light",
            proto="sig",
            model="lemesh.light.rgba04",
            saved=True,
        )
        dev_unverified.learned_rules[(2, 2)] = MeshSpecRule(
            siid=2, piid=2, fmt="uint8", index=0, notify="824E", name="brightness"
        )
        grp_incomplete = MeshDevice(
            did="grp_incomplete",
            name="Group With Missing Member",
            pri_address=0xC002,
            ele_num=1,
            category="cct_light",
            proto="sig",
            member_dids=("wy0c15_1", "missing_member"),
            saved=True,
        )
        for d in (dev_wy0c15, dev_wy0a01, grp_pct, grp_incomplete, dev_custom, dev_unverified):
            ctrl.register_device(d)

        # 1. TX for verified wy0* models sends raw 0..100; unverified lemesh.light.rgba04 stays 0..65535
        for pct in (25, 50, 75, 100, 0):
            pdus = ctrl.build_set_property_pdus("wy0c15_1", 2, 2, pct, ack=True)
            self.assertEqual(len(pdus), 1)
            _s, _d, acc = _decrypt_app_access(pdus[0])
            self.assertTrue(acc.startswith(OP_LIGHTNESS_SET))
            self.assertEqual(struct.unpack_from("<H", acc, 2)[0], pct)

        pdus_trzn = ctrl.build_set_property_pdus("wy0a01_1", 2, 2, 50, ack=True)
        self.assertEqual(struct.unpack_from("<H", _decrypt_app_access(pdus_trzn[0])[2], 2)[0], 50)
        pdus_rgba = ctrl.build_set_property_pdus("unverified_1", 2, 2, 50, ack=True)
        self.assertEqual(struct.unpack_from("<H", _decrypt_app_access(pdus_rgba[0])[2], 2)[0], 32768)

        # 2. RX 0x824E and 0x8260 for lemesh.light.wy0c15 decodes 0..100 directly; 0x8278 HSL stays 16-bit
        for raw_pct in (10, 25, 50, 75, 100, 1, 0):
            pdu = elem_lemesh.build_network_pdus_for_access(0x7E88, OP_LIGHTNESS_STATUS + struct.pack("<H", raw_pct))[0]
            evt = ctrl.ingest_adv_mesh_pdu(pdu)[0]
            _, props, _ = ctrl.resolve_decoded_event(evt, 100.0)
            self.assertEqual(props[0]["value"], raw_pct)
            self.assertEqual(dev_wy0c15.last_values[(2, 2)], raw_pct)

        ctl_pdu = elem_lemesh.build_network_pdus_for_access(
            0xC000, OP_CTL_STATUS + struct.pack("<HHHHB", 25, 4000, 75, 3000, 5)
        )[0]
        ctl_evt = ctrl.ingest_adv_mesh_pdu(ctl_pdu)[0]
        _, ctl_props, _ = ctrl.resolve_decoded_event(ctl_evt, 101.0)
        by_piid = {p["piid"]: p["value"] for p in ctl_props}
        self.assertEqual(by_piid[2], 75)
        self.assertEqual(by_piid[3], 3000)

        hsl_pdu = elem_lemesh.build_network_pdus_for_access(
            0x7E88, OP_LIGHT_HSL_STATUS + struct.pack("<HHH", 32768, 0, 0)
        )[0]
        _, hsl_props, _ = ctrl.resolve_decoded_event(ctrl.ingest_adv_mesh_pdu(hsl_pdu)[0], 101.5)
        hsl_bri = next(p["value"] for p in hsl_props if p["piid"] == 2)
        self.assertEqual(hsl_bri, 50)
        hsl_low_pdu = elem_lemesh.build_network_pdus_for_access(
            0x7E88, OP_LIGHT_HSL_STATUS + struct.pack("<HHH", 50, 0, 0)
        )[0]
        _, hsl_low_props, _ = ctrl.resolve_decoded_event(ctrl.ingest_adv_mesh_pdu(hsl_low_pdu)[0], 101.6)
        hsl_low_bri = next(p["value"] for p in hsl_low_props if p["piid"] == 2)
        self.assertEqual(hsl_low_bri, 1)

        # 3. Group command: homogeneous pct group sends 0..100 for 0x824D, keeps 0x8277 HSL at 16-bit;
        # incomplete group (unloaded member) falls back to 16-bit.
        grp_pdus = ctrl.build_group_command_pdus(0xC001, brightness_pct=50)
        self.assertEqual(len(grp_pdus), 1)
        _gs, _gd, grp_acc = _decrypt_app_access(grp_pdus[0])
        self.assertTrue(grp_acc.startswith(OP_LIGHTNESS_SET_UNACK))
        self.assertEqual(struct.unpack_from("<H", grp_acc, 2)[0], 50)

        grp_hsl_pdus = ctrl.build_group_command_pdus(
            0xC001, brightness_pct=50, rgb_u32=0xFF0000, sig_hsl=True
        )
        hsl_accs = [_decrypt_app_access(p)[2] for p in grp_hsl_pdus]
        hsl_unack = next(a for a in hsl_accs if a.startswith(OP_LIGHT_HSL_SET_UNACK))
        self.assertEqual(struct.unpack_from("<H", hsl_unack, 2)[0], 32768)

        grp_inc_pdus = ctrl.build_group_command_pdus(0xC002, brightness_pct=50)
        self.assertEqual(struct.unpack_from("<H", _decrypt_app_access(grp_inc_pdus[0])[2], 2)[0], 32768)

        # 4. Tightened auto-detect: unicast 1..100 without echo does NOT flip unverified_1;
        # already u16-seen lamp does NOT flip either; unknown OEM lamp with echo + clamp DOES flip & persist.
        ctrl.build_set_property_pdus("unverified_1", 2, 2, 25, ack=True)
        no_echo_1 = elem_other.build_network_pdus_for_access(0x7E88, OP_LIGHTNESS_STATUS + struct.pack("<H", 1))[0]
        ctrl.resolve_decoded_event(ctrl.ingest_adv_mesh_pdu(no_echo_1)[0], 101.8)
        self.assertNotIn(("unverified_1", 2, 2), ctrl._sig_lightness_pct_seen)
        self.assertEqual(dev_unverified.sig_lightness_scale, "")

        # Once unverified_1 is in _sig_lightness_u16_seen (e.g. unsolicited 32768), even echo + 1 won't flip it
        ctrl.resolve_decoded_event(
            ctrl.ingest_adv_mesh_pdu(
                elem_other.build_network_pdus_for_access(0xFFFF, OP_LIGHTNESS_STATUS + struct.pack("<H", 32768))[0]
            )[0],
            101.85,
        )
        self.assertIn(("unverified_1", 2, 2), ctrl._sig_lightness_u16_seen)
        ctrl.build_set_property_pdus("unverified_1", 2, 2, 25, ack=True)
        ctrl.resolve_decoded_event(
            ctrl.ingest_adv_mesh_pdu(
                elem_other.build_network_pdus_for_access(0x7E88, OP_LIGHTNESS_STATUS + struct.pack("<H", 16384))[0]
            )[0],
            101.9,
        )
        ctrl.resolve_decoded_event(
            ctrl.ingest_adv_mesh_pdu(
                elem_other.build_network_pdus_for_access(0xFFFF, OP_LIGHTNESS_STATUS + struct.pack("<H", 1))[0]
            )[0],
            101.95,
        )
        self.assertNotIn(("unverified_1", 2, 2), ctrl._sig_lightness_pct_seen)
        self.assertEqual(dev_unverified.sig_lightness_scale, "")

        init_pdu = ctrl.build_set_property_pdus("custom_1", 2, 2, 25, ack=True)[0]
        self.assertEqual(struct.unpack_from("<H", _decrypt_app_access(init_pdu)[2], 2)[0], 16384)
        echo_pdu = elem_custom.build_network_pdus_for_access(0x7E88, OP_LIGHTNESS_STATUS + struct.pack("<H", 16384))[0]
        ctrl.resolve_decoded_event(ctrl.ingest_adv_mesh_pdu(echo_pdu)[0], 102.0)
        self.assertEqual(dev_custom.last_values[(2, 2)], 25)

        clamp_pdu = elem_custom.build_network_pdus_for_access(0xFFFF, OP_LIGHTNESS_STATUS + struct.pack("<H", 1))[0]
        _, clamp_props, _, meta_changed, _ = ctrl.resolve_decoded_event_with_meta(
            ctrl.ingest_adv_mesh_pdu(clamp_pdu)[0], 108.0
        )
        self.assertTrue(meta_changed)
        self.assertEqual(clamp_props[0]["value"], 1)
        self.assertEqual(dev_custom.last_values[(2, 2)], 1)
        self.assertIn(("custom_1", 2, 2), ctrl._sig_lightness_pct_seen)
        self.assertEqual(dev_custom.sig_lightness_scale, "pct")

        # Next TX to custom_1 now sends 0..100 (50) and RX decodes 50 directly
        next_pdu = ctrl.build_set_property_pdus("custom_1", 2, 2, 50, ack=True)[0]
        self.assertEqual(struct.unpack_from("<H", _decrypt_app_access(next_pdu)[2], 2)[0], 50)
        rx_50 = elem_custom.build_network_pdus_for_access(0x7E88, OP_LIGHTNESS_STATUS + struct.pack("<H", 50))[0]
        _, rx_props, _ = ctrl.resolve_decoded_event(ctrl.ingest_adv_mesh_pdu(rx_50)[0], 109.0)
        self.assertEqual(rx_props[0]["value"], 50)

        # Persisted sig_lightness_scale='pct' immediately works on a fresh MeshEngine
        fresh = MeshEngine()
        fresh.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x7E88)
        restored = MeshDevice(
            did="custom_1",
            name="Restored Lamp",
            pri_address=0x0030,
            ele_num=1,
            category="cct_light",
            proto="sig",
            model="vendor.light.custom01",
            sig_lightness_scale="pct",
            saved=True,
        )
        restored.learned_rules[(2, 2)] = MeshSpecRule(
            siid=2, piid=2, fmt="uint8", index=0, notify="824E", name="brightness"
        )
        fresh.register_device(restored)
        restored_pdu = fresh.build_set_property_pdus("custom_1", 2, 2, 75, ack=True)[0]
        self.assertEqual(struct.unpack_from("<H", _decrypt_app_access(restored_pdu)[2], 2)[0], 75)

        # Escape hatch: unsolicited >100 on an auto-detected (non-static) lamp reverts it back to 16-bit
        u16_pdu = elem_custom.build_network_pdus_for_access(0xFFFF, OP_LIGHTNESS_STATUS + struct.pack("<H", 32768))[0]
        _, rev_props, _, rev_meta_changed, _ = ctrl.resolve_decoded_event_with_meta(
            ctrl.ingest_adv_mesh_pdu(u16_pdu)[0], 125.0
        )
        self.assertTrue(rev_meta_changed)
        self.assertEqual(rev_props[0]["value"], 50)
        self.assertEqual(dev_custom.sig_lightness_scale, "")
        self.assertNotIn(("custom_1", 2, 2), ctrl._sig_lightness_pct_seen)
        self.assertIn(("custom_1", 2, 2), ctrl._sig_lightness_u16_seen)
