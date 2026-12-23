from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mi_cloud', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MiCloudQrManagerSplitMixin3:
    __slots__ = ()

    def _complete_from_lp_body(self, sess: MiCloudQrSession, body: dict[str, Any]) -> dict[str, Any] | None:
        """Inspect one decoded LP JSON response; return terminal dict or `None` if still pending."""
        notif = str(body.get("notificationUrl") or "").strip()
        if notif:
            return {
                "state": "error",
                "error": f"小米账号触发安全验证，请先在浏览器打开链接完成验证或登录 account.xiaomi.com 解除风控后重试：{notif}",
            }

        code = body.get("code", 0)
        if code not in (0, None):
            desc = str(body.get("desc") or body.get("description") or "").strip()
            low_desc = desc.lower()
            if code in (70016, 87001, 10002) or "timeout" in low_desc or "expired" in low_desc:
                return {
                    "state": "expired",
                    "error": f"二维码已过期或被取消 (code={code}{f': {desc}' if desc else ''})，请刷新二维码重试",
                }
            return {
                "state": "error",
                "error": f"小米账号扫码登录失败 (code={code}{f': {desc}' if desc else ''})",
            }

        location = str(body.get("location") or "").strip()
        ssecurity = str(body.get("ssecurity") or "").strip()
        user_id = str(body.get("userId") or "").strip()
        c_user_id = str(body.get("cUserId") or "").strip()
        if not location or not ssecurity:
            return None

        sess.status = "confirmed"
        service_token = ""
        try:
            allowed_origins = _custom_allowed_origins(sess.endpoints)
            api_host = (urllib.parse.urlsplit(sess.endpoints.api_base).hostname or "").strip().lower()
            pref_hosts = (api_host, "api.io.mi.com") if api_host and api_host != "api.io.mi.com" else ("api.io.mi.com",)
            service_token = self._finish_sts(
                location,
                sess.user_agent,
                timeout=12.0,
                cookie_jar=sess.cookie_jar,
                allowed_origins=allowed_origins,
                preferred_hosts=pref_hosts,
            )
            if not user_id or not c_user_id:
                cj_lock = getattr(sess.cookie_jar, "_cookies_lock", None)
                with (cj_lock if cj_lock is not None else contextlib.nullcontext()):
                    for cookie in sess.cookie_jar:
                        if not user_id and cookie.name == "userId" and cookie.value:
                            user_id = str(cookie.value).strip()
                        elif not c_user_id and cookie.name == "cUserId" and cookie.value:
                            c_user_id = str(cookie.value).strip()
            bundle, summary = self._extract_bundle(
                endpoints=sess.endpoints,
                user_agent=sess.user_agent,
                user_id=user_id,
                ssecurity=ssecurity,
                service_token=service_token,
                home_id=sess.home_id,
                known_bindkeys=sess.known_bindkeys,
                c_user_id=c_user_id,
            )
            return {"state": "done", "bundle": bundle, "summary": summary}
        except MiCloudError as exc:
            sess.last_error = str(exc)
            return {"state": "error", "error": str(exc)}
        except Exception as exc:
            sess.last_error = str(exc)
            return {"state": "error", "error": f"拉取米家蓝牙 Mesh 配置失败: {exc}"}
        finally:
            sess.cookie_jar.clear()
    def _finish_session(self, sess: MiCloudQrSession, result: dict[str, Any]) -> None:
        sess.status = str(result.get("state") or "error")
        if result.get("error"):
            sess.last_error = str(result["error"])
        sess.qr_data_uri = ""
        sess.cookie_jar.clear()
        sess.known_bindkeys.clear()
        state_val = sess.status
        if state_val in ("done", "error"):
            sess.deadline = time.monotonic() + _DONE_RESULT_TTL_S
        else:
            sess.deadline = min(sess.deadline, time.monotonic() + _DONE_RESULT_TTL_S)
        sess.done_result = result
        if sess.expire_timer is None and state_val != "expired":
            t = threading.Timer(_DONE_RESULT_TTL_S, self._expire_if_unclaimed, args=(sess.flow_id, sess))
            t.daemon = True
            sess.expire_timer = t
            t.start()
        sess.ready_event.set()
    def _complete_from_lp_outcome(self, sess: MiCloudQrSession, outcome: dict[str, Any]) -> dict[str, Any] | None:
        state = str(outcome.get("state") or "")
        notif = str(outcome.get("notification_url") or "").strip()
        if notif:
            return {
                "state": "error",
                "error": str(
                    outcome.get("error")
                    or f"小米账号触发安全验证，请先在浏览器打开链接完成验证或登录 account.xiaomi.com 解除风控后重试：{notif}"
                ),
            }
        if state == "expired":
            err = str(outcome.get("error") or "").strip()
            return {"state": "expired", "error": err or "登录二维码已过期，请刷新二维码重试"}
        if state == "error":
            return {"state": "error", "error": str(outcome.get("error") or "小米账号扫码登录失败")}
        if state != "confirmed":
            return None
        return self._complete_from_lp_body(
            sess,
            {
                "code": 0,
                "location": outcome.get("location") or "",
                "ssecurity": outcome.get("ssecurity") or "",
                "userId": outcome.get("user_id") or "",
                "cUserId": outcome.get("c_user_id") or "",
            },
        )
    def _bg_poll_loop(self, sess: MiCloudQrSession) -> None:
        """Continuously hold `sess.lp` open via Rust `rustls` until confirmed, expired, or stopped."""
        consecutive_errs = 0
        allowed = list(_custom_allowed_origins(sess.endpoints)) or None
        try:
            while not sess.stop_event.is_set():
                left = sess.deadline - time.monotonic()
                if left <= 0:
                    self._finish_session(sess, {"state": "expired", "error": "二维码已过期，请点击重新生成二维码"})
                    return
                outcome = _CLOUD_POLL_LP_ONCE(
                    sess.lp,
                    sess.user_agent,
                    timeout_secs=max(2.0, min(10.0, left)),
                    allowed_origins=allowed,
                )
                if sess.stop_event.is_set():
                    return
                state = str(outcome.get("state") or "")
                err_msg = str(outcome.get("error") or "")
                if state == "pending":
                    consecutive_errs = 0
                    continue
                if state == "expired":
                    self._finish_session(
                        sess,
                        {"state": "expired", "error": f"登录二维码票据已失效 ({err_msg})，请刷新二维码重试"},
                    )
                    return
                if state == "error" and not outcome.get("notification_url") and not err_msg.startswith(
                    ("HTTP 400", "HTTP 401", "HTTP 403", "code=")
                ):
                    consecutive_errs += 1
                    sess.last_error = err_msg[:160]
                    if consecutive_errs < 5:
                        if sess.stop_event.wait(1.0):
                            return
                        continue
                terminal = self._complete_from_lp_outcome(sess, outcome)
                if terminal is not None:
                    self._finish_session(sess, terminal)
                    return
                if sess.stop_event.wait(0.8):
                    return
        finally:
            sess.qr_data_uri = ""
            sess.cookie_jar.clear()
            if (
                sess.stop_event.is_set()
                or (sess.done_result is not None and sess.done_result.get("state") == "expired")
                or time.monotonic() >= sess.deadline
            ):
                with self._lock:
                    if self._flows.get(sess.flow_id) is sess:
                        self._flows.pop(sess.flow_id, None)
                sess.done_result = None
            sess.bg_active = False
            sess.ready_event.set()
    def _pop_done_result(self, flow_id: str, sess: MiCloudQrSession) -> dict[str, Any] | None:
        with self._lock:
            res = sess.done_result
            if res is None:
                return None
            sess.done_result = None
            timer = sess.expire_timer
            sess.expire_timer = None
            if timer is not None:
                with contextlib.suppress(Exception):
                    timer.cancel()
            if self._flows.get(flow_id) is sess:
                self._flows.pop(flow_id, None)
            return res
    def poll_and_extract(self, flow_id: str, *, poll_timeout: float = 8.0) -> dict[str, Any]:
        """Wait for or step the QR login flow; returns `pending` / `done` / `expired` / `error`."""
        now = time.monotonic()
        with self._lock:
            self._gc_locked(now)
            sess = self._flows.get(flow_id)
        if sess is None:
            return {"state": "expired", "error": "二维码已过期，请点击重新生成二维码"}
        done_res = self._pop_done_result(flow_id, sess)
        if done_res is not None:
            return done_res

        left = sess.deadline - time.monotonic()
        if left <= 0:
            self.cancel_session(flow_id)
            return {"state": "expired", "error": "二维码已过期，请点击重新生成二维码"}

        if sess.bg_active or sess.ready_event.is_set():
            wait_s = max(0.05, min(float(poll_timeout), left))
            sess.ready_event.wait(timeout=wait_s)
            if sess.done_result is None and sess.status == "confirmed":
                sess.ready_event.wait(timeout=max(0.5, min(25.0, max(0.0, sess.deadline - time.monotonic()))))
            done_res = self._pop_done_result(flow_id, sess)
            if done_res is not None:
                return done_res
            out: dict[str, Any] = {"state": "pending"}
            if sess.last_error:
                out["warning"] = sess.last_error
            return out

        # Synchronous single-poll when `auto_poll=False`
        allowed = list(_custom_allowed_origins(sess.endpoints)) or None
        outcome = _CLOUD_POLL_LP_ONCE(
            sess.lp,
            sess.user_agent,
            timeout_secs=max(1.5, min(float(poll_timeout), left)),
            allowed_origins=allowed,
        )
        state = str(outcome.get("state") or "")
        err_msg = str(outcome.get("error") or "")
        if state == "pending":
            return {"state": "pending"}
        if state == "error" and not outcome.get("notification_url") and not err_msg.startswith(
            ("HTTP 400", "HTTP 401", "HTTP 403", "code=")
        ):
            if time.monotonic() >= sess.deadline:
                with self._lock:
                    self._flows.pop(flow_id, None)
                return {"state": "expired", "error": "二维码已过期，请重新生成"}
            return {"state": "pending", "warning": err_msg[:120]}
        terminal = self._complete_from_lp_outcome(sess, outcome)
        if terminal is None:
            return {"state": "pending"}
        self._finish_session(sess, terminal)
        self._pop_done_result(flow_id, sess)
        return terminal
