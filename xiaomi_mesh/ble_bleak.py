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
from .mibeacon import ParsedBleAdv

_LOGGER = logging.getLogger(__name__)
_CANDIDATE_TTL_S = 45.0
_MAX_BACKOFF_ENTRIES = 256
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

    def reset_network(self) -> None:
        """Clear discovered GATT Proxy candidates and drop active session after key rotation."""
        self._candidates.clear()
        self._cand_backoff.clear()
        client = self._client
        self._client = None
        self._connected_mac = ""
        if client is not None:
            self._spawn_bg(self._safe_disconnect(client), name="local-bleak-disc")

    @staticmethod
    async def _safe_disconnect(client) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(client.disconnect(), timeout=_DISCONNECT_TIMEOUT_S)

    def _record_failure(self, mac: str) -> None:
        now = time.monotonic()
        fails, _ = self._cand_backoff.get(mac, (0, 0.0))
        fails += 1
        self._cand_backoff[mac] = (fails, now + ConnectionBackoff.cand_delay(fails))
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
                    put_lru(self._candidates, mac, (rssi, time.monotonic()), limit=128)

        scanner = BleakScanner(detection_callback=_cb, **kwargs)
        try:
            await scanner.start()
        except Exception:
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
                self._cand_backoff.pop(target, None)
                _LOGGER.info("Local BLE GATT Proxy connected to %s", target)
            except asyncio.CancelledError:
                if connected and client is not None:
                    with contextlib.suppress(BaseException):
                        await finish_cleanup(self._safe_disconnect(client), grace=3.0)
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
