"""Optional local BlueZ / CoreBluetooth adapter backend via `bleak`.

Allows users with a local USB Bluetooth dongle, Raspberry Pi, or macOS host
to scan `0xFE95` / `0x1828` and connect to a Xiaomi Mesh GATT Proxy (`0x1828`)
directly — either standalone without ESP32s or alongside ESPHome proxies.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable

from .mesh_crypto import (
    GATT_PROXY_DATA_IN_UUID,
    GATT_PROXY_DATA_OUT_UUID,
    PROXY_MSG_NETWORK,
    MeshEngine,
    sar_encode,
)
from .mibeacon import ParsedBleAdv

_LOGGER = logging.getLogger(__name__)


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
        self._best_mac: str = ""
        self._best_rssi: int = -127
        self._task: asyncio.Task | None = None

    @property
    def connected(self) -> bool:
        return bool(self._client is not None and getattr(self._client, "is_connected", False))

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
                self._on_mibeacon_adv("local_ble", parsed)
            if self.mesh.keys_ready and parsed.mesh_proxy_data:
                matched, _ = self.mesh.match_proxy_adv(parsed.mesh_proxy_data)
                if matched and rssi >= self._best_rssi:
                    self._best_mac = mac
                    self._best_rssi = rssi

        self._scanner = BleakScanner(detection_callback=_cb, **kwargs)
        await self._scanner.start()
        self._task = asyncio.create_task(self._maintain_gatt(), name="local-bleak-gatt")
        return True

    async def _maintain_gatt(self) -> None:
        from bleak import BleakClient

        while self._running:
            await asyncio.sleep(2.0)
            if not self.mesh.keys_ready or self.connected or not self._best_mac:
                continue
            target = self._best_mac
            try:
                kwargs = {"adapter": self.adapter} if self.adapter else {}
                client = BleakClient(target, **kwargs)
                await client.connect(timeout=12.0)

                def _on_notify(_sender, data: bytearray) -> None:
                    for evt in self.mesh.ingest_proxy_chunk(bytes(data)):
                        evt["proxy"] = "local_ble"
                        if self._on_mesh_event is not None:
                            self._on_mesh_event(evt)

                await client.start_notify(GATT_PROXY_DATA_OUT_UUID, _on_notify)
                mtu = int(getattr(client, "mtu_size", 23) or 23)
                for chunk in self.mesh.build_proxy_set_filter_blacklist(mtu=mtu):
                    await client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False)
                self._client = client
                _LOGGER.info("Local BLE GATT Proxy connected to %s", target)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("Local BLE GATT connect to %s failed: %s", target, exc)
                self._best_rssi = -127

    async def send_mesh_pdus(self, net_pdus: list[bytes]) -> bool:
        if not self.connected or self._client is None:
            return False
        try:
            mtu = int(getattr(self._client, "mtu_size", 23) or 23)
            for net_pdu in net_pdus:
                for chunk in sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=mtu):
                    await self._client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False)
            return True
        except Exception:  # noqa: BLE001
            return False

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            self._client = None
        if self._scanner is not None:
            try:
                await self._scanner.stop()
            except Exception:  # noqa: BLE001
                pass
            self._scanner = None
