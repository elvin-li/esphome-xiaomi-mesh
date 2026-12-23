from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.app', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _BridgeAppSplitMixin5:
    __slots__ = ()

    def _build_diagnostics(self, pool_snap: dict) -> list[dict]:
        items: list[dict] = []
        proxies = pool_snap.get("proxies") or []
        online = [p for p in proxies if p.get("connected")]
        local_ble_active = self.local_ble is not None
        has_local_ble_gatt = bool(self.local_ble is not None and self.local_ble.connected)
        if not proxies and not local_ble_active:
            if self.local_ble_error:
                items.append(
                    {
                        "level": "warn",
                        "code": "local_ble_unavailable",
                        "message": (
                            f"本机蓝牙暂不可用（{self.local_ble_error}），且尚未添加 ESPHome 蓝牙代理；"
                            "若在 Docker 使用本机蓝牙请挂载 /run/dbus，或点击「mDNS 扫描」添加 ESP32 代理。"
                        ),
                    }
                )
            else:
                items.append(
                    {
                        "level": "warn",
                        "code": "no_proxies",
                        "message": "尚未添加 ESPHome 蓝牙代理：请点击「mDNS 扫描」或填写 ESP32 的 IP 与 Noise 密钥。",
                    }
                )
        elif proxies and not online and not local_ble_active:
            items.append(
                {
                    "level": "warn",
                    "code": "proxies_offline",
                    "message": "所有 ESPHome 蓝牙代理当前均未连上，请检查 IP、6053 端口与 Noise 加密密钥是否正确。",
                }
            )
        conflict_proxies = [
            str(p.get("name") or p.get("host") or "")
            for p in proxies
            if isinstance(p, dict) and p.get("subscription_conflict")
        ]
        if conflict_proxies:
            items.append(
                {
                    "level": "warn",
                    "code": "subscription_conflict",
                    "message": (
                        f"蓝牙广播订阅冲突（{', '.join(conflict_proxies[:3])}）：ESPHome 蓝牙代理同一时间仅允许一个客户端订阅原始广播。"
                        "若该 ESP32 已接入 Home Assistant 内置 ESPHome 集成，请勿同时添加到本工具的直连代理池（HACS 集成会自动复用 HA 蓝牙栈）。"
                    ),
                }
            )
        if not self.mesh.keys_ready:
            items.append(
                {
                    "level": "warn",
                    "code": "keys_missing",
                    "message": "尚未配置 Mesh 密钥：现有小米设备请粘贴导入 NetKey/AppKey；纯离线标准 SIG Mesh 设备请点「生成本地离线密钥」。",
                }
            )
        else:
            mismatched = pool_snap.get("mismatched_network_ids") or []
            nearby_proxies = (pool_snap.get("nearby") or {}).get("mesh_proxies") or []
            own_mismatched_proxies = [
                p
                for p in nearby_proxies
                if isinstance(p, dict)
                and p.get("is_saved_device")
                and not p.get("matches_network")
                and p.get("network_id")
            ]
            stats = pool_snap.get("stats") or {}
            mesh_adv_rx = int(stats.get("mesh_adv_rx", 0))
            mesh_adv_unmatched = int(stats.get("mesh_adv_rx_unmatched", 0))
            foreign_nid = int(getattr(self.mesh, "rx_adv_foreign_nid", 0))
            mic_failed = int(getattr(self.mesh, "rx_adv_mic_failed", 0))
            app_failed = int(getattr(self.mesh, "rx_adv_app_failed", 0))
            detected_iv = getattr(self.mesh, "detected_iv_index", None)
            suggested_iv = getattr(self.mesh, "suggested_iv_index", None)
            candidates = int(pool_snap.get("candidates", 0))
            has_gatt = pool_snap.get("gatt_session") is not None or has_local_ble_gatt
            has_adv_tx = any(bool(p.get("supports_adv_tx")) for p in online)
            has_any_proxy = bool(online) or local_ble_active
            last_gatt_err = str(pool_snap.get("last_gatt_error") or "")
            own_nid = self.mesh.network_id.hex()

            if detected_iv is not None:
                items.append(
                    {
                        "level": "ok",
                        "code": "iv_index_auto_recovered",
                        "message": f"已从 0x2A Mesh 广播自动探测并同步网络 IV Index = {detected_iv}。",
                    }
                )
            if suggested_iv is not None:
                items.append(
                    {
                        "level": "warn",
                        "code": "iv_index_too_high",
                        "message": (
                            f"当前配置的 IV Index ({self.mesh.iv_index}) 高于广播探测到的网络值 ({suggested_iv})，"
                            f"请在「Mesh 网络密钥」中手动调整 IV Index 为 {suggested_iv}。"
                        ),
                    }
                )
            if app_failed > 0:
                items.append(
                    {
                        "level": "warn",
                        "code": "adv_app_key_mismatch",
                        "message": (
                            f"已有 {app_failed} 条同网 0x2A 包通过 NetKey 解密但 AppKey 解密失败"
                            f"（AID=0x{self.mesh.aid:02X} 不匹配），请核对 AppKey 是否来自当前家庭网络。"
                        ),
                    }
                )

            if mismatched and not has_gatt and candidates == 0 and mesh_adv_rx == 0:
                if own_mismatched_proxies:
                    dev_desc = "、".join(
                        f"{p.get('saved_name') or p.get('mac')} ({p.get('mac')}, NetworkID: {p.get('network_id')})"
                        for p in own_mismatched_proxies[:2]
                    )
                    msg = (
                        f"已检测到您自己的 Mesh 设备 {dev_desc} 正在广播 0x1828，"
                        f"但其与当前配置的 NetKey（NetworkID: {own_nid}）不匹配！"
                        "若扫码账号属于共享家庭成员，请改用家庭创建者（房主）账号重新扫码提取，或手动导入该家庭真实的 NetKey/AppKey（切勿点击「生成本地离线密钥」）。"
                    )
                else:
                    msg = (
                        f"已扫描到附近 0x1828 Mesh 代理节点（NetworkID: {', '.join(mismatched[:3])}），"
                        f"与当前配置的 NetKey（NetworkID: {own_nid}）不匹配。"
                        "常见原因：① 尚未导入真实家庭 NetKey/AppKey（或误点了「生成本地离线密钥」）；"
                        "② 当前扫码的是共享家庭成员账号而非家庭创建者（房主）；"
                        "③ 该 0x1828 节点属于邻居/其他网络设备（请对照下方「已入网 Mesh 节点」MAC 核对是否为您自己的设备；若确认是邻居节点且自家开关不广播 0x1828，需接入 1 个同网 0x1828 常电节点或给 ESP32 刷入 xiaomi_mesh_adv）。"
                    )
                items.append({"level": "err", "code": "network_id_mismatch", "message": msg})
            elif mesh_adv_unmatched > 0 and mesh_adv_rx == 0 and not has_gatt:
                if mic_failed > 0:
                    items.append(
                        {
                            "level": "warn",
                            "code": "adv_mic_failed",
                            "message": (
                                f"已收到 {mic_failed} 条同 NID（0x{self.mesh.nid:02X}）0x2A 广播，但 NetKey/IV Index 校验失败"
                                + (f"（另有 {foreign_nid} 条异网 NID 广播）" if foreign_nid > 0 else "")
                                + "。请核对 NetKey 与 IV Index 是否来自当前家庭网络。"
                            ),
                        }
                    )
                else:
                    items.append(
                        {
                            "level": "warn",
                            "code": "adv_foreign_nid",
                            "message": (
                                f"已收到 {foreign_nid or mesh_adv_unmatched} 条异网 0x2A Mesh 广播（NID=0x{self.mesh.nid:02X} 不匹配），"
                                "可能是邻居设备，或当前导入的 NetKey 与家庭网络不一致。"
                            ),
                        }
                    )
            elif has_any_proxy and not has_gatt and not has_adv_tx:
                if candidates > 0 and last_gatt_err:
                    items.append(
                        {
                            "level": "warn",
                            "code": "gatt_connect_error",
                            "message": (
                                f"已发现 {candidates} 个同网 0x1828 GATT Proxy 节点，但连接失败（{last_gatt_err}）。"
                                "请确认 ESPHome 代理仍有空闲 BLE 连接槽、信号强度足够，且未被手机/其他网关占满。"
                            ),
                        }
                    )
                elif candidates == 0 and (mesh_adv_rx > 0 or len(self.mesh.devices_by_did) > 0):
                    extra_note = (
                        f"（当前 NetKey NetworkID: {own_nid} 已正常解密 0x2A 状态；附近扫到的 0x1828 {', '.join(mismatched[:3])} 属于邻居或其他网络，并非密钥错误。）"
                        if (mismatched and mesh_adv_rx > 0)
                        else ""
                    )
                    items.append(
                        {
                            "level": "err",
                            "code": "no_tx_channel",
                            "message": (
                                "已通过标准 ESPHome 代理被动收到 0x2A 设备状态，但当前没有可用的发送（控制）通道："
                                "附近未扫到广播 0x1828 GATT Proxy 的常电节点，且 ESP32 未刷入 xiaomi_mesh_adv 组件，"
                                "因此「能看状态但不能控制」。解决（二选一）：① 附近接入至少 1 个广播 0x1828 的常电 Mesh 设备；"
                                f"② 给 1 台 ESP32 刷入 esphome/components/xiaomi_mesh_adv 直接发 0x2A 广播控全屋。{extra_note}"
                            ),
                        }
                    )
            elif has_any_proxy and (has_gatt or has_adv_tx):
                if has_local_ble_gatt and pool_snap.get("gatt_session") is None:
                    tx_desc = f"本机 BLE GATT Proxy ({self.local_ble.connected_mac})"  # type: ignore[union-attr]
                elif has_gatt:
                    tx_desc = "GATT Proxy (0x1828)"
                else:
                    tx_desc = "ESPHome 0x2A ADV TX"
                items.append(
                    {
                        "level": "ok",
                        "code": "ready",
                        "message": (
                            f"Mesh 双向控制通道已就绪（{tx_desc} · NetworkID: {self.mesh.network_id.hex()}）。"
                            "如果还没添加设备，实体按一下开关或在米家操作一次即可自动发现。"
                        ),
                    }
                )

            if (
                self.mesh.unicast_address == 1
                and self.mesh.seq < 5000
                and (mesh_adv_rx > 0 or has_gatt or has_adv_tx)
            ):
                items.append(
                    {
                        "level": "warn",
                        "code": "replay_addr_risk",
                        "message": (
                            f"防重放提醒：当前控制端地址为 0x0001 且本机 SEQ 较低（{self.mesh.seq}）。"
                            "若密钥是从正在运行的小米网关（同样占用 0x0001）导出的，Mesh 开关会把低 SEQ 控制包当成重放攻击直接丢弃"
                            "（表现为能看状态、点控制无反应）。建议在「Mesh 网络密钥」点击「切换独立控制地址 (防重放)」。"
                        ),
                    }
                )

            device_rssi = pool_snap.get("device_rssi") or {}
            if isinstance(device_rssi, dict) and device_rssi:
                saved_mb = self.store.mibeacon_keys_by_mac()
                weak_devs: list[tuple[float, str, str]] = []
                for dev_key, pmap in device_rssi.items():
                    if not isinstance(pmap, dict) or not pmap:
                        continue
                    best_pk = ""
                    best_rssi = -999.0
                    for pk, sample in pmap.items():
                        if not isinstance(sample, dict):
                            continue
                        rv = sample.get("ema_rssi")
                        if not isinstance(rv, (int, float)):
                            rv = sample.get("last_rssi")
                        if isinstance(rv, (int, float)) and float(rv) > best_rssi:
                            best_rssi = float(rv)
                            best_pk = str(pk)
                    if best_pk and best_rssi <= -88.0:
                        dev_obj = self.mesh.devices_by_did.get(dev_key) or self.mesh.devices_by_mac.get(dev_key)
                        if dev_obj is not None:
                            if not dev_obj.saved:
                                continue
                            label = dev_obj.name or dev_obj.did
                        else:
                            mb_row = saved_mb.get(dev_key)
                            if mb_row is not None:
                                label = str(mb_row.get("name") or dev_key)
                            else:
                                label = str((self._mb_meta.get(dev_key) or {}).get("name") or dev_key)
                        weak_devs.append((best_rssi, label, best_pk))
                if weak_devs:
                    weak_devs.sort(key=lambda item: item[0])
                    desc = "、".join(f"{lbl} ({rssi:.0f} dBm via {pk})" for rssi, lbl, pk in weak_devs[:3])
                    more = f" 等 {len(weak_devs)} 台设备" if len(weak_devs) > 3 else ""
                    items.append(
                        {
                            "level": "warn",
                            "code": "weak_device_rssi",
                            "message": (
                                f"部分设备蓝牙信号较弱（<= -88 dBm）：{desc}{more}，"
                                "建议将就近 ESPHome 代理靠近设备或增设代理节点。"
                            ),
                        }
                    )
        reset_pending_devs = [
            d for d in self.mesh.devices_by_did.values() if d.saved and not d.is_group and d.factory_reset_pending
        ]
        if reset_pending_devs:
            reset_labels = "、".join(f"{d.name or d.did} ({d.mac or d.did})" for d in reset_pending_devs[:4])
            has_gws = bool(self.store.config.get("mesh_gateways"))
            items.append(
                {
                    "level": "warn",
                    "code": "factory_reset_detected",
                    "message": (
                        f"检测到已保存设备疑似误重置：{reset_labels}。"
                        + (
                            "系统已触发局域网自愈重绑，正在等待设备重新上线并恢复凌动开关 / 上电状态。"
                            if has_gws
                            else "标准 0x1827 设备会自动重新配网恢复；若为 0xFE95 私有开关，可在「Mesh 网络密钥 -> 局域网小米网关自愈」填入网关 IP 与 Token，或在米家重新绑定（保持同网密钥将自动无感接回原实体）。"
                        )
                    ),
                }
            )
        return items
    def _status_fingerprint(self) -> tuple:
        now = time.monotonic()
        pool = self.pool
        proxies_sig = tuple(
            (
                key,
                bool(c and c.connected),
                c.connections_free if c else 0,
                c.last_error if c else "",
                bool(getattr(c, "subscription_conflict", False)) if c else False,
            )
            for key, c in ((k, pool._clients.get(k)) for k in pool._configs)
        )
        has_nearby = bool(
            pool._nearby_proxies
            or pool._nearby_unprov_sig
            or pool._nearby_unprov_xiaomi
            or pool._nearby_mibeacon
            or (
                self.local_ble is not None
                and (
                    self.local_ble._nearby_proxies
                    or self.local_ble._nearby_unprov_sig
                    or self.local_ble._nearby_unprov_xiaomi
                    or self.local_ble._nearby_mibeacon
                )
            )
        )
        learn_rem = int(max(0.0, self._learn_until - now)) if self._learn_until > now else 0
        dev_sig = tuple(
            (
                d.did,
                d.name,
                d.category,
                d.pri_address,
                d.saved,
                d.factory_reset_pending,
                d.last_seen,
                d.last_event,
                id(d.spec),
                tuple(d.last_values.items()),
            )
            for d in self.mesh.devices_by_did.values()
        )
        return (
            self._rev,
            self.mesh.keys_ready,
            self.mesh.seq,
            self.mesh.iv_index,
            self.mesh.unicast_address,
            self.mesh.rx_adv_unmatched,
            getattr(self.mesh, "rx_adv_foreign_nid", 0),
            getattr(self.mesh, "rx_adv_mic_failed", 0),
            getattr(self.mesh, "rx_adv_app_failed", 0),
            getattr(self.mesh, "detected_iv_index", None),
            getattr(self.mesh, "suggested_iv_index", None),
            dev_sig,
            len(self.store.config["mibeacon"].get("devices", [])),
            len(self.mesh.recent_unknown_sources),
            proxies_sig,
            id(pool._session),
            pool._cluster_epoch,
            pool._cluster_primary,
            pool._cluster_secondary,
            tuple(sorted(pool._cluster_roles.items())),
            len(pool._candidates),
            pool.last_gatt_error,
            pool._provisioning,
            pool.mesh_adv_total,
            pool.mesh_gatt_rx_total,
            pool.mesh_tx_total,
            int(now // 15) if has_nearby else 0,
            self.mqtt.connected,
            self.mqtt.published,
            self.mqtt.commands_rx,
            self.mqtt.last_error,
            bool(self.local_ble),
            bool(self.local_ble and self.local_ble.connected),
            self.local_ble.connected_mac if self.local_ble is not None else "",
            self.local_ble.candidate_count if self.local_ble is not None else 0,
            len(self.local_ble._nearby_proxies) if self.local_ble is not None else 0,
            self.local_ble_error,
            str(self.store.config.get("local_ble", {}).get("adapter") or ""),
            bool(self.store.config.get("local_ble", {}).get("enabled", True)),
            learn_rem,
            self._learn_target_did,
            len(self._learn_hits),
            self._event_seq,
            len(self.self_healer.history),
            len(self.store.config.get("mesh_gateways", [])),
            bool(self.store.config["mesh"].get("auto_self_heal", True)),
            tuple(sorted(self._unreachable_dids)),
        )
    def status_payload(self, if_none_match: str = "") -> tuple[str, bytes | None]:
        """Return `(etag, json_bytes | None)` for `/api/status`, returning `None` on ETag match (HTTP 304)."""
        fp = self._status_fingerprint()
        cached = self._status_cache
        if cached is not None and cached[0] == fp:
            etag, raw = cached[1], cached[2]
            return (etag, None) if _etag_matches(if_none_match, etag) else (etag, raw)
        snap = self.status_snapshot()
        raw = json.dumps(snap, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        etag = f'W/"{self._rev}-{hashlib.blake2b(raw, digest_size=6).hexdigest()}"'
        self._status_cache = (fp, etag, raw)
        return (etag, None) if _etag_matches(if_none_match, etag) else (etag, raw)
