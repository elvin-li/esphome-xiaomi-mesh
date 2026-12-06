"""Offline loopback tests for zero-gateway Mi Home QR login & BLE Mesh/MiBeacon extraction."""
from __future__ import annotations

import asyncio
import base64
import http.client
import importlib
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs

from tests.test_hacs_integration import _FakeHass, _install_ha_stubs, _restore_modules
from xiaomi_mesh.app import BridgeApp
from xiaomi_mesh.mi_cloud import (
    _rc4_stream,
    decrypt_response,
    encrypt_params,
    signature,
    sign_nonce,
)
from xiaomi_mesh.web_ui import create_web_server, start_web_thread

_FAKE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _make_fake_mi_cloud_server(state: dict[str, Any]) -> tuple[ThreadingHTTPServer, str]:
    ssecurity_b64 = base64.b64encode(b"0123456789abcdef").decode("ascii")
    net_key = "00112233445566778899aabbccddeeff"
    app_key = "ffeeddccbbaa99887766554433221100"

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802
            base_url = f"http://127.0.0.1:{self.server.server_port}"
            if self.path.startswith("/longPolling/loginUrl"):
                body = {
                    "code": 0,
                    "qr": f"{base_url}/qr.png",
                    "loginUrl": f"{base_url}/confirm",
                    "lp": f"{base_url}/lp/poll1",
                }
                raw = ("&&&START&&&" + json.dumps(body)).encode("utf-8")
                self.send_response(200)
                self.end_headers()
                self.wfile.write(raw)
                return
            if self.path == "/qr.png":
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.end_headers()
                self.wfile.write(_FAKE_PNG)
                return
            if self.path.startswith("/lp/"):
                state["lp_calls"] = state.get("lp_calls", 0) + 1
                if state.get("mode") == "notification":
                    raw = (
                        "&&&START&&&"
                        + json.dumps({"code": 0, "notificationUrl": f"{base_url}/verify-2fa"})
                    ).encode("utf-8")
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                ev = state.get("confirm_event")
                if ev is not None:
                    # Simulate real Xiaomi long-poll holding connection until confirmed or server timeout
                    if not ev.wait(timeout=0.35):
                        raw = b'&&&START&&&{"code":0}'
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                elif state["lp_calls"] < state.get("confirm_on_call", 2):
                    raw = b'&&&START&&&{"code":0}'
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                body = {
                    "code": 0,
                    "userId": 100012345,
                    "ssecurity": ssecurity_b64,
                    "location": f"{base_url}/sts?ticket=ok",
                }
                raw = ("&&&START&&&" + json.dumps(body)).encode("utf-8")
                self.send_response(200)
                self.end_headers()
                self.wfile.write(raw)
                return
            if self.path.startswith("/sts?"):
                self.send_response(302)
                self.send_header("Set-Cookie", "serviceToken=st_mock_token_xyz; Path=/")
                self.send_header("Location", f"{base_url}/sts-done")
                self.end_headers()
                return
            if self.path == "/sts-done":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(length).decode("utf-8"))
            nonce = form["_nonce"][0]
            ssec = form["ssecurity"][0]
            sn = sign_nonce(ssec, nonce)
            enc_data = form["data"][0]
            req_data = json.loads(_rc4_stream(sn).crypt(base64.b64decode(enc_data)).decode("utf-8"))
            api_path = self.path[len("/app") :] if self.path.startswith("/app") else self.path

            if api_path == "/v2/blemesh/ctl_info":
                resp_obj = {
                    "code": 0,
                    "result": {
                        "iv_index": "00000005",
                        "primary_netkey": {"key": net_key},
                        "ctl_appkey": {"key": app_key},
                    },
                }
            elif api_path == "/home/device_list":
                resp_obj = {
                    "code": 0,
                    "result": {
                        "list": [
                            {
                                "did": "900001",
                                "name": "客厅三键领普开关",
                                "model": "linp.switch.sw3b1",
                                "mac": "aa:bb:cc:11:22:33",
                                "pid": 16,
                                "pdid": 4567,
                                "spec_type": "urn:miot-spec-v2:device:switch:0000A003:linp-sw3b1:1:0000C802",
                            },
                            {"did": "900001.s2", "name": "中键", "model": "linp.switch.sw3b1", "pid": 16},
                            {"did": "900001.s3", "name": "右键", "model": "linp.switch.sw3b1", "pid": 16},
                            {
                                "did": "blt.3.es3test",
                                "name": "卧室 ES3 人在",
                                "model": "linp.sensor_occupy.es3",
                                "mac": "11:22:33:44:55:66",
                                "pid": 6,
                                "pdid": 19999,
                            },
                            {
                                "did": "123456",
                                "name": "WiFi Router",
                                "model": "xiaomi.router.be6500",
                                "localip": "192.0.2.1",
                                "pid": 0,
                            },
                        ]
                    },
                }
            elif api_path == "/v2/homeroom/gethome":
                resp_obj = {
                    "code": 0,
                    "result": {
                        "homelist": [{"id": "778899", "uid": 100012345}] if state.get("extra_home_device") else []
                    },
                }
            elif api_path == "/v2/home/home_device_list":
                resp_obj = {
                    "code": 0,
                    "result": {
                        "list": [
                            {
                                "did": "900099",
                                "name": "共享家庭开关",
                                "model": "linp.switch.q33",
                                "mac": "aa:bb:cc:44:55:66",
                                "pid": 16,
                                "pdid": 4567,
                                "spec_type": "urn:miot-spec-v2:device:switch:0000A003:linp-q33:2:0000C810",
                            }
                        ]
                        if state.get("extra_home_device")
                        else []
                    },
                }
            elif api_path == "/v2/blemesh/query_dev":
                resp_obj = {
                    "code": 0,
                    "result": {
                        "did": req_data.get("did"),
                        "mac": "AA:BB:CC:11:22:33",
                        "pdid": 4567,
                    },
                }
            elif api_path == "/v2/device/blt_get_beaconkey":
                resp_obj = {
                    "code": 0,
                    "result": {
                        "did": req_data.get("did"),
                        "beaconkey": "0123456789abcdef0123456789abcdef",
                    },
                }
            else:
                resp_obj = {"code": -1, "message": f"unknown {api_path}"}

            enc_resp = base64.b64encode(_rc4_stream(sn).crypt(json.dumps(resp_obj).encode("utf-8")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(enc_resp)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


class TestMiCloudQrExtractor(unittest.IsolatedAsyncioTestCase):
    def test_rc4_param_signing_and_response_roundtrip(self) -> None:
        ssec = base64.b64encode(b"secret16byteskey").decode("ascii")
        nonce = "MTIzNDU2NzgAAADk"
        wire, sn = encrypt_params("POST", "/v2/blemesh/ctl_info", ssec, nonce, {"data": "{}"})
        self.assertIn("rc4_hash__", wire)
        self.assertIn("signature", wire)
        expected_sig = signature(
            "POST",
            "/v2/blemesh/ctl_info",
            sn,
            {"data": wire["data"], "rc4_hash__": wire["rc4_hash__"]},
        )
        self.assertEqual(wire["signature"], expected_sig)

        plain_b64 = base64.b64encode(_rc4_stream(sn).crypt(b'{"code":0,"result":{"ok":true}}'))
        self.assertEqual(decrypt_response(sn, plain_b64)["result"]["ok"], True)

    async def test_loopback_qr_extraction_web_ui_and_hacs_flows(self) -> None:
        state: dict[str, Any] = {"confirm_on_call": 2}
        srv, base = _make_fake_mi_cloud_server(state)
        try:
            # 1. Web UI / BridgeApp QR start + pending poll + confirmed poll + import + merge preserve pri_address
            with tempfile.TemporaryDirectory() as td:
                cfg_path = Path(td) / "config.json"
                app = BridgeApp(cfg_path)
                # Pre-save the 3-gang switch with already learned pri_address=0x0040 so cloud merge preserves it
                app.store.upsert_mesh_device(
                    {
                        "did": "900001",
                        "name": "客厅三键领普开关",
                        "mac": "AA:BB:CC:11:22:33",
                        "pri_address": 0x0040,
                        "ele_num": 3,
                        "category": "switch",
                    }
                )
                loop = asyncio.get_running_loop()
                web_srv = create_web_server(app, loop, "127.0.0.1", 0)
                port = web_srv.server_address[1]
                start_web_thread(web_srv)
                try:
                    def _post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                        try:
                            conn.request(
                                "POST",
                                path,
                                body=json.dumps(payload).encode("utf-8"),
                                headers={"Content-Type": "application/json"},
                            )
                            resp = conn.getresponse()
                            self.assertEqual(resp.status, 200)
                            return json.loads(resp.read().decode("utf-8"))
                        finally:
                            conn.close()

                    orig_for_region = app.cloud_qr.start_session
                    with patch.object(
                        app.cloud_qr,
                        "start_session",
                        side_effect=lambda region="cn", **_kw: orig_for_region(
                            region, account_base=base, api_base=f"{base}/app", auto_poll=False
                        ),
                    ):
                        r_start = await asyncio.to_thread(_post, "/api/cloud/qr/start", {"region": "cn"})
                    self.assertTrue(r_start["qr_data_uri"].startswith("data:image/png;base64,"))
                    fid = r_start["flow_id"]

                    r_pending = await asyncio.to_thread(_post, "/api/cloud/qr/poll", {"flow_id": fid})
                    self.assertEqual(r_pending["state"], "pending")

                    r_done = await asyncio.to_thread(_post, "/api/cloud/qr/poll", {"flow_id": fid})
                    self.assertEqual(r_done["state"], "done")
                    self.assertTrue(r_done["summary"]["has_mesh_keys"])
                    self.assertEqual(r_done["summary"]["mesh_devices"], 1)
                    self.assertEqual(r_done["summary"]["mibeacon_devices"], 1)

                    # Verify Mesh keys loaded, anti-replay 0x7E88 assigned, and pri_address=0x0040 preserved
                    self.assertTrue(app.mesh.keys_ready)
                    self.assertEqual(app.mesh.unicast_address, 0x7E88)
                    dev_900001 = app.mesh.devices_by_did["900001"]
                    self.assertEqual(dev_900001.pri_address, 0x0040)
                    self.assertEqual(dev_900001.ele_num, 3)
                    self.assertIn("11:22:33:44:55:66", app.store.mibeacon_keys_by_mac())
                    # Ensure transient QR session wiped from memory
                    self.assertIsNone(app.cloud_qr.get_session(fid))
                finally:
                    await asyncio.to_thread(web_srv.shutdown)
                    web_srv.server_close()
                    await app.stop()

            # 2. HACS ConfigFlow (background LP polling + HTTPS QR URL + multi-home + error detail surfacing)
            saved_mods, _backend = _install_ha_stubs()
            try:
                cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
                const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
                ha_ce = sys.modules["homeassistant.config_entries"]
                confirm_ev = threading.Event()
                state["lp_calls"] = 0
                state["confirm_event"] = confirm_ev
                state["extra_home_device"] = True

                orig_start = cf_mod._QR_MANAGER.start_session
                with patch.object(
                    cf_mod._QR_MANAGER,
                    "start_session",
                    side_effect=lambda region="cn", **_kw: orig_start(
                        region, account_base=base, api_base=f"{base}/app", auto_poll=True
                    ),
                ):
                    flow = cf_mod.EspHomeXiaomiMeshConfigFlow()
                    flow.hass = _FakeHass(asyncio.get_running_loop())
                    step_qr = await flow.async_step_user(
                        {"qr_cloud_sync": True, "cloud_region": "cn", "esphome_proxy": "192.0.2.50"}
                    )
                    self.assertEqual(step_qr["type"], "form")
                    self.assertEqual(step_qr["step_id"], "cloud_qr")
                    # HACS Markdown uses the direct QR image URL (never data: URI which HA strips)
                    self.assertIn(f"{base}/qr.png", step_qr["description_placeholders"]["qr_markdown"])
                    self.assertNotIn("data:image/png;base64,", step_qr["description_placeholders"]["qr_markdown"])

                    # Background LP thread catches phone confirmation BEFORE user even clicks Submit!
                    confirm_ev.set()
                    created = await flow.async_step_cloud_qr({})
                    self.assertEqual(created["type"], "create_entry")
                    self.assertEqual(created["data"][const.CONF_NET_KEY], "00112233445566778899aabbccddeeff")
                    self.assertEqual(created["data"][const.CONF_IV_INDEX], 5)
                    # Both /home/device_list (900001) and /v2/home/home_device_list (900099) are merged!
                    dids = {d["did"] for d in created["data"][const.CONF_DEVICES]}
                    self.assertEqual(dids, {"900001", "900099"})
                    self.assertEqual(created["data"][const.CONF_MIBEACON_DEVICES][0]["mac"], "11:22:33:44:55:66")
                    self.assertEqual(created["data"][const.CONF_PROXIES][0]["host"], "192.0.2.50")

                    # Verify notificationUrl security check surfaces exact detail in HACS instead of looping pending
                    state["confirm_event"] = None
                    state["mode"] = "notification"
                    flow_err = cf_mod.EspHomeXiaomiMeshConfigFlow()
                    flow_err.hass = flow.hass
                    await flow_err.async_step_user({"qr_cloud_sync": True, "cloud_region": "cn"})
                    err_step = await flow_err.async_step_cloud_qr({})
                    self.assertEqual(err_step["errors"]["base"], "cloud_sync_failed")
                    self.assertIn("/verify-2fa", err_step["description_placeholders"]["qr_markdown"])

                    # OptionsFlow cloud_qr_sync also works end-to-end
                    state["mode"] = ""
                    state["extra_home_device"] = False
                    state["lp_calls"] = 0
                    state["confirm_on_call"] = 1
                    entry = ha_ce.ConfigEntry("e_qr", created["data"])
                    flow.hass.register_entry(entry)
                    opt = cf_mod.EspHomeXiaomiMeshConfigFlow.async_get_options_flow(entry)
                    opt.hass = flow.hass
                    opt.handler = entry.entry_id
                    opt_qr = await opt.async_step_cloud_qr_sync(None)
                    self.assertEqual(opt_qr["step_id"], "cloud_qr_sync")
                    opt_done = await opt.async_step_cloud_qr_sync({"cloud_region": "cn"})
                    self.assertEqual(opt_done["type"], "create_entry")
                    self.assertEqual(len(opt_done["data"][const.CONF_DEVICES]), 2)
                cf_mod._QR_MANAGER.clear()
            finally:
                _restore_modules(saved_mods)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
