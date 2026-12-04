"""Home Assistant Bluetooth Coordinator for Xiaomi BLE Mesh 1.0/2.0, SIG PB-GATT & MiBeacon.

Automatically leverages ALL of Home Assistant's configured ESPHome
`bluetooth_proxy` devices and local Bluetooth adapters via HA's built-in
`homeassistant.components.bluetooth` and `bleak_retry_connector` — no duplicate
`:6053` connections or ESPHome encryption keys required!

Runtime mutable state (SEQ counter, IV Index, auto-bound MAC -> unicast addresses,
and learned MIoT/SIG channel rules) is persisted in Home Assistant's JSON `Store`
so updating SEQ never triggers `ConfigEntry` reload loops.
"""
from __future__ import annotations

import asyncio
import collections
import hashlib
import logging
import time
from typing import Any, Callable

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store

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
from .const import (
    CONF_APP_KEY,
    CONF_DEVICES,
    CONF_IV_INDEX,
    CONF_MIBEACON_DEVICES,
    CONF_NET_KEY,
    CONF_SEQ,
    CONF_UNICAST_ADDRESS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)
_SEQ_STARTUP_STRIDE = 64
_SEQ_PERSIST_STEP = 16
RUNTIME_STORE_VERSION = 1


def runtime_store_key(entry_id: str) -> str:
    return f"{DOMAIN}_{entry_id}_runtime"


class XiaomiMeshCoordinator:
    """Bridges HA Bluetooth (ESPHome proxies + local adapters) with `MeshEngine`."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.mesh = MeshEngine()
        self._store: Store[dict[str, Any]] = Store(
            hass, RUNTIME_STORE_VERSION, runtime_store_key(entry.entry_id)
        )
        self._listeners: list[Callable[[], None]] = []
        self._unsub_bt: Callable[[], None] | None = None
        self._gatt_task: asyncio.Task | None = None
        self._sync_task: asyncio.Task | None = None
        self._client = None
        self._tx_lock = asyncio.Lock()
        self._prov_lock = asyncio.Lock()
        self._provisioning = False
        self._event_waiters: list[tuple[str, int, asyncio.Future[dict]]] = []
        self._running = False

        # Candidate 0x1828 proxy nodes: mac -> (ble_device, rssi, last_seen)
        self._proxy_candidates: dict[str, tuple[object, int, float]] = {}
        self._cand_backoff: dict[str, tuple[int, float]] = {}  # mac -> (fails, retry_after)
        self._src_best_ttl: dict[int, tuple[int, str, float]] = {}  # src -> (ttl, mac, last_seen)
        self.active_proxy_mac: str = ""
        self.active_proxy_source: str = ""

        # Live nearby discovery & diagnostics (for sensor attributes + OptionsFlow UI)
        self.nearby_mismatched_network_ids: set[str] = set()
        self.nearby_unprov_sig: dict[str, dict] = {}  # mac -> {mac, name, rssi, device, last_seen}
        self.nearby_mibeacon: dict[str, dict] = {}  # mac -> {mac, pdid, rssi, encrypted, last_seen}

        # MiBeacon state: mac -> {key: value}
        self._mibeacon_keys: dict[str, dict] = {}
        self._mibeacon_last_cnt: collections.OrderedDict[str, int] = collections.OrderedDict()
        self.mibeacon_states: collections.OrderedDict[str, dict[str, object]] = collections.OrderedDict()

        self._scope_fingerprint: str = ""
        self._persisted_seq: int = 1
        self._persisted_iv: int = 0
        self._runtime_dirty: bool = False

        self._load_config()

    @property
    def mibeacon_keys(self) -> dict[str, dict]:
        return self._mibeacon_keys

    def _merged_entry_config(self) -> dict[str, Any]:
        # Strip any legacy CONF_SEQ from entry.options so it can never freeze SEQ
        opts = {k: v for k, v in self.entry.options.items() if k != CONF_SEQ}
        return {**self.entry.data, **opts}

    def _compute_scope_fingerprint(self, nk: str, uni: int) -> str:
        digest = hashlib.sha256(f"{nk.lower()}:{uni}".encode("ascii")).hexdigest()[:16]
        return digest

    def _load_config(self) -> None:
        data = self._merged_entry_config()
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
            did = str(item.get("did") or (f"mesh_{pri:04x}" if pri > 0 else f"mesh_{mac_s.replace(':', '').lower()}"))
            self.mesh.register_device(
                MeshDevice(
                    did=did,
                    name=str(item.get("name") or (f"Mesh {mac_s[-5:]}" if mac_s else f"Xiaomi Mesh 0x{pri:04X}")),
                    mac=mac_s,
                    pdid=int(item.get("pdid") or 0),
                    model=str(item.get("model") or ""),
                    pri_address=pri,
                    ele_num=max(1, min(16, int(item.get("ele_num") or 1))),
                    mesh_type=int(item.get("mesh_type") or 0),
                    category=str(item.get("category") or "switch"),
                    proto=str(item.get("proto") or "auto"),
                    dev_key=str(item.get("dev_key") or "").strip().lower(),
                    saved=True,
                )
            )
        for mb in data.get(CONF_MIBEACON_DEVICES, []):
            if isinstance(mb, dict) and mb.get("mac"):
                mac = str(mb["mac"]).strip().upper()
                self._mibeacon_keys[mac] = mb

    def _serialize_runtime_state(self) -> dict[str, Any]:
        dev_meta: dict[str, dict[str, Any]] = {}
        for dev in self.mesh.devices_by_did.values():
            if not dev.saved:
                continue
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
            if dev.pri_address > 0 or dev.learned_proto or rules_out:
                dev_meta[dev.did] = {
                    "pri_address": dev.pri_address,
                    "ele_num": dev.ele_num,
                    "mac": dev.mac,
                    "learned_proto": dev.learned_proto,
                    "learned_rules": rules_out,
                }
        return {
            "scope": self._scope_fingerprint,
            "seq": self.mesh.seq,
            "iv_index": self.mesh.iv_index,
            "devices": dev_meta,
        }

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
            stored_iv = max(0, int(stored.get("iv_index") or 0))
            stored_seq = max(1, int(stored.get("seq") or 1))
            if stored_iv > base_iv:
                base_iv = stored_iv
                base_seq = stored_seq
            elif stored_iv == base_iv:
                base_seq = max(base_seq, stored_seq)

            # Restore auto-bound addresses & learned MIoT/SIG channel rules for saved devices
            saved_devs = stored.get("devices")
            if isinstance(saved_devs, dict):
                for did, meta in saved_devs.items():
                    if not isinstance(meta, dict):
                        continue
                    dev = self.mesh.devices_by_did.get(str(did))
                    if dev is None or not dev.saved:
                        continue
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
                    raw_rules = meta.get("learned_rules")
                    if isinstance(raw_rules, dict):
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
                    if changed_dev:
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
            (d for d in self.mesh.devices_by_did.values() if not d.saved),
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
    def _notify_listeners(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Error notifying entity listener")

    async def async_start(self) -> None:
        if self._running:
            return
        self._running = True
        await self._async_load_runtime_state()
        self._unsub_bt = bluetooth.async_register_callback(
            self.hass,
            self._handle_bt_adv,
            bluetooth.BluetoothCallbackMatcher(connectable=False),
            bluetooth.BluetoothScanningMode.PASSIVE,
        )
        self._gatt_task = self.hass.async_create_background_task(
            self._gatt_loop(),
            name=f"esphome_xiaomi_mesh_gatt_{self.entry.entry_id}",
        )

    async def async_stop(self) -> None:
        self._running = False
        if self._unsub_bt is not None:
            self._unsub_bt()
            self._unsub_bt = None
        for task_attr in ("_sync_task", "_gatt_task"):
            task = getattr(self, task_attr, None)
            if task is not None:
                setattr(self, task_attr, None)
                if not task.done():
                    task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        if self._client is not None:
            client = self._client
            self._client = None
            self.active_proxy_mac = ""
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

    @callback
    def _handle_bt_adv(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        _change: bluetooth.BluetoothChange,
    ) -> None:
        mac = service_info.address.upper()
        rssi = int(service_info.rssi or -75)
        svc_data = service_info.service_data or {}
        svc_uuids = {str(u).lower() for u in (service_info.service_uuids or ())}
        now = time.monotonic()

        # 1. Check 0x1828 GATT Proxy Service Data
        proxy_bytes = svc_data.get("00001828-0000-1000-8000-00805f9b34fb")
        if proxy_bytes:
            raw_p = bytes(proxy_bytes)
            if self.mesh.keys_ready:
                matched, matched_addr = self.mesh.match_proxy_adv(raw_p)
                if matched:
                    self._proxy_candidates[mac] = (service_info.device, rssi, now)
                    if matched_addr is not None:
                        entry = self.mesh.addr_to_dev.get(matched_addr)
                        if entry is not None and not entry[0].mac and mac not in self.mesh.devices_by_mac:
                            entry[0].mac = mac
                            self.mesh.devices_by_mac[mac] = entry[0]
                            if entry[0].saved:
                                self._runtime_dirty = True
                                self._schedule_runtime_save()
                elif len(raw_p) >= 9 and raw_p[0] == 0x00:
                    nid_hex = raw_p[1:9].hex()
                    if nid_hex != self.mesh.network_id.hex() and nid_hex not in self.nearby_mismatched_network_ids and len(self.nearby_mismatched_network_ids) < 16:
                        self.nearby_mismatched_network_ids.add(nid_hex)
                        self._notify_listeners()

        # 2. Check 0x1827 PB-GATT unprovisioned standard SIG Mesh devices
        prov_bytes = svc_data.get("00001827-0000-1000-8000-00805f9b34fb")
        if prov_bytes or "00001827-0000-1000-8000-00805f9b34fb" in svc_uuids:
            uuid_hex = bytes(prov_bytes)[:16].hex() if (prov_bytes and len(prov_bytes) >= 16) else ""
            self.nearby_unprov_sig[mac] = {
                "mac": mac,
                "name": str(service_info.name or "").strip(),
                "rssi": rssi,
                "uuid": uuid_hex,
                "device": service_info.device,
                "last_seen": now,
            }
            if len(self.nearby_unprov_sig) > 64:
                oldest = min(self.nearby_unprov_sig.items(), key=lambda kv: kv[1]["last_seen"])[0]
                self.nearby_unprov_sig.pop(oldest, None)

        # 3. Check 0xFE95 Xiaomi MiBeacon Service Data
        mb_bytes = svc_data.get("0000fe95-0000-1000-8000-00805f9b34fb")
        if mb_bytes:
            self._handle_mibeacon(mac, rssi, bytes(mb_bytes), now)

        # 4. Passive raw AD Type 0x2A Mesh Message & 0x2B Secure Network Beacon (when HA exposes raw adv)
        raw_adv = getattr(service_info, "raw", None)
        if self.mesh.keys_ready and isinstance(raw_adv, (bytes, bytearray)) and raw_adv:
            parsed = parse_raw_ble_adv(mac, rssi, bytes(raw_adv))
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
                                self._src_best_ttl[src] = (ttl, mac, now)
                                if len(self._src_best_ttl) > 512:
                                    oldest_sk = min(self._src_best_ttl.items(), key=lambda kv: kv[1][2])[0]
                                    self._src_best_ttl.pop(oldest_sk, None)
                                evt["adv_mac"] = mac
                        if self._apply_resolved_event(evt, now):
                            changed = True
                if changed:
                    self._notify_listeners()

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
        prev_proto = prev_dev.learned_proto if prev_dev is not None else ""
        prev_rules = dict(prev_dev.learned_rules) if prev_dev is not None else {}

        dev, props, ev_out = self.mesh.resolve_decoded_event(evt, now)
        if dev is None:
            return False
        if dev.saved and (
            prev_dev is not dev
            or dev.pri_address != prev_pri
            or dev.ele_num != prev_ele
            or dev.learned_proto != prev_proto
            or dev.learned_rules != prev_rules
        ):
            self._runtime_dirty = True
            self._schedule_runtime_save()
        return bool(props or ev_out is not None or not dev.saved)

    def _handle_mibeacon(self, mac: str, rssi: int, raw: bytes, now: float) -> None:
        frame = parse_mibeacon(raw, rssi=rssi, fallback_mac=mac)
        if frame is None:
            return
        if not frame.is_mesh:
            self.nearby_mibeacon[frame.mac] = {
                "mac": frame.mac,
                "pdid": frame.pdid,
                "rssi": rssi,
                "encrypted": frame.is_encrypted,
                "last_seen": now,
            }
            if len(self.nearby_mibeacon) > 64:
                oldest = min(self.nearby_mibeacon.items(), key=lambda kv: kv[1]["last_seen"])[0]
                self.nearby_mibeacon.pop(oldest, None)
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
        self._mibeacon_last_cnt[frame.mac] = full_cnt
        self._mibeacon_last_cnt.move_to_end(frame.mac)
        while len(self._mibeacon_last_cnt) > 512:
            self._mibeacon_last_cnt.popitem(last=False)

        bucket = self.mibeacon_states.get(frame.mac)
        if bucket is None:
            bucket = {}
            self.mibeacon_states[frame.mac] = bucket
        self.mibeacon_states.move_to_end(frame.mac)
        while len(self.mibeacon_states) > 512:
            self.mibeacon_states.popitem(last=False)

        changed = False
        for obj in parse_mibeacon_objects(plaintext):
            for key, val, _comp, _m in decode_mibeacon_eid(obj.eid, obj.edata):
                bucket[key] = val
                changed = True
        if changed:
            self._notify_listeners()

    async def _gatt_loop(self) -> None:
        from bleak import BleakClient
        from bleak_retry_connector import establish_connection

        while self._running:
            try:
                await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                return
            if not self.mesh.keys_ready or self._provisioning:
                continue
            if self._client is not None and getattr(self._client, "is_connected", False):
                continue

            self.active_proxy_mac = ""
            now = time.monotonic()
            fresh = []
            for mac, (dev, rssi, ts) in list(self._proxy_candidates.items()):
                if now - ts > 60.0:
                    self._proxy_candidates.pop(mac, None)
                    continue
                bo = self._cand_backoff.get(mac)
                if bo is not None and bo[1] > now:
                    continue
                fresh.append((mac, dev, rssi))
            if not fresh:
                continue
            fresh.sort(key=lambda item: item[2], reverse=True)
            mac, ble_dev, rssi = fresh[0]
            client = None
            connected = False
            try:
                fresh_dev = bluetooth.async_ble_device_from_address(self.hass, mac, connectable=True) or ble_dev
                sar = ProxySarAssembler()

                def _on_disc(cl) -> None:
                    def _clear() -> None:
                        if self._client is cl:
                            self._client = None
                            self.active_proxy_mac = ""
                            self._notify_listeners()
                    self.hass.loop.call_soon_threadsafe(_clear)

                client = await establish_connection(
                    BleakClient,
                    fresh_dev,
                    f"xiaomi_mesh_{mac}",
                    disconnected_callback=_on_disc,
                )
                connected = True

                def _on_notify(_sender, data: bytearray) -> None:
                    self.hass.loop.call_soon_threadsafe(self._process_gatt_chunk, sar, bytes(data))

                await client.start_notify(GATT_PROXY_DATA_OUT_UUID, _on_notify)
                mtu = int(getattr(client, "mtu_size", 23) or 23)
                async with self._tx_lock:
                    for chunk in self.mesh.build_proxy_set_filter_blacklist(mtu=mtu):
                        await client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False)
                self._client = client
                self.active_proxy_mac = mac
                self._cand_backoff.pop(mac, None)
                self._schedule_runtime_save()
                _LOGGER.info("Connected to Xiaomi Mesh GATT Proxy %s (RSSI %d dBm, MTU %d)", mac, rssi, mtu)
                self._notify_listeners()
                # Gently query registered devices so HA entities populate real state right away
                if self._sync_task is not None and not self._sync_task.done():
                    self._sync_task.cancel()
                self._sync_task = self.hass.async_create_task(self._async_initial_sync())
            except asyncio.CancelledError:
                if connected and client is not None:
                    try:
                        await client.disconnect()
                    except Exception:  # noqa: BLE001
                        pass
                return
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("Xiaomi Mesh GATT Proxy connect to %s failed: %s", mac, exc)
                self._record_cand_failure(mac)
                if self._client is client:
                    self._client = None
                if connected and client is not None:
                    try:
                        await client.disconnect()
                    except Exception:  # noqa: BLE001
                        pass
                await asyncio.sleep(2.0)

    async def _async_initial_sync(self) -> None:
        try:
            await asyncio.sleep(0.5)
            for did in list(self.mesh.devices_by_did.keys()):
                if not self._running or self._client is None:
                    break
                dev = self.mesh.devices_by_did.get(did)
                if dev is None or not dev.saved or dev.pri_address <= 0:
                    continue
                await self.async_query_device_state(did)
                await asyncio.sleep(0.15)
        except asyncio.CancelledError:
            return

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
            src = evt.get("src")
            if self._event_waiters:
                rem: list[tuple[str, int, asyncio.Future[dict]]] = []
                for w_kind, w_src, fut in self._event_waiters:
                    if fut.done():
                        continue
                    if w_kind == kind and (w_src == 0 or w_src == src):
                        fut.set_result(evt)
                    else:
                        rem.append((w_kind, w_src, fut))
                self._event_waiters = rem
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
        except asyncio.TimeoutError:
            return None
        finally:
            if waiter in self._event_waiters:
                self._event_waiters.remove(waiter)

    async def _send_raw_mesh_pdus(self, pdus: list[bytes]) -> bool:
        if not pdus or self._client is None or not getattr(self._client, "is_connected", False):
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
                _LOGGER.warning("Failed writing Mesh GATT Proxy command: %s", exc)
                if self._client is client:
                    mac = self.active_proxy_mac
                    self._client = None
                    self.active_proxy_mac = ""
                    if mac:
                        self._record_cand_failure(mac)
                    self._notify_listeners()
                try:
                    await client.disconnect()
                except Exception:  # noqa: BLE001
                    pass
                return False

    async def async_set_property(self, did: str, siid: int, piid: int, value: object) -> bool:
        """Send an encrypted SIG Mesh / Xiaomi 0x038F property write through HA's ESPHome proxy."""
        pdus = self.mesh.build_set_property_pdus(did, siid, piid, value, ack=True, dual_fallback=True)
        if not await self._send_raw_mesh_pdus(pdus):
            return False
        dev = self.mesh.devices_by_did.get(did)
        if dev is not None:
            dev.last_values[(siid, piid)] = value
            self._notify_listeners()
        return True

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
        sent_any = False
        for siid, piid in props:
            pdus = self.mesh.build_get_property_pdus(did, siid, piid, dual_fallback=True)
            if await self._send_raw_mesh_pdus(pdus):
                sent_any = True
        return sent_any

    async def async_provision_sig_device(
        self,
        mac: str,
        *,
        pri_address: int,
        category: str = "switch",
    ) -> dict:
        """Provision a standard SIG Mesh `0x1827` PB-GATT device via HA's Bluetooth / ESPHome proxies."""
        from bleak import BleakClient
        from bleak_retry_connector import establish_connection

        if not self.mesh.keys_ready:
            raise ProvisioningError("Mesh NetKey / AppKey not configured")
        norm_mac = mac.strip().upper()
        ble_dev = bluetooth.async_ble_device_from_address(self.hass, norm_mac, connectable=True)
        if ble_dev is None and norm_mac in self.nearby_unprov_sig:
            ble_dev = self.nearby_unprov_sig[norm_mac].get("device")
        if ble_dev is None:
            raise ProvisioningError(f"BLE device {norm_mac} not currently visible via HA Bluetooth proxies")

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
                    BleakClient,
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
                        except asyncio.TimeoutError as exc:
                            raise ProvisioningError(f"PB-GATT timeout ({tmo:.0f}s)") from exc
                        if not data:
                            raise ProvisioningError("PB-GATT disconnected during provisioning")
                        return data

                    def _resolve_addr(requested: int, num_elements: int) -> int:
                        if all(
                            (requested + off) not in self.mesh.addr_to_dev
                            and (requested + off) != self.mesh.unicast_address
                            for off in range(num_elements)
                        ) and requested + num_elements - 1 <= 0x7FFF:
                            return requested
                        return self.mesh.suggest_next_unicast_address(start=requested, ele_num=num_elements)

                    prov = PbGattProvisioner(
                        net_key=self.mesh.net_key,
                        iv_index=self.mesh.iv_index,
                        pri_address=pri_address,
                        flags=0x02 if self.mesh.iv_update_in_progress else 0x00,
                        resolve_address=_resolve_addr,
                    )
                    res = await prov.run(_write_pdu, _recv_pdu)
                finally:
                    try:
                        await client.disconnect()
                    except Exception:  # noqa: BLE001
                        pass
            finally:
                self._provisioning = False

        self.nearby_unprov_sig.pop(norm_mac, None)
        self.mesh.set_device_key(res.pri_address, res.device_key)

        # Wait briefly for 0x1828 GATT Proxy session and auto-configure AppKey + Models
        inferred_cat = category
        ele_num = res.ele_num
        configured = False
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and (self._client is None or not getattr(self._client, "is_connected", False)):
            await asyncio.sleep(0.5)
        if self._client is not None and getattr(self._client, "is_connected", False):
            cfg = await configure_provisioned_node(
                self.mesh,
                pri_address=res.pri_address,
                dev_key=res.device_key,
                ele_num=res.ele_num,
                category=category,
                send_pdus=self._send_raw_mesh_pdus,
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
