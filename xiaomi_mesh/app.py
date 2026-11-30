"""Unified single-process daemon tying ESPHome proxies, Mesh engine, PB-GATT provisioner, MiBeacon, MQTT & Web UI."""
from __future__ import annotations

import asyncio
import collections
import logging
import time
from datetime import datetime
from pathlib import Path

from . import __version__
from .ble_bleak import LocalBleakBackend
from .esphome_pool import ActiveGattSession, EspHomeProxyPool, ProxyConfig, discover_esphome_mdns
from .ha_mqtt import HaMqttBridge
from .key_store import KeyStore, normalize_mac, parse_address
from .mesh_crypto import MeshDevice, MeshEngine
from .mesh_provisioner import ProvisioningError, configure_provisioned_node
from .mibeacon import (
    ParsedBleAdv,
    decode_mibeacon_eid,
    decrypt_mibeacon,
    parse_mibeacon,
    parse_mibeacon_objects,
)
from .web_ui import create_web_server, start_web_thread

_LOGGER = logging.getLogger(__name__)
_SEQ_PERSIST_STEP = 32
_SEQ_STARTUP_STRIDE = 64


class BridgeApp:
    """Main runtime coordinator for standalone / Docker / HAOS Add-on mode."""

    def __init__(self, config_path: str | Path) -> None:
        self.store = KeyStore(config_path)
        self.mesh = MeshEngine()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.pool = EspHomeProxyPool(
            self.mesh,
            on_mesh_event=self._on_mesh_event,
            on_mibeacon_adv=self._on_mibeacon_adv,
            on_gatt_connected=self._on_gatt_connected,
        )
        self.local_ble: LocalBleakBackend | None = None
        self.mqtt = HaMqttBridge(
            self.store.config["mqtt"],
            on_mesh_command=self._on_mqtt_command,
        )
        self._web_server = None
        self._recent_events: collections.deque[dict] = collections.deque(maxlen=80)
        self._mb_last_cnt: dict[str, int] = {}
        self._mb_readings: dict[str, dict[str, object]] = {}
        self._last_net_id: bytes = b""
        self._persisted_seq: int = int(self.store.config["mesh"].get("seq", 1))
        self._persisted_iv: int = int(self.store.config["mesh"].get("iv_index", 0))
        self._sync_task: asyncio.Task | None = None
        self._learn_until: float = 0.0
        self._learn_target_did: str = ""
        self._learn_hits: list[dict] = []

        # Crash-safe startup SEQ stride bump so an abrupt reboot never triggers SIG Mesh replay drops
        if self.store.config["mesh"].get("net_key") and self.store.config["mesh"].get("app_key"):
            self._persisted_seq = self.store.advance_seq_stride(_SEQ_STARTUP_STRIDE)

        self.reload_mesh_config()

    def _log_event(self, kind: str, summary: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self._recent_events.append({"ts": ts, "kind": kind, "summary": summary})

    def _maybe_persist_mesh_state(self, *, force: bool = False) -> None:
        if not self.mesh.keys_ready:
            return
        seq_delta = (self.mesh.seq - self._persisted_seq) & 0xFFFFFF
        iv_changed = self.mesh.iv_index != self._persisted_iv
        if not force and not iv_changed and seq_delta < _SEQ_PERSIST_STEP:
            return
        self.store.config["mesh"]["seq"] = self.mesh.seq
        self.store.config["mesh"]["iv_index"] = self.mesh.iv_index
        try:
            self.store.save()
            self._persisted_seq = self.mesh.seq
            self._persisted_iv = self.mesh.iv_index
        except OSError:
            pass

    def reload_mesh_config(self) -> bool:
        m = self.store.config["mesh"]
        prev_unsaved = [d for d in self.mesh.devices_by_did.values() if not d.saved]
        prev_values = {did: dict(d.last_values) for did, d in self.mesh.devices_by_did.items()}
        prev_seen = {did: d.last_seen for did, d in self.mesh.devices_by_did.items()}
        prev_net_id = self._last_net_id

        self.mesh.devices_by_did.clear()
        self.mesh.devices_by_mac.clear()
        self.mesh.addr_to_dev.clear()
        self.mesh.dev_keys_by_addr.clear()
        ok = False
        if m.get("net_key") and m.get("app_key"):
            ok = self.mesh.configure(
                net_key_hex=str(m["net_key"]),
                app_key_hex=str(m["app_key"]),
                iv_index=int(m.get("iv_index", 0)),
                unicast_address=int(m.get("unicast_address", 1)),
                seq=int(m.get("seq", 1)),
            )
        else:
            self.mesh.keys_ready = False

        new_net_id = self.mesh.network_id if self.mesh.keys_ready else b""
        network_changed = new_net_id != prev_net_id
        self._last_net_id = new_net_id

        for dev in self.store.mesh_devices():
            if dev.did in prev_values:
                dev.last_values = prev_values[dev.did]
            if dev.did in prev_seen:
                dev.last_seen = prev_seen[dev.did]
            self.mesh.register_device(dev)
            self.mqtt.register_mesh_device(dev)

        # Keep unsaved auto-discovered devices if we are still on the same Mesh network
        if not network_changed:
            for udev in prev_unsaved:
                if udev.pri_address not in self.mesh.addr_to_dev and udev.did not in self.mesh.devices_by_did:
                    self.mesh.register_device(udev)

        if network_changed:
            self.mesh.rx_adv_unmatched = 0
            self.pool.recheck_nearby_network_matches()
        return ok

    async def reload_proxies(self) -> None:
        proxies = [
            ProxyConfig(
                host=str(p.get("host") or ""),
                port=int(p.get("port") or 6053),
                noise_psk=str(p.get("noise_psk") or ""),
                name=str(p.get("name") or ""),
                enabled=bool(p.get("enabled", True)),
            )
            for p in self.store.config.get("proxies", [])
            if isinstance(p, dict)
        ]
        self.pool.set_proxies(proxies)

    def _on_gatt_connected(self, sess: ActiveGattSession) -> None:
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
        except Exception:  # noqa: BLE001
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
        return self.learn_snapshot()

    def learn_snapshot(self) -> dict:
        now = time.monotonic()
        rem = max(0.0, self._learn_until - now)
        active = rem > 0.0
        suggested: dict | None = None
        if self._learn_hits:
            last = self._learn_hits[-1]
            anchor = int(last["src"])
            # Collect unique srcs within a tight multi-gang block (span <= 4 elements)
            srcs = sorted({int(h["src"]) for h in self._learn_hits})
            cluster = [s for s in srcs if abs(s - anchor) <= 3]
            if cluster:
                lo, hi = min(cluster), max(cluster)
                if hi - lo <= 3:
                    mac = ""
                    cat = str(last.get("category") or "switch")
                    for h in reversed(self._learn_hits):
                        if lo <= int(h["src"]) <= hi:
                            if not mac and h.get("mac"):
                                mac = str(h["mac"])
                            if h.get("category") in ("cct_light", "light"):
                                cat = str(h["category"])
                    suggested = {
                        "pri_address": lo,
                        "pri_address_hex": f"0x{lo:04X}",
                        "ele_num": max(1, hi - lo + 1),
                        "mac": mac,
                        "category": cat,
                        "channels_seen": [f"0x{s:04X}" for s in cluster],
                    }
        return {
            "active": active,
            "remaining_s": round(rem, 1),
            "target_did": self._learn_target_did,
            "hits": list(self._learn_hits[-20:]),
            "suggested": suggested,
        }

    def _on_mesh_event(self, evt: dict) -> None:
        kind = str(evt.get("kind") or "")
        bearer = str(evt.get("bearer") or "mesh")
        proxy = str(evt.get("proxy") or "")
        if kind in ("mesh_beacon", "proxy_filter_status"):
            self._maybe_persist_mesh_state()
            self._log_event("mesh", f"{kind} via {proxy}: {evt}")
            return
        if kind.startswith("cfg_"):
            self._log_event("cfg", f"{kind} src=0x{int(evt.get('src', 0)):04X} status={evt.get('status', '')}")
            return
        now = time.monotonic()
        src = evt.get("src")
        adv_mac = str(evt.get("adv_mac") or "").strip().upper()
        existed = src in self.mesh.addr_to_dev
        pending_mac_dev = self.mesh.devices_by_mac.get(adv_mac) if adv_mac else None
        was_pending_mac = bool(pending_mac_dev is not None and pending_mac_dev.pri_address == 0)

        dev, props, ev_out = self.mesh.resolve_decoded_event(evt, now)
        if dev is None:
            return

        # Persist automatic MAC -> pri_address binding for a saved MAC-only device
        if was_pending_mac and dev.saved and dev.pri_address > 0:
            try:
                self.store.upsert_mesh_device(
                    {
                        "did": dev.did,
                        "name": dev.name,
                        "mac": dev.mac,
                        "pri_address": dev.pri_address,
                        "ele_num": dev.ele_num,
                        "category": dev.category,
                    }
                )
                self.mqtt.register_mesh_device(dev)
                self._log_event("bind", f"已自动将 MAC {dev.mac} 绑定到设备地址 0x{dev.pri_address:04X}")
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("auto-bind persist failed: %s", exc)
        elif not existed:
            mac_txt = f" MAC={dev.mac}" if dev.mac else ""
            self._log_event(
                "discover",
                f"自动发现同网设备{mac_txt} (0x{dev.pri_address:04X}, {dev.category}) via {proxy} — 可一键保存",
            )

        # Record hit when interactive Learn Mode is active
        if now < self._learn_until and isinstance(src, int):
            if kind in ("ctl_status", "ctl_temp_status"):
                inferred_cat = "cct_light"
            elif kind == "lightness_status":
                inferred_cat = "light"
            else:
                inferred_cat = dev.category or "switch"
            prop_txt = ", ".join(f"{p['siid']}:{p['piid']}={p['value']}" for p in props) if props else kind
            self._learn_hits.append(
                {
                    "ts": datetime.now().strftime("%H:%M:%S"),
                    "src": src,
                    "src_hex": f"0x{src:04X}",
                    "mac": adv_mac or dev.mac,
                    "kind": kind,
                    "category": inferred_cat,
                    "summary": prop_txt,
                    "bearer": bearer,
                }
            )
            # If user explicitly clicked "按键绑定" for a specific MAC-only device, bind immediately!
            if self._learn_target_did:
                target = self.mesh.devices_by_did.get(self._learn_target_did)
                sug = self.learn_snapshot().get("suggested")
                if target is not None and sug is not None:
                    try:
                        self.store.upsert_mesh_device(
                            {
                                "did": target.did,
                                "name": target.name,
                                "mac": target.mac or str(sug.get("mac") or ""),
                                "pri_address": int(sug["pri_address"]),
                                "ele_num": max(target.ele_num, int(sug["ele_num"])),
                                "category": target.category,
                            }
                        )
                        self.reload_mesh_config()
                        self._log_event(
                            "bind",
                            f"按键绑定成功：{target.name} ({target.mac or target.did}) -> 0x{int(sug['pri_address']):04X}",
                        )
                    except Exception as exc:  # noqa: BLE001
                        _LOGGER.debug("learn target bind failed: %s", exc)

        for prop in props:
            self.mqtt.publish_mesh_state(dev, int(prop["siid"]), int(prop["piid"]), prop["value"])
            self._log_event(
                bearer,
                f"{dev.name} ({dev.mac or f'0x{dev.pri_address:04X}'}) {prop['siid']}:{prop['piid']}={prop['value']} via {proxy}",
            )
        if ev_out is not None:
            self._log_event(
                bearer,
                f"{dev.name} event {ev_out['siid']}:{ev_out['eiid']} ({ev_out['data_hex']}) via {proxy}",
            )

    def _on_mibeacon_adv(self, proxy_key: str, adv: ParsedBleAdv) -> None:
        if adv.mibeacon_raw is None:
            return
        frame = parse_mibeacon(adv.mibeacon_raw, rssi=adv.rssi, fallback_mac=adv.mac)
        if frame is None or not frame.has_object:
            return
        known = self.store.mibeacon_keys_by_mac().get(frame.mac)
        bkey = bytes.fromhex(known["beaconkey"]) if (known and known.get("beaconkey")) else b""
        if frame.is_encrypted and not bkey:
            return
        dec = decrypt_mibeacon(frame, bkey)
        if dec is None:
            return
        plaintext, full_cnt = dec
        if self._mb_last_cnt.get(frame.mac) == full_cnt:
            return
        self._mb_last_cnt[frame.mac] = full_cnt

        objs = parse_mibeacon_objects(plaintext)
        if not objs:
            return
        name = str(known.get("name")) if known else f"MiBeacon {frame.mac[-5:]}"
        did = str(known.get("did")) if known else f"ble_{frame.mac.replace(':', '').lower()}"
        model = str(known.get("model", "")) if known else f"pdid_{frame.pdid}"
        bucket = self._mb_readings.setdefault(frame.mac, {})
        for obj in objs:
            for key, val, comp, meta in decode_mibeacon_eid(obj.eid, obj.edata):
                bucket[key] = val
                self.mqtt.publish_mibeacon_reading(did, name, key, val, comp, meta, model=model)
                self._log_event("mibeacon", f"{name} ({frame.mac}) {key}={val} via {proxy_key}")

    def _on_mqtt_command(self, did: str, siid: int, piid: int, value: object) -> None:
        if self._loop is None:
            return
        asyncio.run_coroutine_threadsafe(self.send_mesh_property(did, siid, piid, value), self._loop)

    async def send_mesh_property(self, did: str, siid: int, piid: int, value: object) -> bool:
        pdus = self.mesh.build_set_property_pdus(did, siid, piid, value, ack=True)
        if not pdus:
            return False
        sent = await self.pool.send_mesh_pdus(pdus)
        if not sent and self.local_ble is not None:
            sent = await self.local_ble.send_mesh_pdus(pdus)
        if sent:
            self._maybe_persist_mesh_state()
            dev = self.mesh.devices_by_did.get(did)
            if dev is not None:
                dev.last_values[(siid, piid)] = value
                self.mqtt.publish_mesh_state(dev, siid, piid, value)
            self._log_event("tx", f"set {did} {siid}:{piid}={value}")
        return sent

    async def query_device_state(self, did: str) -> bool:
        """Send SIG Mesh / MIoT `GET` requests for a registered device's primary properties."""
        dev = self.mesh.devices_by_did.get(did)
        if dev is None or not self.mesh.keys_ready:
            return False
        props_to_get: list[tuple[int, int]] = []
        if dev.category in ("light", "dimmer"):
            props_to_get = [(2, 1), (2, 2)]
        elif dev.category == "cct_light":
            props_to_get = [(2, 1), (2, 2), (2, 3)]
        else:
            props_to_get = [(2 + off, 1) for off in range(max(1, min(16, dev.ele_num)))]

        sent_any = False
        for siid, piid in props_to_get:
            pdus = self.mesh.build_get_property_pdus(did, siid, piid)
            if not pdus:
                continue
            ok = await self.pool.send_mesh_pdus(pdus)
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

        if pri_address is None or str(pri_address).strip() == "":
            addr = self.store.next_free_unicast_address(extra_used=set(self.mesh.addr_to_dev.keys()))
        else:
            addr = parse_address(pri_address)
        conflict = self.store.find_address_conflict(addr, 1)
        if conflict:
            raise ProvisioningError(conflict)

        self._log_event("prov", f"开始 PB-GATT 离线配网 {mac} -> 分配单播地址 0x{addr:04X}")
        res = await self.pool.provision_pb_gatt(mac, pri_address=addr, proxy_key=proxy_key)
        dev_key_hex = res.device_key.hex()
        did = f"mesh_{res.pri_address:04x}"
        dev_name = name.strip() or f"SIG Mesh 0x{res.pri_address:04X}"
        cat = category.strip().lower() or "switch"

        rec = self.store.upsert_mesh_device(
            {
                "did": did,
                "name": dev_name,
                "mac": mac,
                "pri_address": res.pri_address,
                "ele_num": res.ele_num,
                "category": cat,
                "dev_key": dev_key_hex,
            }
        )
        self.reload_mesh_config()
        self.pool.recheck_nearby_network_matches()
        self._log_event("prov", f"PB-GATT 入网完成: {dev_name} (0x{res.pri_address:04X}, {res.ele_num} 路)")

        cfg_res: dict = {
            "configured": False,
            "ele_num": res.ele_num,
            "inferred_category": cat,
            "models_bound": [],
            "steps": [],
        }
        if auto_configure:
            gatt_ok = await self.pool.wait_for_gatt_ready(timeout=config_wait_s, prefer_mac=mac)
            if gatt_ok:
                cfg_res = await configure_provisioned_node(
                    self.mesh,
                    pri_address=res.pri_address,
                    dev_key=res.device_key,
                    ele_num=res.ele_num,
                    category=cat,
                    send_pdus=self.pool.send_mesh_pdus,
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

    def _build_diagnostics(self, pool_snap: dict) -> list[dict]:
        items: list[dict] = []
        proxies = pool_snap.get("proxies") or []
        online = [p for p in proxies if p.get("connected")]
        if not proxies:
            items.append(
                {
                    "level": "warn",
                    "code": "no_proxies",
                    "message": "尚未添加 ESPHome 蓝牙代理：请点击「mDNS 扫描」或填写 ESP32 的 IP 与 Noise 密钥。",
                }
            )
        elif not online:
            items.append(
                {
                    "level": "warn",
                    "code": "proxies_offline",
                    "message": "所有 ESPHome 蓝牙代理当前均未连上，请检查 IP、6053 端口与 Noise 加密密钥是否正确。",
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
            if mismatched and pool_snap.get("gatt_session") is None and pool_snap.get("candidates", 0) == 0:
                items.append(
                    {
                        "level": "err",
                        "code": "network_id_mismatch",
                        "message": (
                            f"已扫描到附近 Mesh 代理节点（NetworkID: {', '.join(mismatched[:3])}），"
                            f"但与当前配置的 NetKey（NetworkID: {self.mesh.network_id.hex()}）不匹配！"
                            "如果你要控制米家已入网设备，请导入该家庭真实的 NetKey/AppKey，不要点击「生成本地离线密钥」。"
                        ),
                    }
                )
            elif pool_snap["stats"].get("mesh_adv_rx_unmatched", 0) > 0 and pool_snap["stats"].get("mesh_adv_rx", 0) == 0:
                items.append(
                    {
                        "level": "warn",
                        "code": "adv_key_mismatch",
                        "message": (
                            f"已收到 {pool_snap['stats']['mesh_adv_rx_unmatched']} 条附近 0x2B Mesh 广播，但当前 NetKey/IV Index 无法解密。"
                            "请核对 NetKey 与 IV Index 是否来自当前家庭网络。"
                        ),
                    }
                )
            elif online and pool_snap.get("gatt_session") is not None:
                items.append(
                    {
                        "level": "ok",
                        "code": "ready",
                        "message": (
                            f"Mesh 通道已就绪（NetworkID: {self.mesh.network_id.hex()}）。"
                            "如果还没添加设备，实体按一下开关或在米家操作一次即可自动发现单播地址。"
                        ),
                    }
                )
        return items

    def status_snapshot(self) -> dict:
        pool_snap = self.pool.snapshot()
        saved_mb = self.store.mibeacon_keys_by_mac()
        mb_list = []
        for d in self.store.redacted_config()["mibeacon"]["devices"]:
            item = dict(d)
            item["readings"] = dict(self._mb_readings.get(d["mac"], {}))
            mb_list.append(item)

        # Enrich nearby MiBeacon entries with saved status & live readings
        for nb in pool_snap.get("nearby", {}).get("mibeacon", []):
            mac = str(nb.get("mac") or "")
            meta = saved_mb.get(mac)
            nb["saved"] = meta is not None
            nb["has_beaconkey"] = bool(meta and meta.get("beaconkey"))
            nb["saved_name"] = str(meta.get("name") or "") if meta else ""
            nb["readings"] = dict(self._mb_readings.get(mac, {}))

        next_addr = self.store.next_free_unicast_address(extra_used=set(self.mesh.addr_to_dev.keys()))
        return {
            "version": __version__,
            "config": self.store.redacted_config(),
            "pool": pool_snap,
            "diagnostics": self._build_diagnostics(pool_snap),
            "mesh": {
                "keys_ready": self.mesh.keys_ready,
                "network_id": self.mesh.network_id.hex() if self.mesh.keys_ready else "",
                "nid": self.mesh.nid,
                "aid": self.mesh.aid,
                "iv_index": self.mesh.iv_index,
                "unicast_address": self.mesh.unicast_address,
                "seq": self.mesh.seq,
                "next_free_address": next_addr,
                "next_free_address_hex": f"0x{next_addr:04X}",
                "learn": self.learn_snapshot(),
                "devices": [d.to_dict() for d in sorted(self.mesh.devices_by_did.values(), key=lambda x: (not x.saved, x.pri_address == 0, x.pri_address))],
            },
            "mibeacon": mb_list,
            "mqtt": {
                "connected": self.mqtt.connected,
                "published": self.mqtt.published,
                "commands_rx": self.mqtt.commands_rx,
                "last_error": self.mqtt.last_error,
            },
            "recent_events": list(self._recent_events),
        }

    async def start(self, *, enable_web: bool = True) -> None:
        self._loop = asyncio.get_running_loop()
        await self.reload_proxies()
        await self.pool.start()

        local_cfg = self.store.config.get("local_ble", {})
        if local_cfg.get("enabled"):
            self.local_ble = LocalBleakBackend(
                self.mesh,
                adapter=str(local_cfg.get("adapter") or ""),
                on_mesh_event=self._on_mesh_event,
                on_mibeacon_adv=self._on_mibeacon_adv,
            )
            await self.local_ble.start()

        self.mqtt.start()

        if enable_web:
            web_cfg = self.store.config.get("web", {})
            whost = str(web_cfg.get("host") or "0.0.0.0")
            wport = int(web_cfg.get("port") or 18090)
            self._web_server = create_web_server(self, self._loop, whost, wport)
            start_web_thread(self._web_server)
            _LOGGER.info("Web UI listening on http://%s:%d", whost, wport)

    async def stop(self) -> None:
        if self._sync_task is not None and not self._sync_task.done():
            self._sync_task.cancel()
            try:
                await self._sync_task
            except (asyncio.CancelledError, Exception):
                pass
            self._sync_task = None
        if self._web_server is not None:
            self._web_server.shutdown()
            self._web_server.server_close()
            self._web_server = None
        self.mqtt.stop()
        if self.local_ble is not None:
            await self.local_ble.stop()
            self.local_ble = None
        await self.pool.stop()
        self._maybe_persist_mesh_state(force=True)
