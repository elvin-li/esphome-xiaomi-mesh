from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.health', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MeshHealthTrackerSplitMixin1:
    __slots__ = ()

    def register(
        self,
        did: str,
        power_source: PowerSource,
        *,
        now: float | None = None,
        initial_online: bool = True,
    ) -> DeviceHealthRecord:
        ts = self._clock() if now is None else float(now)
        cfg = self.config
        grace = ts + max(0.0, cfg.startup_grace_min_s) + max(0.0, cfg.startup_grace_jitter_s) * self._rng()
        jitter = (
            max(0.0, cfg.direct_jitter_max_s) * self._rng()
            if power_source not in _PASSIVE_ONLY_POWER_SOURCES
            else 0.0
        )
        dims = HealthDimensions(
            alive=initial_online,
            reachable=initial_online,
            controllable=initial_online,
            fresh=initial_online,
        )
        rec = DeviceHealthRecord(
            did=did,
            power_source=power_source,
            state=HealthState.ONLINE if initial_online else HealthState.OFFLINE,
            last_seen=ts,
            last_trusted_ts=ts if initial_online else 0.0,
            grace_until=grace,
            jitter_s=jitter,
            offline_since=None if initial_online else ts,
            next_probe_at=0.0 if initial_online else (ts + max(0.0, cfg.offline_backoff_s)),
            dimensions=dims,
            shadow_state=HealthState.ONLINE if initial_online else HealthState.OFFLINE,
        )
        self._records[did] = rec
        return rec
    def unregister(self, did: str) -> None:
        self._records.pop(did, None)
        self._offline_reasons.pop(did, None)
    def get(self, did: str) -> DeviceHealthRecord | None:
        return self._records.get(did)
    def state_of(self, did: str) -> HealthState | None:
        rec = self._records.get(did)
        return rec.state if rec is not None else None
    def dimensions_of(self, did: str) -> HealthDimensions | None:
        rec = self._records.get(did)
        return rec.dimensions if rec is not None else None
    def clear(self) -> None:
        self._records.clear()
        self._offline_reasons.clear()
    def register_supply_binding(self, binding: PowerSupplyBinding) -> None:
        key = (binding.switch_did, int(binding.switch_siid))
        bucket = self._supply_bindings.setdefault(key, [])
        bucket[:] = [b for b in bucket if b.light_dids != binding.light_dids or b.mode != binding.mode]
        bucket.append(binding)
    def clear_supply_bindings(self) -> None:
        self._supply_bindings.clear()
    def on_switch_state_change(
        self,
        switch_did: str,
        switch_siid: int,
        is_on: bool,
        *,
        is_flex_mode: bool = False,
        now: float | None = None,
    ) -> list[str]:
        """Translate a wall-switch power change into probe hints (never direct offline)."""
        if is_flex_mode:
            return []
        bindings = self._supply_bindings.get((switch_did, int(switch_siid)))
        if not bindings:
            return []
        ts = self._clock() if now is None else float(now)
        affected: list[str] = []
        for binding in bindings:
            if binding.mode is SupplyBindingMode.FLEX_SWITCH:
                continue
            reason = "switch_power_off" if binding.mode is SupplyBindingMode.EXPLICIT_HARDWIRED else "inferred_switch_off"
            for light_did in binding.light_dids:
                rec = self._records.get(light_did)
                if rec is None or rec.power_source in _PASSIVE_ONLY_POWER_SOURCES:
                    continue
                if not is_on:
                    if self.submit_suspect_evidence(light_did, reason=reason, now=ts):
                        affected.append(light_did)
                elif binding.mode is SupplyBindingMode.EXPLICIT_HARDWIRED and rec.state is HealthState.OFFLINE:
                    rec.next_probe_at = ts
                    affected.append(light_did)
        return affected
    def register_probe_candidate(self, did: str, siid: int, piid: int, *, verified: bool = False) -> None:
        rec = self._records.get(did)
        if rec is None:
            return
        si = int(siid)
        pi = int(piid)
        for cmd in rec.probe_commands:
            if cmd.siid == si and cmd.piid == pi:
                if verified:
                    cmd.verified = True
                return
        if len(rec.probe_commands) >= _MAX_PROBE_COMMANDS:
            # Prefer evicting an unverified low-success entry
            evict_idx = next(
                (i for i, c in enumerate(rec.probe_commands) if not c.verified),
                len(rec.probe_commands) - 1,
            )
            rec.probe_commands.pop(evict_idx)
        rec.probe_commands.append(ProbeCommand(siid=si, piid=pi, verified=bool(verified)))
    def select_probe_command(self, did: str) -> ProbeCommand | None:
        rec = self._records.get(did)
        if rec is None or not rec.probe_commands:
            return None
        verified = [c for c in rec.probe_commands if c.verified]
        pool = verified if verified else rec.probe_commands
        return max(pool, key=lambda c: (c.verified, c.success_rate, c.success_count, -c.fail_count))
    def _record_offline_reason(self, did: str, reason: str) -> None:
        if did in self._offline_reasons:
            self._offline_reasons.move_to_end(did)
        self._offline_reasons[did] = reason
        while len(self._offline_reasons) > _MAX_DIAG_REASONS:
            self._offline_reasons.popitem(last=False)
    def _bump_outcome(self, outcome: ProbeOutcome) -> None:
        self._outcome_counts[outcome.value] = self._outcome_counts.get(outcome.value, 0) + 1
    def record_seen(
        self,
        did: str,
        *,
        source: TrafficSource = TrafficSource.PASSIVE_PROP_EVENT,
        now: float | None = None,
        rtt_ms: float | None = None,
        proxy: str = "",
        siid: int | None = None,
        piid: int | None = None,
    ) -> bool:
        """Record inbound traffic with strict source separation.

        - ``CACHED_OR_REPLAY``: ignored completely.
        - ``PASSIVE_BEACON``: updates passive EMA/quantiles and ``alive``/``fresh`` only;
          an ``OFFLINE`` device transitions to ``SUSPECT`` (not unconditionally ``ONLINE``).
        - ``PASSIVE_PROP_EVENT`` / ``PROBE_REPLY`` / ``CONTROL_ACK``: updates generation &
          trusted timestamp, marks ``alive/reachable/controllable/fresh = True``, wakes
          ``OFFLINE -> ONLINE`` immediately (returns ``True``), and never pollutes passive EMA.
        """
        if source is TrafficSource.CACHED_OR_REPLAY:
            return False
        rec = self._records.get(did)
        if rec is None:
            return False
        ts = self._clock() if now is None else float(now)
        cfg = self.config

        if rtt_ms is not None and math.isfinite(rtt_ms) and rtt_ms >= 0.0:
            rec.rtt_samples_ms.append(float(rtt_ms))
        if proxy:
            rec.best_proxy = proxy

        if source is TrafficSource.PASSIVE_BEACON:
            if rec.last_beacon_ts > 0.0:
                dt = ts - rec.last_beacon_ts
                if dt >= 1.0:
                    clamped = min(cfg.ema_max_interval_s, max(cfg.ema_min_interval_s, dt))
                    rec.passive_intervals.append(clamped)
                    if rec.ema_interval is None:
                        rec.ema_interval = clamped
                    else:
                        updated = cfg.ema_alpha * clamped + (1.0 - cfg.ema_alpha) * rec.ema_interval
                        rec.ema_interval = min(cfg.ema_max_interval_s, max(cfg.ema_min_interval_s, updated))
                    rec.has_periodic_traffic = True
            rec.last_beacon_ts = ts
            rec.last_seen = ts
            rec.dimensions.alive = True
            rec.dimensions.fresh = True
            if rec.state is HealthState.OFFLINE:
                # MAC-only beacon does not prove controllability; trigger fast probe confirmation.
                if rec.power_source in _PASSIVE_ONLY_POWER_SOURCES:
                    rec.state = HealthState.ONLINE
                    rec.shadow_state = HealthState.ONLINE
                    rec.offline_since = None
                    rec.offline_reason = ""
                    rec.generation += 1
                    rec.last_trusted_ts = ts
                    return True
                rec.state = HealthState.SUSPECT
                rec.suspect_since = ts
                rec.suspect_reason = "beacon_seen_after_offline"
                rec.retry_count = 0
                rec.next_probe_at = ts
                return False
            if rec.state is HealthState.SUSPECT and rec.dimensions.controllable:
                rec.state = HealthState.ONLINE
                rec.shadow_state = HealthState.ONLINE
                rec.suspect_since = None
                rec.suspect_reason = ""
                rec.retry_count = 0
                rec.next_probe_at = 0.0
            return False

        # Trusted decrypted traffic (PASSIVE_PROP_EVENT, PROBE_REPLY, CONTROL_ACK)
        rec.generation += 1
        rec.last_trusted_ts = ts
        rec.last_seen = ts
        rec.retry_count = 0
        rec.suspect_since = None
        rec.suspect_reason = ""
        rec.offline_since = None
        rec.offline_reason = ""
        rec.next_probe_at = 0.0
        rec.dimensions.alive = True
        rec.dimensions.reachable = True
        rec.dimensions.controllable = True
        rec.dimensions.fresh = True
        if siid is not None and piid is not None:
            self.register_probe_candidate(did, siid, piid, verified=True)
            for cmd in rec.probe_commands:
                if cmd.siid == int(siid) and cmd.piid == int(piid):
                    cmd.verified = True
                    break
        prev = rec.state
        rec.state = HealthState.ONLINE
        rec.shadow_state = HealthState.ONLINE
        return prev is HealthState.OFFLINE
    def submit_suspect_evidence(
        self,
        did: str,
        *,
        reason: str = "control_timeout",
        now: float | None = None,
        generation: int | None = None,
    ) -> bool:
        """Submit suspect evidence without ever bypassing the probe state machine."""
        rec = self._records.get(did)
        if rec is None or rec.power_source in _PASSIVE_ONLY_POWER_SOURCES:
            return False
        if generation is not None and generation != rec.generation:
            self._bump_outcome(ProbeOutcome.CANCELLED_BY_FRESH_TRAFFIC)
            return False
        ts = self._clock() if now is None else float(now)
        if rec.state is HealthState.ONLINE:
            rec.state = HealthState.SUSPECT
            rec.suspect_since = ts
            rec.suspect_reason = reason
            rec.retry_count = 0
            rec.next_probe_at = ts
            return True
        if rec.state is HealthState.SUSPECT:
            rec.next_probe_at = min(rec.next_probe_at, ts)
            if not rec.suspect_reason:
                rec.suspect_reason = reason
            return True
        return False
    def mark_suspect_immediately(self, did: str, *, now: float | None = None) -> bool:
        """Backward-compatible alias for :meth:`submit_suspect_evidence`."""
        return self.submit_suspect_evidence(did, reason="control_timeout", now=now)
    def mark_offline_external(self, did: str, *, reason: str = "external", now: float | None = None) -> None:
        """Align tracker state when an authoritative external source marks a device offline."""
        rec = self._records.get(did)
        if rec is None:
            return
        ts = self._clock() if now is None else float(now)
        rec.state = HealthState.OFFLINE
        rec.shadow_state = HealthState.OFFLINE
        rec.suspect_since = None
        rec.suspect_reason = ""
        rec.offline_since = ts
        rec.offline_reason = reason
        rec.dimensions.alive = False
        rec.dimensions.reachable = False
        rec.dimensions.controllable = False
        rec.dimensions.fresh = False
        rec.next_probe_at = ts + max(0.0, self.config.offline_backoff_s)
        self._record_offline_reason(did, reason)
    def silence_timeout_for(self, rec: DeviceHealthRecord) -> float:
        cfg = self.config
        loss = rec.packet_loss_rate
        if _NATIVE_SILENCE_TIMEOUT is not None:
            return float(
                _NATIVE_SILENCE_TIMEOUT(
                    rec.has_periodic_traffic,
                    rec.ema_interval,
                    list(rec.passive_intervals),
                    rec.power_source is PowerSource.UNKNOWN,
                    loss,
                    rec.jitter_s,
                    cfg.min_silence_timeout_s,
                    cfg.max_silence_timeout_s,
                    cfg.fallback_silence_timeout_s,
                    cfg.unknown_silence_timeout_s,
                    cfg.silence_multiplier,
                    cfg.direct_jitter_max_s,
                    cfg.fallback_jitter_max_s,
                )
            )
        if rec.has_periodic_traffic and rec.ema_interval is not None:
            p75 = _percentile(rec.passive_intervals, 0.75)
            base_interval = (
                (0.5 * rec.ema_interval + 0.5 * p75) if p75 is not None else rec.ema_interval
            )
            scaled = base_interval * cfg.silence_multiplier * (1.0 + loss * 2.0)
            clamped = min(cfg.max_silence_timeout_s, max(cfg.min_silence_timeout_s, scaled))
            return clamped + rec.jitter_s
        if rec.power_source is PowerSource.UNKNOWN:
            return cfg.unknown_silence_timeout_s * (1.0 + loss) + rec.jitter_s
        scale = cfg.fallback_jitter_max_s / max(cfg.direct_jitter_max_s, 1e-6)
        return cfg.fallback_silence_timeout_s * (1.0 + loss) + (rec.jitter_s * scale)
    def probe_timeout_for(self, rec: DeviceHealthRecord) -> float:
        cfg = self.config
        if not rec.rtt_samples_ms:
            return cfg.probe_timeout_s
        if _NATIVE_PROBE_TIMEOUT is not None:
            return float(
                _NATIVE_PROBE_TIMEOUT(
                    list(rec.rtt_samples_ms),
                    rec.packet_loss_rate,
                    cfg.probe_timeout_s,
                    cfg.min_probe_timeout_s,
                    cfg.max_probe_timeout_s,
                )
            )
        p90_s = (_percentile(rec.rtt_samples_ms, 0.90) or 0.0) / 1000.0
        est = max(cfg.probe_timeout_s * 0.6, p90_s * 2.5) * (1.0 + rec.packet_loss_rate * 0.5)
        return min(cfg.max_probe_timeout_s, max(cfg.min_probe_timeout_s, est))
    def evaluate_due(self, *, now: float | None = None) -> tuple[list[str], list[str]]:
        """Evaluate all records and return ``(due_probes, newly_offline)``."""
        ts = self._clock() if now is None else float(now)
        cfg = self.config
        suspect_due: list[str] = []
        offline_due: list[str] = []
        newly_offline: list[str] = []
        for rec in self._records.values():
            if rec.power_source is PowerSource.EVENT_ONLY:
                continue
            if rec.power_source in (PowerSource.BATTERY, PowerSource.SLEEPY):
                if rec.state is HealthState.ONLINE and (ts - rec.last_seen) > cfg.battery_timeout_s:
                    rec.shadow_state = HealthState.OFFLINE
                    if cfg.shadow_mode:
                        self._shadow_deltas += 1
                    else:
                        rec.state = HealthState.OFFLINE
                        rec.offline_since = ts
                        rec.offline_reason = "battery_timeout"
                        rec.dimensions = HealthDimensions(False, False, False, False)
                        self._record_offline_reason(rec.did, "battery_timeout")
                        newly_offline.append(rec.did)
                continue
            if rec.probe_inflight:
                continue
            if rec.state is HealthState.ONLINE:
                if ts >= rec.grace_until and (ts - rec.last_seen) > self.silence_timeout_for(rec):
                    rec.state = HealthState.SUSPECT
                    rec.suspect_since = ts
                    rec.suspect_reason = "silence_timeout"
                    rec.retry_count = 0
                    rec.next_probe_at = ts
                    suspect_due.append(rec.did)
            elif rec.state is HealthState.SUSPECT:
                has_verified = any(c.verified for c in rec.probe_commands)
                all_candidates_exhausted = (
                    not rec.probe_commands
                    or all(c.fail_count >= max(1, cfg.probe_max_retries) for c in rec.probe_commands)
                )
                unverified_timeout = max(
                    cfg.unverified_offline_timeout_s,
                    self.silence_timeout_for(rec) * 3.0,
                )
                if (
                    not has_verified
                    and all_candidates_exhausted
                    and cfg.unverified_offline_timeout_s > 0
                    and (ts - rec.last_seen) > unverified_timeout
                ):
                    rec.shadow_state = HealthState.OFFLINE
                    if cfg.shadow_mode:
                        self._shadow_deltas += 1
                        rec.next_probe_at = ts + max(0.0, cfg.offline_backoff_s)
                    else:
                        rec.state = HealthState.OFFLINE
                        rec.suspect_since = None
                        rec.offline_since = ts
                        rec.offline_reason = "unverified_silence_timeout"
                        rec.dimensions = HealthDimensions(False, False, False, False)
                        rec.next_probe_at = ts + max(0.0, cfg.offline_backoff_s)
                        self._record_offline_reason(rec.did, "unverified_silence_timeout")
                        newly_offline.append(rec.did)
                elif ts >= rec.next_probe_at:
                    suspect_due.append(rec.did)
            elif rec.state is HealthState.OFFLINE:
                if cfg.offline_backoff_s > 0 and ts >= rec.next_probe_at:
                    offline_due.append(rec.did)
        return suspect_due + offline_due, newly_offline
    def record_probe_result(
        self,
        did: str,
        *,
        responded: bool | None = None,
        outcome: ProbeOutcome | None = None,
        start_generation: int | None = None,
        start_trusted_ts: float | None = None,
        proxy: str = "",
        bearer: str = "",
        rtt_ms: float | None = None,
        cmd: ProbeCommand | None = None,
        now: float | None = None,
    ) -> bool | None:
        """Apply the outcome of an active probe with generation/freshness protection."""
        rec = self._records.get(did)
        if rec is None:
            return None
        ts = self._clock() if now is None else float(now)
        cfg = self.config

        if outcome is None:
            outcome = ProbeOutcome.RESPONDED if responded else ProbeOutcome.NO_RESPONSE

        if outcome is not ProbeOutcome.RESPONDED and (
            (start_generation is not None and rec.generation != start_generation)
            or (start_trusted_ts is not None and rec.last_trusted_ts > start_trusted_ts)
        ):
            self._bump_outcome(ProbeOutcome.CANCELLED_BY_FRESH_TRAFFIC)
            return None

        self._bump_outcome(outcome)
        if proxy:
            rec.last_probe_proxy = proxy
        if bearer:
            rec.last_probe_bearer = bearer

        if outcome is ProbeOutcome.RESPONDED:
            rec.probe_outcomes.append(True)
            if cmd is not None:
                cmd.verified = True
                cmd.success_count += 1
            woke = self.record_seen(
                did,
                source=TrafficSource.PROBE_REPLY,
                now=ts,
                rtt_ms=rtt_ms,
                proxy=proxy,
                siid=cmd.siid if cmd is not None else None,
                piid=cmd.piid if cmd is not None else None,
            )
            return True if woke else None

        if outcome in _NON_FAILURE_OUTCOMES:
            if rec.state is HealthState.SUSPECT:
                delay = cfg.retry_backoff_base_s * (1.5 ** min(rec.retry_count, 4))
                rec.next_probe_at = ts + delay
            elif rec.state is HealthState.OFFLINE:
                rec.next_probe_at = ts + max(0.0, cfg.offline_backoff_s)
            return None

        # Genuine NO_RESPONSE when TX succeeded and observer RX is healthy
        if cmd is not None and not cmd.verified:
            cmd.fail_count += 1
            self._bump_outcome(ProbeOutcome.UNVERIFIED_COMMAND)
            if rec.state is HealthState.SUSPECT:
                has_untried = any(c.fail_count == 0 for c in rec.probe_commands)
                if has_untried:
                    delay = cfg.retry_backoff_base_s
                else:
                    min_fails = min((c.fail_count for c in rec.probe_commands), default=1)
                    raw_delay = cfg.retry_backoff_base_s * (1.5 ** min(max(0, min_fails - 1), 12))
                    cap = max(cfg.retry_backoff_base_s, cfg.offline_backoff_s) if cfg.offline_backoff_s > 0 else raw_delay
                    delay = min(cap, raw_delay)
                rec.next_probe_at = ts + delay
            elif rec.state is HealthState.OFFLINE:
                rec.next_probe_at = ts + max(0.0, cfg.offline_backoff_s)
            return None
        if cmd is not None:
            cmd.fail_count += 1
        rec.probe_outcomes.append(False)

        if rec.state is HealthState.SUSPECT:
            rec.retry_count += 1
            if rec.retry_count >= max(1, cfg.probe_max_retries):
                rec.shadow_state = HealthState.OFFLINE
                if cfg.shadow_mode:
                    self._shadow_deltas += 1
                    rec.next_probe_at = ts + max(0.0, cfg.offline_backoff_s)
                    return None
                reason = rec.suspect_reason or "probe_timeout"
                rec.state = HealthState.OFFLINE
                rec.suspect_since = None
                rec.offline_since = ts
                rec.offline_reason = reason
                rec.dimensions = HealthDimensions(False, False, False, False)
                rec.next_probe_at = ts + max(0.0, cfg.offline_backoff_s)
                self._record_offline_reason(did, reason)
                return False
            delay = cfg.retry_backoff_base_s * (1.5 ** (rec.retry_count - 1))
            rec.next_probe_at = ts + delay
            return None
        if rec.state is HealthState.OFFLINE:
            rec.next_probe_at = ts + max(0.0, cfg.offline_backoff_s)
        return None
    def suspect_count(self) -> int:
        return sum(1 for rec in self._records.values() if rec.state is HealthState.SUSPECT)
    def avalanche_detected(self) -> bool:
        return self.suspect_count() > self.config.avalanche_suspect_threshold
    def has_active_devices(self) -> bool:
        return any(rec.power_source not in _PASSIVE_ONLY_POWER_SOURCES for rec in self._records.values())
    def diagnostics(self, *, observer: LifeguardObserver | None = None) -> dict[str, Any]:
        now = self._clock()
        state_counts: dict[str, int] = {s.value: 0 for s in HealthState}
        power_counts: dict[str, int] = {p.value: 0 for p in PowerSource}
        for rec in self._records.values():
            state_counts[rec.state.value] += 1
            power_counts[rec.power_source.value] += 1
        data: dict[str, Any] = {
            "total": len(self._records),
            "state_counts": state_counts,
            "power_counts": power_counts,
            "outcomes": dict(self._outcome_counts),
            "shadow_mode": self.config.shadow_mode,
            "shadow_deltas": self._shadow_deltas,
            "offline_reasons": dict(self._offline_reasons),
        }
        if observer is not None:
            data["lifeguard"] = observer.diagnostics(now)
        return data
