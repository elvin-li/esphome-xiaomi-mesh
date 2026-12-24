from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.bridge', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _HaMqttBridgeSplitMixin4:
    __slots__ = ()

    def _run_loop(self, stop_evt: threading.Event | None = None) -> None:
        stop = stop_evt if stop_evt is not None else self._stop
        backoff = ConnectionBackoff(
            min_s=RECONNECT_S,
            max_s=60.0,
            factor=1.8,
            spread=0.2,
            stable_s=15.0,
            settle_s=RECONNECT_S,
        )
        while not stop.is_set():
            with self._lock:
                cfg = dict(self._cfg)
            host = str(cfg.get("host") or "").strip()
            port = int(cfg.get("port") or 1883)
            if not cfg.get("enabled") or not host:
                return
            sock: socket.socket | None = None
            sel = selectors.DefaultSelector()
            wake_r: socket.socket | None = None
            wake_w: socket.socket | None = None
            connected_at: float | None = None
            auth_rejected = False
            try:
                wake_r, wake_w = socket.socketpair()
                wake_r.setblocking(False)
                wake_w.setblocking(False)
                sel.register(wake_r, selectors.EVENT_READ, data="wake")
                with self._lock:
                    self._wake_w = wake_w

                raw_sock = socket.create_connection((host, port), timeout=8.0)
                with contextlib.suppress(OSError):
                    raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                if cfg.get("tls"):
                    ctx = ssl.create_default_context()
                    sock = ctx.wrap_socket(raw_sock, server_hostname=host)
                else:
                    sock = raw_sock
                sock.setblocking(False)
                disc_prefix = str(cfg.get("discovery_prefix") or "homeassistant")
                topic_prefix = str(cfg.get("topic_prefix") or "esphome_xiaomi_mesh")
                avail_topic = f"{topic_prefix}/bridge/status"
                client_id = f"exm_{os.getpid()}_{id(self) & 0xFFFF:04x}"
                conn_pkt = build_mqtt_connect(
                    client_id,
                    username=str(cfg.get("username") or ""),
                    password=str(cfg.get("password") or ""),
                    will_topic=avail_topic,
                    will_payload=b"offline",
                )
                self._send_all_blocking(sock, conn_pkt)
                sel.register(sock, selectors.EVENT_READ, data="sock")

                rx_buf = bytearray()
                connack_ok = False
                deadline = time.monotonic() + 5.0
                while not connack_ok and not stop.is_set():
                    rem_conn = deadline - time.monotonic()
                    if rem_conn <= 0:
                        break
                    has_pending = isinstance(sock, ssl.SSLSocket) and sock.pending() > 0
                    if not has_pending:
                        events = sel.select(timeout=min(0.5, rem_conn))
                        sock_ready = False
                        for key, _mask in events:
                            if key.data == "wake":
                                with contextlib.suppress(OSError, BlockingIOError):
                                    while wake_r.recv(1024):
                                        pass
                            elif key.data == "sock":
                                sock_ready = True
                        if not sock_ready:
                            continue
                    chunk = self._recv_nonblocking(sock)
                    if chunk is None:
                        continue
                    if not chunk:
                        raise ConnectionError("broker closed before CONNACK")
                    rx_buf.extend(chunk)
                    for ptype, _fl, body in parse_mqtt_packets(rx_buf):
                        if ptype == 2 and len(body) >= 2:
                            if body[1] != 0:
                                auth_rejected = body[1] in (4, 5)
                                raise ConnectionError(f"MQTT CONNACK rejected (rc={body[1]})")
                            connack_ok = True
                if not connack_ok:
                    raise TimeoutError("MQTT CONNACK timeout")

                connected_at = time.monotonic()
                self.connected = True
                self.last_error = ""
                self._send_all_blocking(sock, build_mqtt_publish(avail_topic, b"online", retain=True))
                self._send_all_blocking(sock, build_mqtt_subscribe(1, f"{topic_prefix}/mesh/+/set"))
                self._send_all_blocking(sock, build_mqtt_subscribe(2, f"{topic_prefix}/mesh/+/+/set"))
                self._send_all_blocking(sock, build_mqtt_subscribe(3, f"{disc_prefix}/status"))
                self._requeue_all_discovery()
                if self._on_connect is not None:
                    with contextlib.suppress(Exception):
                        self._on_connect()

                now = time.monotonic()
                last_ping = now
                last_rx = now
                while not stop.is_set():
                    # 1. Flush retained discovery configs in batches
                    flushed_disc = 0
                    while True:
                        with self._lock:
                            if not self._pending_discovery:
                                break
                            disc_batch = list(itertools.islice(self._pending_discovery.items(), 16))
                        wire_disc = b"".join(build_mqtt_publish(t, p, retain=True) for t, p in disc_batch)
                        self._send_all_blocking(sock, wire_disc)
                        with self._lock:
                            for d_topic, d_payload in disc_batch:
                                if self._pending_discovery.get(d_topic) == d_payload:
                                    self._pending_discovery.pop(d_topic, None)
                        self.published += len(disc_batch)
                        flushed_disc += len(disc_batch)

                    # Let HA subscribe after newly emitted discovery before firing non-retained events
                    if flushed_disc > 0:
                        with self._lock:
                            has_non_retained = any(not item[2] for item in self._queue)
                        if has_non_retained:
                            stop.wait(0.12)

                    # 2. Flush state/event queue in batches (pop atomically under _lock)
                    while True:
                        with self._lock:
                            if not self._queue:
                                break
                            state_batch = [self._queue.popleft() for _ in range(min(32, len(self._queue)))]
                        wire_state = b"".join(build_mqtt_publish(t, p, retain=r) for t, p, r in state_batch)
                        self._send_all_blocking(sock, wire_state)
                        self.published += len(state_batch)

                    now = time.monotonic()
                    if now - last_rx > KEEPALIVE_S * 1.5:
                        raise TimeoutError("MQTT keepalive timeout (no PINGRESP)")
                    if now - last_ping >= PING_INTERVAL_S:
                        self._send_all_blocking(sock, b"\xc0\x00")  # PINGREQ
                        last_ping = now

                    with self._lock:
                        has_work = bool(self._pending_discovery or self._queue)
                    has_pending = isinstance(sock, ssl.SSLSocket) and sock.pending() > 0
                    if has_work and not has_pending:
                        continue
                    if has_pending:
                        sock_ready = True
                    else:
                        next_deadline = min(last_ping + PING_INTERVAL_S, last_rx + KEEPALIVE_S * 1.5)
                        wait_s = max(0.05, next_deadline - now)
                        events = sel.select(timeout=wait_s)
                        sock_ready = False
                        for key, _mask in events:
                            if key.data == "wake":
                                with contextlib.suppress(OSError, BlockingIOError):
                                    while wake_r.recv(1024):
                                        pass
                            elif key.data == "sock":
                                sock_ready = True
                    if sock_ready:
                        while True:
                            chunk = self._recv_nonblocking(sock)
                            if chunk is None:
                                break
                            if not chunk:
                                raise ConnectionError("broker closed connection")
                            last_rx = time.monotonic()
                            rx_buf.extend(chunk)
                            for ptype, flags, body in parse_mqtt_packets(rx_buf):
                                if ptype == 3 and len(body) >= 2:  # PUBLISH
                                    tlen = _ST_U16_BE.unpack_from(body, 0)[0]
                                    if 2 + tlen <= len(body):
                                        topic_s = body[2 : 2 + tlen].decode("utf-8", errors="replace")
                                        qos = (flags >> 1) & 0x03
                                        p_start = 2 + tlen + (2 if qos > 0 else 0)
                                        self._handle_incoming_publish(topic_s, body[p_start:])
                            if not (isinstance(sock, ssl.SSLSocket) and sock.pending() > 0):
                                break
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)
                _LOGGER.debug("HA MQTT disconnected: %s", exc)
            finally:
                with self._lock:
                    if self._wake_w is wake_w:
                        self._wake_w = None
                    self._last_retained_state.clear()
                    if self._telemetry_gate is not None:
                        self._telemetry_gate.clear()
                sel.close()
                for s_close in (wake_r, wake_w, sock):
                    if s_close is not None:
                        with contextlib.suppress(OSError):
                            s_close.close()
                self.connected = False
            if connected_at is not None:
                wait_s = backoff.after_session(time.monotonic() - connected_at)
            else:
                wait_s = backoff.next()
                if auth_rejected:
                    wait_s = max(wait_s, 15.0)
            stop.wait(wait_s)
    @staticmethod
    def _send_all_blocking(sock: socket.socket, data: bytes) -> None:
        sock.settimeout(5.0)
        try:
            sock.sendall(data)
        finally:
            sock.setblocking(False)
