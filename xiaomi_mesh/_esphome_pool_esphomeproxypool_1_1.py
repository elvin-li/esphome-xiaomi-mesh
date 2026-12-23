from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.esphome_pool', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeProxyPoolSplitMixin1:
    __slots__ = ()

    # ------------------------------------------------------------------
    # Public inspection properties & helpers (no private attribute poking)
    # ------------------------------------------------------------------

    @property
    def engine(self) -> MeshEngine:
        return self.mesh
    @property
    def running(self) -> bool:
        return self._running
    @property
    def active_session(self) -> ActiveGattSession | None:
        return self._session
    def _reconcile_sessions(self) -> None:
        """Honor external `self._session = None` assignments by pruning the retired primary slot."""
        if self._session is None and self._primary_key:
            self._sessions.pop(self._primary_key, None)
            self._primary_key = ""
            if self._sessions:
                self._promote_primary_session()
    @property
    def active_sessions(self) -> list[ActiveGattSession]:
        """Return all active GATT Proxy sessions (primary first, deduplicated by proxy key)."""
        self._reconcile_sessions()
        out: list[ActiveGattSession] = []
        seen: set[str] = set()
        if self._session is not None:
            out.append(self._session)
            seen.add(self._session.proxy_key)
        for pk, sess in self._sessions.items():
            if pk not in seen:
                out.append(sess)
                seen.add(pk)
        return out
    @property
    def has_active_gatt(self) -> bool:
        for sess in self.active_sessions:
            cl = self._clients.get(sess.proxy_key)
            if cl is not None and cl.connected:
                return True
        return False
    @property
    def cluster_primary(self) -> str:
        """Currently elected Primary coordinator proxy key (if any)."""
        return self._cluster_primary
    @property
    def cluster_secondary(self) -> str:
        """Currently elected Zone-Diverse Secondary standby/co-TX proxy key."""
        return self._cluster_secondary
    @property
    def cluster_epoch(self) -> int:
        """Monotonic election epoch incremented whenever Primary changes."""
        return self._cluster_epoch
    def cluster_snapshot(self, now: float | None = None) -> dict[str, Any]:
        """Return current cluster election state for diagnostics & UI."""
        t = time.monotonic() if now is None else now
        return {
            "primary": self._cluster_primary,
            "secondary": self._cluster_secondary,
            "epoch": self._cluster_epoch,
            "reason": self._cluster_reason,
            "held_s": round(max(0.0, t - self._cluster_elected_at), 1) if self._cluster_primary else 0.0,
            "roles": dict(self._cluster_roles),
            "scores": dict(self._cluster_scores),
        }
    def _invalidate_cluster_cache(self) -> None:
        self._cluster_cache_fp = None
        self._cluster_cache_ts = 0.0
    def _cluster_election_fingerprint(self) -> tuple[Any, ...]:
        client_sig = tuple(
            sorted(
                (
                    k,
                    bool(getattr(cl, "connected", False)),
                    bool(getattr(cl, "supports_adv_tx", False)),
                    int(getattr(cl, "connections_free", 0) or 0),
                    bool(getattr(cl, "subscription_conflict", False)),
                    round(float(getattr(cl, "ping_ms", 0.0) or 0.0), 1),
                )
                for k, cl in self._clients.items()
            )
        )
        health_sig = tuple(
            sorted(
                (
                    k,
                    round(h.successes + h.failures, 1),
                    round(h.success_rate, 3),
                    round(float(h.ema_ack_ms or 0.0), 1),
                )
                for k, h in self._proxy_health.items()
            )
        )
        breaker_sig = tuple(sorted((k, b.state) for k, b in self._breakers.items()))
        return (
            tuple(sorted(self._configs.keys())),
            client_sig,
            health_sig,
            breaker_sig,
            len(self._device_proxy_rssi),
        )
    def elect_cluster_roles(self, now: float | None = None) -> tuple[str, str]:
        """Elect deterministic `(primary, secondary)` cluster roles with hysteresis & zone diversity."""
        t = time.monotonic() if now is None else now
        fp: tuple[Any, ...] | None = None
        if now is None:
            fp = self._cluster_election_fingerprint()
            if self._cluster_cache_fp == fp and (t - self._cluster_cache_ts) < 1.0:
                return self._cluster_cache_result
        else:
            self._invalidate_cluster_cache()
        all_keys: list[str] = list(self._configs.keys())
        seen_keys = set(all_keys)
        for ck in self._clients:
            if ck not in seen_keys:
                all_keys.append(ck)
                seen_keys.add(ck)

        if not all_keys:
            self._cluster_primary = ""
            self._cluster_secondary = ""
            self._cluster_roles.clear()
            self._cluster_scores.clear()
            self._cluster_reason = "no_proxies"
            if now is None and fp is not None:
                self._cluster_cache_fp = fp
                self._cluster_cache_ts = t
                self._cluster_cache_result = ("", "")
            return ("", "")

        rssi_cutoff = t - _AFFINITY_STALE_S
        covered_devices: dict[str, int] = {}
        dev_rssi_by_proxy: dict[str, dict[str, float]] = {}
        for dev_key, pmap in self._device_proxy_rssi.items():
            for pkey, sample in pmap.items():
                if sample.last_seen >= rssi_cutoff:
                    covered_devices[pkey] = covered_devices.get(pkey, 0) + 1
                    dev_rssi_by_proxy.setdefault(pkey, {})[dev_key] = float(sample.ema_rssi)

        scores: dict[str, float] = {}
        eligible: list[str] = []
        roles: dict[str, str] = {}
        for k in all_keys:
            cl = self._clients.get(k)
            br = self._breakers.get(k)
            is_open = br is not None and br.state is BreakerState.OPEN
            has_conflict = bool(getattr(cl, "subscription_conflict", False)) if cl is not None else False
            if cl is None or not getattr(cl, "connected", False) or is_open or has_conflict:
                roles[k] = "standby"
                continue
            h = self._proxy_health.get(k)
            seed = self._health_seeds.get(k, {})
            if h is not None:
                sr = h.success_rate
            elif isinstance(seed.get("success_rate"), (int, float)):
                sr = float(seed["success_rate"])
            else:
                sr = 0.75
            sr_score = (sr - 0.5) * 24.0
            rtt = self._effective_rtt(k, cl)
            rtt_score = max(-15.0, 12.0 - min(float(rtt), 250.0) * 0.08) if isinstance(rtt, (int, float)) else 0.0
            ack_ms = h.ema_ack_ms if h is not None else None
            ack_score = max(-10.0, 8.0 - min(float(ack_ms), 2000.0) * 0.008) if isinstance(ack_ms, (int, float)) else 0.0
            adv_bonus = 15.0 if getattr(cl, "supports_adv_tx", False) else 0.0
            slot_bonus = min(4, max(0, int(getattr(cl, "connections_free", 0) or 0))) * 3.0
            cov_bonus = min(10.0, covered_devices.get(k, 0) * 1.2)
            br_penalty = -10.0 if (br is not None and br.state is BreakerState.HALF_OPEN) else 0.0
            total = 50.0 + sr_score + rtt_score + ack_score + adv_bonus + slot_bonus + cov_bonus + br_penalty
            scores[k] = round(total, 1)
            eligible.append(k)

        self._cluster_scores = scores
        if not eligible:
            self._cluster_primary = ""
            self._cluster_secondary = ""
            self._cluster_roles = roles
            self._cluster_reason = "no_eligible"
            if now is None and fp is not None:
                self._cluster_cache_fp = fp
                self._cluster_cache_ts = t
                self._cluster_cache_result = ("", "")
            return ("", "")

        eligible.sort(key=lambda pk: (scores[pk], pk), reverse=True)
        top_pk = eligible[0]
        top_score = scores[top_pk]
        prev_pri = self._cluster_primary
        prev_sec = self._cluster_secondary

        new_pri = top_pk
        reason = "initial"
        if prev_pri and prev_pri in scores:
            cur_score = scores[prev_pri]
            held_s = t - self._cluster_elected_at
            if prev_pri == top_pk or held_s < _ELECTION_MIN_HOLD_S or top_score < (cur_score + _ELECTION_HYSTERESIS):
                new_pri = prev_pri
                reason = self._cluster_reason or "steady"
            else:
                reason = "better_score_preempt"
        elif prev_pri:
            # Failover immediately; break close ties in favor of previous Secondary
            best_cand = top_pk
            if prev_sec and prev_sec in scores and scores[prev_sec] >= (top_score - 2.0):
                best_cand = prev_sec
            new_pri = best_cand
            reason = "failover"

        if new_pri != prev_pri:
            self._cluster_epoch += 1
            self._cluster_elected_at = t
            self._cluster_reason = reason
            _LOGGER.info(
                "Cluster Primary elected: %s (epoch=%d, reason=%s, score=%.1f)",
                new_pri,
                self._cluster_epoch,
                reason,
                scores.get(new_pri, 0.0),
            )
        elif not self._cluster_reason:
            self._cluster_reason = reason

        pri_cfg = self._configs.get(new_pri)
        pri_room = pri_cfg.room.strip().casefold() if (pri_cfg is not None and pri_cfg.room) else ""
        pri_devs = dev_rssi_by_proxy.get(new_pri, {})

        new_sec = ""
        best_sec_score = -1e9
        for k in eligible:
            if k == new_pri:
                continue
            k_cfg = self._configs.get(k)
            k_room = k_cfg.room.strip().casefold() if (k_cfg is not None and k_cfg.room) else ""
            room_bonus = 10.0 if (k_room and pri_room and k_room != pri_room) else 0.0
            disjoint = 0
            for dkey in dev_rssi_by_proxy.get(k, {}):
                if dkey not in pri_devs or pri_devs[dkey] < -75.0:
                    disjoint += 1
            zone_score = scores[k] + room_bonus + min(8.0, disjoint * 2.0)
            if zone_score > best_sec_score:
                best_sec_score = zone_score
                new_sec = k

        for k in eligible:
            if k == new_pri:
                roles[k] = "primary"
            elif k == new_sec:
                roles[k] = "secondary"
            else:
                roles[k] = "follower"

        self._cluster_primary = new_pri
        self._cluster_secondary = new_sec
        self._cluster_roles = roles
        if now is None and fp is not None:
            self._cluster_cache_fp = fp
            self._cluster_cache_ts = t
            self._cluster_cache_result = (new_pri, new_sec)
        return (new_pri, new_sec)
    @property
    def has_adv_tx(self) -> bool:
        """Return True when at least one connected proxy exposes `send_mesh_pdu`."""
        return any(bool(cl.connected and getattr(cl, "supports_adv_tx", False)) for cl in self._clients.values())
    @property
    def adv_tx_proxy_keys(self) -> list[str]:
        return [k for k, cl in self._clients.items() if cl.connected and getattr(cl, "supports_adv_tx", False)]
    @property
    def connected_proxy_keys(self) -> list[str]:
        return [k for k, cl in self._clients.items() if cl.connected]
    @property
    def subscription_conflicts(self) -> list[str]:
        """Return proxy keys currently reporting a BLE advertisement single-subscriber conflict."""
        return [k for k, cl in self._clients.items() if bool(getattr(cl, "subscription_conflict", False))]
    @property
    def candidate_count(self) -> int:
        cutoff = time.monotonic() - self._candidate_ttl_s
        for k, cand in list(self._candidates.items()):
            if cand.last_seen < cutoff:
                self._candidates.pop(k, None)
        return len(self._candidates)
    def _prune_nearby(self, store: collections.OrderedDict[str, dict], now: float) -> dict[str, dict]:
        cutoff = now - self._nearby_ttl_s
        for k, rec in list(store.items()):
            if float(rec.get("last_seen", 0.0)) < cutoff:
                store.pop(k, None)
        return dict(store)
    def get_nearby_unprov_sig(self) -> dict[str, dict]:
        return self._prune_nearby(self._nearby_unprov_sig, time.monotonic())
    def get_nearby_unprov_xiaomi(self) -> dict[str, dict]:
        return self._prune_nearby(self._nearby_unprov_xiaomi, time.monotonic())
    def get_nearby_mibeacon(self) -> dict[str, dict]:
        return self._prune_nearby(self._nearby_mibeacon, time.monotonic())
    def get_mismatched_network_ids(self) -> set[str]:
        if not self.mesh.keys_ready:
            return set()
        now = time.monotonic()
        cutoff = now - self._nearby_ttl_s
        own = self.mesh.network_id.hex()
        out: set[str] = set()
        for k, p in list(self._nearby_proxies.items()):
            if float(p.get("last_seen", 0.0)) < cutoff:
                self._nearby_proxies.pop(k, None)
                continue
            nid = str(p.get("network_id") or "")
            if nid and not p.get("matches_network") and nid != own:
                out.add(nid)
        return out
    def find_srcs_for_mac(self, mac: str) -> list[int]:
        """Return Mesh unicast `src` addresses recently observed originating from `mac`."""
        target = mac.strip().upper()
        if not target:
            return []
        cutoff = time.monotonic() - _SRC_TTL_S
        out: list[int] = []
        for src, (_ttl, seen_mac, ts) in list(self._src_best_ttl.items()):
            if ts < cutoff:
                self._src_best_ttl.pop(src, None)
                continue
            if seen_mac == target and 1 <= src <= 0x7FFF:
                out.append(src)
        return out
    def _proxy_tx_lock(self, proxy_key: str) -> asyncio.Lock:
        lk = self._proxy_tx_locks.get(proxy_key)
        if lk is None:
            lk = asyncio.Lock()
            put_lru(self._proxy_tx_locks, proxy_key, lk, limit=_MAX_PROXY_TRACKERS)
        else:
            self._proxy_tx_locks.move_to_end(proxy_key)
        return lk
    def _breaker_for(self, proxy_key: str) -> ProxyCircuitBreaker:
        br = self._breakers.get(proxy_key)
        if br is None:
            br = ProxyCircuitBreaker(failures=3, cooldown=10.0, max_cooldown=120.0)
            self._breakers[proxy_key] = br
        return br
    def _health_for(self, proxy_key: str) -> ProxyHealth:
        h = self._proxy_health.get(proxy_key)
        if h is None:
            h = ProxyHealth()
            self._proxy_health[proxy_key] = h
        return h
    def _effective_rtt(self, proxy_key: str, client: EspHomeProxyClient | None) -> float | None:
        rtt = getattr(client, "rtt_ms", None) if client is not None else None
        if isinstance(rtt, (int, float)) and not isinstance(rtt, bool) and math.isfinite(float(rtt)):
            return float(rtt)
        seed_rtt = self._health_seeds.get(proxy_key, {}).get("rtt_ms")
        if isinstance(seed_rtt, (int, float)) and math.isfinite(float(seed_rtt)):
            return float(seed_rtt)
        return None
    def _snapshot_client_rtt(self, proxy_key: str, client: EspHomeProxyClient | None) -> None:
        if self._configs and proxy_key not in self._configs:
            return
        rtt = getattr(client, "rtt_ms", None) if client is not None else None
        if isinstance(rtt, (int, float)) and not isinstance(rtt, bool) and math.isfinite(float(rtt)):
            clamped = round(max(1.0, min(2000.0, float(rtt))), 2)
            seed = self._health_seeds.get(proxy_key)
            if seed is None:
                seed = {}
                put_lru(self._health_seeds, proxy_key, seed, limit=64)
            else:
                self._health_seeds.move_to_end(proxy_key)
            seed["rtt_ms"] = clamped
    def export_health_seeds(self) -> dict[str, dict[str, float]]:
        """Export bounded per-proxy RTT, RSSI, and success-rate hints for fast restart warm-up."""
        if self._configs:
            for stale_key in [k for k in self._health_seeds if k not in self._configs]:
                self._health_seeds.pop(stale_key, None)
            keys = set(self._configs)
        else:
            keys = set(self._proxy_health) | set(self._clients) | set(self._health_seeds)
        out: dict[str, dict[str, float]] = {}
        for key in keys:
            entry: dict[str, float] = {}
            seed = self._health_seeds.get(key, {})
            rtt = self._effective_rtt(key, self._clients.get(key))
            if rtt is not None:
                entry["rtt_ms"] = round(max(1.0, min(2000.0, rtt)), 2)
            h = self._proxy_health.get(key)
            ema_rssi = h.ema_rssi if (h is not None and h.ema_rssi is not None) else seed.get("ema_rssi")
            if isinstance(ema_rssi, (int, float)) and math.isfinite(float(ema_rssi)):
                entry["ema_rssi"] = round(max(-127.0, min(0.0, float(ema_rssi))), 2)
            if h is not None and (h.successes > 0.0 or h.failures > 0.0):
                entry["success_rate"] = round(max(0.0, min(1.0, h.success_rate)), 4)
            elif isinstance(seed.get("success_rate"), (int, float)) and math.isfinite(float(seed["success_rate"])):
                entry["success_rate"] = round(max(0.0, min(1.0, float(seed["success_rate"]))), 4)
            if entry:
                out[key] = entry
        return out
    def import_health_seeds(self, seeds: Mapping[str, Any]) -> None:
        """Restore persisted per-proxy RTT, RSSI, and success-rate hints before ranking."""
        if not isinstance(seeds, Mapping):
            return
        if self._configs:
            for stale_key in [k for k in self._health_seeds if k not in self._configs]:
                self._health_seeds.pop(stale_key, None)
        for raw_key, raw_vals in seeds.items():
            key = str(raw_key or "").strip()
            if not key or not isinstance(raw_vals, Mapping):
                continue
            if self._configs and key not in self._configs:
                continue
            cleaned: dict[str, float] = {}
            raw_rtt = raw_vals.get("rtt_ms")
            if isinstance(raw_rtt, (int, float)) and not isinstance(raw_rtt, bool) and math.isfinite(float(raw_rtt)):
                rtt = round(max(1.0, min(2000.0, float(raw_rtt))), 2)
                cleaned["rtt_ms"] = rtt
                cl = self._clients.get(key)
                if cl is not None and getattr(cl, "rtt_ms", None) is None:
                    cl.rtt_ms = rtt
            raw_rssi = raw_vals.get("ema_rssi")
            if isinstance(raw_rssi, (int, float)) and not isinstance(raw_rssi, bool) and math.isfinite(float(raw_rssi)):
                rssi = round(max(-127.0, min(0.0, float(raw_rssi))), 2)
                cleaned["ema_rssi"] = rssi
                h = self._health_for(key)
                if h.ema_rssi is None:
                    h.ema_rssi = rssi
            raw_sr = raw_vals.get("success_rate")
            if isinstance(raw_sr, (int, float)) and not isinstance(raw_sr, bool) and math.isfinite(float(raw_sr)):
                sr = round(max(0.0, min(1.0, float(raw_sr))), 4)
                cleaned["success_rate"] = sr
                h = self._health_for(key)
                if h.successes == 0.0 and h.failures == 0.0:
                    h.successes = sr * 6.0
                    h.failures = (1.0 - sr) * 6.0
            if cleaned:
                put_lru(self._health_seeds, key, cleaned, limit=64)
    def _spawn_bg(self, coro: Awaitable[object], *, name: str = "") -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if asyncio.iscoroutine(coro):
                coro.close()
            return
        task = loop.create_task(coro, name=name or None)
        self._bg_tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            self._bg_tasks.discard(t)
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    t.exception()

        task.add_done_callback(_done)
    def _wake_gatt_manager(self) -> None:
        if self._gatt_wake is not None:
            self._gatt_wake.set()
    def _promote_primary_session(self) -> ActiveGattSession | None:
        """Promote the healthiest connected secondary session when `_session` is absent."""
        best: tuple[int, int, ActiveGattSession] | None = None
        for pk, s in list(self._sessions.items()):
            cl = self._clients.get(pk)
            if cl is None or not cl.connected:
                self._sessions.pop(pk, None)
                continue
            br = self._breakers.get(pk)
            br_tier = 1 if (br is None or br.healthy) else 0
            cand = (br_tier, int(round(s.ema_rssi)), s)
            if best is None or cand[:2] > best[:2]:
                best = cand
        self._session = best[2] if best is not None else None
        self._primary_key = self._session.proxy_key if self._session is not None else ""
        return self._session
    def _next_proxy_generation(self, proxy_key: str) -> int:
        self._proxy_gen_seq += 1
        gen = self._proxy_gen_seq
        self._proxy_generations[proxy_key] = gen
        return gen
    def _owns_proxy_generation(self, proxy_key: str, gen: int | None) -> bool:
        if gen is None:
            return proxy_key in self._configs
        return self._proxy_generations.get(proxy_key) == gen
    def _owns_client(
        self,
        proxy_key: str,
        client: EspHomeProxyClient,
        gen: int | None = None,
    ) -> bool:
        if self._clients.get(proxy_key) is not client:
            return False
        if gen is None:
            return True
        return (
            self._proxy_generations.get(proxy_key) == gen
            and self._client_generations.get(proxy_key) == gen
        )
    def _start_proxy_task(self, key: str, cfg: ProxyConfig) -> asyncio.Task:
        gen = self._next_proxy_generation(key)
        task = asyncio.create_task(
            self._proxy_runner(cfg, gen=gen),
            name=f"proxy-run-{key}",
        )
        self._tasks[key] = task
        return task
    def _clear_session(
        self,
        *,
        proxy_key: str | None = None,
        notify: bool = True,
        promote: bool = True,
        expected_gen: int | None = None,
    ) -> ActiveGattSession | None:
        if proxy_key is None:
            popped = self._session
            if popped is None and self._sessions:
                popped = next(iter(self._sessions.values()))
            self._sessions.clear()
            self._session_generations.clear()
            self._session = None
            self._primary_key = ""
            self._wake_gatt_manager()
            if notify and popped is not None:
                self._notify_gatt_disconnected()
            return popped

        if expected_gen is not None:
            sess_gen = self._session_generations.get(proxy_key)
            proxy_gen = self._proxy_generations.get(proxy_key)
            if sess_gen is not None:
                if sess_gen != expected_gen:
                    return None
            elif proxy_gen != expected_gen:
                return None

        popped = self._sessions.pop(proxy_key, None)
        self._session_generations.pop(proxy_key, None)
        if self._session is not None and self._session.proxy_key == proxy_key:
            popped = popped or self._session
            self._session = None
        if self._primary_key == proxy_key:
            self._primary_key = ""
        if popped is None:
            return None
        promoted = (self._promote_primary_session() if promote else None) if self._session is None else self._session
        self._wake_gatt_manager()
        if notify and promoted is None:
            self._notify_gatt_disconnected()
        return popped
    def set_proxies(self, proxies: list[ProxyConfig]) -> None:
        """Replace configured proxies; retains equivalent configs and restarts modified tasks once."""
        old_map = self._configs
        incoming = {p.key: p for p in proxies if p.enabled and p.host}
        removed = set(old_map.keys()) - set(incoming.keys())
        modified: set[str] = set()
        new_map: dict[str, ProxyConfig] = {}
        for k, cfg in incoming.items():
            prev = old_map.get(k)
            if prev is None:
                new_map[k] = cfg
            elif _proxy_config_equal(prev, cfg):
                new_map[k] = prev
            elif not _proxy_config_connection_changed(prev, cfg):
                prev.room = cfg.room
                new_map[k] = prev
            else:
                modified.add(k)
                new_map[k] = cfg
        self._configs = new_map
        self._invalidate_cluster_cache()

        for key in removed | modified:
            self._auth_warned_proxies.discard(key)
        for key in removed:
            self._breakers.pop(key, None)
            self._proxy_health.pop(key, None)
            self._health_seeds.pop(key, None)
            lk = self._proxy_tx_locks.get(key)
            if lk is not None and not lk.locked():
                self._proxy_tx_locks.pop(key, None)
            for ck in [k for k in self._candidates if k[0] == key]:
                self._candidates.pop(ck, None)
            for bk in [k for k in self._cand_backoff if k[0] == key]:
                self._cand_backoff.pop(bk, None)
            for pmap in self._device_proxy_rssi.values():
                pmap.pop(key, None)
            for dkey, aff in list(self._device_affinity.items()):
                if aff.owner_proxy == key:
                    self._device_affinity.pop(dkey, None)
                elif aff.backup_proxy == key:
                    aff.backup_proxy = ""
        for stale_seed in [k for k in self._health_seeds if k not in new_map]:
            self._health_seeds.pop(stale_seed, None)

        if not self._running:
            return
        for key in removed | modified:
            self._stop_proxy_task(key)
        for key, cfg in new_map.items():
            if key not in self._tasks or self._tasks[key].done():
                self._start_proxy_task(key, cfg)
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._gatt_wake = asyncio.Event()
        for key, cfg in list(self._configs.items()):
            self._start_proxy_task(key, cfg)
        self._manager_task = asyncio.create_task(self._gatt_manager_loop(), name="mesh-gatt-mgr")
