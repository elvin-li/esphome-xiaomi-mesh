"""Home Assistant Bluetooth Coordinator for Xiaomi BLE Mesh 1.0/2.0, SIG PB-GATT & MiBeacon.

Automatically leverages ALL of Home Assistant's configured ESPHome
`bluetooth_proxy` devices and local Bluetooth adapters via HA's built-in
`homeassistant.components.bluetooth` and `bleak_retry_connector` — no duplicate
`:6053` connections or ESPHome encryption keys required!
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from ._mesh_crypto import (
    GATT_PROV_DATA_IN_UUID,
    GATT_PROV_DATA_OUT_UUID,
    GATT_PROXY_DATA_IN_UUID,
    GATT_PROXY_DATA_OUT_UUID,
    PROXY_MSG_NETWORK,
    PROXY_MSG_PROV,
    MeshDevice,
    MeshEngine,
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
)

_LOGGER = logging.getLogger(__name__)
_SEQ_STARTUP_STRIDE = 64
_SEQ_PERSIST_STEP = 32


class XiaomiMeshCoordinator:
    """Bridges HA Bluetooth (ESPHome proxies + local adapters) with `MeshEngine`."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.mesh = MeshEngine()
        self._listeners: list[Callable[[], None]] = []
        self._unsub_bt: Callable[[], None] | None = None
        self._gatt_task: asyncio.Task | None = None
        self._client = None
        self._tx_lock = asyncio.Lock()
        self._prov_lock = asyncio.Lock()
        self._provisioning = False
        self._event_waiters: list[tuple[str, int, asyncio.Future[dict]]] = []
        self._running = False

        # Candidate 0x1828 proxy nodes: mac -> (ble_device, rssi, last_seen)
        self._proxy_candidates: dict[str, tuple[object, int, float]] = {}
        self.active_proxy_mac: str = ""
        self.active_proxy_source: str = ""

        # Live nearby discovery & diagnostics (for sensor attributes + OptionsFlow UI)
        self.nearby_mismatched_network_ids: set[str] = set()
        self.nearby_unprov_sig: dict[str, dict] = {}  # mac -> {mac, name, rssi, device, last_seen}
        self.nearby_mibeacon: dict[str, dict] = {}  # mac -> {mac, pdid, rssi, encrypted, last_seen}

        # MiBeacon state: mac -> {key: value}
        self._mibeacon_keys: dict[str, dict] = {}
        self._mibeacon_last_cnt: dict[str, int] = {}
        self.mibeacon_states: dict[str, dict[str, object]] = {}

        self._persisted_seq: int = 1
        self._persisted_iv: int = 0

        self._load_config()

    def _load_config(self) -> None:
        data = {**self.entry.data, **self.entry.options}
        nk = str(data.get(CONF_NET_KEY) or "").strip()
        ak = str(data.get(CONF_APP_KEY) or "").strip()
        iv = int(data.get(CONF_IV_INDEX, 0))
        uni = int(data.get(CONF_UNICAST_ADDRESS, 1))
        seq = max(1, int(data.get(CONF_SEQ, 1)))
        if nk and ak:
            # Startup SEQ stride jump so unclean HA restarts never trigger SIG Mesh replay drops
            bumped = (seq + _SEQ_STARTUP_STRIDE) & 0xFFFFFF
            if bumped == 0:
                bumped = 1
            self.mesh.configure(
                net_key_hex=nk,
                app_key_hex=ak,
                iv_index=iv,
                unicast_address=uni,
                seq=bumped,
            )
            self._persisted_seq = bumped
            self._persisted_iv = iv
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
                    ele_num=int(item.get("ele_num") or 1),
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

    def _persist_seq_if_needed(self, *, force: bool = False) -> None:
        if not self.mesh.keys_ready:
            return
        delta = (self.mesh.seq - self._persisted_seq) & 0xFFFFFF
        iv_changed = self.mesh.iv_index != self._persisted_iv
        if not force and not iv_changed and delta < _SEQ_PERSIST_STEP:
            return
        self._persisted_seq = self.mesh.seq
        self._persisted_iv = self.mesh.iv_index
        try:
            new_data = {**self.entry.data, CONF_SEQ: self.mesh.seq, CONF_IV_INDEX: self.mesh.iv_index}
            self.hass.config_entries.async_update_entry(self.entry, data=new_data)
        except Exception:  # noqa: BLE001
            pass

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
        self._running = True
        self._persist_seq_if_needed(force=True)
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
        if self._gatt_task is not None:
            self._gatt_task.cancel()
            try:
                await self._gatt_task
            except (asyncio.CancelledError, Exception):
                pass
            self._gatt_task = None
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            self._client = None
        self._persist_seq_if_needed(force=True)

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
                matched, _ = self.mesh.match_proxy_adv(raw_p)
                if matched:
                    self._proxy_candidates[mac] = (service_info.device, rssi, now)
                elif len(raw_p) >= 9 and raw_p[0] == 0x00:
                    nid_hex = raw_p[1:9].hex()
                    if nid_hex not in self.nearby_mismatched_network_ids and len(self.nearby_mismatched_network_ids) < 16:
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
                    self._persist_seq_if_needed()
            if parsed.mesh_pdus:
                changed = False
                for net_pdu in parsed.mesh_pdus:
                    for evt in self.mesh.ingest_adv_mesh_pdu(net_pdu):
                        evt["adv_mac"] = mac
                        dev, props, ev_out = self.mesh.resolve_decoded_event(evt, now)
                        if dev is not None and (props or ev_out is not None or not dev.saved):
                            changed = True
                if changed:
                    self._notify_listeners()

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
        bkey = bytes.fromhex(meta["beaconkey"]) if (meta and meta.get("beaconkey")) else b""
        if frame.is_encrypted and not bkey:
            return
        dec = decrypt_mibeacon(frame, bkey)
        if dec is None:
            return
        plaintext, full_cnt = dec
        if self._mibeacon_last_cnt.get(frame.mac) == full_cnt:
            return
        self._mibeacon_last_cnt[frame.mac] = full_cnt
        bucket = self.mibeacon_states.setdefault(frame.mac, {})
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
            await asyncio.sleep(2.0)
            if not self.mesh.keys_ready or self._provisioning:
                continue
            if self._client is not None and getattr(self._client, "is_connected", False):
                continue

            self.active_proxy_mac = ""
            now = time.monotonic()
            fresh = [
                (mac, dev, rssi)
                for mac, (dev, rssi, ts) in list(self._proxy_candidates.items())
                if now - ts <= 60.0
            ]
            if not fresh:
                continue
            fresh.sort(key=lambda item: item[2], reverse=True)
            mac, ble_dev, rssi = fresh[0]
            try:
                fresh_dev = bluetooth.async_ble_device_from_address(self.hass, mac, connectable=True) or ble_dev
                client = await establish_connection(BleakClient, fresh_dev, f"xiaomi_mesh_{mac}")

                def _on_notify(_sender, data: bytearray) -> None:
                    self.hass.loop.call_soon_threadsafe(self._process_gatt_chunk, bytes(data))

                await client.start_notify(GATT_PROXY_DATA_OUT_UUID, _on_notify)
                mtu = int(getattr(client, "mtu_size", 23) or 23)
                for chunk in self.mesh.build_proxy_set_filter_blacklist(mtu=mtu):
                    await client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False)
                self._client = client
                self.active_proxy_mac = mac
                _LOGGER.info("Connected to Xiaomi Mesh GATT Proxy %s (RSSI %d dBm, MTU %d)", mac, rssi, mtu)
                self._notify_listeners()
                # Gently query registered devices so HA entities populate real state right away
                self.hass.async_create_task(self._async_initial_sync())
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("Xiaomi Mesh GATT Proxy connect to %s failed: %s", mac, exc)
                self._client = None
                await asyncio.sleep(3.0)

    async def _async_initial_sync(self) -> None:
        await asyncio.sleep(0.5)
        for did in list(self.mesh.devices_by_did.keys()):
            if not self._running or self._client is None:
                break
            await self.async_query_device_state(did)
            await asyncio.sleep(0.15)

    @callback
    def _process_gatt_chunk(self, data: bytes) -> None:
        changed = False
        now = time.monotonic()
        for evt in self.mesh.ingest_proxy_chunk(data):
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
                self._persist_seq_if_needed()
                continue
            dev, props, ev_out = self.mesh.resolve_decoded_event(evt, now)
            if dev is not None and (props or ev_out is not None or not dev.saved):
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
            try:
                mtu = int(getattr(self._client, "mtu_size", 23) or 23)
                for net_pdu in pdus:
                    for chunk in sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=mtu):
                        await self._client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False)
                self._persist_seq_if_needed()
                return True
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("Failed writing Mesh GATT Proxy command: %s", exc)
                self._client = None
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
        if dev is None or not self.mesh.keys_ready:
            return False
        if dev.category in ("light", "dimmer"):
            props = [(2, 1), (2, 2)]
        elif dev.category == "cct_light":
            props = [(2, 1), (2, 2), (2, 3)]
        else:
            props = [(2 + off, 1) for off in range(max(1, min(16, dev.ele_num)))]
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
                client = await establish_connection(BleakClient, ble_dev, f"sig_prov_{norm_mac}")
                try:
                    q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=32)
                    asm = make_prov_sar_assembler()

                    def _on_prov_notify(_sender, data: bytearray) -> None:
                        assembled = asm.feed(bytes(data))
                        if assembled is not None and assembled[0] == PROXY_MSG_PROV:
                            self.hass.loop.call_soon_threadsafe(q.put_nowait, assembled[1])

                    await client.start_notify(GATT_PROV_DATA_OUT_UUID, _on_prov_notify)
                    mtu = int(getattr(client, "mtu_size", 23) or 23)

                    async def _write_pdu(pdu: bytes) -> None:
                        for chunk in frame_prov_pdu(pdu, mtu=mtu):
                            await client.write_gatt_char(GATT_PROV_DATA_IN_UUID, chunk, response=False)

                    async def _recv_pdu(tmo: float) -> bytes:
                        try:
                            return await asyncio.wait_for(q.get(), timeout=tmo)
                        except asyncio.TimeoutError as exc:
                            raise ProvisioningError(f"PB-GATT timeout ({tmo:.0f}s)") from exc

                    prov = PbGattProvisioner(
                        net_key=self.mesh.net_key,
                        iv_index=self.mesh.iv_index,
                        pri_address=pri_address,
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
