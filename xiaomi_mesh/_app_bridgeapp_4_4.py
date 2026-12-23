from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.app', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _BridgeAppSplitMixin4:
    __slots__ = ()

    async def send_mesh_property_detailed(
        self, did: str, siid: int, piid: int, value: object
    ) -> dict:
        """Send a Mesh SET command (auto-learning SIG/MIoT + dual-protocol fallback or group multicast)."""
        if not self.mesh.keys_ready:
            return {"sent": False, "bearer": "none", "detail": "Mesh 密钥尚未就绪，请先配置 NetKey / AppKey"}
        dev = self.mesh.devices_by_did.get(did)
        if dev is None:
            return {"sent": False, "bearer": "none", "detail": f"未找到设备: {did}"}
        if dev.factory_reset_pending and did not in self._restoring_dids:
            return {"sent": False, "bearer": "none", "detail": "设备正在等待误重置自愈恢复"}
        if dev.pri_address <= 0:
            return {
                "sent": False,
                "bearer": "none",
                "detail": "该设备尚未绑定底层单播地址，请先按一下实体开关或点「按键绑定」",
            }
        self._cmd_verifier.cancel(did, siid, piid)
        pending: PendingCommandVerify | None = None
        if dev.is_group:
            onoff_arg: bool | None = None
            bri_arg: int | None = None
            ct_arg: int | None = None
            rgb_arg: int | None = None
            ls_match: dict[str, Any] | None = None
            lspecs = (
                light_specs_for_dev(dev)
                if dev.category in ("light", "dimmer", "cct_light", "rgb_light")
                else []
            )
            for ls_item in lspecs:
                if int(ls_item["siid"]) == siid:
                    ls_match = ls_item
                    break
            if ls_match is None and lspecs and siid == 2:
                ls_match = lspecs[0]
            grp_prop_val = value
            if dev.proto != "miot":
                if ls_match is not None:
                    on_p = ls_match.get("on_piid")
                    bri_p = ls_match.get("brightness_piid")
                    ct_p = ls_match.get("color_temp_piid")
                    col_p = ls_match.get("color_piid")
                    if on_p is not None and piid == int(on_p):
                        onoff_arg = bool(value)
                    elif bri_p is not None and piid == int(bri_p):
                        raw_lo, raw_hi = ls_match.get("raw_brightness_range", (1, 100))
                        _eff_lo, eff_hi = self.mesh.effective_brightness_range(
                            dev, siid, piid, (raw_lo, raw_hi)
                        )
                        with contextlib.suppress(ValueError, TypeError):
                            fval = float(value)  # type: ignore[arg-type]
                            bri_arg = max(0, min(100, round(fval * 100.0 / max(1, eff_hi))))
                            if eff_hi == 100 and raw_hi > 100:
                                if fval <= 0.0:
                                    grp_prop_val = 0
                                elif raw_lo >= 1:
                                    pct = max(1.0, min(100.0, fval))
                                    grp_prop_val = max(
                                        raw_lo,
                                        min(raw_hi, round(raw_lo + (pct - 1.0) * (raw_hi - raw_lo) / 99.0)),
                                    )
                                else:
                                    grp_prop_val = max(0, min(raw_hi, round(fval * raw_hi / 100.0)))
                    elif ct_p is not None and piid == int(ct_p):
                        with contextlib.suppress(ValueError, TypeError):
                            ct_arg = round(float(value))  # type: ignore[arg-type]
                    elif col_p is not None and piid == int(col_p):
                        with contextlib.suppress(ValueError, TypeError):
                            rgb_arg = int(value)  # type: ignore[arg-type]
                elif dev.category in ("switch", "plug") and siid == 2 and piid == 1:
                    onoff_arg = bool(value)
            has_sig_grp = any(x is not None for x in (onoff_arg, bri_arg, ct_arg, rgb_arg))
            grp_props = [(siid, piid, grp_prop_val)] if (has_sig_grp and dev.proto == "auto") else None
            pdus = self.mesh.build_group_command_pdus(
                dev.pri_address,
                siid=siid,
                piid=piid,
                value=value,
                props=grp_props,
                onoff=onoff_arg,
                brightness_pct=bri_arg,
                color_temp_k=ct_arg,
                rgb_u32=rgb_arg,
                color_piid=int(ls_match["color_piid"]) if (ls_match and ls_match.get("color_piid") is not None) else None,
                sig_hsl=(dev.category == "rgb_light" and rgb_arg is not None),
            )
            proto_label = "GROUP-UNACK"
        else:
            if self._cmd_verify_enabled:
                pending = self._cmd_verifier.prepare(
                    did,
                    siid,
                    piid,
                    category=dev.category,
                    target=value,
                    max_retries=self._cmd_verify_retries,
                )
            pdus = self.mesh.build_set_property_pdus(did, siid, piid, value, ack=True, dual_fallback=True)
            if dev.proto in ("sig", "miot"):
                proto_label = dev.proto.upper()
            elif dev.learned_proto:
                proto_label = f"auto→{dev.learned_proto.upper()}"
            else:
                proto_label = "SIG+MIoT 双协议"

        if not pdus:
            self._cmd_verifier.discard(pending)
            return {"sent": False, "bearer": "none", "detail": f"无法编码控制指令 ({siid}:{piid}={value})"}

        try:
            sent, bearer, detail = await self._dispatch_mesh_pdus(pdus, target_did=dev.did, target_mac=dev.mac)
        except BaseException:
            self._cmd_verifier.discard(pending)
            raise

        last_seq = max(1, (self.mesh.seq - 1) & 0xFFFFFF)
        if sent:
            if not dev.is_group:
                put_lru(self._last_tx_meta, dev.did, (time.monotonic(), bearer, ""), 256)
            self._maybe_persist_mesh_state()
            already_matched = bool(pending is not None and pending.matched)
            if not already_matched:
                if dev.is_group:
                    updates = self.mesh.apply_group_command_state(dev, siid=siid, piid=piid, value=value)
                    if dev.saved:
                        for u_siid, u_piid, u_val in updates:
                            self.mqtt.publish_mesh_state(dev, u_siid, u_piid, u_val)
                    if dev.member_dids:
                        now_grp = time.monotonic()
                        for mdid in dev.member_dids:
                            mdev = self.mesh.devices_by_did.get(mdid)
                            if mdev is not None and not mdev.is_group:
                                mdev.last_values[(siid, piid)] = value
                                mdev.last_seen = now_grp
                                if mdev.saved:
                                    self.mqtt.publish_mesh_state(mdev, siid, piid, value)
                else:
                    dev.last_values[(siid, piid)] = value
                    self.mqtt.publish_mesh_state(dev, siid, piid, value)
                    if siid == 2 and piid == 1:
                        self._sync_group_state_from_member(dev.did, time.monotonic())
            if pending is not None:
                def _dev_active() -> MeshDevice | None:
                    d = self.mesh.devices_by_did.get(did)
                    if d is None or d.pri_address <= 0 or d.is_group:
                        return None
                    return d

                async def _send_retry(entry: PendingCommandVerify, attempt: int) -> bool | None:
                    d = _dev_active()
                    if d is None:
                        return None
                    r_pdus = self.mesh.build_set_property_pdus(
                        entry.did, entry.siid, entry.piid, entry.target, ack=True, dual_fallback=True
                    )
                    if not r_pdus:
                        return None
                    retry_bearer = ""
                    if attempt % 2 == 1:
                        prev_meta = self._last_tx_meta.get(entry.did)
                        prev_b = prev_meta[1] if prev_meta is not None else ""
                        if prev_b in ("gatt_proxy", "local_ble") and self.pool.has_adv_tx:
                            retry_bearer = "adv_0x2a"
                        elif prev_b == "adv_0x2a" and self.pool.has_active_gatt:
                            retry_bearer = "gatt"
                    ok, r_bearer, _ = await self._dispatch_mesh_pdus(
                        r_pdus,
                        target_did=d.did,
                        target_mac=d.mac,
                        prefer_bearer=retry_bearer,
                        retry_attempt=attempt,
                    )
                    if ok:
                        put_lru(self._last_tx_meta, d.did, (time.monotonic(), r_bearer, ""), 256)
                        self._maybe_persist_mesh_state()
                        self._log_event(
                            "tx_retry",
                            f"未收到回执，自动补发 ({attempt}/{entry.max_retries}) "
                            f"{d.name} {entry.siid}:{entry.piid}={entry.target} via {r_bearer}",
                        )
                    return ok

                async def _send_get(entry: PendingCommandVerify) -> bool:
                    d_cur = _dev_active()
                    if d_cur is None:
                        return False
                    g_pdus = self.mesh.build_get_property_pdus(
                        entry.did, entry.siid, entry.piid, dual_fallback=True
                    )
                    if not g_pdus:
                        return False
                    q_ok, _, _ = await self._dispatch_mesh_pdus(
                        g_pdus, target_did=d_cur.did, target_mac=d_cur.mac
                    )
                    if q_ok:
                        self._maybe_persist_mesh_state()
                    return q_ok

                def _on_mismatch(entry: PendingCommandVerify) -> None:
                    d = self.mesh.devices_by_did.get(entry.did)
                    if d is not None:
                        d.last_values[(entry.siid, entry.piid)] = entry.last_reported
                        if d.saved:
                            self.mqtt.publish_mesh_state(d, entry.siid, entry.piid, entry.last_reported)
                    self._log_event(
                        "tx_warn",
                        f"状态回查不一致: {d.name if d is not None else entry.did} "
                        f"{entry.siid}:{entry.piid} 目标={entry.target}，实际返回={entry.last_reported}",
                    )

                def _on_unacked(entry: PendingCommandVerify) -> None:
                    self._unreachable_dids.add(entry.did)
                    d = self.mesh.devices_by_did.get(entry.did)
                    self._log_event(
                        "tx_warn",
                        f"指令未收到回执: {d.name if d is not None else entry.did} "
                        f"{entry.siid}:{entry.piid}={entry.target}",
                    )
                    self.bump_rev()

                self._cmd_verifier.activate(
                    pending,
                    create_task=lambda coro: asyncio.get_running_loop().create_task(
                        coro, name=f"bridge_cmd_verify_{did}_{siid}_{piid}"
                    ),
                    ack_timeout_s=self._cmd_verify_wait_s,
                    get_wait_s=self._cmd_verify_get_wait_s,
                    send_retry=_send_retry,
                    send_get=_send_get,
                    is_device_active=lambda: _dev_active() is not None,
                    on_mismatch=_on_mismatch,
                    on_unacked=_on_unacked,
                )
            self._log_event(
                "tx",
                f"set {dev.name} (0x{dev.pri_address:04X}) {siid}:{piid}={value} "
                f"[{proto_label}] via {bearer} (src=0x{self.mesh.unicast_address:04X} seq={last_seq})",
            )
        else:
            self._cmd_verifier.discard(pending)
            self._log_event("tx_err", f"下发失败 {dev.name} (0x{dev.pri_address:04X}): {detail}")

        return {
            "sent": bool(sent),
            "bearer": bearer,
            "detail": detail,
            "proto": proto_label,
            "src": f"0x{self.mesh.unicast_address:04X}",
            "dst": f"0x{dev.pri_address:04X}",
            "seq": last_seq,
            "pdu_count": len(pdus),
        }
    async def send_mesh_property(self, did: str, siid: int, piid: int, value: object) -> bool:
        res = await self.send_mesh_property_detailed(did, siid, piid, value)
        return bool(res["sent"])
    async def query_device_state(self, did: str) -> bool:
        """Send SIG Mesh / MIoT `GET` requests for a registered unicast device's queryable properties."""
        dev = self.mesh.devices_by_did.get(did)
        if (
            dev is None
            or not self.mesh.keys_ready
            or dev.pri_address <= 0
            or dev.is_group
            or is_sleepy_mesh_device(dev.model, dev.category, dev.urn)
        ):
            return False
        props_to_get = query_props_for_device(dev)

        sent_any = False
        for siid, piid in props_to_get:
            pdus = self.mesh.build_get_property_pdus(did, siid, piid, dual_fallback=True)
            if not pdus:
                continue
            ok = await self.pool.send_mesh_pdus(pdus, target_did=dev.did, target_mac=dev.mac)
            if not ok and self.local_ble is not None:
                ok = await self.local_ble.send_mesh_pdus(pdus)
            if ok:
                sent_any = True
                self._maybe_persist_mesh_state()
        if sent_any:
            self._log_event("tx", f"query state {dev.name} (0x{dev.pri_address:04X})")
        return sent_any
    async def query_all_devices(self, *, stagger_s: float = 0.15) -> int:
        count = 0
        for did in list(self.mesh.devices_by_did.keys()):
            if await self.query_device_state(did):
                count += 1
                if stagger_s > 0:
                    await asyncio.sleep(stagger_s)
        return count
    async def provision_sig_device(
        self,
        ble_mac: str,
        *,
        name: str = "",
        pri_address: object = None,
        category: str = "switch",
        proxy_key: str = "",
        auto_configure: bool = True,
        config_wait_s: float = 10.0,
    ) -> dict:
        """Provision a standard SIG Mesh `0x1827` device offline, persist it, and auto-bind AppKey/Models."""
        if not self.mesh.keys_ready:
            raise ProvisioningError("Mesh NetKey / AppKey 未就绪，请先点击「生成本地离线密钥」或导入密钥")
        mac = normalize_mac(ble_mac)
        if not mac:
            raise ProvisioningError(f"无效的 BLE MAC 地址: {ble_mac!r}")

        auto_addr = pri_address is None or str(pri_address).strip() == ""
        existing_dev = self.mesh.devices_by_mac.get(mac)
        existing_saved = (
            existing_dev if (existing_dev is not None and existing_dev.saved and not existing_dev.is_group) else None
        )
        exclude_did = existing_saved.did if existing_saved is not None else ""
        if auto_addr:
            if existing_saved is not None and 1 <= existing_saved.pri_address <= 0x7FFF:
                addr = existing_saved.pri_address
            else:
                addr = self.store.next_free_unicast_address(
                    exclude_did=exclude_did,
                    extra_used=set(self.mesh.addr_to_dev.keys()),
                )
        else:
            addr = parse_address(pri_address)
        if not (1 <= addr <= 0x7FFF):
            raise ProvisioningError(f"PB-GATT 配网仅支持单播地址 0x0001..0x7FFF，收到 0x{addr:04X}")
        conflict = self.store.find_address_conflict(addr, 1, exclude_did=exclude_did, allow_group=False)
        if conflict:
            raise ProvisioningError(conflict)

        def _resolve_addr(requested: int, num_elements: int) -> int:
            err = self.store.find_address_conflict(
                requested, num_elements, exclude_did=exclude_did, allow_group=False
            )
            if not err:
                return requested
            if not auto_addr:
                raise ProvisioningError(err)
            chosen = self.store.next_free_unicast_address(
                start=requested,
                ele_num=num_elements,
                exclude_did=exclude_did,
                extra_used=set(self.mesh.addr_to_dev.keys()),
            )
            err2 = self.store.find_address_conflict(
                chosen, num_elements, exclude_did=exclude_did, allow_group=False
            )
            if err2:
                raise ProvisioningError(err2)
            return chosen

        self._log_event("prov", f"开始 PB-GATT 离线配网 {mac} -> 分配单播地址 0x{addr:04X}")
        used_local_ble = False
        if not self.pool.connected_proxy_keys and self.local_ble is not None and self.local_ble._running:
            res = await self.local_ble.provision_pb_gatt(
                mac,
                net_key=self.mesh.net_key,
                iv_index=self.mesh.iv_index,
                flags=0x02 if self.mesh.iv_update_in_progress else 0x00,
                pri_address=addr,
                resolve_address=_resolve_addr,
            )
            used_local_ble = True
        else:
            try:
                res = await self.pool.provision_pb_gatt(
                    mac,
                    pri_address=addr,
                    proxy_key=proxy_key,
                    resolve_address=_resolve_addr,
                )
            except ProvisioningError:
                if self.local_ble is not None and self.local_ble._running and not proxy_key:
                    res = await self.local_ble.provision_pb_gatt(
                        mac,
                        net_key=self.mesh.net_key,
                        iv_index=self.mesh.iv_index,
                        flags=0x02 if self.mesh.iv_update_in_progress else 0x00,
                        pri_address=addr,
                        resolve_address=_resolve_addr,
                    )
                    used_local_ble = True
                else:
                    raise
        dev_key_hex = res.device_key.hex()
        did = existing_saved.did if existing_saved is not None else f"mesh_{res.pri_address:04x}"
        dev_name = (
            name.strip()
            or (existing_saved.name if existing_saved is not None else "")
            or f"SIG Mesh 0x{res.pri_address:04X}"
        )
        cat = (
            (category.strip().lower() if category else "")
            or (existing_saved.category if existing_saved is not None else "")
            or "switch"
        )
        save_payload: dict[str, Any] = {
            "did": did,
            "name": dev_name,
            "mac": mac,
            "pri_address": res.pri_address,
            "ele_num": res.ele_num,
            "category": cat,
            "dev_key": dev_key_hex,
        }
        if existing_saved is not None:
            if existing_saved.room:
                save_payload["room"] = existing_saved.room
            if existing_saved.model:
                save_payload["model"] = existing_saved.model
            if existing_saved.urn:
                save_payload["urn"] = existing_saved.urn
            if existing_saved.pdid:
                save_payload["pdid"] = existing_saved.pdid
            if existing_saved.proto:
                save_payload["proto"] = existing_saved.proto
            if existing_saved.restore_prefs:
                save_payload["restore_prefs"] = existing_saved.restore_prefs

        self.mesh.purge_replay_cache_for_addrs(range(res.pri_address, res.pri_address + res.ele_num))
        if existing_saved is not None and 1 <= existing_saved.pri_address <= 0x7FFF:
            self.mesh.purge_replay_cache_for_addrs(
                range(existing_saved.pri_address, existing_saved.pri_address + max(1, existing_saved.ele_num))
            )
        rec = self.store.upsert_mesh_device(save_payload)
        self.reload_mesh_config(force_mqtt=True)
        live_dev = self.mesh.devices_by_did.get(did)
        if live_dev is not None:
            self.mesh.clear_device_factory_reset(live_dev)
        self.pool.recheck_node_identity_matches()
        self._log_event("prov", f"PB-GATT 入网完成: {dev_name} (0x{res.pri_address:04X}, {res.ele_num} 路)")

        cfg_res: dict = {
            "configured": False,
            "ele_num": res.ele_num,
            "inferred_category": cat,
            "models_bound": [],
            "steps": [],
        }
        if auto_configure:
            gatt_ok = await self.pool.wait_for_gatt_ready(
                timeout=config_wait_s,
                prefer_mac=mac,
                fail_fast_if_empty=bool(used_local_ble and not self.pool.connected_proxy_keys),
            )
            if not gatt_ok and used_local_ble and self.local_ble is not None:
                deadline_lb = time.monotonic() + min(4.0, config_wait_s)
                while time.monotonic() < deadline_lb and not self.local_ble.connected:
                    await asyncio.sleep(0.25)
                gatt_ok = self.local_ble.connected
            send_cfg_fn = (
                self.pool.send_mesh_pdus
                if self.pool.has_active_gatt or not (self.local_ble and self.local_ble.connected)
                else self.local_ble.send_mesh_pdus
            )
            if gatt_ok:
                cfg_res = await configure_provisioned_node(
                    self.mesh,
                    pri_address=res.pri_address,
                    dev_key=res.device_key,
                    ele_num=res.ele_num,
                    category=cat,
                    send_pdus=send_cfg_fn,
                    wait_event=self.pool.wait_mesh_event,
                )
                self._maybe_persist_mesh_state(force=True)
                if cfg_res.get("inferred_category") != cat or cfg_res.get("ele_num") != res.ele_num:
                    rec = self.store.upsert_mesh_device(
                        {
                            **rec,
                            "category": str(cfg_res.get("inferred_category") or cat),
                            "ele_num": int(cfg_res.get("ele_num") or res.ele_num),
                        }
                    )
                    self.reload_mesh_config()
                self._log_event(
                    "prov",
                    f"自动配置{'成功' if cfg_res['configured'] else '未完成'}: {dev_name} "
                    f"(已绑定 {len(cfg_res.get('models_bound', []))} 个模型)",
                )
            else:
                cfg_res["steps"].append("等待设备重启进入 0x1828 GATT Proxy 超时；设备已保存，稍后可点击「下发 AppKey」重试")
                self._log_event("prov", f"{dev_name} 已入网，等待 0x1828 Proxy 重连超时（可稍后重试下发 AppKey）")

        safe_rec = {k: v for k, v in rec.items() if k != "dev_key"}
        safe_rec["has_dev_key"] = True
        return {
            "ok": True,
            "device": safe_rec,
            "configured": bool(cfg_res.get("configured")),
            "models_bound": list(cfg_res.get("models_bound") or []),
            "steps": list(res.steps) + list(cfg_res.get("steps") or []),
        }
    async def configure_device_models(self, did: str) -> dict:
        """Re-run Foundation Config (`AppKey Add` + `Model App Bind`) for a device with a saved `dev_key`."""
        dev = self.mesh.devices_by_did.get(did)
        if dev is None:
            raise ProvisioningError(f"未找到设备: {did}")
        dkey = self.mesh.dev_keys_by_addr.get(dev.pri_address)
        if not dkey:
            raise ProvisioningError("该设备没有保存 DeviceKey（仅通过 PB-GATT 本地离线配网的设备支持自动下发 AppKey）")
        gatt_ok = await self.pool.wait_for_gatt_ready(timeout=8.0, prefer_mac=dev.mac)
        if not gatt_ok:
            raise ProvisioningError("当前未连接到 0x1828 GATT Proxy，无法下发 AppKey")
        cfg_res = await configure_provisioned_node(
            self.mesh,
            pri_address=dev.pri_address,
            dev_key=dkey,
            ele_num=dev.ele_num,
            category=dev.category,
            send_pdus=self.pool.send_mesh_pdus,
            wait_event=self.pool.wait_mesh_event,
        )
        self._maybe_persist_mesh_state(force=True)
        return {"ok": True, **cfg_res}
    def discover_esphome(self, timeout: float = 2.0) -> list[dict]:
        return [
            {"name": d.name, "host": d.host, "port": d.port, "mac": d.mac, "board": d.board}
            for d in discover_esphome_mdns(timeout=timeout)
        ]
