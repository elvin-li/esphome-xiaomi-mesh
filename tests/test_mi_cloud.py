"""Offline loopback tests for zero-gateway Mi Home QR login & BLE Mesh/MiBeacon extraction."""
from __future__ import annotations

def _load_split_part(_part: str, _g: dict) -> None:
    import pathlib as _pl
    _base = _pl.Path(_g.get("__xiaomi_mesh_dir__") or _g["__file__"]).resolve()
    if _base.is_file():
        _base = _base.parent
    _p = _base / f"{_part}.py"
    _prev = _g.get("__load_split_active__")
    _g["__load_split_active__"] = True
    try:
        exec(compile(_p.read_bytes(), str(_p), "exec"), _g)
    finally:
        if _prev is None:
            _g.pop("__load_split_active__", None)
        else:
            _g["__load_split_active__"] = _prev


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

        def do_GET(self) -> None:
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

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(length).decode("utf-8"))
            nonce = form["_nonce"][0]
            ssec = form["ssecurity"][0]
            sn = sign_nonce(ssec, nonce)
            enc_data = form["data"][0]
            req_data = json.loads(_rc4_stream(sn).crypt(base64.b64decode(enc_data)).decode("utf-8"))
            api_path = self.path[len("/app") :] if self.path.startswith("/app") else self.path

            if api_path == "/v2/blemesh/ctl_info":
                if state.get("omit_ctl_keys"):
                    resp_obj = {"code": 0, "result": {}}
                else:
                    resp_obj = {
                        "code": 0,
                        "result": {
                            "iv_index": "00000005",
                            "primary_netkey": {"id": "00", "key": net_key},
                            "ctl_appkey": {"id": "0000000000000000", "bind_id": "00", "key": app_key},
                        },
                    }
            elif api_path == "/v2/blemesh/ctl_netkey_get":
                if state.get("omit_ctl_keys"):
                    resp_obj = {"code": 0, "result": {"netkey_list": []}}
                else:
                    nk_list = [{"id": "00", "key": net_key}]
                    if state.get("secondary_net_key"):
                        nk_list.append({"id": "01", "key": state["secondary_net_key"]})
                    resp_obj = {"code": 0, "result": {"netkey_list": nk_list}}
            elif api_path == "/v2/blemesh/ctl_appkey_get":
                if state.get("omit_ctl_keys"):
                    resp_obj = {"code": 0, "result": {"appkey_list": []}}
                else:
                    ak_list = [{"id": "0000000000000000", "bind_id": "00", "key": app_key}]
                    if state.get("secondary_app_key"):
                        ak_list.append({"id": "0000000000000001", "bind_id": "01", "key": state["secondary_app_key"]})
                    resp_obj = {"code": 0, "result": {"appkey_list": ak_list}}
            elif api_path == "/home/device_list":
                dev_items = (
                    []
                    if state.get("shared_home_only")
                    else [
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
                        *(
                            [
                                {
                                    "did": "blt.3.lockd100",
                                    "name": "门锁",
                                    "model": "lumi.lock.bacn01",
                                    "mac": "f6:19:6f:8c:61:db",
                                    "pid": 6,
                                    "pdid": 1890,
                                }
                            ]
                            if state.get("include_lock")
                            else []
                        ),
                        {
                            "did": "123456",
                            "name": "WiFi Router",
                            "model": "xiaomi.router.be6500",
                            "localip": "192.0.2.1",
                            "pid": 0,
                        },
                        *(state.get("extra_dev_items") or []),
                    ]
                )
                resp_obj = {"code": 0, "result": {"list": dev_items}}
            elif api_path == "/v2/homeroom/gethome":
                if state.get("custom_homelist") is not None:
                    hl = list(state["custom_homelist"])
                elif state.get("shared_home_only"):
                    hl = [{"id": "889900", "uid": 200099999, "name": "他人共享家庭"}]
                elif state.get("extra_home_device"):
                    hl = [{"id": "778899", "uid": 100012345}]
                else:
                    hl = []
                resp_obj = {"code": 0, "result": {"homelist": hl}}
            elif api_path == "/v2/home/home_device_list":
                if state.get("shared_home_only") or state.get("extra_home_device"):
                    hlist = [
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
                else:
                    hlist = []
                resp_obj = {"code": 0, "result": {("device_info" if state.get("extra_home_device") else "list"): hlist}}
            elif api_path == "/v2/blemesh/query_dev":
                qd_res: dict[str, Any] = {
                    "did": req_data.get("did"),
                    "mac": "AA:BB:CC:11:22:33",
                    "pdid": 4567,
                }
                if state.get("secondary_net_key"):
                    qd_res["appkey_id_list"] = [{"net_id": "01", "app_id": "0000000000000001"}]
                resp_obj = {"code": 0, "result": qd_res}
            elif api_path == "/v2/device/blt_get_beaconkey":
                did_req = req_data.get("did")
                pdid_req = int(req_data.get("pdid") or 1)
                bk_val = "0123456789abcdef0123456789abcdef"
                if did_req == "blt.3.lockd100":
                    if state.get("lock_retry_real_pdid") and pdid_req == 1890:
                        bk_val = "fedcba9876543210fedcba9876543210"
                    else:
                        bk_val = "ffffffffffffffffffffffffffffffff"
                resp_obj = {
                    "code": 0,
                    "result": {
                        "did": did_req,
                        "beaconkey": bk_val,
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


_load_split_part('_test_mi_cloud_testmicloudqrextractor_1_1', globals())
_load_split_part('_test_mi_cloud_testmicloudqrextractor_2_2', globals())
class TestMiCloudQrExtractor(_TestMiCloudQrExtractorSplitMixin1, _TestMiCloudQrExtractorSplitMixin2, unittest.IsolatedAsyncioTestCase):
    pass


if __name__ == "__main__":
    unittest.main()
