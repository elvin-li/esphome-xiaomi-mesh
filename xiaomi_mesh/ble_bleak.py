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
from collections.abc import Callable

from .mesh_crypto import (
    GATT_PROXY_DATA_IN_UUID,
    GATT_PROXY_DATA_OUT_UUID,
    PROXY_MSG_NETWORK,
    MeshEngine,
    ProxySarAssembler,
    sar_encode,
)
from .mibeacon import ParsedBleAdv

_LOGGER = logging.getLogger(__name__)
_CANDIDATE_TTL_S = 45.0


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
    ) -> None:
        self.mesh = mesh_engine
        self.adapter = adapter.strip()
        self._on_mesh_event = on_mesh_event
        self._on_mibeacon_adv = on_mibeacon_adv
        self._running = False
        self._scanner = None
        self._client = None
        self._connected_mac: str = ""
        self._candidates: OrderedDict[str, tuple[int, float]] = OrderedDict()  # mac -> (rssi, last_seen)
        self._cand_backoff: dict[str, tuple[int, float]] = {}  # mac -> (fails, retry_at)
        self._tx_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None

    @property
    def connected(self) -> bool:
        return bool(self._client is not None and getattr(self._client, "is_connected", False))

    @property
    def connected_mac(self) -> str:
        return self._connected_mac if self.connected else ""

    def reset_network(self) -> None:
        """Clear discovered GATT Proxy candidates and drop active session after key rotation."""
        self._candidates.clear()
        self._cand_backoff.clear()
        client = self._client
        self._client = None
        self._connected_mac = ""
        if client is not None:
            try:
                asyncio.get_running_loop().create_task(self._safe_disconnect(client))
            except RuntimeError:
                pass

    @staticmethod
    async def _safe_disconnect(client) -> None:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass

    def _record_failure(self, mac: str) -> None:
        now = time.monotonic()
        fails, _ = self._cand_backoff.get(mac, (0, 0.0))
        fails += 1
        delay = min(120.0, 5.0 * (2 ** min(fails - 1, 5)))
        self._cand_backoff[mac] = (fails, now + delay)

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
            parsed = ParsedBleAdv(
                mac=mac,
                rssi=rssi,
                local_name=str(getattr(adv_data, "local_name", "") or ""),
                service_data_16=svc16,
            )
            if parsed.mibeacon_raw is not None and self._on_mibeacon_adv is not None:
                try:
                    self._on_mibeacon_adv("local_ble", parsed)
                except Exception:  # noqa: BLE001
                    pass
            if self.mesh.keys_ready and parsed.mesh_proxy_data and mac:
                matched, _ = self.mesh.match_proxy_adv(parsed.mesh_proxy_data)
                if matched:
                    self._candidates[mac] = (rssi, time.monotonic())
                    self._candidates.move_to_end(mac)
                    if len(self._candidates) > 128:
                        self._candidates.popitem(last=False)

        self._scanner = BleakScanner(detection_callback=_cb, **kwargs)
        await self._scanner.start()
        self._task = asyncio.create_task(self._maintain_gatt(), name="local-bleak-gatt")
        return True

    async def _maintain_gatt(self) -> None:
        from bleak import BleakClient

        while self._running:
            try:
                await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                return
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
                await client.connect(timeout=12.0)
                connected = True

                def _on_notify(_sender, data: bytearray, assembler: ProxySarAssembler = sar) -> None:
                    assembled = assembler.feed(bytes(data))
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

                await client.start_notify(GATT_PROXY_DATA_OUT_UUID, _on_notify)
                mtu = int(getattr(client, "mtu_size", 23) or 23)
                async with self._tx_lock:
                    for chunk in self.mesh.build_proxy_set_filter_blacklist(mtu=mtu):
                        await client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False)
                self._client = client
                self._connected_mac = target
                self._cand_backoff.pop(target, None)
                _LOGGER.info("Local BLE GATT Proxy connected to %s", target)
            except asyncio.CancelledError:
                if connected and client is not None:
                    await self._safe_disconnect(client)
                return
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("Local BLE GATT connect to %s failed: %s", target, exc)
                self._record_failure(target)
                if connected and client is not None:
                    await self._safe_disconnect(client)

    async def send_mesh_pdus(self, net_pdus: list[bytes]) -> bool:
        if not net_pdus or not self.connected or self._client is None:
            return False
        async with self._tx_lock:
            client = self._client
            if client is None or not getattr(client, "is_connected", False):
                return False
            try:
                mtu = int(getattr(client, "mtu_size", 23) or 23)
                for net_pdu in net_pdus:
                    for chunk in sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=mtu):
                        await client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False)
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
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        if self._client is not None:
            client = self._client
            self._client = None
            self._connected_mac = ""
            await self._safe_disconnect(client)
        if self._scanner is not None:
            with contextlib.suppress(Exception):
                await self._scanner.stop()
            self._scanner = None
