"""End-to-end HTTP tests for Web UI (:18090), API CRUD, and secret redaction."""
from __future__ import annotations

import asyncio
import gzip
import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from xiaomi_mesh import __version__
from xiaomi_mesh import web_ui as web_ui_mod
from xiaomi_mesh.app import BridgeApp
from xiaomi_mesh.web_ui import create_web_server, start_web_thread


class TestWebUi(unittest.IsolatedAsyncioTestCase):
    async def test_web_ui_endpoints_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app = BridgeApp(Path(td) / "config.json")
            loop = asyncio.get_running_loop()
            server = create_web_server(app, loop, "127.0.0.1", 0)
            port = server.server_address[1]
            start_web_thread(server)
            base = f"http://127.0.0.1:{port}"

            def req(method: str, path: str, body: dict | None = None) -> tuple[int, str]:
                data = json.dumps(body).encode("utf-8") if body is not None else None
                r = urllib.request.Request(
                    base + path,
                    data=data,
                    method=method,
                    headers={"Content-Type": "application/json"} if data is not None else {},
                )
                with urllib.request.urlopen(r, timeout=5.0) as resp:
                    return resp.status, resp.read().decode("utf-8")

            try:
                code, html = await asyncio.to_thread(req, "GET", "/")
                self.assertEqual(code, 200)
                self.assertIn("ESPHome Xiaomi Mesh Bridge", html)

                # Verify pre-compressed gzip negotiation for HTML & JSON + q=0 opt-out
                def req_raw(path: str, accept_encoding: str) -> tuple[int, dict[str, str], bytes]:
                    r = urllib.request.Request(
                        base + path,
                        headers={"Accept-Encoding": accept_encoding},
                    )
                    with urllib.request.urlopen(r, timeout=5.0) as resp:
                        return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()

                g_code, g_hdrs, g_body = await asyncio.to_thread(req_raw, "/", "gzip, deflate")
                self.assertEqual(g_code, 200)
                self.assertEqual(g_hdrs.get("content-encoding"), "gzip")
                self.assertIn("Accept-Encoding", g_hdrs.get("vary", ""))
                self.assertEqual(gzip.decompress(g_body).decode("utf-8"), html)

                ng_code, ng_hdrs, ng_body = await asyncio.to_thread(req_raw, "/", "gzip;q=0, identity")
                self.assertEqual(ng_code, 200)
                self.assertIsNone(ng_hdrs.get("content-encoding"))
                self.assertEqual(ng_body.decode("utf-8"), html)

                code, body = await asyncio.to_thread(req, "POST", "/api/mesh/generate", {})
                self.assertEqual(code, 200)
                j = json.loads(body)
                self.assertEqual(len(j["network_id"]), 16)
                self.assertEqual(len(j["net_key"]), 32)
                self.assertEqual(len(j["app_key"]), 32)

                code, _ = await asyncio.to_thread(
                    req,
                    "POST",
                    "/api/mesh/devices",
                    {"name": "Kitchen Switch", "pri_address": "0x0015", "category": "switch", "ele_num": 2},
                )
                self.assertEqual(code, 200)

                # MAC-only device creation (no unicast address required!) + Learn Mode endpoints
                code, mac_resp = await asyncio.to_thread(
                    req,
                    "POST",
                    "/api/mesh/devices",
                    {"name": "Linptech Hall", "mac": "AA:BB:CC:11:22:99", "category": "switch", "ele_num": 3},
                )
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(mac_resp)["device"]["pri_address"], 0)
                self.assertEqual(json.loads(mac_resp)["device"]["mac"], "AA:BB:CC:11:22:99")

                code, ls = await asyncio.to_thread(req, "POST", "/api/mesh/learn/start", {"duration_s": 20})
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(ls)["learn"]["active"])
                code, le = await asyncio.to_thread(req, "POST", "/api/mesh/learn/stop", {})
                self.assertEqual(code, 200)
                self.assertFalse(json.loads(le)["learn"]["active"])

                # Rotate controller unicast address & test detailed control failure diagnostics
                code, rot_txt = await asyncio.to_thread(req, "POST", "/api/mesh/rotate-addr", {})
                self.assertEqual(code, 200)
                rot = json.loads(rot_txt)
                self.assertEqual(rot["unicast_address"], 0x7E88)
                self.assertEqual(rot["unicast_address_hex"], "0x7E88")

                code, ctrl_txt = await asyncio.to_thread(
                    req,
                    "POST",
                    "/api/mesh/control",
                    {"did": "mesh_0015", "siid": 2, "piid": 1, "value": True},
                )
                self.assertEqual(code, 200)
                ctrl = json.loads(ctrl_txt)
                self.assertFalse(ctrl["sent"])
                self.assertEqual(ctrl["bearer"], "none")
                self.assertIn("0x1828", ctrl["detail"])

                # Safe export omits secrets; explicit secret export includes them
                code, exp_safe = await asyncio.to_thread(req, "POST", "/api/export", {"include_secrets": False})
                self.assertEqual(code, 200)
                self.assertNotIn(app.store.config["mesh"]["net_key"], exp_safe)
                code, exp_full = await asyncio.to_thread(req, "POST", "/api/export", {"include_secrets": True})
                self.assertEqual(code, 200)
                self.assertIn(app.store.config["mesh"]["net_key"], exp_full)

                code, status_txt = await asyncio.to_thread(req, "GET", "/api/status")
                self.assertEqual(code, 200)
                st = json.loads(status_txt)
                self.assertTrue(st["mesh"]["keys_ready"])
                self.assertEqual(st["mesh"]["devices"][0]["pri_address"], 0x0015)
                self.assertEqual(st["mesh"]["next_free_address"], 0x0010)
                self.assertIn("diagnostics", st)
                self.assertIn("nearby", st["pool"])
                # Raw secrets must never leak on /api/status
                self.assertNotIn(app.store.config["mesh"]["net_key"], status_txt)
                self.assertNotIn(app.store.config["mesh"]["app_key"], status_txt)

                # Verify gzipped /api/status payload decodes to equivalent JSON
                js_code, js_hdrs, js_raw = await asyncio.to_thread(req_raw, "/api/status", "gzip")
                self.assertEqual(js_code, 200)
                self.assertEqual(js_hdrs.get("content-encoding"), "gzip")
                self.assertEqual(json.loads(gzip.decompress(js_raw).decode("utf-8"))["mesh"]["keys_ready"], True)
                self.assertEqual(js_hdrs.get("cache-control"), "no-cache")
                status_etag = js_hdrs.get("etag", "")
                self.assertTrue(status_etag.startswith('W/"'))

                # Verify /api/status & GET / ETag 304 Not Modified fast paths
                def req_if_none_match(path: str, etag: str) -> tuple[int, str]:
                    r = urllib.request.Request(base + path, headers={"If-None-Match": etag})
                    try:
                        with urllib.request.urlopen(r, timeout=5.0) as resp:
                            return resp.status, str(resp.headers.get("ETag") or "")
                    except urllib.error.HTTPError as err:
                        try:
                            return err.code, str(err.headers.get("ETag") or "")
                        finally:
                            err.close()

                st_304, st_304_etag = await asyncio.to_thread(req_if_none_match, "/api/status", status_etag)
                self.assertEqual(st_304, 304)
                self.assertEqual(st_304_etag, status_etag)

                idx_etag = g_hdrs.get("etag", "")
                self.assertTrue(idx_etag.startswith(f'W/"idx-{__version__}-'))
                idx_304, _ = await asyncio.to_thread(req_if_none_match, "/", idx_etag)
                self.assertEqual(idx_304, 304)

                # Mutation bumps rev and invalidates /api/status ETag
                code, _ = await asyncio.to_thread(req, "POST", "/api/mesh/learn/start", {"duration_s": 10})
                self.assertEqual(code, 200)
                st_200, new_etag = await asyncio.to_thread(req_if_none_match, "/api/status", status_etag)
                self.assertEqual(st_200, 200)
                self.assertNotEqual(new_etag, status_etag)

                # Dynamic __version__ injection & keyed tr[data-did] incremental DOM patching
                self.assertIn(f"v{__version__}", web_ui_mod._INDEX_HTML)
                self.assertIn(f"const APP_VER = '{__version__}';", web_ui_mod._INDEX_HTML)
                self.assertIn("tr.dataset.did = d.did;", web_ui_mod._INDEX_HTML)
                self.assertIsNotNone(web_ui_mod._INDEX_HTML_GZIP)
            finally:
                server.shutdown()
                server.server_close()
                await app.stop()


if __name__ == "__main__":
    unittest.main()
