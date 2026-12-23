from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mesh_self_heal', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class MeshSelfHealCoordinator:
    """Coordinates frozen switch snapshots, LAN gateway `miot_scan_device`/`miot_bind_device`, and history."""

    __slots__ = (
        "_bad_gateways",
        "_cooldown_by_mac",
        "_cooldown_step_by_mac",
        "_frozen_prefs",
        "_lock",
        "_max_rescans",
        "_pb_attempts_by_mac",
        "_rescan_delay_s",
        "_rpc_fn",
        "_warn_cache",
        "history",
    )

    def __init__(
        self,
        *,
        rpc_fn: RpcFn | None = None,
        rescan_delay_s: float = 2.0,
        max_rescans: int = 1,
    ) -> None:
        self._rpc_fn: RpcFn = rpc_fn or _default_async_rpc
        self._rescan_delay_s = max(0.0, float(rescan_delay_s))
        self._max_rescans = max(0, int(max_rescans))
        self._bad_gateways: dict[str, float] = {}
        self._cooldown_by_mac: dict[str, float] = {}
        self._cooldown_step_by_mac: dict[str, int] = {}
        self._pb_attempts_by_mac: dict[str, int] = {}
        self._warn_cache: dict[str, str] = {}
        self._frozen_prefs: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._lock = asyncio.Lock()
        self.history: collections.deque[dict[str, Any]] = collections.deque(maxlen=20)

    def _cooldown_duration_for(self, mac: str) -> float:
        step = self._cooldown_step_by_mac.get(mac, 0)
        idx = max(0, min(len(_MAC_COOLDOWN_SCHEDULE_S) - 1, step))
        return _MAC_COOLDOWN_SCHEDULE_S[idx]

    def can_attempt_mac(
        self,
        mac: str,
        *,
        kind: str = "gw",
        force: bool = False,
        now: float | None = None,
    ) -> bool:
        """Return True if *mac* is not cooling down (and under PB-GATT retry cap when `kind == 'pb'`)."""
        norm = normalize_mac(mac) if mac else ""
        if not norm or force:
            return True
        if kind == "pb" and self._pb_attempts_by_mac.get(norm, 0) >= _MAX_PB_GATT_RETRIES:
            return False
        last = self._cooldown_by_mac.get(norm)
        if last is None:
            return True
        cur = time.monotonic() if now is None else float(now)
        return (cur - last) >= self._cooldown_duration_for(norm)

    def record_mac_attempt(self, mac: str, *, kind: str = "gw", now: float | None = None) -> None:
        """Record a gateway or PB-GATT self-heal attempt and advance escalating cooldown."""
        norm = normalize_mac(mac) if mac else ""
        if not norm:
            return
        cur = time.monotonic() if now is None else float(now)
        self._cooldown_by_mac[norm] = cur
        prev_step = self._cooldown_step_by_mac.get(norm, -1)
        self._cooldown_step_by_mac[norm] = min(len(_MAC_COOLDOWN_SCHEDULE_S) - 1, prev_step + 1)
        if kind == "pb":
            self._pb_attempts_by_mac[norm] = self._pb_attempts_by_mac.get(norm, 0) + 1

    def reset_mac_backoff(self, mac: str) -> None:
        """Clear cooldown and retry counters when a fresh reset beacon arrives or recovery completes."""
        norm = normalize_mac(mac) if mac else ""
        if not norm:
            return
        self._cooldown_by_mac.pop(norm, None)
        self._cooldown_step_by_mac.pop(norm, None)
        self._pb_attempts_by_mac.pop(norm, None)

    def warn_once_per_change(self, key: str, state: str, log_fn: Callable[[], None]) -> None:
        """Invoke *log_fn* only when *state* changes for *key* to avoid watchdog log spam."""
        if self._warn_cache.get(key) == state:
            return
        self._warn_cache[key] = state
        if len(self._warn_cache) > 256:
            self._warn_cache.pop(next(iter(self._warn_cache)))
        log_fn()

    def freeze_device_prefs(self, did: str, prefs: Mapping[str, Any] | None) -> dict[str, Any]:
        """Freeze a device's pre-reset settings snapshot so post-reset defaults cannot overwrite it."""
        if not did:
            return {}
        existing = self._frozen_prefs.get(did)
        if existing is not None:
            self._frozen_prefs.move_to_end(did)
            return dict(existing)
        snap = dict(prefs) if isinstance(prefs, Mapping) else {}
        self._frozen_prefs[did] = snap
        self._frozen_prefs.move_to_end(did)
        while len(self._frozen_prefs) > 128:
            self._frozen_prefs.popitem(last=False)
        return dict(snap)

    def has_pending_restore(self, did: str) -> bool:
        """Return True if *did* holds a frozen pre-reset settings snapshot."""
        return did in self._frozen_prefs

    def peek_frozen_prefs(self, did: str) -> dict[str, Any] | None:
        """Inspect frozen pre-reset preferences without removing them."""
        snap = self._frozen_prefs.get(did)
        return dict(snap) if snap is not None else None

    def pop_frozen_prefs(self, did: str) -> dict[str, Any] | None:
        """Consume and return frozen pre-reset preferences for *did*."""
        snap = self._frozen_prefs.pop(did, None)
        return dict(snap) if snap is not None else None

    def forget_device(self, *, did: str = "", mac: str = "") -> None:
        """Clear frozen restore snapshot and bind cooldown for a removed device."""
        if did:
            self._frozen_prefs.pop(did, None)
        norm = normalize_mac(mac) if mac else ""
        if norm:
            self.reset_mac_backoff(norm)
            for wk in [k for k in self._warn_cache if norm in k]:
                self._warn_cache.pop(wk, None)

    def export_state(self) -> dict[str, Any]:
        """Serialize secret-free frozen prefs and bounded recovery history for restart persistence."""
        return {
            "frozen_prefs": {str(k): dict(v) for k, v in self._frozen_prefs.items() if k},
            "history": [dict(item) for item in self.history],
        }

    def import_state(self, data: Mapping[str, Any] | None) -> None:
        """Restore frozen prefs and recovery history from persisted storage."""
        if not isinstance(data, Mapping):
            return
        raw_fp = data.get("frozen_prefs")
        if isinstance(raw_fp, Mapping):
            for k, v in raw_fp.items():
                ks = str(k or "").strip()
                if ks and isinstance(v, Mapping):
                    self.freeze_device_prefs(ks, v)
        raw_hist = data.get("history")
        if isinstance(raw_hist, list):
            self.history.clear()
            for item in raw_hist[-20:]:
                if isinstance(item, Mapping):
                    self.history.append(dict(item))

    def record_recovery(
        self,
        *,
        did: str,
        mac: str,
        name: str,
        path: str,
        gateway: str = "",
        old_pri: int = 0,
        new_pri: int = 0,
        restored_flex: bool = False,
        restored_power_on: bool = False,
    ) -> dict[str, Any]:
        """Append a secret-free recovery record to the bounded ring buffer."""
        entry: dict[str, Any] = {
            "ts": int(time.time()),
            "did": str(did),
            "mac": normalize_mac(mac) or str(mac),
            "name": str(name),
            "path": str(path),
            "gateway": str(gateway),
            "old_pri": int(old_pri or 0),
            "new_pri": int(new_pri or 0),
            "restored_flex": bool(restored_flex),
            "restored_power_on": bool(restored_power_on),
        }
        self.history.append(entry)
        return entry

    async def _scan_once(
        self,
        gateways: list[dict[str, Any]],
        known_macs: set[str],
        now: float,
    ) -> dict[str, list[GatewayScanHit]]:
        async def _probe_one(gw: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
            try:
                reply = await self._rpc_fn(
                    gw["ip"],
                    gw["token"],
                    "miIO.miot_scan_device",
                    {"connect_type": 16, "rssi_threshold": -95, "time_offset": 180, "limit_num": 16},
                    5.0,
                )
                return gw, reply if isinstance(reply, dict) else None
            except Exception as exc:
                _LOGGER.debug("miIO scan to %s failed: %s", gw["ip"], exc)
                return gw, None

        results = await asyncio.gather(*(_probe_one(g) for g in gateways))
        hits_by_mac: dict[str, list[GatewayScanHit]] = {}
        for gw, reply in results:
            if reply is None:
                continue
            if is_unsupported_miio_error(reply):
                self._bad_gateways[gw["ip"]] = time.monotonic()
                continue
            rows = reply.get("result")
            if isinstance(rows, dict):
                rows = rows.get("list") or rows.get("devices") or []
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                raw_mac = str(row.get("mac") or "").strip()
                norm_mac = normalize_mac(raw_mac)
                if not norm_mac or norm_mac not in known_macs:
                    continue
                scan_did = str(row.get("did") or "").strip()
                if not scan_did:
                    continue
                with contextlib.suppress(TypeError, ValueError):
                    pdid = int(row.get("pdid") or 0)
                    rssi = int(row.get("rssi") if row.get("rssi") is not None else -99)
                    hits_by_mac.setdefault(norm_mac, []).append(
                        GatewayScanHit(
                            gw_did=gw.get("did", ""),
                            gw_name=gw.get("name", gw["ip"]),
                            gw_ip=gw["ip"],
                            gw_token=gw["token"],
                            scan_did=scan_did,
                            pdid=pdid,
                            raw_mac=raw_mac or norm_mac,
                            norm_mac=norm_mac,
                            rssi=rssi,
                        )
                    )
        for hits in hits_by_mac.values():
            hits.sort(key=lambda h: h.rssi, reverse=True)
        return hits_by_mac

    async def async_scan_and_bind(
        self,
        gateways: Sequence[Mapping[str, Any]],
        known_by_mac: Mapping[str, Any],
        *,
        target_mac: str = "",
        force: bool = False,
    ) -> dict[str, Any]:
        """Scan eligible LAN Xiaomi gateways and re-bind reset known Mesh devices."""
        async with self._lock:
            now = time.monotonic()
            if force:
                self._bad_gateways.clear()
            else:
                for bg_ip in [k for k, ts in self._bad_gateways.items() if (now - ts) >= GATEWAY_BAD_TTL_S]:
                    self._bad_gateways.pop(bg_ip, None)
            max_cd = _MAC_COOLDOWN_SCHEDULE_S[-1]
            for cd_mac in [k for k, ts in self._cooldown_by_mac.items() if (now - ts) >= max_cd]:
                self._cooldown_by_mac.pop(cd_mac, None)
                self._cooldown_step_by_mac.pop(cd_mac, None)
            eligible_gws = [
                gw
                for gw in normalize_gateway_list(gateways)
                if gw.get("enabled", True)
                and (force or (now - self._bad_gateways.get(gw["ip"], -99999.0)) >= GATEWAY_BAD_TTL_S)
            ]
            norm_target = normalize_mac(target_mac) if target_mac else ""
            norm_known: dict[str, Any] = {}
            for raw_k, dev in known_by_mac.items():
                mk = normalize_mac(raw_k)
                if mk:
                    norm_known[mk] = dev
            if not eligible_gws or not norm_known:
                return {
                    "ok": bool(eligible_gws),
                    "scanned_gateways": len(eligible_gws),
                    "matched_macs": [],
                    "bound": [],
                }

            hits_by_mac = await self._scan_once(eligible_gws, set(norm_known.keys()), now)
            if norm_target and norm_target in norm_known and norm_target not in hits_by_mac:
                for _ in range(self._max_rescans):
                    if self._rescan_delay_s > 0:
                        await asyncio.sleep(self._rescan_delay_s)
                    hits_by_mac = await self._scan_once(eligible_gws, set(norm_known.keys()), now)
                    if norm_target in hits_by_mac:
                        break

            bound: list[dict[str, Any]] = []
            for mac, hits in hits_by_mac.items():
                if not hits:
                    continue
                cur_now = time.monotonic()
                if not self.can_attempt_mac(mac, kind="gw", force=force, now=cur_now):
                    continue
                chosen: GatewayScanHit | None = None
                for cand in hits[:2]:
                    try:
                        bind_reply = await self._rpc_fn(
                            cand.gw_ip,
                            cand.gw_token,
                            "miIO.miot_bind_device",
                            {
                                "connect_type": 16,
                                "list": [{"did": cand.scan_did, "mac": cand.raw_mac, "pdid": cand.pdid}],
                            },
                            12.0,
                        )
                    except Exception as exc:
                        _LOGGER.debug("miIO bind to %s via %s failed: %s", mac, cand.gw_ip, exc)
                        continue
                    if isinstance(bind_reply, Mapping) and not bind_reply.get("error"):
                        res_obj = bind_reply.get("result")
                        unknown_raw = res_obj.get("unknown_dev") if isinstance(res_obj, Mapping) else None
                        unknown_set = (
                            {str(x).strip() for x in unknown_raw if str(x).strip()}
                            if isinstance(unknown_raw, (list, tuple, set))
                            else set()
                        )
                        if cand.scan_did in unknown_set:
                            _LOGGER.debug(
                                "Gateway %s returned unknown_dev for %s (%s); skipping",
                                cand.gw_ip,
                                cand.scan_did,
                                mac,
                            )
                            continue
                        chosen = cand
                        break
                self.record_mac_attempt(mac, kind="gw")
                if chosen is None:
                    continue
                dev_obj = norm_known.get(mac)
                dev_did = str(getattr(dev_obj, "did", "") or (dev_obj.get("did") if isinstance(dev_obj, Mapping) else "") or "")
                bound.append(
                    {
                        "mac": mac,
                        "did": dev_did,
                        "scan_did": chosen.scan_did,
                        "pdid": chosen.pdid,
                        "rssi": chosen.rssi,
                        "gateway_did": chosen.gw_did,
                        "gateway_ip": chosen.gw_ip,
                        "gateway_name": chosen.gw_name,
                    }
                )
            return {
                "ok": True,
                "scanned_gateways": len(eligible_gws),
                "matched_macs": sorted(hits_by_mac.keys()),
                "bound": bound,
            }
