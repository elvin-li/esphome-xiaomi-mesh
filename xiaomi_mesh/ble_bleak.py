"""Optional local BlueZ / CoreBluetooth adapter backend via `bleak`.

Allows users with a local USB Bluetooth dongle, Raspberry Pi, or macOS host
to scan `0xFE95` / `0x1828` and connect to a Xiaomi Mesh GATT Proxy (`0x1828`)
directly — either standalone without ESP32s or alongside ESPHome proxies.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable

from .esphome_api import finish_cleanup
from .esphome_pool import ConnectionBackoff, put_lru
from .mesh_crypto import (
    GATT_PROXY_DATA_IN_UUID,
    GATT_PROXY_DATA_OUT_UUID,
    PROXY_MSG_NETWORK,
    MeshEngine,
    ProxySarAssembler,
    sar_encode,
)
from .mibeacon import ParsedBleAdv, parse_mibeacon

_LOGGER = logging.getLogger(__name__)
_CANDIDATE_TTL_S = 45.0
_NEARBY_TTL_S = 120.0
_MAX_BACKOFF_ENTRIES = 256
_MAX_NEARBY_ENTRIES = 64
_SEEN_DEVICES_MAX = 256
_GATT_WRITE_TIMEOUT_S = 6.0
_DISCONNECT_TIMEOUT_S = 4.0

_MACOS_ARP_CHECKED = False
_MACOS_ARP_FN = None
_CB_UUIDS_CHECKED = False
_CB_UUIDS_TRIPLE: tuple[object, object, object] | None = None


def _macos_autorelease_pool():
    global _MACOS_ARP_CHECKED, _MACOS_ARP_FN
    if sys.platform != "darwin":
        return None
    if not _MACOS_ARP_CHECKED:
        _MACOS_ARP_CHECKED = True
        try:
            import objc  # type: ignore[import-not-found]

            _MACOS_ARP_FN = getattr(objc, "autorelease_pool", None)
        except Exception:  # noqa: BLE001
            _MACOS_ARP_FN = None
    return _MACOS_ARP_FN


def _install_macos_autorelease_loop(loop: asyncio.AbstractEventLoop) -> bool:
    """Drain PyObjC's thread-local @autoreleasepool on every asyncio loop turn on macOS."""
    arp = _macos_autorelease_pool()
    run_once = getattr(loop, "_run_once", None)
    if arp is None or not callable(run_once) or getattr(loop, "_exm_arp_installed", False):
        return False

    def _wrapped_run_once(_orig=run_once, _pool=arp):
        with _pool():
            return _orig()

    try:
        loop._run_once = _wrapped_run_once  # type: ignore[method-assign]
        loop._exm_arp_installed = True  # type: ignore[attr-defined]
        return True
    except Exception:  # noqa: BLE001
        return False


def _cb_target_uuids() -> tuple[object, object, object] | None:
    global _CB_UUIDS_CHECKED, _CB_UUIDS_TRIPLE
    if sys.platform != "darwin":
        return None
    if not _CB_UUIDS_CHECKED:
        _CB_UUIDS_CHECKED = True
        try:
            from CoreBluetooth import CBUUID  # type: ignore[import-not-found]

            _CB_UUIDS_TRIPLE = (
                CBUUID.UUIDWithString_("FE95"),
                CBUUID.UUIDWithString_("1828"),
                CBUUID.UUIDWithString_("1827"),
            )
        except Exception:  # noqa: BLE001
            _CB_UUIDS_TRIPLE = None
    return _CB_UUIDS_TRIPLE


def _install_cb_service_data_filter(scanner: object) -> None:
    """Drop non-Xiaomi/non-Mesh advertisements in O(1) and drain PyObjC autorelease pool."""
    backend = getattr(scanner, "_backend", None)
    manager = getattr(backend, "_manager", None)
    cb_map = getattr(manager, "callbacks", None)
    if not isinstance(cb_map, dict) or not cb_map:
        return
    arp = _macos_autorelease_pool()
    uuids = _cb_target_uuids()
    cb_fe95, cb_1828, cb_1827 = uuids if uuids is not None else (None, None, None)
    for key, orig_cb in list(cb_map.items()):
        if callable(orig_cb) and not getattr(orig_cb, "_exm_sd_filtered", False):
            if arp is not None:

                def _filtered(
                    p,
                    a,
                    r,
                    _orig=orig_cb,
                    _pool=arp,
                    _u1=cb_fe95,
                    _u2=cb_1828,
                    _u3=cb_1827,
                ):
                    with _pool():
                        obj_for_key = getattr(a, "objectForKey_", None)
                        if obj_for_key is not None:
                            sd = obj_for_key("kCBAdvDataServiceData")
                            su = obj_for_key("kCBAdvDataServiceUUIDs")
                            matched = False
                            if sd and _u1 is not None:
                                sd_get = getattr(sd, "objectForKey_", None)
                                if sd_get is not None:
                                    matched = (
                                        sd_get(_u1) is not None
                                        or sd_get(_u2) is not None
                                        or sd_get(_u3) is not None
                                    )
                                else:
                                    matched = True
                            elif sd:
                                matched = True
                            if not matched and su and _u2 is not None:
                                contains = getattr(su, "containsObject_", None)
                                if contains is not None:
                                    matched = bool(contains(_u2) or contains(_u3))
                                else:
                                    matched = True
                            if not matched:
                                return
                            _orig(p, a, r)
                        elif a.get("kCBAdvDataServiceData") or a.get("kCBAdvDataServiceUUIDs"):
                            _orig(p, a, r)

            else:

                def _filtered(p, a, r, _orig=orig_cb):
                    if a.get("kCBAdvDataServiceData") or a.get("kCBAdvDataServiceUUIDs"):
                        _orig(p, a, r)

            _filtered._exm_sd_filtered = True  # type: ignore[attr-defined]
            cb_map[key] = _filtered


def _trim_seen_devices(scanner: object) -> int:
    """Clear bleak's cached `seen_devices` once it grows past `_SEEN_DEVICES_MAX`."""
    backend = getattr(scanner, "_backend", None)
    seen = getattr(backend, "seen_devices", None)
    if not isinstance(seen, dict):
        return 0
    n = len(seen)
    if n <= _SEEN_DEVICES_MAX:
        return 0
    seen.clear()
    return n


def has_bleak() -> bool:
    try:
        import bleak  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False


class LocalBleakBackend:
    """Optional local Bluetooth adapter scanner + GATT Proxy client using `bleak`."""

    def __init__(
        self,
        mesh_engine: MeshEngine,
        *,
        adapter: str = "",
        on_mesh_event: Callable[[dict], None] | None = None,
        on_mibeacon_adv: Callable[[str, ParsedBleAdv], None] | None = None,
        on_gatt_connected: Callable[[str, int], None] | None = None,
        has_external_gatt: Callable[[], bool] | None = None,
    ) -> None:
        self.mesh = mesh_engine
        self.adapter = adapter.strip()
        self._on_mesh_event = on_mesh_event
        self._on_mibeacon_adv = on_mibeacon_adv
        self._on_gatt_connected = on_gatt_connected
        self._has_external_gatt = has_external_gatt
        self._running = False
        self._scanner = None
        self._client = None
        self._connected_mac: str = ""
        self.last_error: str = ""
        self._candidates: OrderedDict[str, tuple[int, float]] = OrderedDict()  # mac -> (rssi, last_seen)
        self._cand_backoff: dict[str, tuple[int, float]] = {}  # mac -> (fails, retry_at)
        self._nearby_proxies: OrderedDict[str, dict] = OrderedDict()
        self._nearby_unprov_sig: OrderedDict[str, dict] = OrderedDict()
        self._nearby_unprov_xiaomi: OrderedDict[str, dict] = OrderedDict()
        self._nearby_mibeacon: OrderedDict[str, dict] = OrderedDict()
        self._tx_lock = asyncio.Lock()
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task | None = None
        self._bg_tasks: set[asyncio.Task] = set()

    @property
    def connected(self) -> bool:
        return bool(self._client is not None and getattr(self._client, "is_connected", False))

    @property
    def connected_mac(self) -> str:
        return self._connected_mac if self.connected else ""

    def _spawn_bg(self, coro: Awaitable[object], *, name: str = "") -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if asyncio.iscoroutine(coro):
                coro.close()
            return
        task = loop.create_task(coro, name=name or None)
        self._bg_tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            self._bg_tasks.discard(t)
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    t.exception()

        task.add_done_callback(_done)

    @property
    def candidate_count(self) -> int:
        now = time.monotonic()
        cutoff = now - _CANDIDATE_TTL_S
        return sum(1 for _rssi, ts in list(self._candidates.values()) if ts >= cutoff)

    def get_mismatched_network_ids(self) -> set[str]:
        if not self.mesh.keys_ready:
            return set()
        own = self.mesh.network_id.hex()
        out: set[str] = set()
        for rec in list(self._nearby_proxies.values()):
            nid = str(rec.get("network_id") or "")
            if nid and not rec.get("matches_network") and nid != own:
                out.add(nid)
        return out

    def _wake_loop(self) -> None:
        if self._wake is not None:
            self._wake.set()

    def recheck_nearby_network_matches(self) -> None:
        """Re-evaluate cached nearby `0x1828` advertisements after NetKey/AppKey updates."""
        now = time.monotonic()
        self._candidates.clear()
        self._cand_backoff.clear()
        for mac, rec in list(self._nearby_proxies.items()):
            raw_svc = rec.get("_raw_svc")
            if isinstance(raw_svc, bytes) and self.mesh.keys_ready and raw_svc:
                matched, matched_addr = self.mesh.match_proxy_adv(raw_svc)
            else:
                matched, matched_addr = False, None
            rec["matches_network"] = bool(matched)
            rec["matched_addr"] = matched_addr
            if matched:
                self.mesh.bind_node_identity_mac(matched_addr, mac)
                ts = float(rec.get("last_seen", now))
                if mac and (now - ts) <= _CANDIDATE_TTL_S:
                    put_lru(self._candidates, mac, (int(rec.get("rssi", -75)), ts), limit=128)
        self._wake_loop()

    def reset_network(self) -> None:
        """Clear active GATT session and re-evaluate cached `0x1828` nodes after key rotation."""
        self.recheck_nearby_network_matches()
        client = self._client
        self._client = None
        self._connected_mac = ""
        if client is not None:
            self._spawn_bg(self._safe_disconnect(client), name="local-bleak-disc")
        self._wake_loop()

    @staticmethod
    def _fresh_nearby(store: OrderedDict[str, dict], now: float) -> list[dict]:
        cutoff = now - _NEARBY_TTL_S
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

    def get_nearby_mesh_proxies(self) -> list[dict]:
        return self._fresh_nearby(self._nearby_proxies, time.monotonic())

    def get_nearby_unprovisioned(self) -> list[dict]:
        now = time.monotonic()
        return self._fresh_nearby(self._nearby_unprov_sig, now)

    def get_nearby_unprovisioned_xiaomi(self) -> list[dict]:
        return self._fresh_nearby(self._nearby_unprov_xiaomi, time.monotonic())

    def get_nearby_mibeacon(self) -> list[dict]:
        return self._fresh_nearby(self._nearby_mibeacon, time.monotonic())

    def process_adv(self, parsed: ParsedBleAdv) -> None:
        """Ingest one parsed local BLE advertisement for MiBeacon, Mesh Proxy, and provisioning."""
        now = time.monotonic()
        mac = parsed.mac
        rssi = parsed.rssi

        if parsed.mesh_proxy_data or (0x1828 in parsed.service_uuids_16):
            raw_svc = parsed.mesh_proxy_data or b""
            matched, matched_addr = (
                self.mesh.match_proxy_adv(raw_svc) if (self.mesh.keys_ready and raw_svc) else (False, None)
            )
            if matched:
                self.mesh.bind_node_identity_mac(matched_addr, mac)
                if mac:
                    is_new_cand = mac not in self._candidates
                    put_lru(self._candidates, mac, (rssi, now), limit=128)
                    if is_new_cand and not self.connected:
                        self._wake_loop()
            if mac:
                prev_p = self._nearby_proxies.get(mac)
                if prev_p is not None:
                    prev_p["rssi"] = rssi
                    prev_p["address_type"] = parsed.address_type
                    if parsed.mesh_proxy_id_type is not None:
                        prev_p["id_type"] = parsed.mesh_proxy_id_type
                    if parsed.mesh_proxy_network_id:
                        prev_p["network_id"] = parsed.mesh_proxy_network_id
                    prev_p["matches_network"] = bool(matched)
                    prev_p["matched_addr"] = matched_addr
                    prev_p["last_seen"] = now
                    if raw_svc:
                        prev_p["_raw_svc"] = raw_svc
                    self._nearby_proxies.move_to_end(mac)
                else:
                    put_lru(
                        self._nearby_proxies,
                        mac,
                        {
                            "mac": mac,
                            "proxy": "local_ble",
                            "rssi": rssi,
                            "address_type": parsed.address_type,
                            "id_type": parsed.mesh_proxy_id_type,
                            "network_id": parsed.mesh_proxy_network_id,
                            "matches_network": bool(matched),
                            "matched_addr": matched_addr,
                            "last_seen": now,
                            "_raw_svc": raw_svc,
                        },
                        limit=_MAX_NEARBY_ENTRIES,
                    )

        if parsed.is_sig_unprovisioned and mac:
            prev_u = self._nearby_unprov_sig.get(mac)
            if prev_u is not None:
                prev_u["rssi"] = rssi
                prev_u["address_type"] = parsed.address_type
                if parsed.mesh_prov_uuid:
                    prev_u["uuid"] = parsed.mesh_prov_uuid
                if parsed.local_name:
                    prev_u["local_name"] = parsed.local_name
                prev_u["last_seen"] = now
                self._nearby_unprov_sig.move_to_end(mac)
            else:
                put_lru(
                    self._nearby_unprov_sig,
                    mac,
                    {
                        "mac": mac,
                        "proxy": "local_ble",
                        "rssi": rssi,
                        "address_type": parsed.address_type,
                        "uuid": parsed.mesh_prov_uuid,
                        "local_name": parsed.local_name,
                        "last_seen": now,
                    },
                    limit=_MAX_NEARBY_ENTRIES,
                )

        if parsed.mibeacon_raw is not None:
            frame = parse_mibeacon(parsed.mibeacon_raw, rssi=rssi, fallback_mac=mac)
            if frame is not None:
                if frame.is_mesh and frame.is_unprov:
                    prev_ux = self._nearby_unprov_xiaomi.get(frame.mac)
                    if prev_ux is not None:
                        prev_ux["rssi"] = rssi
                        prev_ux["pdid"] = frame.pdid
                        prev_ux["mesh_ver"] = frame.mesh_ver
                        prev_ux["pb_type"] = frame.pb_type
                        prev_ux["local_name"] = parsed.local_name
                        prev_ux["last_seen"] = now
                        self._nearby_unprov_xiaomi.move_to_end(frame.mac)
                    else:
                        put_lru(
                            self._nearby_unprov_xiaomi,
                            frame.mac,
                            {
                                "mac": frame.mac,
                                "proxy": "local_ble",
                                "rssi": rssi,
                                "pdid": frame.pdid,
                                "mesh_ver": frame.mesh_ver,
                                "pb_type": frame.pb_type,
                                "local_name": parsed.local_name,
                                "last_seen": now,
                            },
                            limit=_MAX_NEARBY_ENTRIES,
                        )
                else:
                    prev_mb = self._nearby_mibeacon.get(frame.mac)
                    if prev_mb is not None:
                        prev_mb["rssi"] = rssi
                        prev_mb["pdid"] = frame.pdid
                        prev_mb["version"] = frame.version
                        prev_mb["encrypted"] = frame.is_encrypted
                        prev_mb["has_object"] = frame.has_object
                        prev_mb["local_name"] = parsed.local_name
                        prev_mb["last_seen"] = now
                        self._nearby_mibeacon.move_to_end(frame.mac)
                    else:
                        put_lru(
                            self._nearby_mibeacon,
                            frame.mac,
                            {
                                "mac": frame.mac,
                                "proxy": "local_ble",
                                "rssi": rssi,
                                "pdid": frame.pdid,
                                "version": frame.version,
                                "encrypted": frame.is_encrypted,
                                "has_object": frame.has_object,
                                "local_name": parsed.local_name,
                                "last_seen": now,
                            },
                            limit=_MAX_NEARBY_ENTRIES,
                        )
            if self._on_mibeacon_adv is not None:
                try:
                    self._on_mibeacon_adv("local_ble", parsed)
                except Exception:  # noqa: BLE001
                    pass

    @staticmethod
    async def _safe_disconnect(client) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(client.disconnect(), timeout=_DISCONNECT_TIMEOUT_S)

    def _record_failure(self, mac: str) -> None:
        now = time.monotonic()
        fails, _ = self._cand_backoff.get(mac, (0, 0.0))
        fails += 1
        self._cand_backoff[mac] = (fails, now + max(15.0, ConnectionBackoff.cand_delay(fails)))
        if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
            for k in [bk for bk, (_f, ra) in self._cand_backoff.items() if ra <= now]:
                self._cand_backoff.pop(k, None)
            if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
                oldest = sorted(self._cand_backoff.items(), key=lambda kv: kv[1][1])
                for bk, _ in oldest[: len(self._cand_backoff) - _MAX_BACKOFF_ENTRIES]:
                    self._cand_backoff.pop(bk, None)

    def _pick_candidate(self) -> str:
        now = time.monotonic()
        cutoff = now - _CANDIDATE_TTL_S
        best_mac = ""
        best_rssi = -999
        for mac, (rssi, ts) in list(self._candidates.items()):
            if ts < cutoff:
                self._candidates.pop(mac, None)
                continue
            bo = self._cand_backoff.get(mac)
            if bo is not None and bo[1] > now:
                continue
            if rssi > best_rssi:
                best_rssi = rssi
                best_mac = mac
        return best_mac

    async def start(self) -> bool:
        if not has_bleak():
            return False
        from bleak import BleakScanner

        self._running = True
        self._wake = asyncio.Event()
        kwargs = {"adapter": self.adapter} if self.adapter else {}

        def _cb(device, adv_data) -> None:
            raw_sd = getattr(adv_data, "service_data", None)
            raw_uu = getattr(adv_data, "service_uuids", None)
            svc16: dict[int, bytes] = {}
            if raw_sd:
                for uuid_str, data in raw_sd.items():
                    u = uuid_str.lower()
                    if u.startswith("0000fe95"):
                        svc16[0xFE95] = bytes(data)
                    elif u.startswith("00001828"):
                        svc16[0x1828] = bytes(data)
                    elif u.startswith("00001827"):
                        svc16[0x1827] = bytes(data)
            svc_uuids_16: list[int] = []
            if raw_uu:
                for uuid_str in raw_uu:
                    u = uuid_str.lower()
                    if u.startswith("00001828"):
                        svc_uuids_16.append(0x1828)
                    elif u.startswith("00001827"):
                        svc_uuids_16.append(0x1827)
            if not svc16 and not svc_uuids_16:
                return
            mac = str(getattr(device, "address", "") or "").upper()
            if not mac:
                return
            rssi = int(getattr(adv_data, "rssi", -75) or -75)
            parsed = ParsedBleAdv(
                mac=mac,
                rssi=rssi,
                local_name=str(getattr(adv_data, "local_name", "") or ""),
                service_data_16=svc16,
                service_uuids_16=tuple(svc_uuids_16),
            )
            self.process_adv(parsed)

        _install_macos_autorelease_loop(asyncio.get_running_loop())
        scanner = None
        for scan_kw in ({"scanning_mode": "passive", **kwargs}, dict(kwargs)):
            try:
                scanner = BleakScanner(detection_callback=_cb, **scan_kw)
                await scanner.start()
                break
            except Exception as exc:
                if scan_kw is not kwargs and "scanning_mode" in scan_kw:
                    _LOGGER.debug("Passive BleakScanner mode unavailable (%s); falling back", exc)
                    continue
                self._running = False
                self._scanner = None
                raise
        if scanner is not None:
            _install_cb_service_data_filter(scanner)
        self._scanner = scanner
        self._task = asyncio.create_task(self._maintain_gatt(), name="local-bleak-gatt")
        return True

    async def _maintain_gatt(self) -> None:
        from bleak import BleakClient

        wake = self._wake
        wait_s = 0.0
        while self._running:
            try:
                if wait_s > 0.0:
                    if wake is not None:
                        wake.clear()
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(wake.wait(), timeout=wait_s)
                    else:
                        await asyncio.sleep(wait_s)
            except asyncio.CancelledError:
                return
            if not self._running:
                return
            if self._scanner is not None:
                _trim_seen_devices(self._scanner)
            if self._has_external_gatt is not None and self._has_external_gatt():
                if self._client is not None:
                    client = self._client
                    self._client = None
                    self._connected_mac = ""
                    await self._safe_disconnect(client)
                wait_s = 30.0
                continue
            if not self.mesh.keys_ready or self.connected:
                wait_s = 60.0
                continue
            target = self._pick_candidate()
            if not target:
                now = time.monotonic()
                next_bo = [ra - now for _f, ra in self._cand_backoff.values() if ra > now]
                wait_s = max(1.0, min(30.0, min(next_bo))) if next_bo else 30.0
                continue
            client = None
            connected = False
            try:
                kwargs = {"adapter": self.adapter} if self.adapter else {}
                sar = ProxySarAssembler()

                def _on_disc(cl, mac: str = target) -> None:
                    if self._client is cl:
                        self._client = None
                        self._connected_mac = ""
                        self._wake_loop()
                        _LOGGER.info("Local BLE GATT Proxy %s disconnected", mac)

                client = BleakClient(target, disconnected_callback=_on_disc, **kwargs)
                await client.connect(timeout=6.0)
                connected = True

                def _on_notify(_sender, data: bytearray, assembler: ProxySarAssembler = sar) -> None:
                    self._ingest_notify(assembler, bytes(data))

                await asyncio.wait_for(
                    client.start_notify(GATT_PROXY_DATA_OUT_UUID, _on_notify),
                    timeout=_GATT_WRITE_TIMEOUT_S,
                )
                mtu = int(getattr(client, "mtu_size", 23) or 23)
                async with self._tx_lock:
                    filter_chunks = self.mesh.build_proxy_set_filter_blacklist(mtu=mtu)
                    for idx, chunk in enumerate(filter_chunks):
                        if idx > 0:
                            await asyncio.sleep(0.012)
                        await asyncio.wait_for(
                            client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False),
                            timeout=_GATT_WRITE_TIMEOUT_S,
                        )
                self._client = client
                self._connected_mac = target
                self.last_error = ""
                self._cand_backoff.pop(target, None)
                wait_s = 60.0
                _LOGGER.info("Local BLE GATT Proxy connected to %s (MTU %d)", target, mtu)
                if self._on_gatt_connected is not None:
                    try:
                        self._on_gatt_connected(target, mtu)
                    except Exception:  # noqa: BLE001
                        pass
            except asyncio.CancelledError:
                if connected and client is not None:
                    with contextlib.suppress(BaseException):
                        await finish_cleanup(self._safe_disconnect(client), grace=3.0)
                return
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)
                _LOGGER.debug("Local BLE GATT connect to %s failed: %s", target, exc)
                self._record_failure(target)
                wait_s = 5.0
                if connected and client is not None:
                    await self._safe_disconnect(client)

    def _ingest_notify(self, assembler: ProxySarAssembler, data: bytes) -> None:
        assembled = assembler.feed(data)
        if assembled is None:
            return
        mtype, payload = assembled
        for evt in self.mesh.ingest_proxy_pdu(mtype, payload):
            evt["proxy"] = "local_ble"
            if self._on_mesh_event is not None:
                try:
                    self._on_mesh_event(evt)
                except Exception:  # noqa: BLE001
                    pass
        acks = self.mesh.pop_pending_segment_acks()
        if acks:
            self._spawn_bg(self.send_mesh_pdus(acks), name="local-bleak-seg-ack")

    async def send_mesh_pdus(self, net_pdus: list[bytes]) -> bool:
        if not net_pdus or not self.connected or self._client is None:
            return False
        async with self._tx_lock:
            client = self._client
            if client is None or not getattr(client, "is_connected", False):
                return False
            try:
                mtu = int(getattr(client, "mtu_size", 23) or 23)
                chunks = [chunk for net_pdu in net_pdus for chunk in sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=mtu)]
                for idx, chunk in enumerate(chunks):
                    if idx > 0:
                        await asyncio.sleep(0.012)
                    await asyncio.wait_for(
                        client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False),
                        timeout=_GATT_WRITE_TIMEOUT_S,
                    )
                return True
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("Local BLE GATT write failed: %s", exc)
                if self._client is client:
                    mac = self._connected_mac
                    self._client = None
                    self._connected_mac = ""
                    if mac:
                        self._record_failure(mac)
                await self._safe_disconnect(client)
                return False

    async def stop(self) -> None:
        self._running = False
        self._wake_loop()
        tasks: list[asyncio.Task] = []
        if self._task is not None:
            self._task.cancel()
            tasks.append(self._task)
            self._task = None
        for bg in list(self._bg_tasks):
            if not bg.done():
                bg.cancel()
            tasks.append(bg)
        self._bg_tasks.clear()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._client is not None:
            client = self._client
            self._client = None
            self._connected_mac = ""
            await self._safe_disconnect(client)
        if self._scanner is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._scanner.stop(), timeout=_DISCONNECT_TIMEOUT_S)
            self._scanner = None
