from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_web_ui', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestWebUiSplitMixin2:
    __slots__ = ()

    async def test_v012_deploy_test_tx_batch_save_sse_and_generate_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app = BridgeApp(Path(td) / "v012.json")
            loop = asyncio.get_running_loop()
            server = create_web_server(app, loop, "127.0.0.1", 0)
            port = server.server_address[1]
            start_web_thread(server)
            base = f"http://127.0.0.1:{port}"

            def req(method: str, path: str, body: dict | None = None) -> tuple[int, bytes, dict[str, str]]:
                data = json.dumps(body).encode("utf-8") if body is not None else None
                headers = {"Origin": base, "Authorization": f"Bearer {server.auth_token}"}
                if data is not None:
                    headers["Content-Type"] = "application/json"
                r = urllib.request.Request(base + path, data=data, headers=headers, method=method)
                try:
                    with urllib.request.urlopen(r, timeout=5.0) as resp:
                        return resp.status, resp.read(), {k.lower(): v for k, v in resp.headers.items()}
                except urllib.error.HTTPError as err:
                    try:
                        return err.code, err.read(), {k.lower(): v for k, v in err.headers.items()}
                    finally:
                        err.close()

            try:
                # 1. POST /api/deploy/esphome-yaml
                code, raw, _ = await asyncio.to_thread(
                    req,
                    "POST",
                    "/api/deploy/esphome-yaml",
                    {
                        "board_profile": "esp32s3",
                        "node_name": "hall-proxy",
                        "friendly_name": "Hall Proxy",
                        "mode": "full",
                        "source_mode": "offline_local",
                        "api_syntax": "actions",
                        "tx_duration_ms": 150,
                        "repeat_count": 2,
                    },
                )
                self.assertEqual(code, 200)
                yaml_res = json.loads(raw.decode("utf-8"))
                self.assertTrue(yaml_res["ok"])
                self.assertEqual(yaml_res["node_name"], "hall-proxy")
                self.assertEqual(yaml_res["source_mode"], "offline_local")
                self.assertIn("type: esp-idf", yaml_res["yaml"])
                self.assertIn("path: my_components", yaml_res["yaml"])
                self.assertIn("action: send_mesh_pdu", yaml_res["yaml"])
                self.assertIn("tx_duration_ms: 150", yaml_res["yaml"])

                # 2. GET /api/deploy/xiaomi_mesh_adv.zip
                code, zip_bytes, hdrs = await asyncio.to_thread(
                    req,
                    "GET",
                    "/api/deploy/xiaomi_mesh_adv.zip?include_yaml=true&node_name=hall-proxy",
                )
                self.assertEqual(code, 200)
                self.assertEqual(hdrs.get("content-type"), "application/zip")
                with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                    names = set(zf.namelist())
                    self.assertIn("my_components/xiaomi_mesh_adv/__init__.py", names)
                    self.assertIn("my_components/xiaomi_mesh_adv/xiaomi_mesh_adv.h", names)
                    self.assertIn("my_components/xiaomi_mesh_adv/xiaomi_mesh_adv.cpp", names)
                    self.assertIn("README.txt", names)
                    self.assertIn("hall-proxy.yaml", names)

                # 3. POST /api/deploy/docker-proxy
                code, raw, _ = await asyncio.to_thread(
                    req,
                    "POST",
                    "/api/deploy/docker-proxy",
                    {"proxy_name": "N1-Hall", "adapter": "hci1", "port": 6055, "tx_duration_ms": 140},
                )
                self.assertEqual(code, 200)
                dp_res = json.loads(raw.decode("utf-8"))
                self.assertTrue(dp_res["ok"])
                self.assertEqual(dp_res["port"], 6055)
                self.assertEqual(dp_res["adapter"], "hci1")
                self.assertIn('EXM_PROXY_PORT: "6055"', dp_res["yaml"])
                self.assertIn("NET_RAW", dp_res["yaml"])

                # 4. POST /api/proxies/test-tx
                seen_tx_calls: list[tuple[str, str]] = []

                async def _fake_tx_test(*, proxy_key: str = "", target_did: str = "", timeout: float = 2.5):
                    seen_tx_calls.append((proxy_key, target_did))
                    return {
                        "ok": True,
                        "proxy": proxy_key,
                        "ping_ok": True,
                        "rtt_ms": 8.4,
                        "adv_tx_ok": True,
                        "rf_loopback_ok": True,
                        "rf_witness_proxy": "192.168.1.11:6053",
                    }

                with patch.object(app, "run_proxy_tx_test", side_effect=_fake_tx_test):
                    code, raw, _ = await asyncio.to_thread(
                        req,
                        "POST",
                        "/api/proxies/test-tx",
                        {"proxy_key": "192.168.1.10:6053", "target_did": "lamp1"},
                    )
                self.assertEqual(code, 200)
                tx_res = json.loads(raw.decode("utf-8"))
                self.assertTrue(tx_res["ok"])
                self.assertTrue(tx_res["rf_loopback_ok"])
                self.assertEqual(seen_tx_calls, [("192.168.1.10:6053", "lamp1")])

                # 5. POST /api/mesh/generate force guard when Xiaomi devices / keys exist
                code, raw, _ = await asyncio.to_thread(req, "POST", "/api/mesh/generate", {})
                self.assertEqual(code, 200)
                first_keys = json.loads(raw.decode("utf-8"))

                app.store.upsert_mesh_device(
                    {
                        "did": "xiaomi_dev_1",
                        "name": "Xiaomi Plug",
                        "pri_address": 0x0012,
                        "category": "plug",
                        "dev_key": "00112233445566778899aabbccddeeff",
                    }
                )
                app.reload_mesh_config()

                code_guard, raw_guard, _ = await asyncio.to_thread(req, "POST", "/api/mesh/generate", {})
                self.assertEqual(code_guard, 400)
                self.assertIn("force=True", json.loads(raw_guard.decode("utf-8"))["error"])
                self.assertEqual(app.store.config["mesh"]["net_key"], first_keys["net_key"])

                code_force, raw_force, _ = await asyncio.to_thread(
                    req, "POST", "/api/mesh/generate", {"force": True}
                )
                self.assertEqual(code_force, 200)
                forced_keys = json.loads(raw_force.decode("utf-8"))
                self.assertTrue(forced_keys["backed_up"])
                self.assertNotEqual(forced_keys["net_key"], first_keys["net_key"])

                # 6. POST /api/devices/batch-save
                app.mesh.register_device(
                    MeshDevice(
                        did="disc_mesh_0018",
                        name="Hall Switch",
                        mac="AA:BB:CC:55:66:77",
                        pri_address=0x0018,
                        category="switch",
                        saved=False,
                    )
                )
                app._mb_meta["11:22:33:44:55:66"] = {
                    "did": "ble_112233445566",
                    "name": "Desk TH",
                    "model": "miaomiaoce.sensor_ht.t2",
                    "encrypted": False,
                }
                code, raw, _ = await asyncio.to_thread(
                    req,
                    "POST",
                    "/api/devices/batch-save",
                    {"mesh_dids": ["disc_mesh_0018"], "mibeacon_macs": ["11:22:33:44:55:66"]},
                )
                self.assertEqual(code, 200)
                bs_res = json.loads(raw.decode("utf-8"))
                self.assertEqual(bs_res["saved_mesh"], 1)
                self.assertEqual(bs_res["saved_mibeacon"], 1)
                self.assertEqual(bs_res["total_saved"], 2)
                self.assertIn("disc_mesh_0018", {d["did"] for d in app.store.config["mesh"]["devices"]})
                self.assertIn("11:22:33:44:55:66", app.store.mibeacon_keys_by_mac())

                # 7. GET /api/events SSE stream (text/event-stream + live event emission)
                sse_lines: list[str] = []
                sse_ctype = ""

                def _read_sse() -> None:
                    nonlocal sse_ctype
                    r = urllib.request.Request(
                        base + "/api/events",
                        headers={"Authorization": f"Bearer {server.auth_token}"},
                    )
                    with urllib.request.urlopen(r, timeout=5.0) as resp:
                        sse_ctype = str(resp.headers.get("Content-Type") or "")
                        while len(sse_lines) < 12:
                            line = resp.readline()
                            if not line:
                                break
                            sse_lines.append(line.decode("utf-8", errors="replace").rstrip("\r\n"))
                            if any("SSE live ping" in ln for ln in sse_lines):
                                break

                sse_task = asyncio.create_task(asyncio.to_thread(_read_sse))
                for _ in range(30):
                    if app._sse_subs:
                        break
                    await asyncio.sleep(0.02)
                app._log_event("mesh", "SSE live ping")
                await asyncio.wait_for(sse_task, timeout=4.0)
                for q in list(app._sse_subs):
                    q.put_nowait(None)

                self.assertTrue(sse_ctype.startswith("text/event-stream"))
                self.assertIn("retry: 2000", sse_lines)
                self.assertTrue(any(ln == "event: event" for ln in sse_lines))
                self.assertTrue(any("SSE live ping" in ln for ln in sse_lines))
            finally:
                for q in list(app._sse_subs):
                    with contextlib.suppress(Exception):
                        q.put_nowait(None)
                server.shutdown()
                server.server_close()
                await app.stop()
    async def test_yeelink_light3_web_ui_snapshot_and_group_brightness_scale(self) -> None:
        import struct

        from xiaomi_mesh.mesh_crypto import (
            OP_LIGHTNESS_SET_UNACK,
            OP_MIOT_SET_UNACK,
            decrypt_access_payload,
            decrypt_network_pdu,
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

        with tempfile.TemporaryDirectory() as td:
            app = BridgeApp(Path(td) / "light3_ui.json")
            nk = "00112233445566778899aabbccddeeff"
            ak = "ffeeddccbbaa99887766554433221100"
            app.store.config["mesh"]["net_key"] = nk
            app.store.config["mesh"]["app_key"] = ak
            app.reload_mesh_config()

            dev_auto = MeshDevice(
                did="l3_auto",
                name="Downlight Auto",
                pri_address=0x0060,
                ele_num=2,
                category="cct_light",
                proto="auto",
                model="yeelink.light.light3",
                spec=spec,
                saved=True,
            )
            dev_miot = MeshDevice(
                did="l3_miot",
                name="Downlight MIoT",
                pri_address=0x0062,
                ele_num=2,
                category="cct_light",
                proto="miot",
                model="yeelink.light.light3",
                spec=spec,
                saved=True,
            )
            dev_grp = MeshDevice(
                did="l3_grp",
                name="Downlight Group",
                pri_address=0xC000,
                ele_num=1,
                category="cct_light",
                proto="auto",
                model="yeelink.light.light3",
                spec=spec,
                saved=True,
            )
            for d in (dev_auto, dev_miot, dev_grp):
                app.mesh.register_device(d)

            snap = app.status_snapshot()
            by_did = {d["did"]: d for d in snap["mesh"]["devices"]}

            # Auto / SIG device uses [1, 100] in Web UI without mutating shared spec summary for pure MIoT device
            self.assertEqual(by_did["l3_auto"]["spec"]["brightness_range"], [1, 100])
            self.assertEqual(by_did["l3_auto"]["spec"]["lights"][0]["brightness_range"], [1, 100])
            self.assertEqual(by_did["l3_grp"]["spec"]["brightness_range"], [1, 100])
            self.assertEqual(by_did["l3_grp"]["spec"]["lights"][0]["brightness_range"], [1, 100])
            self.assertEqual(by_did["l3_miot"]["spec"]["brightness_range"], [1, 65535])
            self.assertEqual(by_did["l3_miot"]["spec"]["lights"][0]["brightness_range"], [1, 65535])

            # Group brightness 50% sends SIG Lightness ~32768 (NOT 0!) and MIoT C5 ~32437, and keeps state=50
            captured_pdus: list[bytes] = []

            async def _fake_dispatch(pdus: list[bytes], **_kw: object) -> tuple[bool, str, str]:
                captured_pdus.extend(pdus)
                return True, "mock_adv", "ok"

            app._dispatch_mesh_pdus = _fake_dispatch  # type: ignore[method-assign]
            res = await app.send_mesh_property_detailed("l3_grp", 2, 2, 50)
            self.assertTrue(res["sent"])
            self.assertEqual(dev_grp.last_values[(2, 2)], 50)
            ops = []
            for pdu in captured_pdus:
                dec = decrypt_network_pdu(
                    pdu,
                    nid=app.mesh.nid,
                    enc_key=app.mesh.enc_key,
                    priv_key=app.mesh.priv_key,
                    iv_index=app.mesh.iv_index,
                )
                assert dec is not None
                acc = decrypt_access_payload(
                    app_key=app.mesh.app_key,
                    iv_index=app.mesh.iv_index,
                    seq=dec.seq,
                    src=dec.src,
                    dst=dec.dst,
                    enc_access=dec.transport_pdu[1:],
                )
                assert acc is not None
                ops.append(acc)
            self.assertTrue(ops[0].startswith(OP_LIGHTNESS_SET_UNACK))
            self.assertAlmostEqual(struct.unpack_from("<H", ops[0], 2)[0], 32768, delta=700)
            self.assertTrue(ops[1].startswith(OP_MIOT_SET_UNACK))
            self.assertEqual(struct.unpack_from("<I", ops[1], 5)[0], 32437)
            await app.stop()
    async def test_v0122_room_assignment_discovery_options_and_auto_discover_ble(self) -> None:
        """Verify Web UI discovery options, proxy room prediction, and passive BLE auto-join/suppression."""
        import time

        from xiaomi_mesh.mibeacon import ParsedBleAdv

        with tempfile.TemporaryDirectory() as td:
            app = BridgeApp(Path(td) / "cfg.json")
            app.store.generate_offline_mesh()
            app.reload_mesh_config()

            loop = asyncio.get_running_loop()
            server = create_web_server(app, loop, "127.0.0.1", 0)
            port = server.server_address[1]
            start_web_thread(server)
            base = f"http://127.0.0.1:{port}"

            def req(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
                data = json.dumps(body).encode() if body is not None else None
                headers = {"Origin": base, "Authorization": f"Bearer {server.auth_token}"}
                if data is not None:
                    headers["Content-Type"] = "application/json"
                r = urllib.request.Request(base + path, data=data, headers=headers, method=method)
                with urllib.request.urlopen(r, timeout=5.0) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))

            try:
                # 1. Configure proxy with room and add a roomless Mesh device seen via that proxy
                code, p_res = await asyncio.to_thread(
                    req,
                    "POST",
                    "/api/proxies",
                    {"host": "198.51.100.88", "port": 6053, "name": "esp-lr", "room": "客厅"},
                )
                self.assertEqual(code, 200)
                self.assertEqual(p_res["room"], "客厅")

                code, _m_res = await asyncio.to_thread(
                    req,
                    "POST",
                    "/api/mesh/devices",
                    {"name": "客厅壁灯", "pri_address": "0x0031", "category": "light"},
                )
                self.assertEqual(code, 200)
                app.pool._observe_device_rssi("mesh_0031", "198.51.100.88:6053", -52, time.monotonic(), "adv")

                snap = app.status_snapshot()
                by_did = {d["did"]: d for d in snap["mesh"]["devices"]}
                self.assertEqual(by_did["mesh_0031"]["predicted_room"], "客厅")

                # 2. Trigger discovery options + run_assign and verify persisted room
                code, d_res = await asyncio.to_thread(
                    req,
                    "POST",
                    "/api/discovery/options",
                    {"auto_assign_room": True, "auto_discover_ble": True, "run_assign": True},
                )
                self.assertEqual(code, 200)
                self.assertTrue(d_res["auto_assign_room"])
                self.assertTrue(d_res["auto_discover_ble"])
                self.assertEqual(d_res["assigned_rooms"], 1)
                self.assertEqual(app.mesh.devices_by_did["mesh_0031"].room, "客厅")

                # 3. Unencrypted decoded BTHome packet hot-joins when auto_discover_ble=True
                bthome_payload = bytes([0x40, 0x02, 0x64, 0x09])  # unencrypted temp 24.04 C
                adv = ParsedBleAdv(
                    mac="AA:BB:CC:99:88:77",
                    rssi=-60,
                    local_name="客厅BTHome",
                    service_data_16={0xFCD2: bthome_payload},
                )
                app.pool._observe_device_rssi("AA:BB:CC:99:88:77", "198.51.100.88:6053", -60, time.monotonic(), "mibeacon")
                app._on_mibeacon_adv("198.51.100.88:6053", adv)
                saved_mb = app.store.mibeacon_keys_by_mac()
                self.assertIn("AA:BB:CC:99:88:77", saved_mb)
                self.assertEqual(saved_mb["AA:BB:CC:99:88:77"]["room"], "客厅")

                # 4. Deleting a MiBeacon device suppresses it from auto re-joining
                code, _del_res = await asyncio.to_thread(
                    req, "DELETE", "/api/mibeacon/devices", {"mac": "AA:BB:CC:99:88:77"}
                )
                self.assertEqual(code, 200)
                app._on_mibeacon_adv("198.51.100.88:6053", adv)
                self.assertNotIn("AA:BB:CC:99:88:77", app.store.mibeacon_keys_by_mac())

                # 5. _mb_meta bounded at 512 even when overwhelmed by undecodable encrypted BLE ads
                for idx in range(620):
                    mac = f"EE:EE:{(idx >> 8) & 0xFF:02X}:{idx & 0xFF:02X}:00:01"
                    app._update_mb_meta(mac, brand="Xiaomi", protocol="mibeacon", encrypted=True, rssi=-70, now=1.0)
                self.assertLessEqual(len(app._mb_meta), 512)
            finally:
                server.shutdown()
                server.server_close()
                await app.stop()
