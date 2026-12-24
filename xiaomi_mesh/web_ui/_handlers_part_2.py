from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.handlers', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_load_split_part('_handlers_post', globals())

def create_web_server(
    app: BridgeApp,
    loop: asyncio.AbstractEventLoop,
    host: str,
    port: int,
    *,
    auth_token: str | None = None,
    token_file: str | Path | None = None,
    trusted_proxies: Iterable[str] | str | None = None,
    allow_lan: bool | None = None,
    max_workers: int = _DEFAULT_MAX_WORKERS,
    max_per_peer: int = _DEFAULT_MAX_PER_PEER,
    request_timeout: float = _HEADER_TIMEOUT_S,
    request_deadline: float = _REQUEST_DEADLINE_S,
) -> ThreadingHTTPServer:
    """Create a bounded, authenticated `ThreadingHTTPServer` wired to `BridgeApp`."""
    eff_token, eff_token_path = _resolve_web_auth_token(app, auth_token, token_file=token_file)
    eff_trusted_proxies = _resolve_trusted_proxies(app, trusted_proxies)
    eff_allow_lan = _resolve_allow_lan(app, allow_lan)
    eff_req_timeout = max(0.2, float(request_timeout))
    eff_req_deadline = max(0.2, float(request_deadline))

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = eff_req_timeout
        _req_deadline: float = 0.0

        def setup(self) -> None:
            self.timeout = eff_req_timeout
            try:
                self.request.settimeout(eff_req_timeout)
            except OSError:
                pass
            super().setup()

        def handle_one_request(self) -> None:
            self._req_deadline = time.monotonic() + eff_req_deadline
            try:
                self.connection.settimeout(min(eff_req_timeout, eff_req_deadline))
            except OSError:
                pass
            try:
                super().handle_one_request()
            except (TimeoutError, socket.timeout):
                self.close_connection = True
                try:
                    self._send_json(408, {"error": "request timeout"})
                except OSError:
                    pass

        def _apply_deadline_timeout(self) -> float:
            rem = self._req_deadline - time.monotonic()
            if rem <= 0.0:
                raise TimeoutError("request deadline exceeded")
            sock_tmo = min(eff_req_timeout, max(0.05, rem))
            try:
                self.connection.settimeout(sock_tmo)
            except OSError:
                pass
            return rem

        def _extract_presented_token(self) -> str:
            auth_hdr = str(self.headers.get("Authorization") or "").strip()
            if auth_hdr.lower().startswith("bearer "):
                return auth_hdr[7:].strip()
            hdr_tok = str(self.headers.get("X-EXM-Token") or "").strip()
            if hdr_tok:
                return hdr_tok
            return ""

        def _extract_session_cookie(self) -> str:
            raw_cookie = str(self.headers.get("Cookie") or "").strip()
            if not raw_cookie:
                return ""
            jar = SimpleCookie()
            try:
                jar.load(raw_cookie)
            except Exception:
                return ""
            morsel = jar.get(_SESSION_COOKIE_NAME)
            return str(morsel.value).strip() if morsel is not None else ""

        def _is_authenticated(self) -> bool:
            presented = self._extract_presented_token()
            if presented and hmac.compare_digest(presented, self.server.auth_token):  # type: ignore[attr-defined]
                return True
            sess_tok = self._extract_session_cookie()
            if sess_tok and self.server.validate_session(sess_tok):  # type: ignore[attr-defined]
                return True
            peer_ip = str(self.client_address[0]) if self.client_address else ""
            ingress_path = str(self.headers.get("X-Ingress-Path") or "").strip()
            return bool(self.server.is_trusted_ingress_request(peer_ip, ingress_path))  # type: ignore[attr-defined]

        def _require_auth(self) -> bool:
            if self._is_authenticated():
                return True
            self._send_json(401, {"error": "authentication required"})
            return False

        def log_message(self, fmt: str, *args: object) -> None:
            _LOGGER.debug("web: " + fmt, *args)

        def _send_bytes(
            self,
            code: int,
            content_type: str,
            raw: bytes,
            *,
            gzip_bytes: bytes | None = None,
            compress_threshold: int = 1024,
            compress: bool = True,
            etag: str = "",
            cache_control: str = "no-store",
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            body = raw
            encoded_gzip = False
            if compress and _accepts_gzip(str(self.headers.get("Accept-Encoding") or "")):
                if gzip_bytes is not None:
                    body = gzip_bytes
                    encoded_gzip = True
                elif len(raw) >= compress_threshold:
                    compressed = gzip.compress(raw, compresslevel=5)
                    if len(compressed) < len(raw):
                        body = compressed
                        encoded_gzip = True
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if compress:
                self.send_header("Vary", "Accept-Encoding")
            if encoded_gzip:
                self.send_header("Content-Encoding", "gzip")
            if etag:
                self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if extra_headers:
                for hk, hv in extra_headers.items():
                    self.send_header(hk, hv)
            if code >= 400:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            self.wfile.write(body)

        def _send_not_modified(self, etag: str) -> None:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()

        def _send_json(
            self,
            code: int,
            obj: dict,
            *,
            etag: str = "",
            cache_control: str = "no-store",
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._send_bytes(
                code,
                "application/json; charset=utf-8",
                raw,
                etag=etag,
                cache_control=cache_control,
                extra_headers=extra_headers,
            )

        def _send_index_html(self) -> None:
            gz, etag = _get_index_gzip_and_etag()
            if _etag_matches(str(self.headers.get("If-None-Match") or ""), etag):
                self._send_not_modified(etag)
                return
            if _accepts_gzip(str(self.headers.get("Accept-Encoding") or "")):
                self._send_bytes(
                    200,
                    "text/html; charset=utf-8",
                    b"",
                    gzip_bytes=gz,
                    etag=etag,
                    cache_control="no-cache",
                )
            else:
                self._send_bytes(
                    200,
                    "text/html; charset=utf-8",
                    _INDEX_HTML.encode("utf-8"),
                    etag=etag,
                    cache_control="no-cache",
                )

        def _check_mutation_security(self) -> bool:
            """Guard state-changing POST/DELETE endpoints against browser CSRF attacks."""
            ctype = str(self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._send_json(415, {"error": "Content-Type must be application/json"})
                return False
            sec_site = str(self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sec_site and sec_site not in ("same-origin", "same-site", "none"):
                self._send_json(403, {"error": "cross-site request blocked"})
                return False
            origin = str(self.headers.get("Origin") or "").strip()
            if origin:
                allowed_hosts = [str(self.headers.get("Host") or "").strip()]
                peer_ip = str(self.client_address[0]) if self.client_address else ""
                if self.server.is_trusted_proxy_peer(peer_ip):  # type: ignore[attr-defined]
                    xfh = str(self.headers.get("X-Forwarded-Host") or "").strip()
                    if xfh:
                        allowed_hosts.append(xfh)
                if not any(h and _origin_matches_host(origin, h) for h in allowed_hosts):
                    self._send_json(403, {"error": "cross-origin request blocked"})
                    return False
            return True

        def _read_chunked_body(self) -> bytes:
            out = bytearray()
            while True:
                self._apply_deadline_timeout()
                line = self.rfile.readline(128)
                if not line:
                    raise ValueError("unexpected EOF in chunked body")
                size_str = line.split(b";", 1)[0].strip()
                try:
                    chunk_len = int(size_str, 16)
                except ValueError as exc:
                    raise ValueError("invalid chunked transfer size") from exc
                if chunk_len < 0 or len(out) + chunk_len > _MAX_BODY_BYTES:
                    raise ValueError("request body too large")
                if chunk_len == 0:
                    # Consume trailing CRLF / trailer headers up to empty line (capped at 16 lines)
                    for _ in range(16):
                        self._apply_deadline_timeout()
                        trailer = self.rfile.readline(1024)
                        if not trailer or trailer in (b"\r\n", b"\n"):
                            break
                    else:
                        raise ValueError("too many chunked trailers")
                    break
                remaining = chunk_len
                while remaining > 0:
                    self._apply_deadline_timeout()
                    part = self.rfile.read(min(remaining, _CHUNK_READ_SIZE))
                    if not part:
                        raise ValueError("truncated chunked body")
                    out.extend(part)
                    remaining -= len(part)
                self._apply_deadline_timeout()
                crlf = self.rfile.readline(4)
                if crlf not in (b"\r\n", b"\n"):
                    raise ValueError("malformed chunked terminator")
            return bytes(out)

        def _read_json(self) -> dict:
            te = str(self.headers.get("Transfer-Encoding") or "").lower()
            if "chunked" in te:
                raw = self._read_chunked_body() or b"{}"
            else:
                clen_raw = self.headers.get("Content-Length")
                if clen_raw is None or not clen_raw.strip():
                    raw = b"{}"
                else:
                    clen = int(clen_raw)
                    if clen < 0 or clen > _MAX_BODY_BYTES:
                        raise ValueError("request body too large")
                    if clen == 0:
                        raw = b"{}"
                    else:
                        buf = bytearray()
                        remaining = clen
                        while remaining > 0:
                            self._apply_deadline_timeout()
                            part = self.rfile.read(min(remaining, _CHUNK_READ_SIZE))
                            if not part:
                                raise ValueError("truncated request body")
                            buf.extend(part)
                            remaining -= len(part)
                        raw = bytes(buf)
            obj = json.loads(raw.decode("utf-8"))
            if not isinstance(obj, dict):
                raise ValueError("expected JSON object")
            return obj

        def do_GET(self) -> None:
            path = _normalize_req_path(self.path)
            try:
                if path in ("/", "/index.html"):
                    self._send_index_html()
                    return
                if path.startswith("/api/"):
                    if not self._require_auth():
                        return
                if path == "/api/export":
                    self._send_json(405, {"error": "GET export is disabled; use authenticated POST /api/export"})
                    return
                if path == "/api/status":
                    inm = str(self.headers.get("If-None-Match") or "")
                    etag, raw = _call_in_loop(loop, lambda: app.status_payload(inm))
                    if raw is None:
                        self._send_not_modified(etag)
                    else:
                        gz_status: bytes | None = None
                        if _accepts_gzip(str(self.headers.get("Accept-Encoding") or "")) and len(raw) >= 1024:
                            global _STATUS_GZIP_CACHE
                            with _STATUS_GZIP_LOCK:
                                cached_st = _STATUS_GZIP_CACHE
                                if cached_st is not None and cached_st[0] == etag:
                                    gz_status = cached_st[1]
                            if gz_status is None:
                                comp = gzip.compress(raw, compresslevel=5)
                                if len(comp) < len(raw):
                                    gz_status = comp
                                    with _STATUS_GZIP_LOCK:
                                        _STATUS_GZIP_CACHE = (etag, comp)
                        self._send_bytes(
                            200,
                            "application/json; charset=utf-8",
                            raw,
                            gzip_bytes=gz_status,
                            etag=etag,
                            cache_control="no-cache",
                        )
                    return
                if path == "/api/events":
                    handle_sse_stream(
                        self,
                        app,
                        loop,
                        call_in_loop=_call_in_loop,
                        run_coro_sync=_run_coro_sync,
                        send_json_error=self._send_json,
                    )
                    return
                if path == "/api/discover/esphome":
                    devices = app.discover_esphome(timeout=1.8)
                    self._send_json(200, {"devices": devices})
                    return
                if path == "/api/deploy/xiaomi_mesh_adv.zip":
                    qs = parse_qs(urlparse(self.path).query)
                    params = {k: vals[0] for k, vals in qs.items() if vals}
                    zip_bytes = self._build_adv_zip(params, allow_secrets=False)
                    self._send_bytes(
                        200,
                        "application/zip",
                        zip_bytes,
                        compress=False,
                        extra_headers={"Content-Disposition": 'attachment; filename="xiaomi_mesh_adv.zip"'},
                    )
                    return
                self._send_json(404, {"error": "not found"})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True
            except Exception as exc:
                _LOGGER.debug("GET %s error: %s", path, exc)
                self._send_json(500, {"error": str(exc)})

        @staticmethod
        def _build_adv_zip(params: dict[str, Any], *, allow_secrets: bool) -> bytes:
            node_name = str(params.get("node_name") or "xiaomi-mesh-adv-proxy") or "xiaomi-mesh-adv-proxy"
            yaml_content = ""
            if _parse_bool(params.get("include_yaml"), default=allow_secrets):
                yaml_res = deploy_gen.generate_esphome_adv_yaml(
                    board_profile=str(params.get("board_profile") or "esp32dev"),
                    node_name=node_name,
                    friendly_name=str(params.get("friendly_name") or "Xiaomi Mesh ADV Proxy"),
                    mode=str(params.get("mode") or "full"),
                    source_mode=str(params.get("source_mode") or "local"),
                    api_syntax=str(params.get("api_syntax") or "actions"),
                    wifi_ssid=str(params.get("wifi_ssid") or ""),
                    wifi_password=str(params.get("wifi_password") or "") if allow_secrets else "",
                    api_key=str(params.get("api_key") or "") if allow_secrets else "",
                    ota_password=str(params.get("ota_password") or "") if allow_secrets else "",
                    tx_duration_ms=_parse_int_field(params.get("tx_duration_ms"), 120),
                    repeat_count=_parse_int_field(params.get("repeat_count"), 1),
                    active_scan=_parse_bool(params.get("active_scan", True), default=True),
                )
                yaml_content = str(yaml_res.get("yaml") or "")
            return deploy_gen.build_offline_component_zip(
                yaml_content=yaml_content,
                node_name=node_name,
            )

        def do_POST(self) -> None:
            _dispatch_web_post(self, app, loop)

        def do_DELETE(self) -> None:
            if not self._check_mutation_security():
                return
            path = _normalize_req_path(self.path)
            if path.startswith("/api/") and not self._require_auth():
                return
            try:
                body = self._read_json()
                if path == "/api/proxies":
                    _call_in_loop(
                        loop,
                        lambda: app.store.remove_proxy(
                            str(body.get("host") or ""),
                            _parse_int_field(body.get("port"), 6053) or 6053,
                        ),
                    )
                    _run_coro_sync(loop, app.reload_proxies())
                    self._send_json(200, {"ok": True})
                    return
                if path == "/api/mesh/devices":
                    did = str(body.get("did") or "").strip()

                    def _del_mesh() -> None:
                        dev_obj = app.mesh.devices_by_did.get(did)
                        dev_mac = dev_obj.mac if dev_obj is not None else ""
                        app.mqtt.unregister_mesh_device(did)
                        app.self_healer.forget_device(did=did, mac=dev_mac)
                        app._unreachable_dids.discard(did)
                        app._cmd_verifier.cancel(did)
                        app._last_tx_meta.pop(did, None)
                        app.store.remove_mesh_device(did)
                        app.mesh.remove_device(did)
                        app._save_mesh_state(fsync=False)
                        app.reload_mesh_config()

                    _call_in_loop(loop, _del_mesh)
                    self._send_json(200, {"ok": True})
                    return
                if path == "/api/mibeacon/devices":
                    raw_mac = str(body.get("mac") or "")

                    def _del_mb() -> None:
                        norm = normalize_mac(raw_mac)
                        if norm:
                            existing = app.store.mibeacon_keys_by_mac().get(norm)
                            did = str(existing.get("did")) if existing and existing.get("did") else f"ble_{norm.replace(':', '').lower()}"
                            app.mqtt.unregister_mibeacon_device(did)
                            app.discard_mibeacon_state(norm)
                        app.store.remove_mibeacon_device(raw_mac)
                        if norm:
                            app.store.suppress_mibeacon_mac(norm)
                        app.bump_rev()

                    _call_in_loop(loop, _del_mb)
                    self._send_json(200, {"ok": True})
                    return
                if path == "/api/mesh/gateways":
                    key = str(body.get("ip") or body.get("did") or "").strip()
                    removed = _call_in_loop(loop, lambda: app.remove_mesh_gateway(key))
                    self._send_json(200, {"ok": True, "removed": bool(removed)})
                    return
                self._send_json(404, {"error": "not found"})
            except (TimeoutError, socket.timeout):
                self.close_connection = True
                self._send_json(408, {"error": "request timeout"})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})

    server = _BoundedThreadingHTTPServer(
        (host, port),
        Handler,
        max_workers=max_workers,
        max_per_peer=max_per_peer,
        request_timeout=eff_req_timeout,
        auth_token=eff_token,
        auth_token_path=eff_token_path,
        trusted_proxies=eff_trusted_proxies,
        allow_lan=eff_allow_lan,
    )
    server.daemon_threads = True
    server._sse_shutdown_evt = threading.Event()  # type: ignore[attr-defined]
    return server
