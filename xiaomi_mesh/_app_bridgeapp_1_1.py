from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.app', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _BridgeAppSplitMixin1:
    __slots__ = ()

    @property
    def cloud_qr(self) -> MiCloudQrManager:
        if self._cloud_qr is None:
            from .mi_cloud import MiCloudQrManager

            self._cloud_qr = MiCloudQrManager()
        return self._cloud_qr
    def subscribe_sse(self) -> queue.Queue[tuple[str, dict[str, Any]]] | None:
        """Register and return a bounded queue for real-time SSE updates, or None if full/stopping."""
        q: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue(maxsize=64)
        with self._sse_lock:
            if self._stopping or len(self._sse_subs) >= 64:
                return None
            self._sse_subs.add(q)
        return q  # type: ignore[return-value]
    def unsubscribe_sse(self, q: queue.Queue[tuple[str, dict[str, Any]]]) -> None:
        """Remove an SSE subscriber queue."""
        with self._sse_lock:
            self._sse_subs.discard(q)  # type: ignore[arg-type]
    def _broadcast_sse(self, ev_name: str, payload: dict[str, Any]) -> None:
        with self._sse_lock:
            subs = list(self._sse_subs)
        if not subs:
            return
        msg = (ev_name, payload)
        for q in subs:
            if ev_name == "status_dirty":
                replaced = False
                with q.mutex:
                    for idx in range(len(q.queue) - 1, -1, -1):
                        queued = q.queue[idx]
                        if queued is not None and isinstance(queued, tuple) and queued[0] == "status_dirty":
                            q.queue[idx] = msg
                            replaced = True
                            break
                if replaced:
                    continue
            try:
                q.put_nowait(msg)
            except queue.Full:
                with contextlib.suppress(queue.Empty):
                    q.get_nowait()
                with contextlib.suppress(queue.Full):
                    q.put_nowait(msg)
    def bump_rev(self) -> int:
        self._rev += 1
        self._status_cache = None
        self._broadcast_sse("status_dirty", {"rev": self._rev})
        return self._rev
    def _log_event(self, kind: str, summary: str) -> None:
        self._event_seq += 1
        ts = datetime.now().strftime("%H:%M:%S")
        evt_dict = {"id": self._event_seq, "ts": ts, "kind": kind, "summary": summary}
        self._recent_events.append(evt_dict)
        self._broadcast_sse("event", evt_dict)
        self.bump_rev()
    def _load_mesh_state(self) -> None:
        if not self._mesh_state_path.is_file() or self._mesh_state_path.is_symlink():
            return
        try:
            raw = self._mesh_state_path.read_bytes()
            if not raw or len(raw) > 256 * 1024:
                return
            data = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(data, dict):
            return
        seeds = data.get("proxy_seeds")
        if isinstance(seeds, dict):
            imp_fn = getattr(self.pool, "import_health_seeds", None)
            if callable(imp_fn):
                with contextlib.suppress(Exception):
                    imp_fn(seeds)
            self._last_saved_proxy_seeds = {
                str(k): dict(v) for k, v in seeds.items() if isinstance(v, dict)
            }
        raw_reset = data.get("reset_pending_dids")
        if isinstance(raw_reset, list):
            self._loaded_reset_pending_dids = {str(x).strip() for x in raw_reset if str(x or "").strip()}
        self.self_healer.import_state(data.get("self_heal"))
    def _save_mesh_state(self, *, fsync: bool = True) -> None:
        exp_fn = getattr(self.pool, "export_health_seeds", None)
        seeds: dict[str, dict[str, float]] = {}
        if callable(exp_fn):
            try:
                raw_seeds = exp_fn()
                if isinstance(raw_seeds, dict):
                    seeds = raw_seeds
            except Exception:
                seeds = {}
        if seeds and self._last_saved_proxy_seeds is not None and proxy_seeds_within_epsilon(
            seeds, self._last_saved_proxy_seeds
        ):
            seeds_out = {str(k): dict(v) for k, v in self._last_saved_proxy_seeds.items()}
        else:
            seeds_out = {str(k): dict(v) for k, v in seeds.items() if isinstance(v, dict)}
        pending_dids = sorted(
            d.did for d in self.mesh.devices_by_did.values() if d.saved and d.factory_reset_pending
        )
        sh_state = self.self_healer.export_state()
        if not seeds_out and not pending_dids and not sh_state.get("frozen_prefs") and not sh_state.get("history"):
            return
        payload = {
            "proxy_seeds": seeds_out,
            "reset_pending_dids": pending_dids,
            "self_heal": sh_state,
        }
        digest = hashlib.blake2b(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
            digest_size=16,
        ).digest()
        now = time.monotonic()
        if not fsync and digest == self._last_saved_mesh_state_digest:
            return
        if not fsync and (now - self._last_meta_save_ts) < 60.0 and self._last_saved_mesh_state_digest is not None:
            return
        with contextlib.suppress(OSError):
            atomic_write_json(self._mesh_state_path, payload, mode=0o600, fsync=fsync)
            self._last_saved_mesh_state_digest = digest
            self._last_meta_save_ts = now
            if seeds_out:
                self._last_saved_proxy_seeds = {str(k): dict(v) for k, v in seeds_out.items()}
    def _commit_mesh_seq_iv(
        self,
        *,
        target_seq: int,
        target_iv: int,
        target_reserved: int | None = None,
        reset_reserved: bool = False,
        fsync: bool = False,
        propagate_error: bool = False,
    ) -> bool:
        """Persist SEQ/IV to disk and update confirmed watermarks ONLY on write success."""
        try:
            self.store.persist_seq_iv(target_seq, target_iv, fsync=fsync)
        except OSError as exc:
            if propagate_error:
                raise
            _LOGGER.warning("Failed to persist Mesh SEQ/IV (seq=%s iv=%s): %s", target_seq, target_iv, exc)
            return False
        if target_reserved is not None:
            self._reserved_seq = (
                target_reserved if reset_reserved else max(self._reserved_seq, target_reserved)
            )
        self._persisted_seq = target_seq
        self._persisted_iv = target_iv
        self._last_persist_ts = time.monotonic()
        return True
    def _maybe_persist_mesh_state(self, *, force: bool = False) -> None:
        if force:
            self._save_mesh_state(fsync=True)
        if not self.mesh.keys_ready:
            return
        seq_exhausted = self.mesh.seq > self._reserved_seq or self._reserved_seq <= 0
        iv_changed = self.mesh.iv_index != self._persisted_iv
        seq_unconfirmed = self.mesh.seq > self._persisted_seq
        if not force and not iv_changed and not seq_exhausted and not seq_unconfirmed:
            return
        target_reserved = (
            min(0xFFFFFF, self.mesh.seq + _SEQ_BLOCK_RESERVE)
            if (seq_exhausted or self._reserved_seq <= 0)
            else self._reserved_seq
        )
        target_seq = self.mesh.seq if self._stopping else max(self.mesh.seq, target_reserved)
        if not self._commit_mesh_seq_iv(
            target_seq=target_seq,
            target_iv=self.mesh.iv_index,
            target_reserved=target_reserved,
            fsync=force or seq_exhausted or iv_changed or seq_unconfirmed,
        ):
            return
        if not force:
            self._save_mesh_state(fsync=False)
    def update_mqtt_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        """Validate, persist, and apply updated MQTT bridge settings."""
        new_mq = self.store.set_mqtt(cfg)
        self.mqtt.update_config(new_mq)
        for dev in list(self.mesh.devices_by_did.values()):
            if dev.saved:
                self.mqtt.register_mesh_device(dev, force=True)
        self._republish_all_mqtt()
        self.bump_rev()
        return new_mq
    def _republish_all_mqtt(self) -> None:
        for dev in list(self.mesh.devices_by_did.values()):
            if not dev.saved or dev.pri_address <= 0:
                continue
            self.mqtt.register_mesh_device(dev, force=False)
            for (siid, piid), val in list(dev.last_values.items()):
                self.mqtt.publish_mesh_state(dev, siid, piid, val)
        saved_mb = self.store.mibeacon_keys_by_mac()
        for mac, bucket in list(self._mb_readings.items()):
            if not bucket:
                continue
            meta_rec = self._mb_meta.get(mac) or {}
            saved_row = saved_mb.get(mac)
            did = (
                str(saved_row.get("did") or "") if saved_row else ""
            ) or str(meta_rec.get("did") or f"ble_{mac.replace(':', '').lower()}")
            name = (
                str(saved_row.get("name") or "") if saved_row else ""
            ) or str(meta_rec.get("name") or f"MiBeacon {mac[-5:]}")
            model = (
                str(saved_row.get("model") or "") if saved_row else ""
            ) or str(meta_rec.get("model") or "Xiaomi MiBeacon")
            room = str(saved_row.get("room") or "") if saved_row else ""
            key_specs = meta_rec.get("key_specs") or {}
            for key, val in list(bucket.items()):
                if key == "action":
                    continue
                comp, meta = key_specs.get(key, ("sensor", {}))
                self.mqtt.publish_mibeacon_reading(did, name, key, val, comp, meta, model=model, room=room)
    def _on_mqtt_connect(self) -> None:
        if self._loop is not None and self._loop.is_running():
            try:
                self._loop.call_soon_threadsafe(self._republish_all_mqtt)
                return
            except RuntimeError:
                pass
        self._republish_all_mqtt()
    def reload_mesh_config(self, *, force_mqtt: bool = False) -> bool:
        m = self.store.config["mesh"]
        self._cmd_verify_enabled = bool(m.get("command_verify", True))
        try:
            self._cmd_verify_retries = max(0, min(3, int(m.get("command_retries", 2))))
        except (ValueError, TypeError):
            self._cmd_verify_retries = 2
        prev_unsaved = [d for d in self.mesh.devices_by_did.values() if not d.saved]
        prev_state = {
            did: (
                dict(d.last_values),
                d.last_seen,
                d.last_event,
                d.learned_proto,
                d.sig_lightness_scale,
                dict(d.learned_rules),
                d.last_rssi,
                d.last_bearer,
                d.last_proxy,
                d.factory_reset_pending,
                d.factory_reset_at,
                dict(d.restore_prefs),
            )
            for did, d in self.mesh.devices_by_did.items()
        }
        prev_net_id = self._last_net_id

        self.mesh.devices_by_did.clear()
        self.mesh.devices_by_mac.clear()
        self.mesh.addr_to_dev.clear()
        self.mesh.dev_keys_by_addr.clear()
        self.mesh._registered_spans.clear()
        ok = False
        if m.get("net_key") and m.get("app_key"):
            cur_live_seq = self.mesh.seq if (self.mesh.keys_ready and self._reserved_seq > 0) else 1
            eff_seq = max(1, int(m.get("seq", 1)), cur_live_seq if cur_live_seq <= self._reserved_seq else 1)
            ok = self.mesh.configure(
                net_key_hex=str(m["net_key"]),
                app_key_hex=str(m["app_key"]),
                iv_index=int(m.get("iv_index", 0)),
                unicast_address=int(m.get("unicast_address", 1)),
                seq=eff_seq,
            )
            if ok:
                new_net = self.mesh.network_id != prev_net_id
                if new_net:
                    self._reserved_seq = 0
                if (
                    self._reserved_seq <= 0
                    or new_net
                    or self.mesh.seq > self._reserved_seq
                    or self.mesh.iv_index != self._persisted_iv
                ):
                    target_reserved = min(0xFFFFFF, self.mesh.seq + _SEQ_BLOCK_RESERVE)
                    target_seq = self.mesh.seq if self._stopping else max(self.mesh.seq, target_reserved)
                    self._commit_mesh_seq_iv(
                        target_seq=target_seq,
                        target_iv=self.mesh.iv_index,
                        target_reserved=target_reserved,
                        reset_reserved=new_net,
                        fsync=False,
                    )
        else:
            self.mesh.keys_ready = False
            self._reserved_seq = 0

        new_net_id = self.mesh.network_id if self.mesh.keys_ready else b""
        network_changed = new_net_id != prev_net_id
        self._last_net_id = new_net_id

        needs_spec_fetch = False
        for dev in self.store.mesh_devices():
            if not network_changed and dev.did in prev_state:
                (
                    dev.last_values,
                    dev.last_seen,
                    dev.last_event,
                    dev.learned_proto,
                    dev.sig_lightness_scale,
                    dev.learned_rules,
                    dev.last_rssi,
                    dev.last_bearer,
                    dev.last_proxy,
                    dev.factory_reset_pending,
                    dev.factory_reset_at,
                    prev_rprefs,
                ) = prev_state[dev.did]
                if not dev.restore_prefs and prev_rprefs:
                    dev.restore_prefs = prev_rprefs
            if dev.model or dev.urn:
                sp = self.spec_registry.get_cached_spec(model=dev.model, urn=dev.urn)
                if sp is not None:
                    dev.spec = sp
                    if not dev.urn and sp.urn:
                        dev.urn = sp.urn
                else:
                    needs_spec_fetch = True
            if dev.did in self._loaded_reset_pending_dids and not dev.factory_reset_pending:
                dev.factory_reset_pending = True
                if dev.factory_reset_at <= 0.0:
                    dev.factory_reset_at = time.monotonic()
            self.mesh.register_device(dev)
            self.mqtt.register_mesh_device(dev, force=force_mqtt)
        self._loaded_reset_pending_dids.clear()

        if (
            needs_spec_fetch
            and self._loop is not None
            and self._loop.is_running()
            and (self._spec_task is None or self._spec_task.done())
        ):
            self._spec_task = self._loop.create_task(self.sync_missing_specs(), name="miot-spec-sync")

        # Keep unsaved auto-discovered devices if we are still on the same Mesh network
        if not network_changed:
            for udev in prev_unsaved:
                if self.mesh.is_provisioner_address(udev.pri_address):
                    continue
                if udev.pri_address not in self.mesh.addr_to_dev and udev.did not in self.mesh.devices_by_did:
                    if udev.mac and (owner := self.mesh.devices_by_mac.get(udev.mac)) is not None and owner.saved:
                        udev.mac = ""
                    self.mesh.register_device(udev)

        if network_changed:
            self.mesh.rx_adv_unmatched = 0
            self.pool.recheck_nearby_network_matches()
            if self.local_ble is not None:
                self.local_ble.reset_network()
        self.bump_rev()
        return ok
    async def sync_missing_specs(self) -> int:
        """Resolve MIoT-Spec definitions for any device with `model`/`urn` not yet in offline catalog."""
        targets = [
            dev
            for dev in list(self.mesh.devices_by_did.values())
            if dev.spec is None and (dev.model or dev.urn)
        ]
        resolved = 0
        for dev in targets:
            try:
                sp = await asyncio.to_thread(
                    self.spec_registry.fetch_spec,
                    model=dev.model,
                    urn=dev.urn,
                    timeout=8.0,
                )
            except asyncio.CancelledError:
                return resolved
            except Exception:
                sp = None
            if sp is not None:
                dev.spec = sp
                normalize_single_light_sig_rules(dev)
                if not dev.urn and sp.urn:
                    dev.urn = sp.urn
                if dev.saved:
                    self.mqtt.register_mesh_device(dev, force=True)
                resolved += 1
        if resolved and self.spec_registry.dirty:
            self.spec_registry.save_cache_file(self._spec_cache_path)
        if resolved:
            self.bump_rev()
        return resolved
    async def reload_proxies(self) -> None:
        proxies = [
            ProxyConfig(
                host=str(p.get("host") or ""),
                port=int(p.get("port") or 6053),
                noise_psk=str(p.get("noise_psk") or ""),
                name=str(p.get("name") or ""),
                enabled=bool(p.get("enabled", True)),
                room=str(p.get("room") or ""),
            )
            for p in self.store.config.get("proxies", [])
            if isinstance(p, dict)
        ]
        self.pool.set_proxies(proxies)
        self.bump_rev()
    def _on_gatt_connected(self, sess: ActiveGattSession) -> None:
        self._maybe_persist_mesh_state()
        self._log_event("gatt", f"GATT Proxy 已连接 {sess.ble_mac} (via {sess.proxy_key}, MTU {sess.mtu})")
        if self._loop is not None and self.mesh.devices_by_did:
            if self._sync_task is not None and not self._sync_task.done():
                self._sync_task.cancel()
            self._sync_task = self._loop.create_task(self._initial_state_sync(), name="mesh-initial-sync")
    async def _initial_state_sync(self) -> None:
        await asyncio.sleep(0.5)
        try:
            await self.query_all_devices(stagger_s=0.15)
        except asyncio.CancelledError:
            return
        except Exception:
            pass
    def start_learn_mode(self, *, duration_s: float = 45.0, target_did: str = "") -> dict:
        """Start interactive switch-press Learn Mode to identify devices without knowing unicast addresses."""
        self._learn_hits.clear()
        self._learn_target_did = target_did.strip()
        self._learn_until = time.monotonic() + max(5.0, min(120.0, float(duration_s)))
        label = f"（目标设备 {self._learn_target_did}）" if self._learn_target_did else ""
        self._log_event("learn", f"已开启按键识别模式{label}，请在 {int(duration_s)} 秒内按一下实体开关或在米家操作一次")
        return self.learn_snapshot()
    def stop_learn_mode(self) -> dict:
        self._learn_until = 0.0
        self._learn_target_did = ""
        self.bump_rev()
        return self.learn_snapshot()
    def learn_snapshot(self) -> dict:
        now = time.monotonic()
        rem = max(0.0, self._learn_until - now)
        active = rem > 0.0
        suggested: dict | None = None
        if self._learn_hits:
            last = self._learn_hits[-1]
            anchor = int(last["src"])
            anchor_mac = str(last.get("mac") or "")
            # Prefer hits from the same BLE MAC if available; fall back to tight address window
            scoped_hits = (
                [h for h in self._learn_hits if not h.get("mac") or h.get("mac") == anchor_mac]
                if anchor_mac
                else list(self._learn_hits)
            )
            srcs = sorted({int(h["src"]) for h in scoped_hits})
            cluster = [s for s in srcs if abs(s - anchor) <= 3]
            while cluster and (max(cluster) - min(cluster) > 3):
                # Trim whichever end is farther from anchor
                if abs(cluster[0] - anchor) >= abs(cluster[-1] - anchor):
                    cluster.pop(0)
                else:
                    cluster.pop()
            if cluster:
                lo, hi = min(cluster), max(cluster)
                mac = anchor_mac
                cat = str(last.get("category") or "switch")
                cluster_hits = [h for h in scoped_hits if lo <= int(h["src"]) <= hi]
                miot_gangs = 1
                saw_miot = False
                saw_sig = False
                for h in reversed(cluster_hits):
                    if not mac and h.get("mac"):
                        mac = str(h["mac"])
                    if h.get("category") in ("cct_light", "light", "sensor"):
                        cat = str(h["category"])
                    if h.get("kind") == "miot_status":
                        saw_miot = True
                    elif h.get("kind") == "gen_onoff_status":
                        saw_sig = True
                    for s_id in h.get("siids") or ():
                        if isinstance(s_id, int) and 2 <= s_id <= 9:
                            miot_gangs = max(miot_gangs, s_id - 1)
                # Keep 'auto' for hybrid switches (both SIG + MIoT) so per-property learning controls every gang!
                if saw_miot and saw_sig:
                    proto = "auto"
                elif saw_miot:
                    proto = "miot"
                elif saw_sig:
                    proto = "sig"
                else:
                    proto = "auto"
                suggested = {
                    "pri_address": lo,
                    "pri_address_hex": f"0x{lo:04X}",
                    "ele_num": max(1, hi - lo + 1, miot_gangs if cat == "switch" else 1),
                    "mac": mac,
                    "category": cat,
                    "proto": proto,
                    "channels_seen": [f"0x{s:04X}" for s in cluster],
                }
        candidates = self.mesh.recent_onboarding_candidates(now)
        return {
            "active": active,
            "remaining_s": round(rem, 1),
            "target_did": self._learn_target_did,
            "hits": list(self._learn_hits)[-20:],
            "suggested": suggested,
            "candidates": candidates,
        }
