"""Unified single-process daemon tying ESPHome proxies, Mesh engine, PB-GATT provisioner, MiBeacon, MQTT & Web UI."""
from __future__ import annotations

import asyncio
import collections
import contextlib
import hashlib
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .mi_cloud import MiCloudQrManager

from . import __version__
from .ble_bleak import LocalBleakBackend, has_bleak
from .esphome_pool import ActiveGattSession, EspHomeProxyPool, ProxyConfig, discover_esphome_mdns
from .ha_mqtt import (
    HaMqttBridge,
    _climate_specs_for_dev,
    _curtain_spec_for_dev,
    _curtain_specs_for_dev,
    _light_ranges,
    _light_specs_for_dev,
)
from .key_store import KeyStore, atomic_write_json, normalize_mac, parse_address
from .mesh_crypto import MeshDevice, MeshEngine, is_group_address, mesh_values_match
from .mesh_provisioner import ProvisioningError, configure_provisioned_node
from .mibeacon import (
    MiBeaconCounterTracker,
    ParsedBleAdv,
    decode_mibeacon_eid,
    decrypt_mibeacon,
    extract_mibeacon_frame_counter,
    is_placeholder_beaconkey,
    parse_mibeacon,
    parse_mibeacon_objects,
)
from .miot_spec import MiotSpecRegistry, default_query_props
from .web_ui import create_web_server, start_web_thread

_LOGGER = logging.getLogger(__name__)
_SEQ_PERSIST_STEP = 32
_SEQ_STARTUP_STRIDE = 64


@dataclass(slots=True)
class _PendingBridgeVerify:
    did: str
    siid: int
    piid: int
    target: object
    category: str
    event: asyncio.Event
    matched: bool = False
    received_any: bool = False
    last_reported: object = None
    task: asyncio.Task | None = None


def _query_props_for_device(dev: MeshDevice) -> list[tuple[int, int]]:
    """Return ordered `(siid, piid)` properties to poll for a Mesh device."""
    props = default_query_props(dev.category, dev.ele_num, dev.spec)
    seen = set(props)
    if dev.category in ("switch", "plug"):
        for siid in dev.switch_siids():
            if (siid, 1) not in seen:
                props.append((siid, 1))
                seen.add((siid, 1))
    elif dev.category == "climate" and dev.spec is None:
        for pair in ((2, 1), (2, 2), (2, 4)):
            if pair not in seen:
                props.append(pair)
                seen.add(pair)
    elif dev.spec is not None:
        if dev.category in ("light", "dimmer", "cct_light") and callable(getattr(dev.spec, "light_specs", None)):
            for ls in dev.spec.light_specs():
                for p in (ls.on_piid, ls.brightness_piid, ls.color_temp_piid, ls.color_piid, ls.mode_piid):
                    if p is not None and (ls.siid, p) not in seen:
                        props.append((ls.siid, p))
                        seen.add((ls.siid, p))
        elif dev.category == "curtain" and callable(getattr(dev.spec, "curtain_specs", None)):
            for cs in dev.spec.curtain_specs():
                for p in (cs.current_position_piid, cs.target_position_piid, cs.status_piid):
                    if p is not None and (cs.siid, p) not in seen:
                        props.append((cs.siid, p))
                        seen.add((cs.siid, p))
        elif dev.category == "climate" and callable(getattr(dev.spec, "climate_specs", None)):
            for cl in dev.spec.climate_specs():
                for p in (cl.on_piid, cl.mode_piid, cl.target_temp_piid):
                    if p is not None and (cl.siid, p) not in seen:
                        props.append((cl.siid, p))
                        seen.add((cl.siid, p))
                if cl.fan_piid is not None:
                    fan_s = cl.fan_siid if getattr(cl, "fan_siid", None) is not None else cl.siid
                    if (fan_s, cl.fan_piid) not in seen:
                        props.append((fan_s, cl.fan_piid))
                        seen.add((fan_s, cl.fan_piid))
                if cl.current_temp_piid is not None:
                    cur_s = cl.current_temp_siid if cl.current_temp_siid is not None else cl.siid
                    if (cur_s, cl.current_temp_piid) not in seen:
                        props.append((cur_s, cl.current_temp_piid))
                        seen.add((cur_s, cl.current_temp_piid))
    return props


def _etag_matches(header_val: str, etag: str) -> bool:
    if not header_val:
        return False
    norm = etag.removeprefix("W/").strip()
    for part in header_val.split(","):
        tok = part.strip()
        if tok == "*" or tok == etag or tok.removeprefix("W/").strip() == norm:
            return True
    return False


def _merge_nearby_lists(base: list[dict], extra: list[dict]) -> list[dict]:
    """Merge proxy/local BLE nearby discovery lists by MAC, keeping stronger RSSI."""
    if not extra:
        return base
    by_mac: dict[str, dict] = {}
    for item in base:
        mac = str(item.get("mac") or "")
        if mac:
            by_mac[mac] = dict(item)
    for item in extra:
        mac = str(item.get("mac") or "")
        if not mac:
            continue
        cur = by_mac.get(mac)
        if cur is None or int(item.get("rssi", -127)) > int(cur.get("rssi", -127)):
            by_mac[mac] = dict(item)
    merged = list(by_mac.values())
    merged.sort(key=lambda x: int(x.get("rssi", -127)), reverse=True)
    return merged


class BridgeApp:
    """Main runtime coordinator for standalone / Docker / HAOS Add-on mode."""

    def __init__(self, config_path: str | Path) -> None:
        self.store = KeyStore(config_path)
        self.mesh = MeshEngine()
        self.spec_registry = MiotSpecRegistry()
        self._spec_cache_path = Path(config_path).with_name("miot_specs_cache.json")
        self._mesh_state_path = Path(config_path).with_name("mesh_state.json")
        self.spec_registry.load_cache_file(self._spec_cache_path)
        self._loop: asyncio.AbstractEventLoop | None = None
        self.pool = EspHomeProxyPool(
            self.mesh,
            on_mesh_event=self._on_mesh_event,
            on_mibeacon_adv=self._on_mibeacon_adv,
            on_gatt_connected=self._on_gatt_connected,
        )
        self._load_mesh_state()
        self.local_ble: LocalBleakBackend | None = None
        self.local_ble_error: str = ""
        self._cloud_qr: MiCloudQrManager | None = None
        self.mqtt = HaMqttBridge(
            self.store.config["mqtt"],
            on_mesh_command=self._on_mqtt_command,
            on_connect=self._on_mqtt_connect,
        )
        self._web_server = None
        self._recent_events: collections.deque[dict] = collections.deque(maxlen=80)
        self._mb_counter = MiBeaconCounterTracker(max_entries=512)
        self._mb_readings: collections.OrderedDict[str, dict[str, object]] = collections.OrderedDict()
        self._last_net_id: bytes = b""
        self._persisted_seq: int = int(self.store.config["mesh"].get("seq", 1))
        self._persisted_iv: int = int(self.store.config["mesh"].get("iv_index", 0))
        self._last_persist_ts: float = 0.0
        self._sync_task: asyncio.Task | None = None
        self._spec_task: asyncio.Task | None = None
        self._learn_until: float = 0.0
        self._learn_target_did: str = ""
        self._learn_hits: collections.deque[dict] = collections.deque(maxlen=200)
        self._rev: int = 1
        self._event_seq: int = 0
        self._status_cache: tuple[tuple, str, bytes] | None = None
        self._cmd_verify_enabled: bool = True
        self._cmd_verify_retries: int = 2
        self._cmd_verify_wait_s: float = 1.2
        self._cmd_verify_get_wait_s: float = 1.2
        self._pending_cmd_verify: dict[tuple[str, int, int], _PendingBridgeVerify] = {}
        self._cmd_verify_tasks: set[asyncio.Task] = set()
        self._cmd_verify_stats: dict[str, int] = {
            "confirmed": 0,
            "retries": 0,
            "recovered": 0,
            "queries": 0,
            "mismatches": 0,
        }

        # Crash-safe startup SEQ stride bump so an abrupt reboot never triggers SIG Mesh replay drops
        if self.store.config["mesh"].get("net_key") and self.store.config["mesh"].get("app_key"):
            self._persisted_seq = self.store.advance_seq_stride(_SEQ_STARTUP_STRIDE)

        self.reload_mesh_config()

    @property
    def cloud_qr(self) -> MiCloudQrManager:
        if self._cloud_qr is None:
            from .mi_cloud import MiCloudQrManager

            self._cloud_qr = MiCloudQrManager()
        return self._cloud_qr

    def bump_rev(self) -> int:
        self._rev += 1
        self._status_cache = None
        return self._rev

    def _log_event(self, kind: str, summary: str) -> None:
        self._event_seq += 1
        ts = datetime.now().strftime("%H:%M:%S")
        self._recent_events.append({"id": self._event_seq, "ts": ts, "kind": kind, "summary": summary})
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

    def _save_mesh_state(self, *, fsync: bool = True) -> None:
        exp_fn = getattr(self.pool, "export_health_seeds", None)
        if not callable(exp_fn):
            return
        try:
            seeds = exp_fn()
        except Exception:  # noqa: BLE001
            return
        if not isinstance(seeds, dict) or not seeds:
            return
        with contextlib.suppress(OSError):
            atomic_write_json(self._mesh_state_path, {"proxy_seeds": seeds}, mode=0o600, fsync=fsync)

    def _maybe_persist_mesh_state(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if force:
            self._save_mesh_state(fsync=True)
        if not self.mesh.keys_ready:
            return
        seq_delta = (self.mesh.seq - self._persisted_seq) & 0xFFFFFF
        iv_changed = self.mesh.iv_index != self._persisted_iv
        if not force and not iv_changed:
            if seq_delta < _SEQ_PERSIST_STEP:
                return
            if seq_delta < (_SEQ_PERSIST_STEP * 2) and (now - self._last_persist_ts) < 10.0:
                return
        self.store.config["mesh"]["seq"] = self.mesh.seq
        self.store.config["mesh"]["iv_index"] = self.mesh.iv_index
        with contextlib.suppress(OSError):
            self.store.save(fsync=force)
            self._persisted_seq = self.mesh.seq
            self._persisted_iv = self.mesh.iv_index
            self._last_persist_ts = now
        if not force:
            self._save_mesh_state(fsync=False)

    def _republish_all_mqtt(self) -> None:
        for dev in list(self.mesh.devices_by_did.values()):
            if not dev.saved or dev.pri_address <= 0:
                continue
            self.mqtt.register_mesh_device(dev, force=False)
            for (siid, piid), val in list(dev.last_values.items()):
                self.mqtt.publish_mesh_state(dev, siid, piid, val)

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
            did: (dict(d.last_values), d.last_seen, d.last_event, d.learned_proto, dict(d.learned_rules))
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
            ok = self.mesh.configure(
                net_key_hex=str(m["net_key"]),
                app_key_hex=str(m["app_key"]),
                iv_index=int(m.get("iv_index", 0)),
                unicast_address=int(m.get("unicast_address", 1)),
                seq=int(m.get("seq", 1)),
            )
            if ok:
                self._persisted_seq = self.mesh.seq
                self._persisted_iv = self.mesh.iv_index
        else:
            self.mesh.keys_ready = False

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
                    dev.learned_rules,
                ) = prev_state[dev.did]
            if dev.model or dev.urn:
                sp = self.spec_registry.get_cached_spec(model=dev.model, urn=dev.urn)
                if sp is not None:
                    dev.spec = sp
                    if not dev.urn and sp.urn:
                        dev.urn = sp.urn
                else:
                    needs_spec_fetch = True
            self.mesh.register_device(dev)
            self.mqtt.register_mesh_device(dev, force=force_mqtt)

        if needs_spec_fetch and self._loop is not None and self._loop.is_running():
            if self._spec_task is None or self._spec_task.done():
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
            except Exception:  # noqa: BLE001
                sp = None
            if sp is not None:
                dev.spec = sp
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
        return {
            "active": active,
            "remaining_s": round(rem, 1),
            "target_did": self._learn_target_did,
            "hits": list(self._learn_hits)[-20:],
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
        prev_mac_pri = pending_mac_dev.pri_address if pending_mac_dev is not None else 0
        prev_mac_ele = pending_mac_dev.ele_num if pending_mac_dev is not None else 0

        dev, props, ev_out = self.mesh.resolve_decoded_event(evt, now)
        if dev is None:
            return

        # Persist automatic MAC -> pri_address binding OR multi-gang lower-bound alignment for saved devices
        addr_aligned = bool(
            pending_mac_dev is dev
            and dev.saved
            and dev.pri_address > 0
            and (dev.pri_address != prev_mac_pri or dev.ele_num != prev_mac_ele)
        )
        if (was_pending_mac or addr_aligned) and dev.saved and dev.pri_address > 0:
            try:
                self.store.upsert_mesh_device(
                    {
                        "did": dev.did,
                        "name": dev.name,
                        "mac": dev.mac,
                        "pri_address": dev.pri_address,
                        "ele_num": dev.ele_num,
                        "category": dev.category,
                        "proto": dev.proto,
                    }
                )
                self.mqtt.register_mesh_device(dev)
                if was_pending_mac:
                    self._log_event("bind", f"已自动将 MAC {dev.mac} 绑定到设备地址 0x{dev.pri_address:04X}")
                else:
                    self._log_event(
                        "bind",
                        f"已自动对齐多键开关地址：{dev.name} -> 0x{dev.pri_address:04X} ({dev.ele_num} 路)",
                    )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("auto-bind persist failed: %s", exc)
            self.pool.recheck_node_identity_matches()
        elif not existed:
            mac_txt = f" MAC={dev.mac}" if dev.mac else ""
            proto_txt = f", {dev.learned_proto.upper()}" if dev.learned_proto else ""
            self._log_event(
                "discover",
                f"自动发现同网设备{mac_txt} (0x{dev.pri_address:04X}, {dev.category}{proto_txt}) via {proxy} — 可一键保存",
            )
            self.pool.recheck_node_identity_matches()

        # Record hit when interactive Learn Mode is active
        if now < self._learn_until and isinstance(src, int):
            if kind in ("ctl_status", "ctl_temp_status"):
                inferred_cat = "cct_light"
            elif kind == "lightness_status":
                inferred_cat = "light"
            else:
                inferred_cat = dev.category or "switch"
            prop_txt = ", ".join(f"{p['siid']}:{p['piid']}={p['value']}" for p in props) if props else kind
            hit_siids = [int(p["siid"]) for p in props if int(p.get("piid", 0)) == 1]
            self._learn_hits.append(
                {
                    "ts": datetime.now().strftime("%H:%M:%S"),
                    "src": src,
                    "src_hex": f"0x{src:04X}",
                    "mac": adv_mac or dev.mac,
                    "kind": kind,
                    "category": inferred_cat,
                    "siids": hit_siids,
                    "summary": prop_txt,
                    "bearer": bearer,
                }
            )
            # If user explicitly clicked "按键绑定" for a specific MAC-only device, bind safely without hijacking!
            if self._learn_target_did:
                target = self.mesh.devices_by_did.get(self._learn_target_did)
                sug = self.learn_snapshot().get("suggested")
                hit_mac = adv_mac or dev.mac
                mac_compatible = bool(
                    target is not None
                    and (not target.mac or not hit_mac or target.mac == hit_mac)
                )
                if target is not None and sug is not None and mac_compatible:
                    try:
                        self.store.upsert_mesh_device(
                            {
                                "did": target.did,
                                "name": target.name,
                                "mac": target.mac or str(sug.get("mac") or ""),
                                "pri_address": int(sug["pri_address"]),
                                "ele_num": max(target.ele_num, int(sug["ele_num"])),
                                "category": target.category,
                                "proto": target.proto,
                            }
                        )
                        self.reload_mesh_config(force_mqtt=True)
                        self._log_event(
                            "bind",
                            f"按键绑定成功：{target.name} ({target.mac or target.did}) -> 0x{int(sug['pri_address']):04X}",
                        )
                        self._learn_target_did = ""
                    except Exception as exc:  # noqa: BLE001
                        _LOGGER.debug("learn target bind failed: %s", exc)

        for prop in props:
            p_siid = int(prop["siid"])
            p_piid = int(prop["piid"])
            p_val = prop["value"]
            pending = self._pending_cmd_verify.get((dev.did, p_siid, p_piid))
            if pending is not None:
                pending.received_any = True
                pending.last_reported = p_val
                if mesh_values_match(p_val, pending.target, category=pending.category, piid=pending.piid):
                    pending.matched = True
                    pending.event.set()
            if dev.saved:
                self.mqtt.publish_mesh_state(dev, p_siid, p_piid, p_val)
            self._log_event(
                bearer,
                f"{dev.name} ({dev.mac or f'0x{dev.pri_address:04X}'}) {p_siid}:{p_piid}={p_val} via {proxy}",
            )
        if ev_out is not None:
            ev_siid = int(ev_out["siid"])
            ev_eiid = int(ev_out["eiid"])
            ev_slug = str(ev_out.get("event_slug") or "")
            ev_label = str(ev_out.get("event_name") or "")
            ev_data_hex = str(ev_out.get("data_hex") or "")
            if dev.saved:
                self.mqtt.publish_mesh_event(
                    dev,
                    ev_siid,
                    ev_eiid,
                    ev_data_hex,
                    label=ev_label,
                    event_slug=ev_slug,
                )
            ev_desc = ev_label or f"{ev_siid}:{ev_eiid}"
            self._log_event(
                bearer,
                f"{dev.name} event {ev_desc}"
                + (f" ({ev_data_hex})" if ev_data_hex else "")
                + f" via {proxy}",
            )

    def discard_mibeacon_state(self, mac: str) -> None:
        self._mb_readings.pop(mac, None)
        self._mb_counter.discard(mac)

    def _on_mibeacon_adv(self, proxy_key: str, adv: ParsedBleAdv) -> None:
        if adv.mibeacon_raw is None:
            return
        frame = parse_mibeacon(adv.mibeacon_raw, rssi=adv.rssi, fallback_mac=adv.mac)
        if frame is None or not frame.has_object:
            return
        entry = self.store.mibeacon_entry_for_mac(frame.mac)
        known = entry[0] if entry is not None else None
        bkey = entry[1] if entry is not None else b""
        if frame.is_encrypted and not bkey:
            return
        if not frame.is_encrypted and bkey:
            return
        now = time.monotonic()
        strict_v4 = bool(frame.is_encrypted and frame.version >= 4)
        peek_cnt = extract_mibeacon_frame_counter(frame)
        if peek_cnt is None or not self._mb_counter.should_decrypt(frame.mac, peek_cnt, now, strict_v4=strict_v4):
            return
        dec = decrypt_mibeacon(frame, bkey)
        if dec is None:
            return
        plaintext, full_cnt = dec
        if not self._mb_counter.commit(frame.mac, full_cnt, now, strict_v4=strict_v4):
            return

        objs = parse_mibeacon_objects(plaintext)
        if not objs:
            return
        name = str(known.get("name")) if known else f"MiBeacon {frame.mac[-5:]}"
        did = str(known.get("did")) if known else f"ble_{frame.mac.replace(':', '').lower()}"
        model = str(known.get("model", "")) if known else f"pdid_{frame.pdid}"
        bucket = self._mb_readings.get(frame.mac)
        if bucket is None:
            bucket = {}
            self._mb_readings[frame.mac] = bucket
        self._mb_readings.move_to_end(frame.mac)
        while len(self._mb_readings) > 512:
            self._mb_readings.popitem(last=False)
        for obj in objs:
            decoded = decode_mibeacon_eid(obj.eid, obj.edata)
            if not decoded:
                self._log_event(
                    "mibeacon",
                    f"{name} ({frame.mac}) raw eid=0x{obj.eid:04X} data={obj.edata.hex()} via {proxy_key}",
                )
                continue
            for key, val, comp, meta in decoded:
                bucket[key] = val
                self.mqtt.publish_mibeacon_reading(did, name, key, val, comp, meta, model=model)
                self._log_event("mibeacon", f"{name} ({frame.mac}) {key}={val} via {proxy_key}")

    async def start_cloud_qr(self, region: str = "cn", *, account_base: str | None = None, api_base: str | None = None) -> dict:
        """Start a one-time Mi Home QR login flow (tokens stay in RAM only)."""
        sess = await asyncio.to_thread(
            self.cloud_qr.start_session,
            region,
            account_base=account_base,
            api_base=api_base,
        )
        return {
            "flow_id": sess.flow_id,
            "region": sess.region,
            "qr_image_url": sess.qr_image_url,
            "qr_data_uri": sess.qr_data_uri,
            "login_url": sess.login_url,
        }

    async def poll_cloud_qr(self, flow_id: str, *, poll_timeout: float = 3.0) -> dict:
        """Poll Mi Home QR flow and import extracted Mesh keys & devices on confirmation."""
        res = await asyncio.to_thread(self.cloud_qr.poll_and_extract, flow_id, poll_timeout=poll_timeout)
        state = str(res.get("state") or "")
        if state != "done":
            return res

        bundle = dict(res["bundle"])
        # Preserve already-rotated controller unicast address if not at default 1
        cur_uni = int(self.store.config["mesh"].get("unicast_address", 1) or 1)
        if cur_uni != 1 and isinstance(bundle.get("mesh"), dict):
            bundle["mesh"] = {**bundle["mesh"], "unicast_address": cur_uni}

        self.store.import_bundle(bundle)
        if int(self.store.config["mesh"].get("unicast_address", 1) or 1) == 1:
            with contextlib.suppress(ValueError):
                self.store.rotate_controller_address(None, extra_used=set(self.mesh.addr_to_dev.keys()))
        self.reload_mesh_config(force_mqtt=True)
        summary = dict(res.get("summary") or {})
        if self.mesh.keys_ready and not summary.get("network_id"):
            summary["network_id"] = self.mesh.network_id.hex()
        nid_note = f"（NetworkID: {summary['network_id']}）" if summary.get("network_id") else ""
        self._log_event(
            "cloud",
            f"已通过米家扫码（{summary.get('region', 'cn')} 区）提取配置：Mesh 设备 {summary.get('mesh_devices', 0)} 台、"
            f"MiBeacon {summary.get('mibeacon_devices', 0)} 台{nid_note}",
        )
        return {"state": "done", "summary": summary}

    def _on_mqtt_command(self, did: str, siid: int, piid: int, value: object) -> None:
        if self._loop is None:
            return
        asyncio.run_coroutine_threadsafe(self.send_mesh_property(did, siid, piid, value), self._loop)

    async def async_send_group_command(
        self,
        group_addr: int | str,
        *,
        siid: int = 2,
        piid: int = 1,
        value: object = True,
        props: list[tuple[int, int, object]] | None = None,
        onoff: bool | None = None,
        brightness_pct: int | None = None,
        color_temp_k: int | None = None,
        rgb_color: tuple[int, int, int] | list[int] | None = None,
    ) -> dict:
        """Send an unacknowledged `AppKey` Mesh group multicast command (`0xC000..0xFEFF`)."""
        addr = parse_address(group_addr)
        if not is_group_address(addr):
            raise ValueError(f"group_addr must be in 0xC000..0xFEFF, got 0x{addr:04X}")
        rgb_u32: int | None = None
        if rgb_color is not None:
            if not isinstance(rgb_color, (tuple, list)) or len(rgb_color) != 3:
                raise ValueError("rgb_color must be a 3-element [r, g, b] sequence")
            r_c, g_c, b_c = (max(0, min(255, int(c))) for c in rgb_color)
            rgb_u32 = ((r_c & 0xFF) << 16) | ((g_c & 0xFF) << 8) | (b_c & 0xFF)
        if not self.mesh.keys_ready:
            return {
                "sent": False,
                "bearer": "none",
                "detail": "Mesh 密钥尚未就绪，请先配置 NetKey / AppKey",
                "dst": f"0x{addr:04X}",
                "group_address": addr,
                "pdu_count": 0,
            }
        grp_kwargs: dict[str, object] = {
            "siid": siid,
            "piid": piid,
            "value": value,
            "props": props,
            "onoff": onoff,
            "brightness_pct": brightness_pct,
            "color_temp_k": color_temp_k,
        }
        if rgb_u32 is not None:
            grp_kwargs["rgb_u32"] = rgb_u32
        try:
            pdus = self.mesh.build_group_command_pdus(addr, **grp_kwargs)  # type: ignore[arg-type]
        except TypeError:
            if "rgb_u32" not in grp_kwargs:
                raise
            grp_kwargs.pop("rgb_u32", None)
            extra_props = list(props or ())
            extra_props.append((int(siid), 4, rgb_u32))
            grp_kwargs["props"] = extra_props
            pdus = self.mesh.build_group_command_pdus(addr, **grp_kwargs)  # type: ignore[arg-type]
        if not pdus:
            return {
                "sent": False,
                "bearer": "none",
                "detail": f"无法编码组控指令 (0x{addr:04X})",
                "dst": f"0x{addr:04X}",
                "group_address": addr,
                "pdu_count": 0,
            }

        sent, bearer, detail = await self.pool.send_mesh_pdus_detailed(pdus)
        if not sent and self.local_ble is not None:
            if await self.local_ble.send_mesh_pdus(pdus):
                sent, bearer, detail = True, "local_ble", "Local Bleak GATT Proxy"

        last_seq = max(1, (self.mesh.seq - 1) & 0xFFFFFF)
        if sent:
            self._maybe_persist_mesh_state()
            updates: list[tuple[int, int, object]] = []
            if props:
                updates.extend((int(s), int(p), v) for s, p, v in props)
            if onoff is not None:
                updates.append((2, 1, bool(onoff)))
            if brightness_pct is not None:
                updates.append((2, 2, int(brightness_pct)))
            if color_temp_k is not None:
                updates.append((2, 3, int(color_temp_k)))
            if rgb_u32 is not None:
                updates.append((int(siid), 4, rgb_u32))
            if not updates:
                updates.append((int(siid), int(piid), value))
            for dev in list(self.mesh.devices_by_did.values()):
                if dev.pri_address != addr:
                    continue
                for u_siid, u_piid, u_val in updates:
                    dev.last_values[(u_siid, u_piid)] = u_val
                    if dev.saved:
                        self.mqtt.publish_mesh_state(dev, u_siid, u_piid, u_val)
            self._log_event(
                "tx",
                f"group 0x{addr:04X} [GROUP-UNACK] via {bearer} "
                f"(src=0x{self.mesh.unicast_address:04X} seq={last_seq}, {len(pdus)} PDU)",
            )
        else:
            self._log_event("tx_err", f"组控下发失败 0x{addr:04X}: {detail}")

        return {
            "sent": bool(sent),
            "bearer": bearer,
            "detail": detail,
            "proto": "GROUP-UNACK",
            "src": f"0x{self.mesh.unicast_address:04X}",
            "dst": f"0x{addr:04X}",
            "group_address": addr,
            "seq": last_seq,
            "pdu_count": len(pdus),
        }

    def _cancel_pending_verify(self, key: tuple[str, int, int]) -> None:
        pending = self._pending_cmd_verify.pop(key, None)
        if pending is not None and pending.task is not None and not pending.task.done():
            pending.task.cancel()

    async def _send_pdus_any_bearer(self, pdus: list[bytes]) -> tuple[bool, str, str]:
        sent, bearer, detail = await self.pool.send_mesh_pdus_detailed(pdus)
        if not sent and self.local_ble is not None:
            if await self.local_ble.send_mesh_pdus(pdus):
                sent, bearer, detail = True, "local_ble", "Local Bleak GATT Proxy"
        return sent, bearer, detail

    async def _async_verify_command(self, pending: _PendingBridgeVerify) -> None:
        key = (pending.did, pending.siid, pending.piid)

        def _still_active() -> bool:
            return self._pending_cmd_verify.get(key) is pending

        try:
            if not _still_active():
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(pending.event.wait(), timeout=self._cmd_verify_wait_s)
            if pending.matched:
                self._cmd_verify_stats["confirmed"] += 1
                return
            if not _still_active():
                return

            retried_any = False
            for attempt in range(1, self._cmd_verify_retries + 1):
                if not _still_active() or pending.matched:
                    break
                dev = self.mesh.devices_by_did.get(pending.did)
                if dev is None or dev.pri_address <= 0 or dev.is_group:
                    return
                pdus = self.mesh.build_set_property_pdus(
                    pending.did, pending.siid, pending.piid, pending.target, ack=True, dual_fallback=True
                )
                if not pdus:
                    break
                pending.received_any = False
                ok, bearer, _detail = await self._send_pdus_any_bearer(pdus)
                if ok:
                    retried_any = True
                    self._cmd_verify_stats["retries"] += 1
                    self._maybe_persist_mesh_state()
                    self._log_event(
                        "tx_retry",
                        f"未收到回执，自动补发 ({attempt}/{self._cmd_verify_retries}) "
                        f"{dev.name} {pending.siid}:{pending.piid}={pending.target} via {bearer}",
                    )
                if pending.matched:
                    self._cmd_verify_stats["confirmed"] += 1
                    self._cmd_verify_stats["recovered"] += 1
                    return
                if not _still_active():
                    return
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(pending.event.wait(), timeout=self._cmd_verify_wait_s)
                if pending.matched:
                    self._cmd_verify_stats["confirmed"] += 1
                    self._cmd_verify_stats["recovered"] += 1
                    return

            if not _still_active() or pending.matched:
                return

            dev = self.mesh.devices_by_did.get(pending.did)
            if dev is None or dev.pri_address <= 0 or dev.is_group:
                return
            get_pdus = self.mesh.build_get_property_pdus(
                pending.did, pending.siid, pending.piid, dual_fallback=True
            )
            if get_pdus:
                pending.received_any = False
                q_ok, _q_bearer, _q_detail = await self._send_pdus_any_bearer(get_pdus)
                if q_ok:
                    self._cmd_verify_stats["queries"] += 1
                    self._maybe_persist_mesh_state()

            if pending.matched:
                self._cmd_verify_stats["confirmed"] += 1
                if retried_any:
                    self._cmd_verify_stats["recovered"] += 1
                return
            if not _still_active():
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(pending.event.wait(), timeout=self._cmd_verify_get_wait_s)
            if pending.matched:
                self._cmd_verify_stats["confirmed"] += 1
                if retried_any:
                    self._cmd_verify_stats["recovered"] += 1
            elif pending.received_any and _still_active():
                self._cmd_verify_stats["mismatches"] += 1
                dev = self.mesh.devices_by_did.get(pending.did)
                if dev is not None:
                    dev.last_values[(pending.siid, pending.piid)] = pending.last_reported
                    if dev.saved:
                        self.mqtt.publish_mesh_state(dev, pending.siid, pending.piid, pending.last_reported)
                self._log_event(
                    "tx_warn",
                    f"状态回查不一致: {dev.name if dev is not None else pending.did} "
                    f"{pending.siid}:{pending.piid} 目标={pending.target}，实际返回={pending.last_reported}",
                )
        except asyncio.CancelledError:
            return
        finally:
            if self._pending_cmd_verify.get(key) is pending:
                self._pending_cmd_verify.pop(key, None)

    async def send_mesh_property_detailed(self, did: str, siid: int, piid: int, value: object) -> dict:
        """Send a Mesh SET command (auto-learning SIG/MIoT + dual-protocol fallback or group multicast)."""
        if not self.mesh.keys_ready:
            return {"sent": False, "bearer": "none", "detail": "Mesh 密钥尚未就绪，请先配置 NetKey / AppKey"}
        dev = self.mesh.devices_by_did.get(did)
        if dev is None:
            return {"sent": False, "bearer": "none", "detail": f"未找到设备: {did}"}
        if dev.pri_address <= 0:
            return {
                "sent": False,
                "bearer": "none",
                "detail": "该设备尚未绑定底层单播地址，请先按一下实体开关或点「按键绑定」",
            }
        key = (did, siid, piid)
        self._cancel_pending_verify(key)
        pending: _PendingBridgeVerify | None = None
        if dev.is_group:
            onoff_arg: bool | None = None
            bri_arg: int | None = None
            ct_arg: int | None = None
            if dev.proto != "miot":
                if dev.category in ("light", "dimmer", "cct_light") and siid == 2:
                    if piid == 1:
                        onoff_arg = bool(value)
                    elif piid == 2:
                        _bri_lo, bri_hi, _ct_lo, _ct_hi = _light_ranges(dev)
                        with contextlib.suppress(ValueError, TypeError):
                            bri_arg = max(0, min(100, int(round(float(value) * 100.0 / max(1, bri_hi)))))  # type: ignore[arg-type]
                    elif piid == 3:
                        with contextlib.suppress(ValueError, TypeError):
                            ct_arg = int(round(float(value)))  # type: ignore[arg-type]
                elif dev.category in ("switch", "plug") and siid == 2 and piid == 1:
                    onoff_arg = bool(value)
            has_sig_grp = onoff_arg is not None or bri_arg is not None or ct_arg is not None
            grp_props = [(siid, piid, value)] if (has_sig_grp and dev.proto == "auto") else None
            pdus = self.mesh.build_group_command_pdus(
                dev.pri_address,
                siid=siid,
                piid=piid,
                value=value,
                props=grp_props,
                onoff=onoff_arg,
                brightness_pct=bri_arg,
                color_temp_k=ct_arg,
            )
            proto_label = "GROUP-UNACK"
        else:
            if self._cmd_verify_enabled:
                pending = _PendingBridgeVerify(
                    did=did,
                    siid=siid,
                    piid=piid,
                    target=value,
                    category=dev.category,
                    event=asyncio.Event(),
                )
                self._pending_cmd_verify[key] = pending
            pdus = self.mesh.build_set_property_pdus(did, siid, piid, value, ack=True, dual_fallback=True)
            if dev.proto in ("sig", "miot"):
                proto_label = dev.proto.upper()
            elif dev.learned_proto:
                proto_label = f"auto→{dev.learned_proto.upper()}"
            else:
                proto_label = "SIG+MIoT 双协议"

        if not pdus:
            if pending is not None and self._pending_cmd_verify.get(key) is pending:
                self._pending_cmd_verify.pop(key, None)
            return {"sent": False, "bearer": "none", "detail": f"无法编码控制指令 ({siid}:{piid}={value})"}

        sent, bearer, detail = await self._send_pdus_any_bearer(pdus)

        last_seq = max(1, (self.mesh.seq - 1) & 0xFFFFFF)
        if sent:
            self._maybe_persist_mesh_state()
            if pending is not None and pending.matched:
                if self._pending_cmd_verify.get(key) is pending:
                    self._pending_cmd_verify.pop(key, None)
                self._cmd_verify_stats["confirmed"] += 1
            else:
                dev.last_values[(siid, piid)] = value
                self.mqtt.publish_mesh_state(dev, siid, piid, value)
                if pending is not None:
                    vtask = asyncio.get_running_loop().create_task(
                        self._async_verify_command(pending),
                        name=f"bridge_cmd_verify_{did}_{siid}_{piid}",
                    )
                    pending.task = vtask
                    self._cmd_verify_tasks.add(vtask)
                    vtask.add_done_callback(self._cmd_verify_tasks.discard)
            self._log_event(
                "tx",
                f"set {dev.name} (0x{dev.pri_address:04X}) {siid}:{piid}={value} "
                f"[{proto_label}] via {bearer} (src=0x{self.mesh.unicast_address:04X} seq={last_seq})",
            )
        else:
            if pending is not None and self._pending_cmd_verify.get(key) is pending:
                self._pending_cmd_verify.pop(key, None)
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
        if dev is None or not self.mesh.keys_ready or dev.pri_address <= 0 or dev.is_group:
            return False
        props_to_get = _query_props_for_device(dev)

        sent_any = False
        for siid, piid in props_to_get:
            pdus = self.mesh.build_get_property_pdus(did, siid, piid, dual_fallback=True)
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

        auto_addr = pri_address is None or str(pri_address).strip() == ""
        if auto_addr:
            addr = self.store.next_free_unicast_address(extra_used=set(self.mesh.addr_to_dev.keys()))
        else:
            addr = parse_address(pri_address)
        if not (1 <= addr <= 0x7FFF):
            raise ProvisioningError(f"PB-GATT 配网仅支持单播地址 0x0001..0x7FFF，收到 0x{addr:04X}")
        conflict = self.store.find_address_conflict(addr, 1, allow_group=False)
        if conflict:
            raise ProvisioningError(conflict)

        def _resolve_addr(requested: int, num_elements: int) -> int:
            err = self.store.find_address_conflict(requested, num_elements, allow_group=False)
            if not err:
                return requested
            if not auto_addr:
                raise ProvisioningError(err)
            chosen = self.store.next_free_unicast_address(
                start=requested,
                ele_num=num_elements,
                extra_used=set(self.mesh.addr_to_dev.keys()),
            )
            err2 = self.store.find_address_conflict(chosen, num_elements, allow_group=False)
            if err2:
                raise ProvisioningError(err2)
            return chosen

        self._log_event("prov", f"开始 PB-GATT 离线配网 {mac} -> 分配单播地址 0x{addr:04X}")
        res = await self.pool.provision_pb_gatt(
            mac,
            pri_address=addr,
            proxy_key=proxy_key,
            resolve_address=_resolve_addr,
        )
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
        self.reload_mesh_config(force_mqtt=True)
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
            candidates = int(pool_snap.get("candidates", 0))
            has_gatt = pool_snap.get("gatt_session") is not None or has_local_ble_gatt
            has_adv_tx = any(bool(p.get("supports_adv_tx")) for p in online)
            has_any_proxy = bool(online) or local_ble_active
            last_gatt_err = str(pool_snap.get("last_gatt_error") or "")
            own_nid = self.mesh.network_id.hex()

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
                items.append(
                    {
                        "level": "warn",
                        "code": "adv_key_mismatch",
                        "message": (
                            f"已收到 {mesh_adv_unmatched} 条附近 0x2A Mesh 广播，但当前 NetKey/IV Index 无法解密。"
                            "请核对 NetKey 与 IV Index 是否来自当前家庭网络。"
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
            (d.did, d.name, d.category, d.pri_address, d.saved, d.last_seen, d.last_event, id(d.spec), tuple(d.last_values.items()))
            for d in self.mesh.devices_by_did.values()
        )
        return (
            self._rev,
            self.mesh.keys_ready,
            self.mesh.seq,
            self.mesh.iv_index,
            self.mesh.unicast_address,
            self.mesh.rx_adv_unmatched,
            dev_sig,
            len(self.store.config["mibeacon"].get("devices", [])),
            proxies_sig,
            id(pool._session),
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

    def status_snapshot(self) -> dict:
        pool_snap = self.pool.snapshot()
        proxies_list = pool_snap.get("proxies") or []
        if any(isinstance(p, dict) and "subscription_conflict" not in p for p in proxies_list):
            status_by_key: dict[str, dict] = {}
            proxy_status_fn = getattr(self.pool, "proxy_status", None)
            if callable(proxy_status_fn):
                raw_ps = proxy_status_fn()
                if isinstance(raw_ps, list):
                    for item in raw_ps:
                        if isinstance(item, dict) and item.get("key"):
                            status_by_key[str(item["key"])] = item
                elif isinstance(raw_ps, dict):
                    for k, item in raw_ps.items():
                        if isinstance(item, dict):
                            status_by_key[str(k)] = item
            for p in proxies_list:
                if not isinstance(p, dict) or "subscription_conflict" in p:
                    continue
                pkey = str(p.get("key") or "")
                ps_item = status_by_key.get(pkey)
                client = self.pool._clients.get(pkey)
                if ps_item is not None and "subscription_conflict" in ps_item:
                    p["subscription_conflict"] = bool(ps_item["subscription_conflict"])
                else:
                    p["subscription_conflict"] = bool(getattr(client, "subscription_conflict", False))

        if self.local_ble is not None:
            nearby = pool_snap.setdefault("nearby", {})
            nearby["mesh_proxies"] = _merge_nearby_lists(
                nearby.get("mesh_proxies") or [],
                self.local_ble.get_nearby_mesh_proxies(),
            )
            nearby["unprov_sig"] = _merge_nearby_lists(
                nearby.get("unprov_sig") or [],
                self.local_ble.get_nearby_unprovisioned(),
            )
            nearby["unprov_xiaomi"] = _merge_nearby_lists(
                nearby.get("unprov_xiaomi") or [],
                self.local_ble.get_nearby_unprovisioned_xiaomi(),
            )
            nearby["mibeacon"] = _merge_nearby_lists(
                nearby.get("mibeacon") or [],
                self.local_ble.get_nearby_mibeacon(),
            )
            pool_snap["candidates"] = int(pool_snap.get("candidates", 0)) + self.local_ble.candidate_count

        own_nid = self.mesh.network_id.hex() if self.mesh.keys_ready else ""
        merged_proxies = (pool_snap.get("nearby") or {}).get("mesh_proxies") or []
        mismatched_set = set(pool_snap.get("mismatched_network_ids") or [])
        for p in merged_proxies:
            if not isinstance(p, dict):
                continue
            mac = str(p.get("mac") or "").strip().upper()
            dev = self.mesh.devices_by_mac.get(mac) if mac else None
            p["is_saved_device"] = bool(dev is not None and dev.saved)
            p["saved_name"] = dev.name if (dev is not None and dev.saved) else ""
            nid_s = str(p.get("network_id") or "")
            if nid_s and not p.get("matches_network") and (not own_nid or nid_s != own_nid):
                mismatched_set.add(nid_s)
        pool_snap["mismatched_network_ids"] = sorted(mismatched_set)

        redacted = self.store.redacted_config()
        saved_mb = self.store.mibeacon_keys_by_mac()
        mb_list = []
        for d in redacted["mibeacon"]["devices"]:
            item = dict(d)
            item["readings"] = dict(self._mb_readings.get(d["mac"], {}))
            mb_list.append(item)

        # Enrich nearby MiBeacon entries with saved status & live readings
        for nb in pool_snap.get("nearby", {}).get("mibeacon", []):
            mac = str(nb.get("mac") or "")
            meta = saved_mb.get(mac)
            raw_bk = meta.get("beaconkey") if meta else ""
            nb["saved"] = meta is not None
            nb["has_beaconkey"] = bool(raw_bk) and not is_placeholder_beaconkey(raw_bk)
            nb["placeholder_beaconkey"] = is_placeholder_beaconkey(raw_bk)
            nb["saved_name"] = str(meta.get("name") or "") if meta else ""
            nb["readings"] = dict(self._mb_readings.get(mac, {}))

        mesh_devs_out = []
        for dev in sorted(
            self.mesh.devices_by_did.values(),
            key=lambda x: (not x.saved, x.pri_address == 0, x.pri_address),
        ):
            d_dict = dev.to_dict()
            d_dict.setdefault("is_group", dev.is_group)
            spec_obj = d_dict.get("spec") if isinstance(d_dict.get("spec"), dict) else None
            if dev.category in ("light", "dimmer", "cct_light"):
                bri_lo, bri_hi, ct_lo, ct_hi = _light_ranges(dev)
                if spec_obj is None:
                    spec_obj = {}
                    d_dict["spec"] = spec_obj
                spec_obj.setdefault("brightness_range", [bri_lo, bri_hi])
                spec_obj.setdefault("color_temp_range", [ct_lo, ct_hi])
                if "lights" not in spec_obj:
                    spec_obj["lights"] = [
                        {
                            "siid": ls["siid"],
                            "on_piid": ls["on_piid"],
                            "brightness_piid": ls["brightness_piid"],
                            "color_temp_piid": ls["color_temp_piid"],
                            "color_piid": ls["color_piid"],
                            "mode_piid": ls["mode_piid"],
                            "brightness_range": list(ls["brightness_range"]),
                            "color_temp_range": list(ls["color_temp_range"]),
                            "effects": [{"value": v, "label": lbl} for v, lbl in ls["effects"]],
                        }
                        for ls in _light_specs_for_dev(dev)
                    ]
            if dev.category == "curtain":
                curtain_summary = _curtain_spec_for_dev(dev)
                curtains_summary = _curtain_specs_for_dev(dev)
                if spec_obj is None:
                    spec_obj = {}
                    d_dict["spec"] = spec_obj
                spec_obj.setdefault("curtain", curtain_summary)
                spec_obj.setdefault("curtains", curtains_summary)
                d_dict.setdefault("curtain", curtain_summary)
            if dev.category == "climate":
                if spec_obj is None:
                    spec_obj = {}
                    d_dict["spec"] = spec_obj
                if "climates" not in spec_obj:
                    spec_obj["climates"] = [
                        {
                            "siid": cl["siid"],
                            "on_piid": cl["on_piid"],
                            "mode_piid": cl["mode_piid"],
                            "target_temp_piid": cl["target_temp_piid"],
                            "current_temp_siid": cl["current_temp_siid"],
                            "current_temp_piid": cl["current_temp_piid"],
                            "fan_siid": cl["fan_siid"],
                            "fan_piid": cl["fan_piid"],
                            "temp_range": list(cl["temp_range"]),
                            "hvac_modes": [{"value": v, "mode": lbl} for v, lbl in cl["hvac_modes"]],
                            "fan_modes": [{"value": v, "mode": lbl} for v, lbl in cl["fan_modes"]],
                        }
                        for cl in _climate_specs_for_dev(dev)
                    ]
            mesh_devs_out.append(d_dict)

        next_addr = self.store.next_free_unicast_address(extra_used=set(self.mesh.addr_to_dev.keys()))
        return {
            "version": __version__,
            "rev": self._rev,
            "config": redacted,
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
                "command_verify": self._cmd_verify_enabled,
                "command_retries": self._cmd_verify_retries,
                "command_verify_stats": dict(self._cmd_verify_stats),
                "learn": self.learn_snapshot(),
                "devices": mesh_devs_out,
            },
            "mibeacon": mb_list,
            "local_ble": self._local_ble_status_dict(),
            "mqtt": {
                "connected": self.mqtt.connected,
                "published": self.mqtt.published,
                "commands_rx": self.mqtt.commands_rx,
                "last_error": self.mqtt.last_error,
            },
            "miot_spec": {
                "catalog_models": self.spec_registry.catalog_model_count,
                "bundled_specs": self.spec_registry.bundled_spec_count,
            },
            "recent_events": list(self._recent_events),
        }

    def _local_ble_status_dict(self) -> dict[str, object]:
        cfg = self.store.config.get("local_ble", {})
        err = self.local_ble_error or (self.local_ble.last_error if self.local_ble is not None else "")
        return {
            "enabled": bool(cfg.get("enabled", True)),
            "adapter": str(cfg.get("adapter") or ""),
            "active": self.local_ble is not None,
            "connected": bool(self.local_ble is not None and self.local_ble.connected),
            "ble_mac": self.local_ble.connected_mac if self.local_ble is not None else "",
            "error": err,
        }

    async def apply_local_ble_config(
        self,
        *,
        enabled: bool,
        adapter: str = "",
        persist: bool = True,
    ) -> dict[str, object]:
        """Apply and optionally persist host Bluetooth adapter settings cleanly without failing headless hosts."""
        clean_adapter = "".join(ch for ch in str(adapter or "").strip() if ch.isalnum() or ch in "-_:.")[:32]
        if persist:
            self.store.set_local_ble(enabled=bool(enabled), adapter=clean_adapter)
        else:
            self.store.config["local_ble"] = {"enabled": bool(enabled), "adapter": clean_adapter}

        prev = self.local_ble
        if prev is not None:
            self.local_ble = None
            with contextlib.suppress(Exception):
                await prev.stop()

        if not enabled:
            self.local_ble_error = ""
            self.bump_rev()
            return self._local_ble_status_dict()

        if not has_bleak():
            self.local_ble_error = "未安装 bleak（独立版请使用 :ble 蓝牙镜像或 pip install '.[ble]'）"
            _LOGGER.info("Local BLE skipped (bleak not installed); continuing with ESPHome proxies")
            self.bump_rev()
            return self._local_ble_status_dict()

        ble = LocalBleakBackend(
            self.mesh,
            adapter=clean_adapter,
            on_mesh_event=self._on_mesh_event,
            on_mibeacon_adv=self._on_mibeacon_adv,
            on_gatt_connected=lambda mac, mtu: self._on_gatt_connected(
                SimpleNamespace(ble_mac=mac, proxy_key="local_ble", mtu=mtu)  # type: ignore[arg-type]
            ),
            has_external_gatt=lambda: self.pool.has_active_gatt,
        )
        try:
            if await ble.start():
                self.local_ble = ble
                self.local_ble_error = ""
            else:
                self.local_ble = None
                self.local_ble_error = "未安装 bleak（独立版请使用 :ble 蓝牙镜像或 pip install '.[ble]'）"
                _LOGGER.info("Local BLE skipped (bleak unavailable); continuing with ESPHome proxies")
        except Exception as exc:  # noqa: BLE001
            self.local_ble = None
            self.local_ble_error = f"本机蓝牙不可用: {exc}"
            _LOGGER.info("Local BLE adapter unavailable (%s); continuing with ESPHome proxies", exc)
        self.bump_rev()
        return self._local_ble_status_dict()

    async def start(self, *, enable_web: bool = True, enable_local_ble: bool | None = None) -> None:
        self._loop = asyncio.get_running_loop()
        await self.reload_proxies()
        await self.pool.start()

        local_cfg = self.store.config.get("local_ble", {})
        want_local_ble = bool(local_cfg.get("enabled", True)) if enable_local_ble is None else bool(enable_local_ble)
        in_test_harness = enable_local_ble is None and (
            "unittest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))
        )
        if want_local_ble and not in_test_harness:
            await self.apply_local_ble_config(
                enabled=True,
                adapter=str(local_cfg.get("adapter") or ""),
                persist=False,
            )

        self.mqtt.start()
        if any(d.spec is None and (d.model or d.urn) for d in self.mesh.devices_by_did.values()):
            self._spec_task = self._loop.create_task(self.sync_missing_specs(), name="miot-spec-sync")

        if enable_web:
            web_cfg = self.store.config.get("web", {})
            whost = str(web_cfg.get("host") or "0.0.0.0")
            wport = int(web_cfg.get("port") or 18090)
            self._web_server = create_web_server(self, self._loop, whost, wport)
            start_web_thread(self._web_server)
            _LOGGER.info("Web UI listening on http://%s:%d", whost, wport)

    async def stop(self) -> None:
        try:
            self._pending_cmd_verify.clear()
            for vtask in list(self._cmd_verify_tasks):
                if not vtask.done():
                    vtask.cancel()
            if self._cmd_verify_tasks:
                await asyncio.gather(*list(self._cmd_verify_tasks), return_exceptions=True)
                self._cmd_verify_tasks.clear()
            for task_attr in ("_spec_task", "_sync_task"):
                task = getattr(self, task_attr, None)
                if task is not None:
                    setattr(self, task_attr, None)
                    if not task.done():
                        task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
            if self._web_server is not None:
                srv = self._web_server
                self._web_server = None
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.to_thread(srv.shutdown), timeout=3.0)
                with contextlib.suppress(Exception):
                    srv.server_close()
            with contextlib.suppress(Exception):
                self.mqtt.stop()
            if self.local_ble is not None:
                ble = self.local_ble
                self.local_ble = None
                with contextlib.suppress(Exception):
                    await ble.stop()
            with contextlib.suppress(Exception):
                if self._cloud_qr is not None:
                    self._cloud_qr.clear()
                await self.pool.stop()
        finally:
            self._maybe_persist_mesh_state(force=True)
