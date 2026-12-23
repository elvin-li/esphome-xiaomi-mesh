from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.esphome_pool', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeProxyPoolSplitMixin6:
    __slots__ = ()

    async def run_tx_self_test(
        self,
        *,
        proxy_key: str = "",
        target_did: str = "",
        timeout: float = 2.5,
    ) -> dict[str, Any]:
        """Run a live TX diagnostic across Ping RTT, `send_mesh_pdu`, 0x2A RF loopback, and optional device ACK."""
        chosen_key = proxy_key.strip()
        client: EspHomeProxyClient | None = None
        if chosen_key:
            client = self._clients.get(chosen_key)
        else:
            adv_ranked = self._select_adv_tx_clients(target_did=target_did)
            if adv_ranked:
                chosen_key, client = adv_ranked[0]
            elif self._session is not None and self._session.proxy_key in self._clients:
                chosen_key = self._session.proxy_key
                client = self._clients.get(chosen_key)
            else:
                for k, cl in self._clients.items():
                    if getattr(cl, "connected", False):
                        chosen_key, client = k, cl
                        break

        if client is None or not getattr(client, "connected", False):
            return {
                "ok": False,
                "proxy": chosen_key,
                "proxy_name": chosen_key,
                "ping_ok": False,
                "rtt_ms": None,
                "supports_adv_tx": False,
                "adv_tx_args": [],
                "adv_tx_ok": False,
                "rf_loopback_ok": None,
                "rf_witness_proxy": "",
                "rf_witness_rssi": None,
                "has_gatt_session": self.has_active_gatt,
                "device_ack_ok": None,
                "device_ack_kind": "",
                "device_ack_rtt_ms": None,
                "error": "proxy not connected",
            }

        eff_tmo = max(0.5, float(timeout))
        ping_ok = False
        rtt_ms: float | None = None
        err_msg = ""
        try:
            if hasattr(client, "ping"):
                rtt_ms = await client.ping(timeout=min(eff_tmo, 3.0))
                ping_ok = True
            else:
                rtt_ms = getattr(client, "rtt_ms", None)
                ping_ok = bool(getattr(client, "connected", False))
        except Exception as exc:
            err_msg = f"ping failed: {exc}"

        supports_adv_tx = bool(getattr(client, "supports_adv_tx", False))
        services = getattr(client, "services", None)
        svc = services.get("send_mesh_pdu") if isinstance(services, Mapping) else None
        adv_tx_args = [a[0] for a in getattr(svc, "args", ())] if svc is not None else []

        adv_tx_ok: bool | None = None
        rf_loopback_ok: bool | None = None
        rf_witness_proxy = ""
        rf_witness_rssi: int | None = None

        if supports_adv_tx:
            if self.mesh.keys_ready:
                tx_iv = getattr(self.mesh, "tx_iv_index", self.mesh.iv_index)
                probe_pdu = encrypt_network_pdu(
                    nid=self.mesh.nid,
                    enc_key=self.mesh.enc_key,
                    priv_key=self.mesh.priv_key,
                    iv_index=tx_iv,
                    ctl=True,
                    ttl=0,
                    seq=self.mesh.next_seq(),
                    src=self.mesh.unicast_address,
                    dst=0x0000,
                    transport_pdu=b"\x0a" + os.urandom(4),
                )
            else:
                probe_pdu = b"\x7f" + os.urandom(15)

            peer_online = any(
                k != chosen_key and getattr(cl, "connected", False) for k, cl in self._clients.items()
            )
            fut: asyncio.Future[tuple[str, int, str]] = asyncio.get_running_loop().create_future()
            self._adv_probe_hook[probe_pdu] = (chosen_key, fut)
            try:
                adv_tx_ok = bool(
                    await asyncio.wait_for(client.send_adv_mesh_pdu(probe_pdu), timeout=min(eff_tmo, 4.0))
                )
                self._health_for(chosen_key).record_adv_tx(bool(adv_tx_ok))
                if adv_tx_ok:
                    wait_rf = min(eff_tmo, 1.2) if peer_online else min(eff_tmo, 0.25)
                    try:
                        w_proxy, w_rssi, _w_mac = await asyncio.wait_for(fut, timeout=wait_rf)
                        rf_loopback_ok = True
                        rf_witness_proxy = w_proxy
                        rf_witness_rssi = w_rssi
                    except TimeoutError:
                        rf_loopback_ok = False if peer_online else None
            except Exception as exc:
                adv_tx_ok = False
                self._health_for(chosen_key).record_adv_tx(False)
                if not err_msg:
                    err_msg = f"adv tx failed: {exc}"
            finally:
                self._adv_probe_hook.pop(probe_pdu, None)

        device_ack_ok: bool | None = None
        device_ack_kind = ""
        device_ack_rtt_ms: float | None = None
        did = target_did.strip()
        if did and self.mesh.keys_ready:
            dev = self.mesh.devices_by_did.get(did)
            if dev is not None and dev.pri_address > 0 and not dev.is_group:
                siids = dev.switch_siids() if hasattr(dev, "switch_siids") else []
                probe_siid = siids[0] if siids else 2
                pdus = self.mesh.build_get_property_pdus(did, probe_siid, 1, ttl=7)
                if pdus:
                    wait_task = asyncio.create_task(
                        self.wait_mesh_event("", src=dev.pri_address, timeout=min(eff_tmo, 2.5))
                    )
                    t_ack0 = time.monotonic()
                    try:
                        sent_ok, _bearer, _detail = await self.send_mesh_pdus_detailed(pdus, target_did=did)
                        if sent_ok:
                            evt = await wait_task
                            if evt is not None:
                                device_ack_ok = True
                                device_ack_kind = str(evt.get("kind") or "")
                                device_ack_rtt_ms = round((time.monotonic() - t_ack0) * 1000.0, 2)
                            else:
                                device_ack_ok = False
                        else:
                            device_ack_ok = False
                    finally:
                        if not wait_task.done():
                            wait_task.cancel()
                            with contextlib.suppress(BaseException):
                                await wait_task

        overall_ok = bool(ping_ok and (adv_tx_ok is not False))
        return {
            "ok": overall_ok,
            "proxy": chosen_key,
            "proxy_name": getattr(client, "name", chosen_key),
            "ping_ok": ping_ok,
            "rtt_ms": round(rtt_ms, 2) if isinstance(rtt_ms, (int, float)) else None,
            "supports_adv_tx": supports_adv_tx,
            "adv_tx_args": adv_tx_args,
            "adv_tx_ok": adv_tx_ok,
            "rf_loopback_ok": rf_loopback_ok,
            "rf_witness_proxy": rf_witness_proxy,
            "rf_witness_rssi": rf_witness_rssi,
            "has_gatt_session": self.has_active_gatt,
            "device_ack_ok": device_ack_ok,
            "device_ack_kind": device_ack_kind,
            "device_ack_rtt_ms": device_ack_rtt_ms,
            "error": err_msg,
        }
    def _fresh_nearby(self, store: dict[str, dict], now: float) -> list[dict]:
        cutoff = now - self._nearby_ttl_s
        out: list[dict] = []
        for k, rec in list(store.items()):
            ts = float(rec.get("last_seen", 0.0))
            if ts < cutoff:
                store.pop(k, None)
                continue
            item = {fk: fv for fk, fv in rec.items() if not fk.startswith("_")}
            item["age_s"] = round(max(0.0, now - ts), 1)
            out.append(item)
        out.sort(key=lambda x: int(x.get("rssi", -127)), reverse=True)
        return out
    def proxy_status(self) -> list[dict]:
        """Return per-proxy status summaries including `subscription_conflict` and TX health."""
        self.elect_cluster_roles()
        assign_counts: dict[str, int] = {}
        for aff in self._device_affinity.values():
            if aff.owner_proxy:
                assign_counts[aff.owner_proxy] = assign_counts.get(aff.owner_proxy, 0) + 1
        proxies_out: list[dict] = []
        for key, cfg in self._configs.items():
            client = self._clients.get(key)
            br = self._breakers.get(key)
            h = self._proxy_health.get(key)
            seed = self._health_seeds.get(key, {})
            rtt = getattr(client, "rtt_ms", None) if client else None
            ema_rssi = h.ema_rssi if (h is not None and h.ema_rssi is not None) else seed.get("ema_rssi")
            ema_ack_ms = h.ema_ack_ms if h is not None else None
            if h is not None:
                sr = h.success_rate
            elif isinstance(seed.get("success_rate"), (int, float)):
                sr = float(seed["success_rate"])
            else:
                sr = 0.75
            services = getattr(client, "services", None) if client else None
            svc = services.get("send_mesh_pdu") if isinstance(services, Mapping) else None
            adv_tx_args = [a[0] for a in getattr(svc, "args", ())] if svc is not None else []
            dev_info = getattr(client, "device_info", None) if client else None
            proxies_out.append(
                {
                    "key": key,
                    "name": client.name if client else (cfg.name or key),
                    "host": cfg.host,
                    "port": cfg.port,
                    "room": cfg.room,
                    "encrypted": bool(cfg.noise_psk),
                    "connected": bool(client and client.connected),
                    "connections_free": client.connections_free if client else 0,
                    "connections_limit": client.connections_limit if client else 0,
                    "supports_adv_tx": bool(client and client.supports_adv_tx),
                    "adv_tx_args": adv_tx_args,
                    "adv_count": client.adv_count if client else 0,
                    "esphome_version": str(getattr(dev_info, "esphome_version", "") or "") if dev_info else "",
                    "mac_address": str(getattr(dev_info, "mac_address", "") or "") if dev_info else "",
                    "bluetooth_mac_address": str(getattr(dev_info, "bluetooth_mac_address", "") or "") if dev_info else "",
                    "rtt_ms": round(rtt, 1) if isinstance(rtt, (int, float)) else None,
                    "ema_rssi": round(float(ema_rssi), 1) if isinstance(ema_rssi, (int, float)) else None,
                    "ema_ack_ms": round(float(ema_ack_ms), 1) if isinstance(ema_ack_ms, (int, float)) else None,
                    "assigned_devices": assign_counts.get(key, 0),
                    "role": self._cluster_roles.get(key, "standby"),
                    "election_score": self._cluster_scores.get(key),
                    "success_rate": round(float(sr), 4),
                    "adv_tx_ok": h.adv_tx_ok if h is not None else 0,
                    "adv_tx_err": h.adv_tx_err if h is not None else 0,
                    "gatt_tx_ok": h.gatt_tx_ok if h is not None else 0,
                    "gatt_tx_err": h.gatt_tx_err if h is not None else 0,
                    "breaker": br.state.value if br is not None else "closed",
                    "subscription_confirmed": bool(getattr(client, "subscription_confirmed", False)) if client else False,
                    "subscription_conflict": bool(getattr(client, "subscription_conflict", False)) if client else False,
                    "scanner_state": getattr(client, "scanner_state", None) if client else None,
                    "scanner_mode": getattr(client, "scanner_mode", None) if client else None,
                    "last_error": client.last_error if client else "",
                }
            )
        return proxies_out
    def snapshot(self) -> dict:
        """Public diagnostics snapshot (never contains Noise PSKs or Mesh keys)."""
        now = time.monotonic()
        proxies_out = self.proxy_status()
        sess = self._session
        all_sessions = self.active_sessions
        nearby_proxies = self._fresh_nearby(self._nearby_proxies, now)
        own_nid = self.mesh.network_id.hex() if self.mesh.keys_ready else ""
        mismatched_net_ids = sorted(
            {
                str(p["network_id"])
                for p in nearby_proxies
                if p.get("network_id") and not p.get("matches_network") and str(p["network_id"]) != own_nid
            }
        )
        device_rssi_out: dict[str, dict[str, dict[str, Any]]] = {}
        rssi_cutoff = now - _DEVICE_RSSI_TTL_S
        for dev_key, pmap in list(self._device_proxy_rssi.items()):
            per_proxy: dict[str, dict[str, Any]] = {}
            for pkey, sample in list(pmap.items()):
                if sample.last_seen < rssi_cutoff:
                    pmap.pop(pkey, None)
                    continue
                per_proxy[pkey] = {
                    "ema_rssi": round(sample.ema_rssi, 1),
                    "last_rssi": sample.last_rssi,
                    "age_s": round(max(0.0, now - sample.last_seen), 1),
                    "source": sample.source,
                }
            if per_proxy:
                device_rssi_out[dev_key] = per_proxy
            else:
                self._device_proxy_rssi.pop(dev_key, None)

        return {
            "proxies": proxies_out,
            "cluster": self.cluster_snapshot(now=now),
            "subscription_conflicts": [str(p["key"]) for p in proxies_out if p.get("subscription_conflict")],
            "adv_tx_proxies": self.adv_tx_proxy_keys,
            "gatt_session": (
                {
                    "proxy": sess.proxy_key,
                    "ble_mac": sess.ble_mac,
                    "mtu": sess.mtu,
                    "rssi": sess.rssi,
                    "uptime_s": round(now - sess.connected_at, 1),
                }
                if sess is not None
                else None
            ),
            "gatt_sessions": [
                {
                    "proxy": s.proxy_key,
                    "ble_mac": s.ble_mac,
                    "mtu": s.mtu,
                    "rssi": s.rssi,
                    "uptime_s": round(now - s.connected_at, 1),
                }
                for s in all_sessions
            ],
            "candidates": self.candidate_count,
            "last_gatt_error": self.last_gatt_error,
            "provisioning": self._provisioning,
            "device_rssi": device_rssi_out,
            "device_assignments": self.device_assignments_snapshot(now=now),
            "nearby": {
                "mesh_proxies": nearby_proxies,
                "unprov_sig": self._fresh_nearby(self._nearby_unprov_sig, now),
                "unprov_xiaomi": self._fresh_nearby(self._nearby_unprov_xiaomi, now),
                "mibeacon": self._fresh_nearby(self._nearby_mibeacon, now),
            },
            "mismatched_network_ids": mismatched_net_ids,
            "stats": {
                "adv_total": self.adv_total,
                "mibeacon_total": self.mibeacon_total,
                "mesh_adv_rx": self.mesh_adv_total,
                "mesh_adv_rx_unmatched": self.mesh.rx_adv_unmatched,
                "mesh_gatt_rx": self.mesh_gatt_rx_total,
                "mesh_tx": self.mesh_tx_total,
            },
        }
