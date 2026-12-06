"""Home Assistant Bluetooth & Direct ESPHome Coordinator for Xiaomi BLE Mesh 1.0/2.0 & MiBeacon.

Supports BOTH Home Assistant's built-in `bluetooth` integration (ESPHome proxies
paired into HA + local adapters) AND direct ESPHome Native API (`:6053`) connections
with LAN mDNS (`_esphomelib._tcp.local.`) fallback when HA Bluetooth is disabled
or lacks active scanners.

Fixes HA `bluetooth_data_tools` filtering pitfalls:
  - Polls `async_discovered_service_info` to keep static `0x1828` GATT Proxy Service
    Data fresh indefinitely instead of expiring after 60s.
  - Registers bounded per-MAC `async_register_advertisement_callback` listeners so
    repeated `0x2A` Mesh packets and static `0x1828` beacons are never suppressed by
    change-only dedup filters.
  - Persists SEQ, IV Index, auto-discovered devices, learned MIoT/SIG channel rules,
    and user-deleted (`suppressed_dids`) exclusions in Home Assistant's JSON `Store`.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import hashlib
import logging
import time
from collections.abc import Callable
from typing import Any

try:
    from homeassistant.components import bluetooth
except ImportError:  # pragma: no cover - optional when HA bluetooth disabled
    bluetooth = None  # type: ignore[assignment]

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store

from ._entity_base import strip_device_identifiers_from_config, update_config_entry_data
from ._esphome_pool import (
    ActiveGattSession,
    EspHomeProxyPool,
    ProxyConfig,
    discover_esphome_mdns,
)
from ._mesh_crypto import (
    GATT_PROV_DATA_IN_UUID,
    GATT_PROV_DATA_OUT_UUID,
    GATT_PROXY_DATA_IN_UUID,
    GATT_PROXY_DATA_OUT_UUID,
    PROXY_MSG_NETWORK,
    PROXY_MSG_PROV,
    MeshDevice,
    MeshEngine,
    MeshSpecRule,
    ProxySarAssembler,
    sar_encode,
)
from ._mesh_provisioner import (
    PbGattProvisioner,
    ProvisioningError,
    configure_provisioned_node,
    frame_prov_pdu,
    make_prov_sar_assembler,
)
from ._mibeacon import (
    decode_mibeacon_eid,
    decrypt_mibeacon,
    parse_mibeacon,
    parse_mibeacon_objects,
    parse_raw_ble_adv,
)
from ._miot_spec import MiotSpecRegistry
from .const import (
    CONF_APP_KEY,
    CONF_AUTO_DISCOVER,
    CONF_DEVICES,
    CONF_IV_INDEX,
    CONF_MIBEACON_DEVICES,
    CONF_NET_KEY,
    CONF_PROXIES,
    CONF_SEQ,
    CONF_UNICAST_ADDRESS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)
_SEQ_STARTUP_STRIDE = 64
_SEQ_PERSIST_STEP = 16
_MAX_ADV_MAC_WATCHES = 128
_PROXY_CAND_TTL_S = 60.0
RUNTIME_STORE_VERSION = 1

_UUID_1828 = "00001828-0000-1000-8000-00805f9b34fb"
_UUID_1827 = "00001827-0000-1000-8000-00805f9b34fb"
_UUID_FE95 = "0000fe95-0000-1000-8000-00805f9b34fb"


def runtime_store_key(entry_id: str) -> str:
    return f"{DOMAIN}_{entry_id}_runtime"


def _put_lru(od: collections.OrderedDict[Any, Any], key: Any, val: Any, limit: int) -> None:
    od[key] = val
    od.move_to_end(key)
    while len(od) > limit:
        od.popitem(last=False)


def _normalize_svc_data(raw_map: dict[Any, Any] | None) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    if not raw_map:
        return out
    for k, v in raw_map.items():
        if v is None:
            continue
        ks = str(k).strip().lower()
        out[ks] = bytes(v)
    return out


def _get_svc_bytes(svc_data: dict[str, bytes], full_uuid: str, short_hex: str) -> bytes:
    if full_uuid in svc_data:
        return svc_data[full_uuid]
    if short_hex in svc_data:
        return svc_data[short_hex]
    pref = f"0000{short_hex}-"
    for k, v in svc_data.items():
        if k.startswith(pref):
            return v
    return b""


def _serialize_learned_rules(dev: MeshDevice) -> dict[str, dict[str, Any]]:
    rules_out: dict[str, dict[str, Any]] = {}
    for (siid, piid), rule in dev.learned_rules.items():
        rules_out[f"{siid}:{piid}"] = {
            "siid": rule.siid,
            "piid": rule.piid,
            "fmt": rule.fmt,
            "index": rule.index,
            "notify": rule.notify,
            "name": rule.name,
        }
    return rules_out


def _restore_learned_rules(dev: MeshDevice, raw_rules: Any) -> None:
    if not isinstance(raw_rules, dict):
        return
    for k_str, rdict in raw_rules.items():
        if not isinstance(rdict, dict) or ":" not in str(k_str):
            continue
        try:
            s_str, p_str = str(k_str).split(":", 1)
            siid = int(rdict.get("siid", s_str))
            piid = int(rdict.get("piid", p_str))
            fmt = str(rdict.get("fmt") or "bool")
            idx = max(0, min(15, int(rdict.get("index") or 0)))
            notify = str(rdict.get("notify") or "C5").upper()
            rname = str(rdict.get("name") or "")
            dev.learned_rules[(siid, piid)] = MeshSpecRule(
                siid=siid,
                piid=piid,
                fmt=fmt,
                index=idx,
                notify=notify,
                name=rname,
            )
        except (ValueError, TypeError):
            continue


def _parse_proxy_configs(raw_list: Any) -> list[ProxyConfig]:
    out: list[ProxyConfig] = []
    if not isinstance(raw_list, list):
        return out
    seen_keys: set[str] = set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        host = str(item.get("host") or "").strip()
        if not host:
            continue
        try:
            port = int(item.get("port") or 6053)
        except (ValueError, TypeError):
            port = 6053
        if not (1 <= port <= 65535):
            port = 6053
        cfg = ProxyConfig(
            host=host,
            port=port,
            noise_psk=str(item.get("noise_psk") or "").strip(),
            name=str(item.get("name") or host).strip(),
            enabled=bool(item.get("enabled", True)),
        )
        if cfg.key not in seen_keys:
            seen_keys.add(cfg.key)
            out.append(cfg)
    return out


class XiaomiMeshCoordinator:
    """Bridges HA Bluetooth + optional direct ESPHome `:6053` proxies with `MeshEngine`."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.mesh = MeshEngine()
        self.spec_registry = MiotSpecRegistry()
        self._store: Store[dict[str, Any]] = Store(
            hass, RUNTIME_STORE_VERSION, runtime_store_key(entry.entry_id)
        )
        self._listeners: list[Callable[[], None]] = []
        self._event_listeners: list[Callable[[str, int, int, dict], None]] = []
        self._unsub_bt: Callable[[], None] | None = None
        self._adv_mac_unsubs: collections.OrderedDict[str, Callable[[], None]] = (
            collections.OrderedDict()
        )
        self._gatt_task: asyncio.Task | None = None
        self._sync_task: asyncio.Task | None = None
        self._mdns_task: asyncio.Task | None = None
        self._spec_task: asyncio.Task | None = None
        self._client = None
        self._tx_lock = asyncio.Lock()
        self._gatt_conn_lock = asyncio.Lock()
        self._prov_lock = asyncio.Lock()
        self._provisioning = False
        self._event_waiters: list[tuple[str, int, asyncio.Future[dict]]] = []
        self._running = False
        self._suppress_reload = False

        # Candidate 0x1828 proxy nodes from HA Bluetooth: mac -> (ble_device, rssi, last_seen)
        self._proxy_candidates: dict[str, tuple[object, int, float]] = {}
        self._proxy_connectable: dict[str, bool] = {}
        self._nearby_proxies: collections.OrderedDict[str, tuple[bytes, int, float, object, bool]] = (
            collections.OrderedDict()
        )
        self._cand_backoff: dict[str, tuple[int, float]] = {}  # mac -> (fails, retry_after)
        self._src_best_ttl: collections.OrderedDict[int, tuple[int, str, float]] = (
            collections.OrderedDict()
        )  # src -> (ttl, mac, last_seen)
        self.active_proxy_mac: str = ""
        self.active_proxy_source: str = ""

        # Discovery / suppression controls
        self.auto_discover: bool = True
        self.suppressed_dids: set[str] = set()
        self._proxy_configs: list[ProxyConfig] = []

        # Live nearby discovery & diagnostics (for sensor attributes + OptionsFlow UI)
        self.nearby_mismatched_network_ids: set[str] = set()
        self.nearby_unprov_sig: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self.nearby_unprov_xiaomi: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self.nearby_mibeacon: collections.OrderedDict[str, dict] = collections.OrderedDict()

        # MiBeacon state: mac -> {key: value}
        self._mibeacon_keys: dict[str, dict] = {}
        self._mibeacon_last_cnt: collections.OrderedDict[str, int] = collections.OrderedDict()
        self.mibeacon_states: collections.OrderedDict[str, dict[str, object]] = (
            collections.OrderedDict()
        )

        self._scope_fingerprint: str = ""
        self._persisted_seq: int = 1
        self._persisted_iv: int = 0
        self._runtime_dirty: bool = False
        self.last_gatt_error: str = ""

        self.pool = EspHomeProxyPool(
            self.mesh,
            on_mesh_event=self._handle_pool_mesh_event,
            on_mibeacon_adv=self._handle_pool_mibeacon,
            on_gatt_connected=self._handle_pool_gatt_connected,
            on_gatt_disconnected=self._handle_pool_gatt_disconnected,
            external_gatt_active=self._has_ha_bleak_gatt,
        )

        self._load_config()

    @property
    def mibeacon_keys(self) -> dict[str, dict]:
        return self._mibeacon_keys

    def _merged_entry_config(self) -> dict[str, Any]:
        # Omit CONF_SEQ from entry.options so runtime SEQ is governed by HA Store
        opts = {k: v for k, v in self.entry.options.items() if k != CONF_SEQ}
        return {**self.entry.data, **opts}

    def _compute_scope_fingerprint(self, nk: str, uni: int) -> str:
        digest = hashlib.sha256(f"{nk.lower()}:{uni}".encode("ascii")).hexdigest()[:16]
        return digest

    def _load_config(self) -> None:
        data = self._merged_entry_config()
        self.auto_discover = bool(data.get(CONF_AUTO_DISCOVER, True))
        self._proxy_configs = _parse_proxy_configs(data.get(CONF_PROXIES))
        if self._proxy_configs:
            self.pool.set_proxies(self._proxy_configs)

        nk = str(data.get(CONF_NET_KEY) or "").strip()
        ak = str(data.get(CONF_APP_KEY) or "").strip()
        iv = max(0, int(data.get(CONF_IV_INDEX, 0)))
        uni = max(1, min(0x7FFF, int(data.get(CONF_UNICAST_ADDRESS, 1))))
        seq = max(1, int(data.get(CONF_SEQ, 1)))
        self._scope_fingerprint = self._compute_scope_fingerprint(nk, uni) if nk else ""
        if nk and ak:
            self.mesh.configure(
                net_key_hex=nk,
                app_key_hex=ak,
                iv_index=iv,
                unicast_address=uni,
                seq=seq,
            )
            self._persisted_seq = self.mesh.seq
            self._persisted_iv = self.mesh.iv_index
        for item in data.get(CONF_DEVICES, []):
            if not isinstance(item, dict):
                continue
            pri = int(item.get("pri_address") or 0)
            mac_s = str(item.get("mac") or "").strip().upper()
            if pri <= 0 and not mac_s:
                continue
            did = str(
                item.get("did")
                or (f"mesh_{pri:04x}" if pri > 0 else f"mesh_{mac_s.replace(':', '').lower()}")
            )
            self.suppressed_dids.discard(did)
            model_s = str(item.get("model") or "").strip()
            urn_s = str(item.get("urn") or item.get("spec_type") or "").strip()
            dev_obj = MeshDevice(
                did=did,
                name=str(
                    item.get("name")
                    or (f"Mesh {mac_s[-5:]}" if mac_s else f"Xiaomi Mesh 0x{pri:04X}")
                ),
                mac=mac_s,
                pdid=int(item.get("pdid") or 0),
                model=model_s,
                urn=urn_s,
                pri_address=pri,
                ele_num=max(1, min(16, int(item.get("ele_num") or 1))),
                mesh_type=int(item.get("mesh_type") or 0),
                category=str(item.get("category") or "switch"),
                proto=str(item.get("proto") or "auto"),
                dev_key=str(item.get("dev_key") or "").strip().lower(),
                saved=True,
            )
            self._attach_cached_spec(dev_obj)
            self.mesh.register_device(dev_obj)
        for mb in data.get(CONF_MIBEACON_DEVICES, []):
            if isinstance(mb, dict) and mb.get("mac"):
                mac = str(mb["mac"]).strip().upper()
                self._mibeacon_keys[mac] = mb

    def is_device_exposed(self, dev: MeshDevice) -> bool:
        """Whether `dev` should currently create Home Assistant entities."""
        if dev.did in self.suppressed_dids:
            return False
        return bool(dev.saved or self.auto_discover)

    @property
    def all_nearby_unprov_sig(self) -> dict[str, dict]:
        merged = dict(self.nearby_unprov_sig)
        for mac, rec in self.pool._nearby_unprov_sig.items():
            if mac not in merged:
                merged[mac] = rec
        return merged

    @property
    def all_nearby_unprov_xiaomi(self) -> dict[str, dict]:
        merged = dict(self.nearby_unprov_xiaomi)
        for mac, rec in self.pool._nearby_unprov_xiaomi.items():
            if mac not in merged:
                merged[mac] = rec
        return merged

    @property
    def all_nearby_mibeacon(self) -> dict[str, dict]:
        merged = dict(self.nearby_mibeacon)
        for mac, rec in self.pool._nearby_mibeacon.items():
            if mac not in merged:
                merged[mac] = rec
        return merged

    @property
    def all_mismatched_network_ids(self) -> set[str]:
        out = set(self.nearby_mismatched_network_ids)
        if self.mesh.keys_ready:
            own = self.mesh.network_id.hex()
            for p in self.pool._nearby_proxies.values():
                nid = str(p.get("network_id") or "")
                if nid and not p.get("matches_network") and nid != own:
                    out.add(nid)
        return out

    @property
    def direct_proxies_online(self) -> list[str]:
        return [k for k, cl in self.pool._clients.items() if cl.connected]

    def _attach_cached_spec(self, dev: MeshDevice) -> bool:
        if dev.spec is not None or not (dev.model or dev.urn):
            return dev.spec is not None
        spec = self.spec_registry.get_cached_spec(model=dev.model, urn=dev.urn)
        if spec is None:
            return False
        dev.spec = spec
        if not dev.urn and spec.urn:
            dev.urn = spec.urn
        return True

    async def _async_fetch_missing_specs(self) -> None:
        targets = [
            dev
            for dev in list(self.mesh.devices_by_did.values())
            if dev.spec is None and (dev.model or dev.urn)
        ]
        if not targets:
            return
        updated = False
        for dev in targets:
            if not self._running:
                return
            try:
                spec = await self.hass.async_add_executor_job(
                    lambda m=dev.model, u=dev.urn: self.spec_registry.fetch_spec(model=m, urn=u, timeout=8.0)
                )
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001
                spec = None
            if spec is not None:
                dev.spec = spec
                if not dev.urn and spec.urn:
                    dev.urn = spec.urn
                updated = True
        if updated and self._running:
            self._runtime_dirty = True
            self._schedule_runtime_save()
            self._notify_listeners()

    def _serialize_runtime_state(self) -> dict[str, Any]:
        dev_meta: dict[str, dict[str, Any]] = {}
        auto_devs: list[dict[str, Any]] = []
        for dev in self.mesh.devices_by_did.values():
            rules_out = _serialize_learned_rules(dev)
            if dev.saved:
                if dev.pri_address > 0 or dev.learned_proto or rules_out:
                    dev_meta[dev.did] = {
                        "pri_address": dev.pri_address,
                        "ele_num": dev.ele_num,
                        "mac": dev.mac,
                        "learned_proto": dev.learned_proto,
                        "learned_rules": rules_out,
                    }
            elif dev.did not in self.suppressed_dids and dev.pri_address > 0:
                auto_devs.append(
                    {
                        "did": dev.did,
                        "name": dev.name,
                        "mac": dev.mac,
                        "pri_address": dev.pri_address,
                        "ele_num": dev.ele_num,
                        "category": dev.category,
                        "proto": dev.proto,
                        "learned_proto": dev.learned_proto,
                        "learned_rules": rules_out,
                    }
                )
        return {
            "scope": self._scope_fingerprint,
            "seq": self.mesh.seq,
            "iv_index": self.mesh.iv_index,
            "devices": dev_meta,
            "auto_devices": auto_devs,
            "suppressed_dids": sorted(self.suppressed_dids),
            "miot_spec_cache": self.spec_registry.export_cache_dict(),
        }

    def _apply_saved_dev_meta(self, dev: MeshDevice, meta: dict[str, Any]) -> None:
        changed_dev = False
        s_pri = int(meta.get("pri_address") or 0)
        s_ele = max(1, min(16, int(meta.get("ele_num") or 1)))
        if dev.pri_address == 0 and 1 <= s_pri <= 0x7FFF:
            dev.pri_address = s_pri
            changed_dev = True
        if s_ele > dev.ele_num:
            dev.ele_num = s_ele
            changed_dev = True
        s_mac = str(meta.get("mac") or "").strip().upper()
        if not dev.mac and s_mac:
            dev.mac = s_mac
            changed_dev = True
        lp = str(meta.get("learned_proto") or "").strip().lower()
        if lp in ("sig", "miot"):
            dev.learned_proto = lp
        _restore_learned_rules(dev, meta.get("learned_rules"))
        if changed_dev:
            self.mesh.register_device(dev)

    async def _async_load_runtime_state(self) -> None:
        stored = await self._store.async_load()
        data = self._merged_entry_config()
        nk = str(data.get(CONF_NET_KEY) or "").strip()
        ak = str(data.get(CONF_APP_KEY) or "").strip()
        if not (nk and ak and self.mesh.keys_ready):
            return

        base_seq = max(1, int(self.mesh.seq))
        base_iv = int(self.mesh.iv_index)
        if isinstance(stored, dict) and stored.get("scope") == self._scope_fingerprint:
            if isinstance(stored.get("miot_spec_cache"), dict):
                self.spec_registry.load_cache_dict(stored["miot_spec_cache"])
                for dev in self.mesh.devices_by_did.values():
                    self._attach_cached_spec(dev)
            raw_supp = stored.get("suppressed_dids")
            if isinstance(raw_supp, list):
                # Saved devices explicitly present in config override suppression
                saved_dids = {d.did for d in self.mesh.devices_by_did.values() if d.saved}
                self.suppressed_dids = {str(x) for x in raw_supp if x} - saved_dids

            stored_iv = max(0, int(stored.get("iv_index") or 0))
            stored_seq = max(1, int(stored.get("seq") or 1))
            if stored_iv > base_iv:
                base_iv = stored_iv
                base_seq = stored_seq
            elif stored_iv == base_iv:
                base_seq = max(base_seq, stored_seq)

            saved_devs = stored.get("devices")
            if isinstance(saved_devs, dict):
                for did, meta in saved_devs.items():
                    if not isinstance(meta, dict):
                        continue
                    dev = self.mesh.devices_by_did.get(str(did))
                    if dev is not None and dev.saved:
                        self._apply_saved_dev_meta(dev, meta)

            auto_devs = stored.get("auto_devices")
            if isinstance(auto_devs, list):
                for meta in auto_devs:
                    if not isinstance(meta, dict):
                        continue
                    did = str(meta.get("did") or "").strip()
                    pri = int(meta.get("pri_address") or 0)
                    mac_s = str(meta.get("mac") or "").strip().upper()
                    if not did or did in self.suppressed_dids or not (1 <= pri <= 0x7FFF):
                        continue
                    existing = self.mesh.devices_by_did.get(did)
                    if existing is None and mac_s:
                        existing = self.mesh.devices_by_mac.get(mac_s)
                    if existing is None:
                        entry = self.mesh.addr_to_dev.get(pri)
                        if entry is not None:
                            existing = entry[0]
                    if existing is not None:
                        self._apply_saved_dev_meta(existing, meta)
                        continue
                    cat = str(meta.get("category") or "switch").strip().lower()
                    dev = MeshDevice(
                        did=did,
                        name=str(meta.get("name") or (f"Mesh {mac_s[-5:]}" if mac_s else f"Xiaomi Mesh 0x{pri:04X}")),
                        mac=mac_s,
                        pri_address=pri,
                        ele_num=max(1, min(16, int(meta.get("ele_num") or 1))),
                        category=cat,
                        proto=str(meta.get("proto") or "auto"),
                        saved=False,
                    )
                    lp = str(meta.get("learned_proto") or "").strip().lower()
                    if lp in ("sig", "miot"):
                        dev.learned_proto = lp
                    _restore_learned_rules(dev, meta.get("learned_rules"))
                    self.mesh.register_device(dev)

        # Startup SEQ stride jump so unclean HA restarts never trigger SIG Mesh replay drops
        bumped = base_seq + _SEQ_STARTUP_STRIDE
        if bumped > 0xFFFFFF:
            bumped = 0xFFFFFF
        self.mesh.iv_index = base_iv
        self.mesh.seq = max(1, bumped)
        self._persisted_seq = self.mesh.seq
        self._persisted_iv = self.mesh.iv_index
        await self._store.async_save(self._serialize_runtime_state())

    @callback
    def _schedule_runtime_save(self, *, force: bool = False) -> None:
        if not self.mesh.keys_ready:
            return
        delta = (self.mesh.seq - self._persisted_seq) & 0xFFFFFF
        iv_changed = self.mesh.iv_index != self._persisted_iv
        if not force and not iv_changed and not self._runtime_dirty and delta < _SEQ_PERSIST_STEP:
            return
        self._persisted_seq = self.mesh.seq
        self._persisted_iv = self.mesh.iv_index
        self._runtime_dirty = False
        self._store.async_delay_save(self._serialize_runtime_state, delay=5.0)

    @property
    def discovered_unsaved_devices(self) -> list[MeshDevice]:
        return sorted(
            (
                d
                for d in self.mesh.devices_by_did.values()
                if not d.saved and d.did not in self.suppressed_dids
            ),
            key=lambda d: d.pri_address,
        )

    def suggest_next_unicast_address(self, start: int = 0x0010, ele_num: int = 1) -> int:
        return self.mesh.suggest_next_unicast_address(start=start, ele_num=ele_num)

    @callback
    def async_add_listener(self, update_callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(update_callback)

        def _remove() -> None:
            if update_callback in self._listeners:
                self._listeners.remove(update_callback)

        return _remove

    @callback
    def async_add_event_listener(
        self,
        event_callback: Callable[[str, int, int, dict], None],
    ) -> Callable[[], None]:
        self._event_listeners.append(event_callback)

        def _remove() -> None:
            if event_callback in self._event_listeners:
                self._event_listeners.remove(event_callback)

        return _remove

    @callback
    def _notify_event_listeners(self, dev: MeshDevice, ev_out: dict) -> None:
        siid = int(ev_out.get("siid") or 0)
        eiid = int(ev_out.get("eiid") or 0)
        for cb in list(self._event_listeners):
            try:
                cb(dev.did, siid, eiid, ev_out)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Error notifying event entity listener")
        bus = getattr(self.hass, "bus", None)
        fire_fn = getattr(bus, "async_fire", None)
        if callable(fire_fn):
            try:
                fire_fn(
                    f"{DOMAIN}_event",
                    {
                        "did": dev.did,
                        "name": dev.name,
                        "mac": dev.mac,
                        "model": dev.model,
                        "siid": siid,
                        "eiid": eiid,
                        "event": str(ev_out.get("event_slug") or f"{siid}:{eiid}"),
                        "event_name": str(ev_out.get("event_name") or dev.last_event),
                        "data_hex": str(ev_out.get("data_hex") or ""),
                    },
                )
            except Exception:  # noqa: BLE001
                pass

    @callback
    def _notify_listeners(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Error notifying entity listener")

    # ------------------------------------------------------------------
    # Defensive Home Assistant Bluetooth helpers
    # ------------------------------------------------------------------

    def _bt_scanner_count(self) -> int:
        if bluetooth is None or not hasattr(bluetooth, "async_scanner_count"):
            return 0
        try:
            passive = int(bluetooth.async_scanner_count(self.hass, connectable=False))
            conn = int(bluetooth.async_scanner_count(self.hass, connectable=True))
            return max(passive, conn)
        except Exception:  # noqa: BLE001
            return 0

    def _bt_ble_device_from_address(self, mac: str, *, connectable: bool = True) -> Any:
        if bluetooth is None or not hasattr(bluetooth, "async_ble_device_from_address"):
            return None
        try:
            return bluetooth.async_ble_device_from_address(self.hass, mac, connectable=connectable)
        except Exception:  # noqa: BLE001
            return None

    @callback
    def _watch_raw_adv_mac(self, mac: str) -> None:
        if not self._running or bluetooth is None:
            return
        reg_adv = getattr(bluetooth, "async_register_advertisement_callback", None)
        if reg_adv is None:
            return
        norm = mac.strip().upper()
        if not norm:
            return
        if norm in self._adv_mac_unsubs:
            self._adv_mac_unsubs.move_to_end(norm)
            return
        try:
            unsub = reg_adv(self.hass, self._handle_raw_bt_adv, norm)
        except Exception:  # noqa: BLE001
            return
        self._adv_mac_unsubs[norm] = unsub
        while len(self._adv_mac_unsubs) > _MAX_ADV_MAC_WATCHES:
            _old_mac, old_unsub = self._adv_mac_unsubs.popitem(last=False)
            try:
                old_unsub()
            except Exception:  # noqa: BLE001
                pass

    @callback
    def _refresh_bt_discovered(self, *, include_raw: bool = False) -> None:
        if bluetooth is None:
            return
        disc_fn = getattr(bluetooth, "async_discovered_service_info", None)
        if disc_fn is None:
            return
        now = time.monotonic()
        for conn_flag in (True, False):
            try:
                infos = disc_fn(self.hass, connectable=conn_flag)
            except Exception:  # noqa: BLE001
                continue
            for info in infos or ():
                t_seen = getattr(info, "time", None)
                if isinstance(t_seen, (int, float)) and 0 < t_seen <= now and (now - float(t_seen)) > 120.0:
                    continue
                self._ingest_ha_service_info(
                    info,
                    include_raw=include_raw,
                    connectable_hint=conn_flag,
                )

    @callback
    def _recheck_node_identity_matches(self) -> None:
        if not self.mesh.keys_ready:
            return
        now = time.monotonic()
        for mac, (raw_p, rssi, ts, dev_obj, conn) in list(self._nearby_proxies.items()):
            if now - ts > _PROXY_CAND_TTL_S:
                self._nearby_proxies.pop(mac, None)
                continue
            matched, matched_addr = self.mesh.match_proxy_adv(raw_p)
            if not matched:
                continue
            prev_cand = self._proxy_candidates.get(mac)
            if prev_cand is None or ts > prev_cand[2]:
                self._proxy_candidates[mac] = (dev_obj, rssi, ts)
                if conn:
                    self._proxy_connectable[mac] = True
            if matched_addr is not None:
                entry = self.mesh.addr_to_dev.get(matched_addr)
                if entry is not None and not entry[0].mac and mac not in self.mesh.devices_by_mac:
                    entry[0].mac = mac
                    self.mesh.devices_by_mac[mac] = entry[0]
                    self._runtime_dirty = True
                    self._schedule_runtime_save()

    async def async_start(self) -> None:
        if self._running:
            return
        self._running = True
        await self._async_load_runtime_state()

        # Subscribe HA Bluetooth global change callback (guarded so disabled BT does not fail)
        if bluetooth is not None and hasattr(bluetooth, "async_register_callback"):
            try:
                self._unsub_bt = bluetooth.async_register_callback(
                    self.hass,
                    self._handle_bt_adv,
                    bluetooth.BluetoothCallbackMatcher(connectable=False),
                    bluetooth.BluetoothScanningMode.PASSIVE,
                )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("HA Bluetooth callback unavailable (%s); direct ESPHome pool remains active", exc)
                self._unsub_bt = None

        # Watch known Mesh & MiBeacon MACs for raw 0x2A packet delivery (bypasses dedup)
        for dev in list(self.mesh.devices_by_did.values()):
            if dev.mac:
                self._watch_raw_adv_mac(dev.mac)
        for mac in list(self._mibeacon_keys.keys()):
            self._watch_raw_adv_mac(mac)

        # Pull currently cached HA Bluetooth devices right away
        self._refresh_bt_discovered(include_raw=True)

        # Start direct ESPHome :6053 pool if configured; otherwise probe mDNS when HA BT has 0 scanners
        if self._proxy_configs:
            self.pool.set_proxies(self._proxy_configs)
            await self.pool.start()
        elif self._bt_scanner_count() == 0:
            self._mdns_task = self.hass.async_create_background_task(
                self._async_mdns_auto_connect(),
                name=f"esphome_xiaomi_mesh_mdns_{self.entry.entry_id}",
            )

        if any(dev.spec is None and (dev.model or dev.urn) for dev in self.mesh.devices_by_did.values()):
            self._spec_task = self.hass.async_create_background_task(
                self._async_fetch_missing_specs(),
                name=f"esphome_xiaomi_mesh_spec_{self.entry.entry_id}",
            )

        self._gatt_task = self.hass.async_create_background_task(
            self._gatt_loop(),
            name=f"esphome_xiaomi_mesh_gatt_{self.entry.entry_id}",
        )

    async def _async_mdns_auto_connect(self) -> None:
        try:
            discovered = await self.hass.async_add_executor_job(discover_esphome_mdns, 2.0)
            if not self._running or not discovered or self._proxy_configs:
                return
            cfgs = [ProxyConfig(host=d.host, port=d.port, name=d.name) for d in discovered]
            self.pool.set_proxies(cfgs)
            await self.pool.start()
            self._notify_listeners()
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("Auto mDNS ESPHome proxy discovery failed: %s", exc)

    async def async_stop(self) -> None:
        self._running = False
        if self._unsub_bt is not None:
            try:
                self._unsub_bt()
            except Exception:  # noqa: BLE001
                pass
            self._unsub_bt = None
        for unsub in list(self._adv_mac_unsubs.values()):
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        self._adv_mac_unsubs.clear()

        for task_attr in ("_spec_task", "_mdns_task", "_sync_task", "_gatt_task"):
            task = getattr(self, task_attr, None)
            if task is not None:
                setattr(self, task_attr, None)
                if not task.done():
                    task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

        await self.pool.stop()

        if self._client is not None:
            client = self._client
            self._client = None
            self.active_proxy_mac = ""
            self.active_proxy_source = ""
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
        if self.mesh.keys_ready:
            try:
                await self._store.async_save(self._serialize_runtime_state())
                self._persisted_seq = self.mesh.seq
                self._persisted_iv = self.mesh.iv_index
                self._runtime_dirty = False
            except Exception:  # noqa: BLE001
                pass

    def _record_cand_failure(self, mac: str) -> None:
        now = time.monotonic()
        fails, _ = self._cand_backoff.get(mac, (0, 0.0))
        fails += 1
        delay = min(120.0, 5.0 * (2 ** min(fails - 1, 5)))
        self._cand_backoff[mac] = (fails, now + delay)

    def _has_ha_bleak_gatt(self) -> bool:
        return bool(self._client is not None and getattr(self._client, "is_connected", False))

    def _has_any_gatt(self) -> bool:
        if self._has_ha_bleak_gatt():
            return True
        if self.pool.active_session is not None:
            cl = self.pool._clients.get(self.pool.active_session.proxy_key)
            if cl is not None and cl.connected:
                return True
        return False

    @callback
    def _handle_bt_adv(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        _change: bluetooth.BluetoothChange,
    ) -> None:
        self._ingest_ha_service_info(service_info, include_raw=True)

    @callback
    def _handle_raw_bt_adv(self, service_info: bluetooth.BluetoothServiceInfoBleak) -> None:
        self._ingest_ha_service_info(service_info, include_raw=True)

    @callback
    def _ingest_ha_service_info(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        *,
        include_raw: bool = True,
        connectable_hint: bool | None = None,
    ) -> None:
        mac = str(getattr(service_info, "address", "") or "").upper()
        if not mac:
            return
        rssi = int(getattr(service_info, "rssi", None) or -75)
        svc_data = _normalize_svc_data(getattr(service_info, "service_data", None))
        svc_uuids = {str(u).lower() for u in (getattr(service_info, "service_uuids", None) or ())}
        now = time.monotonic()
        conn_attr = getattr(service_info, "connectable", None)
        is_connectable = bool(conn_attr if conn_attr is not None else (True if connectable_hint is None else connectable_hint))
        ble_dev_obj = getattr(service_info, "device", None)

        should_watch = False

        # 1. Check 0x1828 GATT Proxy Service Data
        proxy_bytes = _get_svc_bytes(svc_data, _UUID_1828, "1828")
        if proxy_bytes:
            should_watch = True
            prev_proxy = self._nearby_proxies.get(mac)
            keep_dev = ble_dev_obj
            keep_conn = is_connectable
            if not is_connectable and prev_proxy is not None and prev_proxy[4]:
                keep_dev = prev_proxy[3]
                keep_conn = True
            _put_lru(self._nearby_proxies, mac, (proxy_bytes, rssi, now, keep_dev, keep_conn), 128)

            if self.mesh.keys_ready:
                matched, matched_addr = self.mesh.match_proxy_adv(proxy_bytes)
                if matched:
                    prev_c = self._proxy_candidates.get(mac)
                    if not is_connectable and prev_c is not None and self._proxy_connectable.get(mac):
                        self._proxy_candidates[mac] = (prev_c[0], rssi, now)
                    else:
                        self._proxy_candidates[mac] = (keep_dev, rssi, now)
                        if keep_conn:
                            self._proxy_connectable[mac] = True
                    if matched_addr is not None:
                        entry = self.mesh.addr_to_dev.get(matched_addr)
                        if entry is not None and not entry[0].mac and mac not in self.mesh.devices_by_mac:
                            entry[0].mac = mac
                            self.mesh.devices_by_mac[mac] = entry[0]
                            self._runtime_dirty = True
                            self._schedule_runtime_save()
                elif len(proxy_bytes) >= 9 and proxy_bytes[0] == 0x00:
                    nid_hex = proxy_bytes[1:9].hex()
                    if (
                        nid_hex != self.mesh.network_id.hex()
                        and nid_hex not in self.nearby_mismatched_network_ids
                        and len(self.nearby_mismatched_network_ids) < 16
                    ):
                        self.nearby_mismatched_network_ids.add(nid_hex)
                        self._notify_listeners()

        # 2. Check 0x1827 PB-GATT unprovisioned standard SIG Mesh devices
        prov_bytes = _get_svc_bytes(svc_data, _UUID_1827, "1827")
        if prov_bytes or _UUID_1827 in svc_uuids or "1827" in svc_uuids:
            should_watch = True
            uuid_hex = prov_bytes[:16].hex() if len(prov_bytes) >= 16 else ""
            _put_lru(
                self.nearby_unprov_sig,
                mac,
                {
                    "mac": mac,
                    "name": str(getattr(service_info, "name", "") or "").strip(),
                    "rssi": rssi,
                    "uuid": uuid_hex,
                    "device": ble_dev_obj,
                    "last_seen": now,
                },
                64,
            )

        # 3. Check 0xFE95 Xiaomi MiBeacon Service Data
        mb_bytes = _get_svc_bytes(svc_data, _UUID_FE95, "fe95")
        if mb_bytes:
            should_watch = True
            self._handle_mibeacon(
                mac,
                rssi,
                mb_bytes,
                now,
                local_name=str(getattr(service_info, "name", "") or "").strip(),
            )

        # 4. Passive raw AD Type 0x2A Mesh Message & 0x2B Secure Network Beacon
        raw_adv = getattr(service_info, "raw", None) if include_raw else None
        if isinstance(raw_adv, (bytes, bytearray)) and raw_adv:
            parsed = parse_raw_ble_adv(mac, rssi, bytes(raw_adv))
            if parsed.mesh_beacons or parsed.mesh_pdus:
                should_watch = True
            if self.mesh.keys_ready:
                if parsed.mesh_beacons:
                    prev_iv = self.mesh.iv_index
                    for beacon in parsed.mesh_beacons:
                        self.mesh.ingest_adv_beacon(beacon)
                    if self.mesh.iv_index != prev_iv:
                        self._schedule_runtime_save(force=True)
                if parsed.mesh_pdus:
                    changed = False
                    for net_pdu in parsed.mesh_pdus:
                        for evt in self.mesh.ingest_adv_mesh_pdu(net_pdu):
                            src = evt.get("src")
                            ttl = int(evt.get("ttl", 0))
                            if isinstance(src, int):
                                prev_t = self._src_best_ttl.get(src)
                                if prev_t is None or (now - prev_t[2] > 600.0) or ttl >= prev_t[0]:
                                    _put_lru(self._src_best_ttl, src, (ttl, mac, now), 512)
                                    evt["adv_mac"] = mac
                            if self._apply_resolved_event(evt, now):
                                changed = True
                    if changed:
                        self._notify_listeners()

        if should_watch:
            self._watch_raw_adv_mac(mac)

    def _cleanup_stale_device_registry(self, orphan_dids: set[str]) -> None:
        if not orphan_dids:
            return
        try:
            dev_reg = dr.async_get(self.hass)
        except Exception:  # noqa: BLE001
            return
        for did in orphan_dids:
            try:
                dev_entry = dev_reg.async_get_device(identifiers={(DOMAIN, did)})
                if dev_entry is not None:
                    dev_reg.async_remove_device(dev_entry.id)
            except Exception:  # noqa: BLE001
                pass

    def _apply_resolved_event(self, evt: dict, now: float) -> bool:
        adv_mac = str(evt.get("adv_mac") or "").strip().upper()
        src = evt.get("src")
        prev_dev = self.mesh.devices_by_mac.get(adv_mac) if adv_mac else None
        if prev_dev is None and isinstance(src, int):
            entry = self.mesh.addr_to_dev.get(src)
            if entry is not None:
                prev_dev = entry[0]
        prev_pri = prev_dev.pri_address if prev_dev is not None else 0
        prev_ele = prev_dev.ele_num if prev_dev is not None else 0
        prev_mac = prev_dev.mac if prev_dev is not None else ""
        prev_proto = prev_dev.learned_proto if prev_dev is not None else ""
        prev_rules = dict(prev_dev.learned_rules) if prev_dev is not None else {}
        before_dids = set(self.mesh.devices_by_did.keys())

        dev, props, ev_out = self.mesh.resolve_decoded_event(evt, now)
        if dev is None:
            return False

        # Clean up any temporary unsaved single-element entry absorbed into a multi-gang switch
        after_dids = set(self.mesh.devices_by_did.keys())
        removed_orphans = before_dids - after_dids
        if removed_orphans:
            self._cleanup_stale_device_registry(removed_orphans)
            self._runtime_dirty = True

        if dev.mac:
            self._watch_raw_adv_mac(dev.mac)

        if (
            prev_dev is not dev
            or dev.pri_address != prev_pri
            or dev.ele_num != prev_ele
            or dev.mac != prev_mac
            or dev.learned_proto != prev_proto
            or dev.learned_rules != prev_rules
        ):
            self._runtime_dirty = True
            self._schedule_runtime_save()
            self._recheck_node_identity_matches()

        if dev.did in self.suppressed_dids:
            return False
        if ev_out is not None:
            self._notify_event_listeners(dev, ev_out)
        return bool(props or ev_out is not None or self.is_device_exposed(dev))

    def _handle_mibeacon(
        self,
        mac: str,
        rssi: int,
        raw: bytes,
        now: float,
        *,
        update_nearby: bool = True,
        local_name: str = "",
    ) -> None:
        frame = parse_mibeacon(raw, rssi=rssi, fallback_mac=mac)
        if frame is None:
            return
        if update_nearby:
            if frame.is_mesh and frame.is_unprov:
                _put_lru(
                    self.nearby_unprov_xiaomi,
                    frame.mac,
                    {
                        "mac": frame.mac,
                        "pdid": frame.pdid,
                        "rssi": rssi,
                        "mesh_ver": frame.mesh_ver,
                        "pb_type": frame.pb_type,
                        "local_name": local_name,
                        "last_seen": now,
                    },
                    64,
                )
            elif not frame.is_mesh:
                _put_lru(
                    self.nearby_mibeacon,
                    frame.mac,
                    {
                        "mac": frame.mac,
                        "pdid": frame.pdid,
                        "rssi": rssi,
                        "encrypted": frame.is_encrypted,
                        "last_seen": now,
                    },
                    64,
                )
        if not frame.has_object:
            return
        meta = self._mibeacon_keys.get(frame.mac)
        bkey = b""
        if meta and meta.get("beaconkey"):
            try:
                bkey = bytes.fromhex(str(meta["beaconkey"]))
            except ValueError:
                bkey = b""
        if frame.is_encrypted and not bkey:
            return
        dec = decrypt_mibeacon(frame, bkey)
        if dec is None:
            return
        plaintext, full_cnt = dec
        if self._mibeacon_last_cnt.get(frame.mac) == full_cnt:
            return
        _put_lru(self._mibeacon_last_cnt, frame.mac, full_cnt, 512)

        bucket = self.mibeacon_states.get(frame.mac)
        if bucket is None:
            bucket = {}
        _put_lru(self.mibeacon_states, frame.mac, bucket, 512)

        changed = False
        for obj in parse_mibeacon_objects(plaintext):
            for key, val, _comp, _m in decode_mibeacon_eid(obj.eid, obj.edata):
                bucket[key] = val
                changed = True
        if changed:
            self._notify_listeners()

    # ------------------------------------------------------------------
    # Direct ESPHome :6053 Pool Callbacks
    # ------------------------------------------------------------------

    @callback
    def _handle_pool_mesh_event(self, evt: dict) -> None:
        self._dispatch_waiters(evt)
        kind = str(evt.get("kind") or "")
        if kind == "mesh_beacon":
            self._schedule_runtime_save(force=True)
            return
        if self._apply_resolved_event(evt, time.monotonic()):
            self._notify_listeners()

    @callback
    def _handle_pool_mibeacon(self, _proxy_key: str, adv: Any) -> None:
        if getattr(adv, "mibeacon_raw", None):
            self._handle_mibeacon(
                adv.mac,
                adv.rssi,
                bytes(adv.mibeacon_raw),
                time.monotonic(),
                update_nearby=False,
            )

    @callback
    def _handle_pool_gatt_connected(self, sess: ActiveGattSession) -> None:
        if not self._has_ha_bleak_gatt():
            self.active_proxy_mac = sess.ble_mac
            self.active_proxy_source = "esphome_pool"
            self.last_gatt_error = ""
            self._schedule_runtime_save()
            self._notify_listeners()
            if self._sync_task is None or self._sync_task.done():
                self._sync_task = self.hass.async_create_task(self._async_initial_sync())

    @callback
    def _handle_pool_gatt_disconnected(self) -> None:
        if self.active_proxy_source == "esphome_pool" and not self._has_ha_bleak_gatt():
            self.active_proxy_mac = ""
            self.active_proxy_source = ""
            self._notify_listeners()

    # ------------------------------------------------------------------
    # GATT Proxy Management (HA Bleak + Pool)
    # ------------------------------------------------------------------

    def _select_ha_candidates(
        self,
        *,
        prefer_mac: str = "",
        ignore_backoff: bool = False,
    ) -> list[tuple[str, object, int]]:
        now = time.monotonic()
        fresh: list[tuple[str, object, int]] = []
        pref = prefer_mac.strip().upper()
        for mac, (dev, rssi, ts) in list(self._proxy_candidates.items()):
            if now - ts > _PROXY_CAND_TTL_S:
                self._proxy_candidates.pop(mac, None)
                self._proxy_connectable.pop(mac, None)
                continue
            bo = self._cand_backoff.get(mac)
            if not ignore_backoff and bo is not None and bo[1] > now:
                continue
            fresh.append((mac, dev, rssi))
        fresh.sort(key=lambda item: (1 if (pref and item[0] == pref) else 0, item[2]), reverse=True)
        return fresh

    async def _connect_ha_bleak_candidate(self, mac: str, fallback_dev: object, rssi: int) -> bool:
        from bleak import BleakClient
        import bleak_retry_connector as _brc

        establish_connection = _brc.establish_connection
        client_cls = getattr(_brc, "BleakClientWithServiceCache", BleakClient)

        async with self._gatt_conn_lock:
            if self._has_ha_bleak_gatt():
                return True
            fresh_dev = self._bt_ble_device_from_address(mac, connectable=True)
            if fresh_dev is None and self._proxy_connectable.get(mac):
                fresh_dev = fallback_dev
            if fresh_dev is None:
                self.last_gatt_error = (
                    f"{mac}: no connectable HA Bluetooth proxy "
                    "(enable bluetooth_proxy active: true or configure a direct :6053 proxy)"
                )
                return False

            client = None
            connected = False
            try:
                sar = ProxySarAssembler()

                def _on_disc(cl) -> None:
                    def _clear() -> None:
                        if self._client is cl:
                            self._client = None
                            if self.active_proxy_source == "ha_bluetooth":
                                sess = self.pool.active_session
                                if sess is not None:
                                    self.active_proxy_mac = sess.ble_mac
                                    self.active_proxy_source = "esphome_pool"
                                else:
                                    self.active_proxy_mac = ""
                                    self.active_proxy_source = ""
                            self._notify_listeners()

                    self.hass.loop.call_soon_threadsafe(_clear)

                client = await establish_connection(
                    client_cls,
                    fresh_dev,
                    f"xiaomi_mesh_{mac}",
                    disconnected_callback=_on_disc,
                )
                connected = True

                def _on_notify(_sender, data: bytearray) -> None:
                    self.hass.loop.call_soon_threadsafe(self._process_gatt_chunk, sar, bytes(data))

                await client.start_notify(GATT_PROXY_DATA_OUT_UUID, _on_notify)

                # Explicit 0x2902 CCCD descriptor write for ESPHome/BlueZ interoperability
                services = getattr(client, "services", None)
                if services is not None:
                    for svc in services:
                        for ch in getattr(svc, "characteristics", ()) or ():
                            if str(getattr(ch, "uuid", "")).lower() == GATT_PROXY_DATA_OUT_UUID:
                                for desc in getattr(ch, "descriptors", ()) or ():
                                    if str(getattr(desc, "uuid", "")).lower().startswith("00002902"):
                                        try:
                                            await client.write_gatt_descriptor(desc.handle, b"\x01\x00")
                                        except Exception:  # noqa: BLE001
                                            pass

                mtu = int(getattr(client, "mtu_size", 23) or 23)
                async with self._tx_lock:
                    for chunk in self.mesh.build_proxy_set_filter_blacklist(mtu=mtu):
                        await client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False)

                self._client = client
                self.active_proxy_mac = mac
                self.active_proxy_source = "ha_bluetooth"
                self.last_gatt_error = ""
                self._cand_backoff.pop(mac, None)
                self._schedule_runtime_save()
                _LOGGER.info(
                    "Connected to Xiaomi Mesh GATT Proxy %s via HA Bluetooth (RSSI %d dBm, MTU %d)",
                    mac,
                    rssi,
                    mtu,
                )
                self._notify_listeners()
                if self._sync_task is not None and not self._sync_task.done():
                    self._sync_task.cancel()
                self._sync_task = self.hass.async_create_task(self._async_initial_sync())
                return True
            except asyncio.CancelledError:
                if connected and client is not None:
                    try:
                        await client.disconnect()
                    except Exception:  # noqa: BLE001
                        pass
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_gatt_error = f"{mac}: {exc}"
                _LOGGER.debug("Xiaomi Mesh GATT Proxy connect to %s failed: %s", mac, exc)
                self._record_cand_failure(mac)
                if self._client is client:
                    self._client = None
                if connected and client is not None:
                    try:
                        await client.disconnect()
                    except Exception:  # noqa: BLE001
                        pass
                return False

    async def _gatt_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                return
            if not self.mesh.keys_ready or self._provisioning:
                continue
            self._refresh_bt_discovered(include_raw=False)
            self._recheck_node_identity_matches()
            if self._has_ha_bleak_gatt():
                continue
            if self.pool.active_session is not None:
                cl = self.pool._clients.get(self.pool.active_session.proxy_key)
                if cl is not None and cl.connected:
                    self.active_proxy_mac = self.pool.active_session.ble_mac
                    self.active_proxy_source = "esphome_pool"
                    continue

            if self.active_proxy_source == "ha_bluetooth":
                self.active_proxy_mac = ""
                self.active_proxy_source = ""
            cands = self._select_ha_candidates(ignore_backoff=False)
            if not cands:
                continue
            mac, ble_dev, rssi = cands[0]
            try:
                ok = await self._connect_ha_bleak_candidate(mac, ble_dev, rssi)
            except asyncio.CancelledError:
                return
            if not ok:
                await asyncio.sleep(1.5)

    async def async_ensure_gatt_connected(self, timeout: float = 8.0, *, prefer_mac: str = "") -> bool:
        """Immediately ensure an active `0x1828` GATT Proxy connection (HA Bleak or `:6053` pool)."""
        if not self.mesh.keys_ready:
            return False
        if self._has_any_gatt():
            return True

        self._refresh_bt_discovered(include_raw=False)
        self._recheck_node_identity_matches()

        cands = self._select_ha_candidates(prefer_mac=prefer_mac, ignore_backoff=False)
        if not cands:
            cands = self._select_ha_candidates(prefer_mac=prefer_mac, ignore_backoff=True)
        for mac, ble_dev, rssi in cands[:2]:
            if await self._connect_ha_bleak_candidate(mac, ble_dev, rssi):
                return True

        if self.pool._running:
            return await self.pool.wait_for_gatt_ready(timeout=timeout, prefer_mac=prefer_mac)
        return self._has_any_gatt()

    async def _async_initial_sync(self) -> None:
        try:
            await asyncio.sleep(0.5)
            for did in list(self.mesh.devices_by_did.keys()):
                if not self._running or not self._has_any_gatt():
                    break
                dev = self.mesh.devices_by_did.get(did)
                if dev is None or not self.is_device_exposed(dev) or dev.pri_address <= 0:
                    continue
                await self.async_query_device_state(did)
                await asyncio.sleep(0.15)
        except asyncio.CancelledError:
            return

    def _dispatch_waiters(self, evt: dict) -> None:
        if not self._event_waiters:
            return
        kind = str(evt.get("kind") or "")
        src = evt.get("src")
        rem: list[tuple[str, int, asyncio.Future[dict]]] = []
        for w_kind, w_src, fut in self._event_waiters:
            if fut.done():
                continue
            if w_kind == kind and (w_src == 0 or w_src == src):
                fut.set_result(evt)
            else:
                rem.append((w_kind, w_src, fut))
        self._event_waiters = rem

    @callback
    def _process_gatt_chunk(self, sar: ProxySarAssembler, data: bytes) -> None:
        assembled = sar.feed(data)
        if assembled is None:
            return
        mtype, payload = assembled
        changed = False
        now = time.monotonic()
        for evt in self.mesh.ingest_proxy_pdu(mtype, payload):
            kind = str(evt.get("kind") or "")
            self._dispatch_waiters(evt)
            if kind == "mesh_beacon":
                self._schedule_runtime_save(force=True)
                continue
            if self._apply_resolved_event(evt, now):
                changed = True
        if changed:
            self._notify_listeners()

    async def _wait_mesh_event(self, kind: str, src: int = 0, timeout: float = 4.0) -> dict | None:
        fut: asyncio.Future[dict] = self.hass.loop.create_future()
        waiter = (kind, int(src), fut)
        self._event_waiters.append(waiter)
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            return None
        finally:
            if waiter in self._event_waiters:
                self._event_waiters.remove(waiter)

    async def _send_raw_mesh_pdus(self, pdus: list[bytes]) -> bool:
        if not pdus or not self._has_ha_bleak_gatt():
            return False
        async with self._tx_lock:
            client = self._client
            if client is None or not getattr(client, "is_connected", False):
                return False
            try:
                mtu = int(getattr(client, "mtu_size", 23) or 23)
                for net_pdu in pdus:
                    for chunk in sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=mtu):
                        await client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False)
                self._schedule_runtime_save()
                return True
            except Exception as exc:  # noqa: BLE001
                self.last_gatt_error = f"GATT 写入失败: {exc}"
                _LOGGER.warning("Failed writing Mesh GATT Proxy command: %s", exc)
                if self._client is client:
                    mac = self.active_proxy_mac
                    self._client = None
                    if self.active_proxy_source == "ha_bluetooth":
                        self.active_proxy_mac = ""
                        self.active_proxy_source = ""
                    if mac:
                        self._record_cand_failure(mac)
                    self._notify_listeners()
                try:
                    await client.disconnect()
                except Exception:  # noqa: BLE001
                    pass
                return False

    async def _send_via_ha_esphome_adv_service(self, pdus: list[bytes]) -> bool:
        services_reg = getattr(self.hass, "services", None)
        if services_reg is None or not hasattr(services_reg, "async_services"):
            return False
        try:
            esphome_svcs = services_reg.async_services().get("esphome") or {}
        except Exception:  # noqa: BLE001
            return False
        adv_svcs = [name for name in esphome_svcs if str(name).endswith("_send_mesh_pdu")]
        if not adv_svcs:
            return False
        sent_any = False
        for svc_name in adv_svcs:
            try:
                ok_one = False
                for net_pdu in pdus:
                    await services_reg.async_call(
                        "esphome",
                        svc_name,
                        {"pdu_hex": net_pdu.hex()},
                        blocking=True,
                    )
                    ok_one = True
                if ok_one:
                    sent_any = True
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("HA esphome.%s call failed: %s", svc_name, exc)
        if sent_any:
            self._schedule_runtime_save()
        return sent_any

    async def _send_any_mesh_pdus(
        self,
        pdus: list[bytes],
        *,
        prefer_mac: str = "",
        allow_on_demand: bool = True,
    ) -> tuple[bool, str]:
        if not pdus:
            return False, "无法构造加密 Mesh 指令包（请检查 NetKey/AppKey 与设备地址）"

        # 1. Existing HA Bleak GATT Proxy session
        if await self._send_raw_mesh_pdus(pdus):
            return True, "ha_gatt_proxy"

        # 2. Existing direct ESPHome :6053 GATT Proxy session
        if self.pool._running and self.pool.active_session is not None:
            ok, _bearer, detail = await self.pool.send_mesh_pdus_detailed(pdus, prefer_adv_fallback=False)
            if ok:
                self._schedule_runtime_save()
                return True, detail

        # 3. On-demand GATT Proxy connection (handles initial startup / idle proxy disconnect)
        if allow_on_demand and await self.async_ensure_gatt_connected(timeout=8.0, prefer_mac=prefer_mac):
            if await self._send_raw_mesh_pdus(pdus):
                return True, "ha_gatt_proxy"
            if self.pool._running:
                ok, _bearer, detail = await self.pool.send_mesh_pdus_detailed(pdus, prefer_adv_fallback=False)
                if ok:
                    self._schedule_runtime_save()
                    return True, detail

        # 4. 0x2A ADV-Bearer TX fallback (direct :6053 ExecuteService + HA native esphome service)
        if self.pool._running:
            ok, _bearer, detail = await self.pool.send_mesh_pdus_detailed(pdus, prefer_adv_fallback=True)
            if ok:
                self._schedule_runtime_save()
                return True, detail

        if await self._send_via_ha_esphome_adv_service(pdus):
            return True, "ha_esphome_adv_0x2a"

        # 5. Build clear diagnostic reason for UI notification
        reasons: list[str] = ["no active Mesh GATT Proxy connection"]
        if not self._proxy_candidates and not self.pool._candidates:
            mismatched = sorted(self.all_mismatched_network_ids)
            if mismatched:
                reasons.append(
                    f"nearby 0x1828 NetworkID mismatch ({', '.join(mismatched[:2])}) — verify NetKey/AppKey"
                )
            elif self._bt_scanner_count() == 0 and not self.direct_proxies_online:
                reasons.append("0 active HA Bluetooth scanners and 0 direct :6053 ESPHome proxies online")
            else:
                reasons.append("no matching 0x1828 Mesh GATT Proxy advertisements seen nearby")
        elif self.last_gatt_error or self.pool.last_gatt_error:
            reasons.append(self.last_gatt_error or self.pool.last_gatt_error)
        return False, "; ".join(reasons)

    def _try_bind_mac_from_seen(self, dev: MeshDevice) -> bool:
        """If a MAC-only device already transmitted a 0x2A frame, bind its unicast `src` now."""
        if dev.pri_address > 0 or not dev.mac:
            return dev.pri_address > 0
        target_mac = dev.mac.strip().upper()
        matched_srcs: list[int] = []
        for src, (_ttl, seen_mac, _ts) in list(self._src_best_ttl.items()) + list(
            self.pool._src_best_ttl.items()
        ):
            if seen_mac.strip().upper() == target_mac and 1 <= src <= 0x7FFF:
                occ = self.mesh.addr_to_dev.get(src)
                if occ is None or occ[0].did == dev.did:
                    matched_srcs.append(src)
        if not matched_srcs:
            return False
        dev.pri_address = min(matched_srcs)
        self.mesh.register_device(dev)
        self._runtime_dirty = True
        self._schedule_runtime_save()
        return True

    async def async_set_property_detailed(
        self, did: str, siid: int, piid: int, value: object
    ) -> tuple[bool, str]:
        """Send an encrypted Mesh property write with on-demand proxy connect and clear diagnostics."""
        if not self.mesh.keys_ready:
            return False, "Mesh NetKey/AppKey not configured"
        dev = self.mesh.devices_by_did.get(did)
        if dev is None:
            return False, f"device {did} not registered"
        if dev.pri_address <= 0 and not self._try_bind_mac_from_seen(dev):
            return (
                False,
                f"{dev.name or did} has no Mesh unicast address yet — press the physical switch once to auto-bind or set Primary Unicast Address in Configure",
            )
        pdus = self.mesh.build_set_property_pdus(did, siid, piid, value, ack=True, dual_fallback=True)
        ok, detail = await self._send_any_mesh_pdus(pdus, prefer_mac=dev.mac, allow_on_demand=True)
        if not ok:
            return False, detail
        dev.last_values[(siid, piid)] = value
        self._notify_listeners()
        return True, detail

    async def async_set_property(self, did: str, siid: int, piid: int, value: object) -> bool:
        """Send an encrypted SIG Mesh / Xiaomi 0x038F property write through HA or direct proxies."""
        ok, _detail = await self.async_set_property_detailed(did, siid, piid, value)
        return ok

    async def async_query_device_state(self, did: str) -> bool:
        """Send `GET` queries for a device's primary properties."""
        dev = self.mesh.devices_by_did.get(did)
        if dev is None or not self.mesh.keys_ready or dev.pri_address <= 0:
            return False
        if dev.category in ("light", "dimmer"):
            props = [(2, 1), (2, 2)]
        elif dev.category == "cct_light":
            props = [(2, 1), (2, 2), (2, 3)]
        elif dev.category == "sensor":
            props = [(2, 1)]
        else:
            props = [(siid, 1) for siid in dev.switch_siids()]
        if dev.spec is not None and dev.spec.queryable_extended_props:
            seen_p = set(props)
            props.extend(p for p in dev.spec.queryable_extended_props if p not in seen_p)
        sent_any = False
        for siid, piid in props:
            pdus = self.mesh.build_get_property_pdus(did, siid, piid, dual_fallback=True)
            ok, _detail = await self._send_any_mesh_pdus(
                pdus, prefer_mac=dev.mac, allow_on_demand=False
            )
            if ok:
                sent_any = True
        return sent_any

    async def async_remove_device_identifiers(self, identifiers: set[str]) -> None:
        """Remove Mesh (`did`) or MiBeacon (`ble_<mac>`) devices from runtime, Store, and ConfigEntry."""
        mesh_dids = {ident for ident in identifiers if ident and not ident.startswith("ble_")}
        mibeacon_ids = {ident.lower() for ident in identifiers if ident.startswith("ble_")}

        for did in mesh_dids:
            self.mesh.remove_device(did)
            self.suppressed_dids.add(did)

        removed_macs = [
            mac
            for mac in list(self._mibeacon_keys.keys())
            if f"ble_{mac.replace(':', '').lower()}" in mibeacon_ids
        ]
        for mac in removed_macs:
            self._mibeacon_keys.pop(mac, None)
            self.mibeacon_states.pop(mac, None)
            self._mibeacon_last_cnt.pop(mac, None)

        new_data = strip_device_identifiers_from_config(dict(self.entry.data), mesh_dids, mibeacon_ids)
        new_options = strip_device_identifiers_from_config(dict(self.entry.options), mesh_dids, mibeacon_ids)

        self._suppress_reload = True
        try:
            update_config_entry_data(self.hass, self.entry, new_data, new_options)
        finally:
            self._suppress_reload = False

        if self.mesh.keys_ready:
            self._persisted_seq = self.mesh.seq
            self._persisted_iv = self.mesh.iv_index
            self._runtime_dirty = False
            await self._store.async_save(self._serialize_runtime_state())
        self._notify_listeners()

    async def async_provision_sig_device(
        self,
        mac: str,
        *,
        pri_address: int,
        category: str = "switch",
    ) -> dict:
        """Provision a standard SIG Mesh `0x1827` PB-GATT device via HA Bluetooth or direct `:6053` proxies."""
        from bleak import BleakClient
        import bleak_retry_connector as _brc

        establish_connection = _brc.establish_connection
        client_cls = getattr(_brc, "BleakClientWithServiceCache", BleakClient)

        if not self.mesh.keys_ready:
            raise ProvisioningError("Mesh NetKey / AppKey not configured")
        norm_mac = mac.strip().upper()
        if norm_mac in self.all_nearby_unprov_xiaomi and norm_mac not in self.all_nearby_unprov_sig:
            raise ProvisioningError(
                f"{norm_mac} is broadcasting Xiaomi proprietary 0xFE95 unprovisioned Mesh, "
                "not standard SIG 0x1827 PB-GATT; pair once in Mi Home then import NetKey/AppKey"
            )
        ble_dev = self._bt_ble_device_from_address(norm_mac, connectable=True)
        if ble_dev is None and norm_mac in self.nearby_unprov_sig:
            ble_dev = self.nearby_unprov_sig[norm_mac].get("device")

        def _resolve_addr(requested: int, num_elements: int) -> int:
            if all(
                (requested + off) not in self.mesh.addr_to_dev
                and (requested + off) != self.mesh.unicast_address
                for off in range(num_elements)
            ) and requested + num_elements - 1 <= 0x7FFF:
                return requested
            return self.mesh.suggest_next_unicast_address(start=requested, ele_num=num_elements)

        if ble_dev is None and self.pool._running:
            res = await self.pool.provision_pb_gatt(
                norm_mac,
                pri_address=pri_address,
                resolve_address=_resolve_addr,
            )
        elif ble_dev is None:
            raise ProvisioningError(
                f"BLE device {norm_mac} not currently visible via HA Bluetooth or direct ESPHome proxies"
            )
        else:
            async with self._prov_lock:
                self._provisioning = True
                try:
                    q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=32)

                    def _on_prov_disc(_cl) -> None:
                        def _sig() -> None:
                            try:
                                q.put_nowait(b"")
                            except asyncio.QueueFull:
                                pass

                        self.hass.loop.call_soon_threadsafe(_sig)

                    client = await establish_connection(
                        client_cls,
                        ble_dev,
                        f"sig_prov_{norm_mac}",
                        disconnected_callback=_on_prov_disc,
                    )
                    try:
                        asm = make_prov_sar_assembler()

                        def _on_prov_notify(_sender, data: bytearray) -> None:
                            assembled = asm.feed(bytes(data))
                            if assembled is not None and assembled[0] == PROXY_MSG_PROV:
                                def _put(item: bytes = assembled[1]) -> None:
                                    try:
                                        q.put_nowait(item)
                                    except asyncio.QueueFull:
                                        pass

                                self.hass.loop.call_soon_threadsafe(_put)

                        await client.start_notify(GATT_PROV_DATA_OUT_UUID, _on_prov_notify)
                        mtu = int(getattr(client, "mtu_size", 23) or 23)

                        async def _write_pdu(pdu: bytes) -> None:
                            for chunk in frame_prov_pdu(pdu, mtu=mtu):
                                await client.write_gatt_char(GATT_PROV_DATA_IN_UUID, chunk, response=False)

                        async def _recv_pdu(tmo: float) -> bytes:
                            try:
                                data = await asyncio.wait_for(q.get(), timeout=tmo)
                            except TimeoutError as exc:
                                raise ProvisioningError(f"PB-GATT timeout ({tmo:.0f}s)") from exc
                            if not data:
                                raise ProvisioningError("PB-GATT disconnected during provisioning")
                            return data

                        prov = PbGattProvisioner(
                            net_key=self.mesh.net_key,
                            iv_index=self.mesh.iv_index,
                            pri_address=pri_address,
                            flags=0x02 if self.mesh.iv_update_in_progress else 0x00,
                            resolve_address=_resolve_addr,
                        )
                        res = await prov.run(_write_pdu, _recv_pdu)
                    finally:
                        with contextlib.suppress(Exception):
                            await client.disconnect()
                finally:
                    self._provisioning = False

        self.nearby_unprov_sig.pop(norm_mac, None)
        self.mesh.set_device_key(res.pri_address, res.device_key)

        inferred_cat = category
        ele_num = res.ele_num
        configured = False
        if await self.async_ensure_gatt_connected(timeout=10.0, prefer_mac=norm_mac):
            async def _cfg_send(pdus: list[bytes]) -> bool:
                ok, _ = await self._send_any_mesh_pdus(pdus, prefer_mac=norm_mac, allow_on_demand=False)
                return ok

            cfg = await configure_provisioned_node(
                self.mesh,
                pri_address=res.pri_address,
                dev_key=res.device_key,
                ele_num=res.ele_num,
                category=category,
                send_pdus=_cfg_send,
                wait_event=self._wait_mesh_event,
            )
            self._schedule_runtime_save(force=True)
            configured = bool(cfg.get("configured"))
            inferred_cat = str(cfg.get("inferred_category") or category)
            ele_num = int(cfg.get("ele_num") or res.ele_num)

        return {
            "pri_address": res.pri_address,
            "ele_num": ele_num,
            "dev_key": res.device_key.hex(),
            "category": inferred_cat,
            "configured": configured,
        }
