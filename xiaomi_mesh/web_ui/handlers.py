"""HTTP/1.1 keep-alive request handlers & REST API routing for the Web UI."""
from __future__ import annotations

import asyncio
import concurrent.futures
import gzip
import inspect
import json
import logging
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

from .. import deploy_gen
from ..key_store import normalize_mac, parse_address
from ..mesh_crypto import is_group_address
from .sse import handle_sse_stream
from .template import _INDEX_HTML, _get_index_gzip_and_etag

if TYPE_CHECKING:
    from ..app import BridgeApp

_LOGGER = logging.getLogger(__name__)
_MAX_BODY_BYTES = 256 * 1024
_STATUS_GZIP_LOCK = threading.Lock()
_STATUS_GZIP_CACHE: tuple[str, bytes] | None = None


def _etag_matches(header_val: str, etag: str) -> bool:
    if not header_val or not etag:
        return False
    norm = etag.removeprefix("W/").strip()
    for part in header_val.split(","):
        tok = part.strip()
        if tok == "*" or tok == etag or tok.removeprefix("W/").strip() == norm:
            return True
    return False


def _accepts_gzip(accept_encoding: str) -> bool:
    for part in accept_encoding.lower().split(","):
        tokens = [t.strip() for t in part.split(";")]
        if not tokens or tokens[0] != "gzip":
            continue
        for param in tokens[1:]:
            if param.startswith("q="):
                try:
                    return float(param[2:].strip()) > 0.0
                except ValueError:
                    return False
        return True
    return False


def _run_coro_sync(loop: asyncio.AbstractEventLoop, coro: Any, timeout: float = 10.0) -> Any:
    try:
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
    except BaseException:
        if asyncio.iscoroutine(coro):
            coro.close()
        raise
    try:
        return fut.result(timeout=timeout)
    except BaseException:
        fut.cancel()
        raise


def _call_in_loop(loop: asyncio.AbstractEventLoop, fn: Callable[[], Any], timeout: float = 10.0) -> Any:
    """Execute a synchronous callable on the asyncio event loop thread for lock-free thread safety."""
    if not loop.is_running():
        return fn()
    fut: concurrent.futures.Future[Any] = concurrent.futures.Future()

    def _runner() -> None:
        if fut.cancelled():
            return
        try:
            fut.set_result(fn())
        except BaseException as exc:
            fut.set_exception(exc)

    loop.call_soon_threadsafe(_runner)
    try:
        return fut.result(timeout=timeout)
    except BaseException:
        fut.cancel()
        raise


def _invoke_app_method(
    loop: asyncio.AbstractEventLoop,
    fn: Callable[..., Any],
    *args: Any,
    timeout: float = 15.0,
    **kwargs: Any,
) -> Any:
    """Invoke a sync or async BridgeApp method safely from a worker HTTP thread."""
    if inspect.iscoroutinefunction(fn):
        return _run_coro_sync(loop, fn(*args, **kwargs), timeout=timeout)
    res = _call_in_loop(loop, lambda: fn(*args, **kwargs), timeout=timeout)
    if inspect.isawaitable(res):
        return _run_coro_sync(loop, res, timeout=timeout)
    return res


def _normalize_req_path(raw_path: str) -> str:
    path = raw_path.split("?", 1)[0]
    while "//" in path:
        path = path.replace("//", "/")
    if path.startswith("/api/hassio_ingress/"):
        parts = path.split("/", 4)
        path = "/" + parts[4] if len(parts) > 4 else "/"
    elif "/api/" in path:
        # Handle reverse-proxy prefixes that do not strip the mount path
        path = path[path.rfind("/api/") :]
    return path or "/"


def _origin_matches_host(origin: str, host_header: str) -> bool:
    if not origin or not host_header:
        return True
    parsed = urlparse(origin)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    orig_host = parsed.netloc.lower()
    req_host = host_header.split(",", 1)[0].strip().lower()
    if orig_host == req_host:
        return True
    # Also tolerate default port elision (e.g. :80 / :443)
    return (parsed.scheme == "http" and f"{orig_host}:80" == req_host) or (
        parsed.scheme == "https" and f"{orig_host}:443" == req_host
    )


def _parse_bool(raw: Any, *, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def create_web_server(app: BridgeApp, loop: asyncio.AbstractEventLoop, host: str, port: int) -> ThreadingHTTPServer:
    """Create a `ThreadingHTTPServer` wired to `BridgeApp`."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 30.0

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

        def _send_json(self, code: int, obj: dict, *, etag: str = "", cache_control: str = "no-store") -> None:
            raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._send_bytes(
                code,
                "application/json; charset=utf-8",
                raw,
                etag=etag,
                cache_control=cache_control,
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
                allowed_hosts = [
                    str(self.headers.get("Host") or "").strip(),
                    str(self.headers.get("X-Forwarded-Host") or "").strip(),
                ]
                if not any(h and _origin_matches_host(origin, h) for h in allowed_hosts):
                    self._send_json(403, {"error": "cross-origin request blocked"})
                    return False
            return True

        def _read_chunked_body(self) -> bytes:
            out = bytearray()
            deadline = time.monotonic() + 30.0
            while True:
                if time.monotonic() > deadline:
                    raise TimeoutError("chunked body read timeout")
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
                        trailer = self.rfile.readline(1024)
                        if not trailer or trailer in (b"\r\n", b"\n"):
                            break
                    else:
                        raise ValueError("too many chunked trailers")
                    break
                chunk = self.rfile.read(chunk_len)
                if len(chunk) != chunk_len:
                    raise ValueError("truncated chunked body")
                out.extend(chunk)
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
                    raw = self.rfile.read(clen) if clen else b"{}"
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
                    node_name = str((qs.get("node_name") or ["xiaomi-mesh-adv-proxy"])[0] or "xiaomi-mesh-adv-proxy")
                    yaml_content = ""
                    if _parse_bool((qs.get("include_yaml") or [""])[0], default=False):
                        yaml_res = deploy_gen.generate_esphome_adv_yaml(
                            board_profile=str((qs.get("board_profile") or ["esp32dev"])[0]),
                            node_name=node_name,
                            friendly_name=str((qs.get("friendly_name") or ["Xiaomi Mesh ADV Proxy"])[0]),
                            mode=str((qs.get("mode") or ["full"])[0]),
                            source_mode=str((qs.get("source_mode") or ["offline_local"])[0]),
                            api_syntax=str((qs.get("api_syntax") or ["actions"])[0]),
                            api_key=str((qs.get("api_key") or [""])[0]),
                            tx_duration_ms=int((qs.get("tx_duration_ms") or ["120"])[0]),
                            repeat_count=int((qs.get("repeat_count") or ["1"])[0]),
                            active_scan=_parse_bool((qs.get("active_scan") or ["true"])[0], default=True),
                        )
                        yaml_content = str(yaml_res.get("yaml") or "")
                    zip_bytes = deploy_gen.build_offline_component_zip(
                        yaml_content=yaml_content,
                        node_name=node_name,
                    )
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

        def do_POST(self) -> None:
            if not self._check_mutation_security():
                return
            path = _normalize_req_path(self.path)
            try:
                body = self._read_json()
                if path == "/api/proxies":
                    def _upsert_proxy() -> dict:
                        return app.store.upsert_proxy(
                            str(body.get("host") or ""),
                            int(body.get("port") or 6053),
                            noise_psk=str(body.get("noise_psk") or ""),
                            name=str(body.get("name") or ""),
                            enabled=bool(body.get("enabled", True)),
                            room=str(body["room"]) if "room" in body else None,
                        )

                    entry = _call_in_loop(loop, _upsert_proxy)
                    _run_coro_sync(loop, app.reload_proxies())
                    self._send_json(
                        200,
                        {"ok": True, "host": entry["host"], "port": entry["port"], "room": entry.get("room", "")},
                    )
                    return
                if path == "/api/discovery/options":
                    def _update_disc_opts() -> dict:
                        opts = app.store.set_discovery_options(
                            auto_assign_room=(
                                _parse_bool(body["auto_assign_room"])
                                if "auto_assign_room" in body
                                else None
                            ),
                            auto_discover_ble=(
                                _parse_bool(body["auto_discover_ble"])
                                if "auto_discover_ble" in body
                                else None
                            ),
                            auto_self_heal=(
                                _parse_bool(body["auto_self_heal"])
                                if "auto_self_heal" in body
                                else None
                            ),
                        )
                        if opts.get("auto_self_heal"):
                            app._ensure_self_heal_watchdog()
                        assigned = 0
                        if _parse_bool(body.get("run_assign", False), default=False):
                            assigned = app.auto_assign_rooms()
                        app.bump_rev()
                        return {"ok": True, **opts, "assigned_rooms": assigned}

                    self._send_json(200, _call_in_loop(loop, _update_disc_opts))
                    return
                if path == "/api/mesh/self-heal":
                    heal_res = _invoke_app_method(
                        loop,
                        app.async_run_self_heal,
                        target_mac=str(body.get("mac") or ""),
                        pb_gatt=_parse_bool(body.get("pb_gatt", False), default=False),
                        force=True,
                        timeout=25.0,
                    )
                    self._send_json(200, dict(heal_res))
                    return
                if path == "/api/mesh/gateways":
                    gw_entry = _call_in_loop(
                        loop,
                        lambda: app.upsert_mesh_gateway(
                            str(body.get("ip") or body.get("host") or ""),
                            str(body.get("token") or ""),
                            name=str(body.get("name") or ""),
                            did=str(body.get("did") or ""),
                            model=str(body.get("model") or ""),
                            enabled=_parse_bool(body.get("enabled", True), default=True),
                        ),
                    )
                    self._send_json(200, {"ok": True, "gateway": gw_entry})
                    return
                if path == "/api/proxies/test-tx":
                    proxy_key = str(body.get("proxy_key") or "").strip()
                    target_did = str(body.get("target_did") or "").strip()
                    test_fn = getattr(app, "run_proxy_tx_test", None)
                    if callable(test_fn):
                        res = _invoke_app_method(loop, test_fn, proxy_key=proxy_key, target_did=target_did, timeout=20.0)
                    else:
                        res = _run_coro_sync(
                            loop,
                            app.pool.run_tx_self_test(proxy_key=proxy_key, target_did=target_did),
                            timeout=20.0,
                        )
                    self._send_json(200, dict(res))
                    return
                if path == "/api/deploy/esphome-yaml":
                    res = deploy_gen.generate_esphome_adv_yaml(
                        board_profile=str(body.get("board_profile") or "esp32dev"),
                        node_name=str(body.get("node_name") or "xiaomi-mesh-adv-proxy"),
                        friendly_name=str(body.get("friendly_name") or "Xiaomi Mesh ADV Proxy"),
                        mode=str(body.get("mode") or "full"),
                        source_mode=str(body.get("source_mode") or "github"),
                        api_syntax=str(body.get("api_syntax") or "actions"),
                        wifi_ssid=str(body.get("wifi_ssid") or ""),
                        wifi_password=str(body.get("wifi_password") or ""),
                        api_key=str(body.get("api_key") or ""),
                        ota_password=str(body.get("ota_password") or ""),
                        tx_duration_ms=int(body.get("tx_duration_ms", 120)),
                        repeat_count=int(body.get("repeat_count", 1)),
                        active_scan=_parse_bool(body.get("active_scan", True), default=True),
                    )
                    self._send_json(200, res)
                    return
                if path == "/api/deploy/docker-proxy":
                    res = deploy_gen.generate_docker_proxy_compose(
                        proxy_name=str(body.get("proxy_name") or "N1-BLE-Proxy"),
                        adapter=str(body.get("adapter") or "hci0"),
                        port=int(body.get("port", 6053)),
                        psk=str(body.get("psk") or ""),
                        tx_duration_ms=int(body.get("tx_duration_ms", 120)),
                        image=str(body.get("image") or "ghcr.io/elvin-li/esphome-xiaomi-mesh:ble"),
                    )
                    self._send_json(200, res)
                    return
                if path == "/api/devices/batch-save":
                    raw_mesh = body.get("mesh_dids")
                    raw_mb = body.get("mibeacon_macs")
                    mesh_dids = [str(x).strip() for x in raw_mesh if str(x).strip()] if isinstance(raw_mesh, list) else []
                    mibeacon_macs = [str(x).strip() for x in raw_mb if str(x).strip()] if isinstance(raw_mb, list) else []
                    batch_fn = getattr(app, "batch_save_discovered", None)
                    if not callable(batch_fn):
                        raise ValueError("batch_save_discovered is not available")
                    res = _invoke_app_method(
                        loop,
                        batch_fn,
                        mesh_dids=mesh_dids,
                        mibeacon_macs=mibeacon_macs,
                        timeout=20.0,
                    )
                    self._send_json(200, {"ok": True, **dict(res)})
                    return
                if path == "/api/local_ble":
                    enabled = _parse_bool(body.get("enabled", True), default=True)
                    adapter = str(body.get("adapter") or "").strip()
                    lb_state = _run_coro_sync(
                        loop,
                        app.apply_local_ble_config(enabled=enabled, adapter=adapter, persist=True),
                        timeout=12.0,
                    )
                    self._send_json(200, {"ok": True, "local_ble": lb_state})
                    return
                if path == "/api/cloud/qr/start":
                    region = str(body.get("region") or "cn").strip().lower()
                    home_id = str(body.get("home_id") or "").strip()
                    kwargs: dict[str, Any] = {}
                    if home_id and "home_id" in inspect.signature(app.start_cloud_qr).parameters:
                        kwargs["home_id"] = home_id
                    res = _run_coro_sync(loop, app.start_cloud_qr(region, **kwargs), timeout=20.0)
                    self._send_json(200, {"ok": True, **res})
                    return
                if path == "/api/cloud/qr/poll":
                    fid = str(body.get("flow_id") or "").strip()
                    home_id = str(body.get("home_id") or "").strip()
                    kwargs = {"poll_timeout": 2.5}
                    if home_id and "home_id" in inspect.signature(app.poll_cloud_qr).parameters:
                        kwargs["home_id"] = home_id
                    res = _run_coro_sync(loop, app.poll_cloud_qr(fid, **kwargs), timeout=30.0)
                    self._send_json(200, {"ok": True, **res})
                    return
                if path == "/api/mesh/keys":
                    def _update_keys() -> dict:
                        cur = dict(app.store.config["mesh"])
                        nk = str(body.get("net_key") or "").strip() or str(cur.get("net_key") or "")
                        ak = str(body.get("app_key") or "").strip() or str(cur.get("app_key") or "")
                        if not nk or not ak:
                            raise ValueError("net_key 和 app_key 均不能为空")
                        iv = int(body.get("iv_index", cur.get("iv_index", 0)))
                        uni_raw = body.get("unicast_address", cur.get("unicast_address", 1))
                        uni = parse_address(uni_raw)
                        app.store.import_bundle({"net_key": nk, "app_key": ak, "iv_index": iv, "unicast_address": uni})
                        ok = app.reload_mesh_config(force_mqtt=True)
                        if not ok:
                            raise ValueError(app.mesh.last_error or "invalid mesh keys")
                        return {"ok": True, "network_id": app.mesh.network_id.hex()}

                    self._send_json(200, _call_in_loop(loop, _update_keys))
                    return
                if path == "/api/mesh/rotate-addr":
                    def _rotate() -> dict:
                        new_addr = app.store.rotate_controller_address(
                            body.get("unicast_address"),
                            extra_used=set(app.mesh.addr_to_dev.keys()),
                        )
                        app.reload_mesh_config()
                        return {
                            "ok": True,
                            "unicast_address": new_addr,
                            "unicast_address_hex": f"0x{new_addr:04X}",
                            "seq": app.mesh.seq,
                        }

                    self._send_json(200, _call_in_loop(loop, _rotate))
                    return
                if path == "/api/mesh/generate":
                    force = bool(body.get("force", False))

                    def _gen() -> dict:
                        keys = app.store.generate_offline_mesh(force=force)
                        app.reload_mesh_config(force_mqtt=True)
                        return {
                            "ok": True,
                            "backed_up": True,
                            "network_id": app.mesh.network_id.hex(),
                            "net_key": keys["net_key"],
                            "app_key": keys["app_key"],
                            "iv_index": keys["iv_index"],
                            "unicast_address": keys["unicast_address"],
                        }

                    self._send_json(200, _call_in_loop(loop, _gen))
                    return
                if path == "/api/export":
                    inc = bool(body.get("include_secrets", False))
                    bundle = _call_in_loop(loop, lambda: app.store.export_bundle(include_secrets=inc))
                    self._send_json(200, {"ok": True, "bundle": bundle})
                    return
                if path == "/api/import":
                    def _do_import() -> list[str]:
                        parsed = app.store.import_bundle(body)
                        app.reload_mesh_config(force_mqtt=True)
                        return list(parsed.keys())

                    imported = _call_in_loop(loop, _do_import)
                    self._send_json(200, {"ok": True, "imported": imported})
                    return
                if path == "/api/mesh/devices":
                    def _upsert_dev() -> dict:
                        rec = app.store.upsert_mesh_device(body)
                        app.reload_mesh_config(force_mqtt=True)
                        safe_rec = {k: v for k, v in rec.items() if k != "dev_key"}
                        safe_rec["has_dev_key"] = bool(rec.get("dev_key"))
                        safe_rec["is_group"] = is_group_address(int(rec.get("pri_address") or 0))
                        return safe_rec

                    self._send_json(200, {"ok": True, "device": _call_in_loop(loop, _upsert_dev)})
                    return
                if path == "/api/mesh/control":
                    did = str(body.get("did") or "").strip()
                    siid = int(body.get("siid", 2))
                    piid = int(body.get("piid", 1))
                    val = body.get("value")
                    dev_ctrl = app.mesh.devices_by_did.get(did)
                    if dev_ctrl is not None and dev_ctrl.spec is not None and isinstance(val, (int, float)) and not isinstance(val, bool):
                        sprop = dev_ctrl.spec.get_property(siid, piid)
                        if sprop is not None and sprop.entity_kind == "number" and sprop.scale != 1.0:
                            val = sprop.to_wire_value(float(val))
                    res = _run_coro_sync(loop, app.send_mesh_property_detailed(did, siid, piid, val))
                    self._send_json(200, {"ok": True, **res})
                    return
                if path == "/api/mesh/group":
                    raw_gaddr = body.get("group_address")
                    if raw_gaddr is None:
                        raw_gaddr = body.get("group_addr")
                    if raw_gaddr is None:
                        raw_gaddr = body.get("address")
                    if raw_gaddr is None or (isinstance(raw_gaddr, str) and not raw_gaddr.strip()):
                        raise ValueError("group_address is required (0xC000..0xFEFF)")
                    group_addr = parse_address(raw_gaddr)
                    siid = int(body.get("siid", 2))
                    piid = int(body.get("piid", 1))
                    val = body.get("value", True)
                    raw_props = body.get("props")
                    props: list[tuple[int, int, object]] | None = None
                    if isinstance(raw_props, list):
                        props = [
                            (int(item[0]), int(item[1]), item[2])
                            for item in raw_props
                            if isinstance(item, (list, tuple)) and len(item) >= 3
                        ]
                    onoff_raw = body.get("onoff") if "onoff" in body else body.get("on")
                    onoff: bool | None = None
                    if onoff_raw is not None:
                        if isinstance(onoff_raw, bool):
                            onoff = onoff_raw
                        elif isinstance(onoff_raw, str):
                            s_on = onoff_raw.strip().lower()
                            if s_on in ("true", "1", "on", "yes"):
                                onoff = True
                            elif s_on in ("false", "0", "off", "no"):
                                onoff = False
                            else:
                                raise ValueError(f"invalid boolean value for on/onoff: {onoff_raw!r}")
                        else:
                            onoff = bool(onoff_raw)
                    bri_pct = int(body["brightness_pct"]) if body.get("brightness_pct") is not None else None
                    ct_k = int(body["color_temp_k"]) if body.get("color_temp_k") is not None else None
                    raw_rgb = body.get("rgb_color")
                    rgb_color: tuple[int, int, int] | None = None
                    if raw_rgb is not None:
                        if isinstance(raw_rgb, str):
                            hex_s = raw_rgb.strip().lstrip("#")
                            if len(hex_s) != 6:
                                raise ValueError("rgb_color hex string must be #RRGGBB")
                            rgb_color = (int(hex_s[0:2], 16), int(hex_s[2:4], 16), int(hex_s[4:6], 16))
                        elif isinstance(raw_rgb, (list, tuple)) and len(raw_rgb) == 3:
                            vals = []
                            for ch in raw_rgb:
                                if isinstance(ch, bool):
                                    raise ValueError("rgb_color channels must be integers 0..255")
                                iv = int(ch)
                                if not (0 <= iv <= 255):
                                    raise ValueError("rgb_color channels must be in 0..255")
                                vals.append(iv)
                            rgb_color = (vals[0], vals[1], vals[2])
                        else:
                            raise ValueError("rgb_color must be [r, g, b] or #RRGGBB")
                    res = _run_coro_sync(
                        loop,
                        app.async_send_group_command(
                            group_addr,
                            siid=siid,
                            piid=piid,
                            value=val,
                            props=props,
                            onoff=onoff,
                            brightness_pct=bri_pct,
                            color_temp_k=ct_k,
                            rgb_color=rgb_color,
                        ),
                    )
                    self._send_json(200, {"ok": True, **res})
                    return
                if path == "/api/mesh/learn/start":
                    dur = float(body.get("duration_s", 45.0))
                    tdid = str(body.get("target_did") or "")
                    learn = _call_in_loop(loop, lambda: app.start_learn_mode(duration_s=dur, target_did=tdid))
                    self._send_json(200, {"ok": True, "learn": learn})
                    return
                if path == "/api/mesh/learn/stop":
                    learn = _call_in_loop(loop, app.stop_learn_mode)
                    self._send_json(200, {"ok": True, "learn": learn})
                    return
                if path == "/api/mesh/spec/sync":
                    cnt = _run_coro_sync(loop, app.sync_missing_specs(), timeout=30.0)
                    self._send_json(200, {"ok": True, "resolved": int(cnt)})
                    return
                if path == "/api/mesh/query":
                    did = str(body.get("did") or "").strip()
                    if did:
                        ok = _run_coro_sync(loop, app.query_device_state(did))
                        self._send_json(200, {"ok": True, "queried": 1 if ok else 0})
                    else:
                        cnt = _run_coro_sync(loop, app.query_all_devices(), timeout=20.0)
                        self._send_json(200, {"ok": True, "queried": int(cnt)})
                    return
                if path == "/api/mesh/provision":
                    res = _run_coro_sync(
                        loop,
                        app.provision_sig_device(
                            str(body.get("mac") or ""),
                            name=str(body.get("name") or ""),
                            pri_address=body.get("pri_address"),
                            category=str(body.get("category") or "switch"),
                            proxy_key=str(body.get("proxy_key") or ""),
                            auto_configure=bool(body.get("auto_configure", True)),
                        ),
                        timeout=45.0,
                    )
                    self._send_json(200, res)
                    return
                if path == "/api/mesh/configure":
                    did = str(body.get("did") or "").strip()
                    res = _run_coro_sync(loop, app.configure_device_models(did), timeout=30.0)
                    self._send_json(200, res)
                    return
                if path == "/api/mibeacon/devices":
                    def _upsert_mb() -> dict:
                        res = app.store.upsert_mibeacon_device(
                            str(body.get("mac") or ""),
                            name=str(body.get("name") or ""),
                            beaconkey=str(body.get("beaconkey") or ""),
                            model=str(body.get("model") or ""),
                            room=str(body["room"]) if "room" in body else None,
                        )
                        if "room" in body:
                            app._republish_all_mqtt()
                        app.bump_rev()
                        return res

                    rec = _call_in_loop(loop, _upsert_mb)
                    self._send_json(200, {"ok": True, "mac": rec["mac"], "room": rec.get("room", "")})
                    return
                if path == "/api/mqtt":
                    def _update_mqtt() -> None:
                        new_mq = dict(app.store.config["mqtt"])
                        new_mq["enabled"] = bool(body.get("enabled", new_mq.get("enabled", False)))
                        if "host" in body:
                            new_mq["host"] = str(body["host"] or "").strip()
                        if "port" in body:
                            port_val = int(body["port"] or 1883)
                            if not (1 <= port_val <= 65535):
                                raise ValueError("MQTT 端口必须在 1..65535 之间")
                            new_mq["port"] = port_val
                        if "tls" in body:
                            new_mq["tls"] = bool(body["tls"])
                        if "username" in body:
                            new_mq["username"] = str(body["username"] or "").strip()
                        if str(body.get("password") or ""):
                            new_mq["password"] = str(body["password"])
                        if "discovery_prefix" in body and str(body["discovery_prefix"]).strip():
                            new_mq["discovery_prefix"] = str(body["discovery_prefix"]).strip()
                        if "topic_prefix" in body and str(body["topic_prefix"]).strip():
                            new_mq["topic_prefix"] = str(body["topic_prefix"]).strip()
                        if new_mq["enabled"] and not new_mq.get("host"):
                            raise ValueError("启用 MQTT 时必须填写 Broker 地址")
                        app.store.config["mqtt"] = new_mq
                        app.store.save()
                        app.mqtt.update_config(new_mq)
                        for dev in list(app.mesh.devices_by_did.values()):
                            if dev.saved:
                                app.mqtt.register_mesh_device(dev, force=True)
                        app.bump_rev()

                    _call_in_loop(loop, _update_mqtt)
                    self._send_json(200, {"ok": True})
                    return
                self._send_json(404, {"error": "not found"})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})

        def do_DELETE(self) -> None:
            if not self._check_mutation_security():
                return
            path = _normalize_req_path(self.path)
            try:
                body = self._read_json()
                if path == "/api/proxies":
                    _call_in_loop(
                        loop,
                        lambda: app.store.remove_proxy(str(body.get("host") or ""), int(body.get("port") or 6053)),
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
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server._sse_shutdown_evt = threading.Event()  # type: ignore[attr-defined]
    return server


def start_web_thread(server: ThreadingHTTPServer) -> threading.Thread:
    t = threading.Thread(target=server.serve_forever, name="web-ui", daemon=True)
    t.start()
    return t
