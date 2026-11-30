"""End-to-end HTTP tests for Web UI (:18090), API CRUD, and secret redaction."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
import urllib.request
from pathlib import Path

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
            finally:
                server.shutdown()
                server.server_close()
                await app.stop()


if __name__ == "__main__":
    unittest.main()
