from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_mi_cloud', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestMiCloudQrExtractorSplitMixin2:
    __slots__ = ()

    async def test_qr_sharded_hosts_sts_cookies_transient_lp_and_nested_keys(self) -> None:
        """Verify SSRF host checks, STS cookie ranking, cUserId, LP disconnect survival, nested keys & cancel."""
        import http.cookiejar
        import ssl

        from xiaomi_mesh.mi_cloud import (
            CloudRegionEndpoints,
            MiCloudError,
            MiCloudQrManager,
            _collect_key_map,
            _extract_ctl_key,
            _same_key_id,
            _unwrap_qdev,
            validate_cloud_url,
        )

        # 1. Sharded Xiaomi domains allowed; untrusted/credentials/non-HTTPS/IPs blocked
        for ok in (
            "https://account.xiaomi.com/pass/qr/login",
            "https://lp.account.xiaomi.com/lp/s",
            "https://c3.lp.account.xiaomi.com/lp/s?id=1",
            "https://ak.lp.account.xiaomi.com/lp/s?id=2",
            "https://c3.account.xiaomi.com/longPolling/login",
            "https://de.sts.api.io.mi.com/sts",
            "https://c.id.mi.com/auth",
        ):
            with self.subTest(ok=ok):
                self.assertTrue(validate_cloud_url(ok).startswith("https://"))

        for bad in (
            "http://account.xiaomi.com/longPolling/loginUrl",
            "https://evil.example/steal",
            "https://evilaccount.xiaomi.com/x",
            "https://account.xiaomi.com.evil.com/x",
            "https://.account.xiaomi.com/x",
            "https://c3..account.xiaomi.com/x",
            "https://-c3.lp.account.xiaomi.com/x",
            "https://account.xiaomi.com./x",
            "https://c3.lp.account.xiaomi.com:8443/lp",
            "https://127.0.0.1/ssrf",
            "https://user:pass@account.xiaomi.com/x",
            # FDS object storage is restricted to QR image fetches in Rust, never general API/STS URLs.
            "https://cnbj1.fds.api.xiaomi.com/qr.png",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(MiCloudError):
                    validate_cloud_url(bad)

        # 2. Nested/flat Mesh key helpers & decimal vs hex key IDs
        self.assertTrue(_same_key_id("16", "0x10"))
        self.assertFalse(_same_key_id("16", "0x16"))
        nk = "aa" * 16
        ak = "bb" * 16
        dk = "cc" * 16
        self.assertEqual(
            _extract_ctl_key({"primary_netkey": nk}, "primary_netkey", ("net_key",), ("net_keys",)),
            nk,
        )
        self.assertEqual(
            _extract_ctl_key({"net_key": {"netkey": nk}}, "primary_netkey", ("net_key",), ("net_keys",)),
            nk,
        )
        self.assertEqual(
            _extract_ctl_key({"netkey_list": [{"net_key": nk}]}, "primary_netkey", ("net_key",), ("netkey_list",)),
            nk,
        )
        km = _collect_key_map([{"netkey_id": 16, "net_key": nk}], bind_field="bind_id")
        self.assertEqual(km["16"][0], nk)
        self.assertEqual(
            _unwrap_qdev({"list": [{"did": "1", "dev_key": {"key": dk}}, {"did": "2", "dev_key": ak}]}, "1")["dev_key"],
            {"key": dk},
        )
        self.assertEqual(_unwrap_qdev({"dev_info": {"dev_key": dk}}, "1")["dev_key"], dk)

        # 3. Real HTTP server testing STS EXPIRED/yetAnotherServiceToken + api.io preference,
        # cUserId-only cookie, >5 transient LP errors, untrusted redirect blocking, and /api/cloud/qr/cancel
        ssecurity_b64 = base64.b64encode(b"0123456789abcdef").decode("ascii")
        recorded_cookies: list[str] = []
        lp_attempts = 0
        sts_mode = "prefer_yast"

        class _HardeningHandler(BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def do_GET(self) -> None:
                nonlocal lp_attempts
                base_url = f"http://127.0.0.1:{self.server.server_port}"
                if self.path.startswith("/longPolling/loginUrl"):
                    body = {
                        "code": 0,
                        "qr": f"{base_url}/qr.png",
                        "loginUrl": f"{base_url}/confirm",
                        "lp": f"{base_url}/lp/poll",
                    }
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(("&&&START&&&" + json.dumps(body)).encode("utf-8"))
                    return
                if self.path == "/qr.png":
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.end_headers()
                    self.wfile.write(_FAKE_PNG)
                    return
                if self.path.startswith("/lp/"):
                    lp_attempts += 1
                    if lp_attempts <= 3:
                        # Close socket immediately -> RemoteDisconnected in urllib!
                        self.connection.close()
                        return
                    if lp_attempts <= 5:
                        self.send_response(504)
                        self.end_headers()
                        return
                    if lp_attempts == 6:
                        self.send_response(408)
                        self.end_headers()
                        return
                    body = {
                        "code": 0,
                        "cUserId": "cuid_only_99",
                        "ssecurity": ssecurity_b64,
                        "location": f"{base_url}/sts?mode={sts_mode}",
                    }
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(("&&&START&&&" + json.dumps(body)).encode("utf-8"))
                    return
                if self.path.startswith("/sts"):
                    if "mode=evil" in self.path:
                        self.send_response(302)
                        self.send_header("Set-Cookie", "serviceToken=leaked_tok; Path=/")
                        self.send_header("Location", "https://evil.example/steal")
                        self.end_headers()
                        return
                    self.send_response(302)
                    self.send_header("Set-Cookie", "serviceToken=EXPIRED; Path=/")
                    self.send_header("Set-Cookie", "yetAnotherServiceToken=yast_good_token; Path=/")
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
                recorded_cookies.append(str(self.headers.get("Cookie") or ""))
                length = int(self.headers.get("Content-Length") or 0)
                form = parse_qs(self.rfile.read(length).decode("utf-8"))
                sn = sign_nonce(form["ssecurity"][0], form["_nonce"][0])
                api_path = self.path[len("/app") :] if self.path.startswith("/app") else self.path
                if api_path == "/v2/blemesh/ctl_info":
                    resp_obj: dict[str, Any] = {
                        "code": 0,
                        "result": {
                            "iv_index": "00000002",
                            "primary_netkey": nk,
                            "ctl_appkey": {"app_key": ak, "id": "0"},
                        },
                    }
                elif api_path == "/home/device_list":
                    resp_obj = {
                        "code": 0,
                        "result": {
                            "list": [
                                {
                                    "did": "910001",
                                    "name": "Nested Key Switch",
                                    "model": "linp.switch.sw1",
                                    "mac": "AA:BB:CC:DD:EE:01",
                                    "pid": "21",
                                }
                            ]
                        },
                    }
                elif api_path == "/v2/homeroom/gethome":
                    resp_obj = {"code": 0, "result": {"homelist": []}}
                elif api_path == "/v2/blemesh/query_dev":
                    resp_obj = {"code": 0, "result": {"dev_info": {"pri_address": 32, "dev_key": {"key": dk}}}}
                else:
                    resp_obj = {"code": 0, "result": {}}
                enc = base64.b64encode(_rc4_stream(sn).crypt(json.dumps(resp_obj).encode("utf-8")))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(enc)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _HardeningHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            mgr = MiCloudQrManager()
            sess = mgr.start_session("cn", account_base=base, api_base=f"{base}/app", auto_poll=True)
            res: dict[str, Any] = {"state": "pending"}
            for _ in range(30):
                res = await asyncio.to_thread(mgr.poll_and_extract, sess.flow_id, poll_timeout=1.0)
                if res.get("state") != "pending":
                    break
            self.assertEqual(res["state"], "done")
            self.assertGreaterEqual(lp_attempts, 7)
            self.assertEqual(res["bundle"]["mesh"]["net_key"], nk)
            self.assertEqual(res["bundle"]["mesh"]["app_key"], ak)
            self.assertEqual(res["bundle"]["mesh"]["devices"][0]["dev_key"], dk)
            # Cookie carries yetAnotherServiceToken + cUserId (never userId=cuid_only_99)
            self.assertTrue(any("yetAnotherServiceToken=yast_good_token" in c for c in recorded_cookies))
            self.assertTrue(any("cUserId=cuid_only_99" in c and "userId=" not in c for c in recorded_cookies))

            # STS untrusted redirect rejected
            sts_mode = "evil"
            with self.assertRaises(MiCloudError):
                mgr._finish_sts(
                    f"{base}/sts?mode=evil",
                    "ua",
                    allowed_origins=frozenset({("http", "127.0.0.1", srv.server_address[1])}),
                )

            # Cookie jar domain preference: api.io.mi.com overrides stale account.xiaomi.com cookie
            cj = http.cookiejar.CookieJar()
            for dom, val in ((".account.xiaomi.com", "stale_account_st"), (".api.io.mi.com", "fresh_api_st")):
                cj.set_cookie(
                    http.cookiejar.Cookie(
                        version=0, name="serviceToken", value=val, port=None, port_specified=False,
                        domain=dom, domain_specified=True, domain_initial_dot=True,
                        path="/", path_specified=True, secure=True, expires=None,
                        discard=True, comment=None, comment_url=None, rest={},
                    )
                )
            from xiaomi_mesh.mi_cloud import _pick_best_service_token
            self.assertEqual(_pick_best_service_token(cj, [], ("api.io.mi.com",)), "fresh_api_st")

            # _is_timeout_exc recognizes ssl.SSLError('The read operation timed out')
            from xiaomi_mesh.mi_cloud import _is_timeout_exc
            self.assertTrue(_is_timeout_exc(ssl.SSLError("The read operation timed out")))

            # Web UI /api/cloud/qr/cancel endpoint cancels flow
            with tempfile.TemporaryDirectory() as td:
                app = BridgeApp(Path(td) / "config.json")
                orig_s = app.cloud_qr.start_session
                app.cloud_qr.start_session = lambda region="cn", **_kw: orig_s(  # type: ignore[method-assign]
                    region, account_base=base, api_base=f"{base}/app", auto_poll=False
                )
                loop = asyncio.get_running_loop()
                web_srv = create_web_server(app, loop, "127.0.0.1", 0)
                wport = web_srv.server_address[1]
                start_web_thread(web_srv)
                try:
                    def _wpost(path: str, payload: dict[str, Any]) -> dict[str, Any]:
                        conn = http.client.HTTPConnection("127.0.0.1", wport, timeout=5.0)
                        try:
                            conn.request(
                                "POST",
                                path,
                                body=json.dumps(payload).encode("utf-8"),
                                headers={
                                    "Content-Type": "application/json",
                                    "Authorization": f"Bearer {web_srv.auth_token}",
                                },
                            )
                            r = conn.getresponse()
                            self.assertEqual(r.status, 200)
                            return json.loads(r.read().decode("utf-8"))
                        finally:
                            conn.close()

                    started = await asyncio.to_thread(_wpost, "/api/cloud/qr/start", {"region": "cn"})
                    cfid = started["flow_id"]
                    self.assertIsNotNone(app.cloud_qr.get_session(cfid))
                    cancelled = await asyncio.to_thread(_wpost, "/api/cloud/qr/cancel", {"flow_id": cfid})
                    self.assertTrue(cancelled["ok"])
                    self.assertIsNone(app.cloud_qr.get_session(cfid))
                finally:
                    await asyncio.to_thread(web_srv.shutdown)
                    web_srv.server_close()
                    await app.stop()

            # Ensure CloudRegionEndpoints helper reference stays intact
            self.assertEqual(CloudRegionEndpoints.for_region("cn").api_base, "https://api.io.mi.com/app")
            mgr.clear()
        finally:
            srv.shutdown()
            srv.server_close()
