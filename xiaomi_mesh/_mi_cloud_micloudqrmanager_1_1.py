from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mi_cloud', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MiCloudQrManagerSplitMixin1:
    __slots__ = ()

    @staticmethod
    def _wipe_session(sess: MiCloudQrSession) -> None:
        timer = sess.expire_timer
        sess.expire_timer = None
        if timer is not None:
            with contextlib.suppress(Exception):
                timer.cancel()
        sess.stop_event.set()
        sess.qr_data_uri = ""
        sess.cookie_jar.clear()
        sess.known_bindkeys.clear()
        sess.done_result = None
        sess.ready_event.set()
    def _expire_if_unclaimed(self, flow_id: str, sess: MiCloudQrSession) -> None:
        wipe = False
        with self._lock:
            if self._flows.get(flow_id) is sess:
                self._flows.pop(flow_id, None)
                wipe = True
            elif sess.done_result is not None:
                wipe = True
        if wipe:
            self._wipe_session(sess)
    def _gc_locked(self, now: float) -> None:
        for fid in [k for k, v in self._flows.items() if now >= v.deadline]:
            old = self._flows.pop(fid, None)
            if old is not None:
                self._wipe_session(old)
        while len(self._flows) > self._max_flows:
            _k, old = self._flows.popitem(last=False)
            self._wipe_session(old)
    def cancel_session(self, flow_id: str) -> None:
        """Cancel an active or completed QR login flow and wipe its in-memory state."""
        if not flow_id:
            return
        with self._lock:
            sess = self._flows.pop(flow_id, None)
        if sess is not None:
            self._wipe_session(sess)
    def clear(self) -> None:
        with self._lock:
            sessions = list(self._flows.values())
            self._flows.clear()
        for sess in sessions:
            self._wipe_session(sess)
    def get_session(self, flow_id: str) -> MiCloudQrSession | None:
        now = time.monotonic()
        with self._lock:
            self._gc_locked(now)
            return self._flows.get(flow_id)
    def start_session(
        self,
        region: str = "cn",
        *,
        account_base: str | None = None,
        api_base: str | None = None,
        auto_poll: bool = True,
        home_id: str | None = None,
        known_bindkeys: Mapping[str, str] | None = None,
    ) -> MiCloudQrSession:
        """Request a fresh Mi Home QR login session via Rust `rustls` and start background polling."""
        endpoints = CloudRegionEndpoints.for_region(region, account_base=account_base, api_base=api_base)
        try:
            native_res = _CLOUD_START_QR_LOGIN(
                endpoints.region,
                account_base=account_base,
                api_base=api_base,
            )
        except ValueError as exc:
            raise MiCloudError(f"无法获取米家登录二维码: {exc}") from exc

        clean_home_id = str(home_id).strip() or None if home_id is not None else None
        clean_bindkeys: dict[str, str] = {}
        if isinstance(known_bindkeys, Mapping):
            for k, v in known_bindkeys.items():
                bk = _parse_hex_key(v, _HEX24_OR_32_RE)
                if not bk or is_placeholder_beaconkey(bk):
                    continue
                ks = str(k or "").strip()
                if not ks:
                    continue
                nmac = normalize_mac(ks)
                clean_bindkeys[nmac or ks] = bk
        sess = MiCloudQrSession(
            flow_id=secrets.token_urlsafe(12),
            region=endpoints.region,
            endpoints=endpoints,
            user_agent=str(native_res["user_agent"]),
            qr_image_url=str(native_res.get("qr_image_url") or ""),
            qr_data_uri=str(native_res.get("qr_data_uri") or ""),
            login_url=str(native_res["login_url"]),
            lp=str(native_res["lp"]),
            deadline=time.monotonic() + self._ttl_s,
            home_id=clean_home_id,
            known_bindkeys=clean_bindkeys,
            bg_active=bool(auto_poll),
        )
        with self._lock:
            self._flows[sess.flow_id] = sess
            self._gc_locked(time.monotonic())
        if auto_poll:
            threading.Thread(
                target=self._bg_poll_loop,
                args=(sess,),
                name=f"mi-qr-{sess.flow_id[:6]}",
                daemon=True,
            ).start()
        return sess
    def _finish_sts(
        self,
        location: str,
        ua: str,
        timeout: float = 12.0,
        *,
        cookie_jar: http.cookiejar.CookieJar | None = None,
        allowed_origins: frozenset[tuple[str, str, int]] = frozenset(),
        preferred_hosts: tuple[str, ...] = ("api.io.mi.com",),
    ) -> str:
        del timeout  # enforced inside Rust finish_sts client
        try:
            res = _CLOUD_FINISH_STS(
                location,
                ua,
                allowed_origins=list(allowed_origins) if allowed_origins else None,
                preferred_hosts=list(preferred_hosts),
            )
        except ValueError as exc:
            raise MiCloudError(str(exc)) from exc
        if cookie_jar is not None:
            cookies_map = res.get("cookies") or {}
            for cname in ("userId", "cUserId"):
                cval = str(cookies_map.get(cname) or "").strip()
                if cval:
                    cookie_jar.set_cookie(
                        http.cookiejar.Cookie(
                            version=0,
                            name=cname,
                            value=cval,
                            port=None,
                            port_specified=False,
                            domain="account.xiaomi.com",
                            domain_specified=True,
                            domain_initial_dot=False,
                            path="/",
                            path_specified=True,
                            secure=True,
                            expires=None,
                            discard=True,
                            comment=None,
                            comment_url=None,
                            rest={},
                        )
                    )
        return str(res["service_token"])
    def _api_post_with_conn(
        self,
        *,
        endpoints: CloudRegionEndpoints,
        user_agent: str,
        user_id: str,
        ssecurity: str,
        service_token: str,
        path: str,
        payload: dict[str, Any],
        timeout: float = 12.0,
        conn_holder: Any = None,
        c_user_id: str = "",
    ) -> Any:
        del conn_holder
        payload_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        try:
            raw_result_json = _CLOUD_API_POST_RC4(
                endpoints.region,
                endpoints.account_base,
                endpoints.api_base,
                user_agent,
                user_id,
                c_user_id,
                ssecurity,
                service_token,
                path,
                payload_json,
                float(timeout),
            )
            return json.loads(raw_result_json)
        except ValueError as exc:
            msg = str(exc)
            status = int(m.group(1)) if (m := _HTTP_ERR_RE.search(msg)) else None
            code = int(mc.group(1)) if (mc := _CLOUD_ERR_RE.search(msg)) else None
            raise MiCloudError(msg, code=code, status=status) from exc
