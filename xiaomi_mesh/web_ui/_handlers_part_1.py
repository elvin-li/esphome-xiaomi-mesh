from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.handlers', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_LOGGER = logging.getLogger(__name__)
_MAX_BODY_BYTES = 256 * 1024
_HEADER_TIMEOUT_S = 10.0
_REQUEST_DEADLINE_S = 15.0
_CHUNK_READ_SIZE = 16384
_DEFAULT_MAX_WORKERS = 24
_DEFAULT_MAX_PER_PEER = 10
_SESSION_COOKIE_NAME = "exm_session"
_MAX_ACTIVE_SESSIONS = 64
_SESSION_TTL_S = 24 * 3600.0
_DEFAULT_TRUSTED_PROXIES: frozenset[str] = frozenset({"172.30.32.2"})
_STATUS_GZIP_LOCK = threading.Lock()
_STATUS_GZIP_CACHE: tuple[str, bytes] | None = None
_IPNet = ipaddress.IPv4Network | ipaddress.IPv6Network
_IPAddr = ipaddress.IPv4Address | ipaddress.IPv6Address
def _normalize_ip(raw: str) -> _IPAddr | None:
    s = str(raw or "").strip()
    if not s:
        return None
    if "%" in s:
        s = s.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(s)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr
def _parse_trusted_proxies(raw: Iterable[str] | str | None) -> tuple[_IPNet, ...]:
    items: list[str] = []
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    elif raw is not None:
        for entry in raw:
            s = str(entry or "").strip()
            if s:
                items.append(s)
    if not items:
        items = sorted(_DEFAULT_TRUSTED_PROXIES)
    nets: list[_IPNet] = []
    for item in items:
        try:
            net = ipaddress.ip_network(item, strict=False)
            if isinstance(net, ipaddress.IPv6Network) and net.network_address.ipv4_mapped is not None:
                prefix_v4 = max(0, net.prefixlen - 96)
                net = ipaddress.IPv4Network(
                    f"{net.network_address.ipv4_mapped}/{prefix_v4}", strict=False
                )
            nets.append(net)
        except ValueError:
            _LOGGER.warning("Ignoring invalid trusted proxy entry: %r", item)
    return tuple(nets)
def _write_token_file_0600(path: Path, token: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".exm_tok_", dir=str(path.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token.strip() + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
def _read_token_file(path: Path) -> str:
    try:
        st = os.lstat(path)
    except OSError:
        return ""
    if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > 4096:
        return ""
    try:
        if stat.S_IMODE(st.st_mode) & 0o077:
            os.chmod(path, 0o600)
    except OSError:
        pass
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
class _BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer backed by a bounded worker pool and per-peer concurrency cap."""

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: type[BaseHTTPRequestHandler],
        *,
        max_workers: int = _DEFAULT_MAX_WORKERS,
        max_per_peer: int = _DEFAULT_MAX_PER_PEER,
        request_timeout: float = _HEADER_TIMEOUT_S,
        auth_token: str = "",
        auth_token_path: Path | None = None,
        trusted_proxies: tuple[_IPNet, ...] = (),
        allow_lan: bool = True,
    ) -> None:
        self.max_workers = max(1, int(max_workers))
        self.max_per_peer = max(1, int(max_per_peer))
        self.request_timeout = max(0.2, float(request_timeout))
        self.auth_token = auth_token or secrets.token_urlsafe(32)
        self.auth_token_path: Path | None = auth_token_path
        self.trusted_proxies: tuple[_IPNet, ...] = trusted_proxies
        self.allow_lan: bool = bool(allow_lan)
        self._sessions_lock = threading.Lock()
        self._sessions: dict[str, float] = {}
        self._conn_lock = threading.Lock()
        self._inflight = 0
        self._per_peer: dict[str, int] = {}
        self.rejected_connections = 0
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix="web-worker",
        )
        super().__init__(server_address, RequestHandlerClass)

    def is_trusted_proxy_peer(self, peer_ip: str) -> bool:
        if not self.trusted_proxies:
            return False
        addr = _normalize_ip(peer_ip)
        if addr is None:
            return False
        return any(
            addr.version == net.version and addr in net
            for net in self.trusted_proxies
        )

    def is_trusted_ingress_request(self, peer_ip: str, ingress_path: str) -> bool:
        if not ingress_path or not ingress_path.startswith("/"):
            return False
        return self.is_trusted_proxy_peer(peer_ip)

    def create_session(self) -> str:
        now = time.monotonic()
        token = secrets.token_urlsafe(32)
        with self._sessions_lock:
            expired = [k for k, exp in self._sessions.items() if exp <= now]
            for k in expired:
                self._sessions.pop(k, None)
            while len(self._sessions) >= _MAX_ACTIVE_SESSIONS:
                oldest = min(self._sessions, key=self._sessions.__getitem__)
                self._sessions.pop(oldest, None)
            self._sessions[token] = now + _SESSION_TTL_S
        return token

    def validate_session(self, token: str) -> bool:
        if not token:
            return False
        now = time.monotonic()
        with self._sessions_lock:
            for sess_tok, exp in list(self._sessions.items()):
                if exp <= now:
                    self._sessions.pop(sess_tok, None)
                    continue
                if hmac.compare_digest(sess_tok, token):
                    return True
        return False

    def is_allowed_peer(self, peer_ip: str) -> bool:
        if self.allow_lan:
            return True
        addr = _normalize_ip(peer_ip)
        if addr is None:
            return False
        if addr.is_loopback:
            return True
        return any(
            addr.version == net.version and addr in net
            for net in self.trusted_proxies
        )

    def _reject_forbidden(self, request: socket.socket) -> None:
        body = b'{"error":"LAN access disabled; open via Home Assistant Ingress or enable allow_lan_access"}'
        try:
            # Drain any already-buffered request bytes so Linux TCP / socketpair
            # does not emit RST (ECONNRESET) when closing the socket after sending 403.
            request.settimeout(0.05)
            with contextlib.suppress(OSError):
                request.recv(4096)
            request.settimeout(0.5)
            request.sendall(
                b"HTTP/1.1 403 Forbidden\r\n"
                b"Content-Type: application/json; charset=utf-8\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"Connection: close\r\n\r\n"
                + body
            )
            with contextlib.suppress(OSError):
                request.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        self.shutdown_request(request)

    def _reject_overloaded(self, request: socket.socket) -> None:
        try:
            request.settimeout(0.5)
            request.sendall(
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: application/json; charset=utf-8\r\n"
                b"Content-Length: 31\r\n"
                b"Connection: close\r\n\r\n"
                b'{"error":"server busy, retry"}'
            )
        except OSError:
            pass
        self.shutdown_request(request)

    def _run_bounded(self, request: Any, client_address: Any, peer_ip: str) -> None:
        try:
            self.process_request_thread(request, client_address)
        finally:
            with self._conn_lock:
                self._inflight = max(0, self._inflight - 1)
                rem = self._per_peer.get(peer_ip, 0) - 1
                if rem <= 0:
                    self._per_peer.pop(peer_ip, None)
                else:
                    self._per_peer[peer_ip] = rem

    def process_request(self, request: Any, client_address: Any) -> None:
        peer_ip = str(client_address[0]) if client_address else ""
        if not self.is_allowed_peer(peer_ip):
            self._reject_forbidden(request)
            return
        try:
            request.settimeout(self.request_timeout)
        except OSError:
            pass
        with self._conn_lock:
            peer_count = self._per_peer.get(peer_ip, 0)
            if self._inflight >= self.max_workers or peer_count >= self.max_per_peer:
                self.rejected_connections += 1
                overloaded = True
            else:
                self._inflight += 1
                self._per_peer[peer_ip] = peer_count + 1
                overloaded = False
        if overloaded:
            self._reject_overloaded(request)
            return
        try:
            self._executor.submit(self._run_bounded, request, client_address, peer_ip)
        except RuntimeError:
            with self._conn_lock:
                self._inflight = max(0, self._inflight - 1)
                rem = self._per_peer.get(peer_ip, 0) - 1
                if rem <= 0:
                    self._per_peer.pop(peer_ip, None)
                else:
                    self._per_peer[peer_ip] = rem
            self.shutdown_request(request)

    def server_close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
        super().server_close()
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
def _parse_int_field(raw: object, default: int) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, int):
        return raw
    s = str(raw).strip()
    if not s:
        return default
    try:
        return int(s)
    except ValueError as exc:
        raise ValueError(f"invalid integer value: {raw!r}") from exc
def _call_in_loop(loop: asyncio.AbstractEventLoop, fn: Callable[[], Any], timeout: float = 10.0) -> Any:
    """Run a synchronous callable on the asyncio event loop thread when running (else inline)."""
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
def _resolve_web_auth_token(
    app: BridgeApp,
    explicit: str | None,
    *,
    token_file: str | Path | None = None,
) -> tuple[str, Path | None]:
    if explicit and explicit.strip():
        return explicit.strip(), None
    env_tok = os.environ.get("EXM_WEB_TOKEN", "").strip()
    env_tok_file = os.environ.get("EXM_WEB_TOKEN_FILE", "").strip()
    if env_tok:
        return env_tok, (Path(env_tok_file) if env_tok_file else None)
    store = getattr(app, "store", None)
    cfg = getattr(store, "config", None) if store is not None else None
    if isinstance(cfg, dict):
        web_cfg = cfg.get("web")
        if isinstance(web_cfg, dict):
            existing = str(web_cfg.get("auth_token") or "").strip()
            if existing:
                return existing, None
    tok_path: Path | None = None
    if token_file:
        tok_path = Path(token_file)
    elif env_tok_file:
        tok_path = Path(env_tok_file)
    else:
        store_path = getattr(store, "path", None) if store is not None else None
        if store_path is not None:
            tok_path = Path(store_path).with_name("web_auth_token")
    if tok_path is not None:
        saved = _read_token_file(tok_path)
        if saved:
            return saved, tok_path
        generated = secrets.token_urlsafe(32)
        try:
            _write_token_file_0600(tok_path, generated)
            _LOGGER.warning(
                "Generated Web UI auth token at %s (mode 0600). "
                "Read this file to sign in directly; verified HA Ingress requests bypass token login.",
                tok_path,
            )
            return generated, tok_path
        except OSError as exc:
            _LOGGER.warning("Failed to persist Web UI auth token to %s: %s", tok_path, exc)
    return secrets.token_urlsafe(32), None
def _resolve_trusted_proxies(
    app: BridgeApp,
    explicit: Iterable[str] | str | None,
) -> tuple[_IPNet, ...]:
    if explicit is not None:
        return _parse_trusted_proxies(explicit)
    env_raw = os.environ.get("EXM_TRUSTED_PROXIES", "").strip()
    if env_raw:
        return _parse_trusted_proxies(env_raw)
    store = getattr(app, "store", None)
    cfg = getattr(store, "config", None) if store is not None else None
    if isinstance(cfg, dict):
        web_cfg = cfg.get("web")
        if isinstance(web_cfg, dict) and web_cfg.get("trusted_proxies"):
            return _parse_trusted_proxies(web_cfg.get("trusted_proxies"))
    return _parse_trusted_proxies(None)
def _resolve_allow_lan(
    app: BridgeApp,
    explicit: bool | None,
) -> bool:
    if explicit is not None:
        return bool(explicit)
    env_raw = os.environ.get("EXM_WEB_ALLOW_LAN", "").strip()
    if env_raw:
        return _parse_bool(env_raw, default=True)
    store = getattr(app, "store", None)
    cfg = getattr(store, "config", None) if store is not None else None
    if isinstance(cfg, dict):
        web_cfg = cfg.get("web")
        if isinstance(web_cfg, dict) and "allow_lan" in web_cfg:
            return _parse_bool(web_cfg.get("allow_lan"), default=True)
    return True
