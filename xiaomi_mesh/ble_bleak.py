"""Optional local BlueZ / CoreBluetooth adapter backend via `bleak`.

Allows users with a local USB Bluetooth dongle, Raspberry Pi, or macOS host
to scan `0xFE95` / `0x1828` and connect to a Xiaomi Mesh GATT Proxy (`0x1828`)
directly — either standalone without ESP32s or alongside ESPHome proxies.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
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
_GATT_WRITE_TIMEOUT_S = 6.0
_DISCONNECT_TIMEOUT_S = 4.0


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

    def reset_network(self) -> None:
        """Clear active GATT session and re-evaluate cached `0x1828` nodes after key rotation."""
        self.recheck_nearby_network_matches()
        client = self._client
        self._client = None
        self._connected_mac = ""
        if client is not None:
            self._spawn_bg(self._safe_disconnect(client), name="local-bleak-disc")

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
                    put_lru(self._candidates, mac, (rssi, now), limit=128)
            if mac:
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
        kwargs = {"adapter": self.adapter} if self.adapter else {}

        def _cb(device, adv_data) -> None:
            mac = str(getattr(device, "address", "") or "").upper()
            rssi = int(getattr(adv_data, "rssi", -75) or -75)
            svc16: dict[int, bytes] = {}
            for uuid_str, data in (getattr(adv_data, "service_data", None) or {}).items():
                u = uuid_str.lower()
                if u.startswith("0000fe95"):
                    svc16[0xFE95] = bytes(data)
                elif u.startswith("00001828"):
                    svc16[0x1828] = bytes(data)
                elif u.startswith("00001827"):
                    svc16[0x1827] = bytes(data)
            svc_uuids_16: list[int] = []
            for uuid_str in getattr(adv_data, "service_uuids", None) or ():
                u = uuid_str.lower()
                if u.startswith("00001828"):
                    svc_uuids_16.append(0x1828)
                elif u.startswith("00001827"):
                    svc_uuids_16.append(0x1827)
            parsed = ParsedBleAdv(
                mac=mac,
                rssi=rssi,
                local_name=str(getattr(adv_data, "local_name", "") or ""),
                service_data_16=svc16,
                service_uuids_16=tuple(svc_uuids_16),
            )
            self.process_adv(parsed)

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
        self._scanner = scanner
        self._task = asyncio.create_task(self._maintain_gatt(), name="local-bleak-gatt")
        return True

    async def _maintain_gatt(self) -> None:
        from bleak import BleakClient

        while self._running:
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                return
            if self._has_external_gatt is not None and self._has_external_gatt():
                if self._client is not None:
                    client = self._client
                    self._client = None
                    self._connected_mac = ""
                    await self._safe_disconnect(client)
                continue
            if not self.mesh.keys_ready or self.connected:
                continue
            target = self._pick_candidate()
            if not target:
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
