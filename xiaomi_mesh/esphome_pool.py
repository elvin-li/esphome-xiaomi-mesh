"""Multi-ESPHome Bluetooth Proxy pool, mDNS auto-discovery & Mesh GATT Proxy manager.

Coordinates 1..N ESPHome `bluetooth_proxy` nodes (`:6053`) simultaneously:
  - Streams raw BLE advertisements (`0xFE95`, `0x1828`, `0x2B`, `0x2A`) from every
    ESP32 in the house into a unified deduplicated pipeline.
  - Tracks all Mesh GATT Proxy (`0x1828`) candidates matching our `NetworkID`,
    ranked by RSSI across all ESPHome proxies with available BLE connection slots.
  - Maintains an active GATT Proxy session (`0x2ADD` write / `0x2ADE` notify)
    with encrypted Proxy Configuration Blacklist filter and automatic failover.
  - Supports active `0x2B` ADV-Bearer TX via any ESPHome node running the
    optional `xiaomi_mesh_adv` external component (`send_mesh_pdu` service).
  - Includes lightweight stdlib-only mDNS (`_esphomelib._tcp.local.`) scanner to
    auto-discover ESPHome proxies on the LAN.
"""
from __future__ import annotations

import asyncio
import logging
import socket
import struct
import time
from dataclasses import dataclass, field
from typing import Callable

from .esphome_api import EspHomeApiError, EspHomeProxyClient
from .mesh_crypto import (
    GATT_PROXY_DATA_IN_UUID,
    GATT_PROXY_DATA_OUT_UUID,
    GATT_PROXY_SERVICE_UUID,
    PROXY_MSG_NETWORK,
    MeshEngine,
    sar_encode,
)
from .mibeacon import ParsedBleAdv, mac_int_to_str, mac_str_to_int

_LOGGER = logging.getLogger(__name__)


@dataclass
class ProxyConfig:
    host: str
    port: int = 6053
    noise_psk: str = ""
    name: str = ""
    enabled: bool = True

    @property
    def key(self) -> str:
        return f"{self.host}:{self.port}"


@dataclass
class ProxyCandidate:
    proxy_key: str
    ble_mac: str
    address_type: int
    rssi: int
    last_seen: float
    matched_addr: int | None = None


@dataclass
class ActiveGattSession:
    proxy_key: str
    ble_mac: str
    ble_addr_int: int
    mtu: int
    handle_data_in: int
    handle_data_out: int
    connected_at: float


@dataclass
class DiscoveredEspHome:
    name: str
    host: str
    port: int = 6053
    mac: str = ""
    board: str = ""


def _dns_read_name(pkt: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    jumped = False
    orig_next = offset
    seen: set[int] = set()
    n = len(pkt)
    while offset < n:
        if offset in seen:
            break
        seen.add(offset)
        length = pkt[offset]
        if length == 0:
            offset += 1
            if not jumped:
                orig_next = offset
            break
        if (length & 0xC0) == 0xC0 and offset + 1 < n:
            ptr = ((length & 0x3F) << 8) | pkt[offset + 1]
            if not jumped:
                orig_next = offset + 2
                jumped = True
            offset = ptr
            continue
        offset += 1
        if offset + length > n:
            break
        labels.append(pkt[offset : offset + length].decode("utf-8", errors="replace"))
        offset += length
        if not jumped:
            orig_next = offset
    return ".".join(labels), orig_next


def _build_mdns_ptr_query(service: str = "_esphomelib._tcp.local") -> bytes:
    hdr = struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0)
    qname = b"".join(bytes([len(p)]) + p.encode("ascii") for p in service.strip(".").split(".")) + b"\x00"
    return hdr + qname + struct.pack(">HH", 12, 1)  # PTR, IN


def discover_esphome_mdns(timeout: float = 2.0) -> list[DiscoveredEspHome]:
    """Send a one-shot mDNS PTR query for `_esphomelib._tcp.local.` (pure stdlib)."""
    mcast_grp = "224.0.0.251"
    mcast_port = 5353
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except (AttributeError, OSError):
            pass
        sock.settimeout(0.25)
        sock.sendto(_build_mdns_ptr_query(), (mcast_grp, mcast_port))

        srv_map: dict[str, tuple[str, int]] = {}  # instance -> (target_host, port)
        a_map: dict[str, str] = {}  # target_host -> ipv4
        txt_map: dict[str, dict[str, str]] = {}  # instance -> kv

        deadline = time.monotonic() + max(0.3, min(10.0, timeout))
        while time.monotonic() < deadline:
            try:
                pkt, _addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(pkt) < 12:
                continue
            _tid, _flags, qd, an, ns, ar = struct.unpack_from(">HHHHHH", pkt, 0)
            pos = 12
            for _ in range(qd):
                _, pos = _dns_read_name(pkt, pos)
                pos += 4
            for _ in range(an + ns + ar):
                if pos >= len(pkt):
                    break
                rname, pos = _dns_read_name(pkt, pos)
                if pos + 10 > len(pkt):
                    break
                rtype, _rclass, _ttl, rdlen = struct.unpack_from(">HHIH", pkt, pos)
                pos += 10
                rdata_start = pos
                pos += rdlen
                if pos > len(pkt):
                    break
                rlow = rname.lower()
                if rtype == 33 and rdlen >= 6:  # SRV
                    _prio, _wt, port = struct.unpack_from(">HHH", pkt, rdata_start)
                    target, _ = _dns_read_name(pkt, rdata_start + 6)
                    if "_esphomelib._tcp" in rlow:
                        srv_map[rlow] = (target.lower(), port)
                elif rtype == 1 and rdlen == 4:  # A
                    a_map[rlow] = socket.inet_ntoa(pkt[rdata_start : rdata_start + 4])
                elif rtype == 16:  # TXT
                    if "_esphomelib._tcp" in rlow:
                        kv: dict[str, str] = {}
                        p = rdata_start
                        while p < rdata_start + rdlen:
                            tl = pkt[p]
                            p += 1
                            if p + tl > rdata_start + rdlen:
                                break
                            item = pkt[p : p + tl].decode("utf-8", errors="replace")
                            p += tl
                            if "=" in item:
                                k, v = item.split("=", 1)
                                kv[k.strip().lower()] = v.strip()
                        txt_map[rlow] = kv

        found: dict[str, DiscoveredEspHome] = {}
        for inst, (target, port) in srv_map.items():
            ip = a_map.get(target, target)
            name = inst.split("._esphomelib._tcp")[0]
            kv = txt_map.get(inst, {})
            found[f"{ip}:{port}"] = DiscoveredEspHome(
                name=name,
                host=ip,
                port=port,
                mac=kv.get("mac", ""),
                board=kv.get("board", ""),
            )
        return sorted(found.values(), key=lambda x: x.name)
    except OSError:
        return []
    finally:
        sock.close()


class EspHomeProxyPool:
    """Manages multiple ESPHome proxies, GATT Proxy roaming, and BLE advertisement dispatch."""

    def __init__(
        self,
        mesh_engine: MeshEngine,
        *,
        on_mesh_event: Callable[[dict], None] | None = None,
        on_mibeacon_adv: Callable[[str, ParsedBleAdv], None] | None = None,
        on_raw_adv: Callable[[str, ParsedBleAdv], None] | None = None,
        candidate_ttl_s: float = 45.0,
    ) -> None:
        self.mesh = mesh_engine
        self._on_mesh_event = on_mesh_event
        self._on_mibeacon_adv = on_mibeacon_adv
        self._on_raw_adv = on_raw_adv
        self._candidate_ttl_s = candidate_ttl_s

        self._configs: dict[str, ProxyConfig] = {}
        self._clients: dict[str, EspHomeProxyClient] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._candidates: dict[tuple[str, str], ProxyCandidate] = {}  # (proxy_key, ble_mac) -> candidate
        self._session: ActiveGattSession | None = None
        self._connect_lock = asyncio.Lock()
        self._running = False
        self._manager_task: asyncio.Task | None = None
        self._tx_lock = asyncio.Lock()

        # Stats
        self.adv_total: int = 0
        self.mibeacon_total: int = 0
        self.mesh_adv_total: int = 0
        self.mesh_gatt_rx_total: int = 0
        self.mesh_tx_total: int = 0

    @property
    def active_session(self) -> ActiveGattSession | None:
        return self._session

    def set_proxies(self, proxies: list[ProxyConfig]) -> None:
        """Replace configured proxies; starts/stops connection loops if running."""
        new_map = {p.key: p for p in proxies if p.enabled and p.host}
        removed = set(self._configs.keys()) - set(new_map.keys())
        self._configs = new_map

        if not self._running:
            return
        for key in removed:
            self._stop_proxy_task(key)
        for key, cfg in new_map.items():
            if key not in self._tasks or self._tasks[key].done():
                self._tasks[key] = asyncio.create_task(
                    self._proxy_runner(cfg), name=f"proxy-run-{key}"
                )

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        for key, cfg in list(self._configs.items()):
            self._tasks[key] = asyncio.create_task(
                self._proxy_runner(cfg), name=f"proxy-run-{key}"
            )
        self._manager_task = asyncio.create_task(self._gatt_manager_loop(), name="mesh-gatt-mgr")

    async def stop(self) -> None:
        self._running = False
        if self._manager_task is not None:
            self._manager_task.cancel()
            try:
                await self._manager_task
            except (asyncio.CancelledError, Exception):
                pass
            self._manager_task = None
        for key in list(self._tasks.keys()):
            self._stop_proxy_task(key)
        for client in list(self._clients.values()):
            await client.close()
        self._clients.clear()
        self._session = None

    def _stop_proxy_task(self, key: str) -> None:
        task = self._tasks.pop(key, None)
        if task is not None and not task.done():
            task.cancel()
        client = self._clients.pop(key, None)
        if client is not None:
            asyncio.create_task(client.close())
        if self._session is not None and self._session.proxy_key == key:
            self._session = None

    async def _proxy_runner(self, cfg: ProxyConfig) -> None:
        backoff = 1.5
        while self._running and cfg.key in self._configs:
            client = EspHomeProxyClient(
                cfg.host,
                cfg.port,
                noise_psk=cfg.noise_psk,
                name=cfg.name or cfg.key,
                on_raw_adv=lambda _pname, adv, k=cfg.key: self._handle_raw_adv(k, adv),
                on_gatt_notify=lambda _pname, addr, handle, data, k=cfg.key: self._handle_gatt_notify(k, addr, handle, data),
                on_disconnect=lambda _pname, reason, k=cfg.key: self._handle_proxy_disconnect(k, reason),
            )
            self._clients[cfg.key] = client
            try:
                await client.connect(timeout=10.0)
                await client.subscribe_bluetooth()
                backoff = 1.5
                _LOGGER.info("Connected to ESPHome proxy %s (%s)", client.name, cfg.key)
                while self._running and client.connected and cfg.key in self._configs:
                    await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                await client.close()
                return
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("ESPHome proxy %s error: %s", cfg.key, exc)
                await client.close()
            if self._session is not None and self._session.proxy_key == cfg.key:
                self._session = None
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 1.8)

    def _handle_proxy_disconnect(self, proxy_key: str, _reason: str) -> None:
        if self._session is not None and self._session.proxy_key == proxy_key:
            self._session = None

    def _handle_raw_adv(self, proxy_key: str, adv: ParsedBleAdv) -> None:
        now = time.monotonic()
        self.adv_total += 1

        if self._on_raw_adv is not None:
            try:
                self._on_raw_adv(proxy_key, adv)
            except Exception:  # noqa: BLE001
                pass

        # 1. Passive AD Type 0x2A Secure Network Beacon -> track IV index
        if self.mesh.keys_ready and adv.mesh_beacons:
            for beacon in adv.mesh_beacons:
                self.mesh.ingest_adv_beacon(beacon)

        # 2. Passive AD Type 0x2B Mesh Message -> instant decryption across ALL ESP32 proxies!
        if self.mesh.keys_ready and adv.mesh_pdus:
            for net_pdu in adv.mesh_pdus:
                events = self.mesh.ingest_adv_mesh_pdu(net_pdu)
                for evt in events:
                    self.mesh_adv_total += 1
                    self._emit_mesh_event(evt, proxy_key)

        # 3. 0x1828 GATT Proxy Service Data -> track candidates for active Mesh connection
        if self.mesh.keys_ready and adv.mesh_proxy_data:
            matched, matched_addr = self.mesh.match_proxy_adv(adv.mesh_proxy_data)
            if matched:
                self._candidates[(proxy_key, adv.mac)] = ProxyCandidate(
                    proxy_key=proxy_key,
                    ble_mac=adv.mac,
                    address_type=adv.address_type,
                    rssi=adv.rssi,
                    last_seen=now,
                    matched_addr=matched_addr,
                )

        # 4. 0xFE95 Xiaomi MiBeacon advertisement
        if adv.mibeacon_raw is not None:
            self.mibeacon_total += 1
            if self._on_mibeacon_adv is not None:
                try:
                    self._on_mibeacon_adv(proxy_key, adv)
                except Exception:  # noqa: BLE001
                    pass

    def _handle_gatt_notify(self, proxy_key: str, addr: int, handle: int, data: bytes) -> None:
        sess = self._session
        if sess is None or sess.proxy_key != proxy_key or sess.ble_addr_int != addr:
            return
        if handle == 0 and not data:
            # Peripheral disconnected
            _LOGGER.info("Mesh GATT Proxy %s disconnected from %s", sess.ble_mac, proxy_key)
            self._session = None
            return
        if handle != sess.handle_data_out or not data:
            return
        events = self.mesh.ingest_proxy_chunk(data)
        for evt in events:
            self.mesh_gatt_rx_total += 1
            self._emit_mesh_event(evt, proxy_key)

    def _emit_mesh_event(self, evt: dict, proxy_key: str) -> None:
        evt["proxy"] = proxy_key
        if self._on_mesh_event is not None:
            try:
                self._on_mesh_event(evt)
            except Exception:  # noqa: BLE001
                pass

    def select_best_candidate(self, now: float | None = None) -> ProxyCandidate | None:
        """Select the strongest-RSSI fresh `0x1828` candidate on an online proxy with free slots."""
        t = time.monotonic() if now is None else now
        cutoff = t - self._candidate_ttl_s
        fresh: list[ProxyCandidate] = []
        for k, cand in list(self._candidates.items()):
            if cand.last_seen < cutoff:
                self._candidates.pop(k, None)
                continue
            client = self._clients.get(cand.proxy_key)
            if client is not None and client.connected and client.connections_free > 0:
                fresh.append(cand)
        if not fresh:
            return None
        fresh.sort(key=lambda c: c.rssi, reverse=True)
        return fresh[0]

    async def _gatt_manager_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(1.5)
                if not self.mesh.keys_ready:
                    continue
                if self._session is not None:
                    client = self._clients.get(self._session.proxy_key)
                    if client is None or not client.connected:
                        self._session = None
                    else:
                        continue
                cand = self.select_best_candidate()
                if cand is not None:
                    await self.connect_gatt_candidate(cand)
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("GATT manager loop error: %s", exc)

    async def connect_gatt_candidate(self, cand: ProxyCandidate) -> bool:
        """Establish SIG Mesh GATT Proxy (`0x1828`) session through an ESPHome proxy."""
        async with self._connect_lock:
            client = self._clients.get(cand.proxy_key)
            if client is None or not client.connected:
                return False
            addr_int = mac_str_to_int(cand.ble_mac)
            try:
                mtu = await client.ble_connect(addr_int, address_type=cand.address_type, timeout=15.0)
                services = await client.ble_get_services(addr_int, timeout=10.0)
                h_in = 0
                h_out = 0
                for svc in services:
                    if svc.uuid.lower() == GATT_PROXY_SERVICE_UUID:
                        for ch in svc.characteristics:
                            u = ch.uuid.lower()
                            if u == GATT_PROXY_DATA_IN_UUID:
                                h_in = ch.handle
                            elif u == GATT_PROXY_DATA_OUT_UUID:
                                h_out = ch.handle
                if not h_in or not h_out:
                    await client.ble_disconnect(addr_int)
                    return False

                self._session = ActiveGattSession(
                    proxy_key=cand.proxy_key,
                    ble_mac=cand.ble_mac,
                    ble_addr_int=addr_int,
                    mtu=max(23, mtu),
                    handle_data_in=h_in,
                    handle_data_out=h_out,
                    connected_at=time.monotonic(),
                )
                await client.ble_start_notify(addr_int, h_out, enable=True, timeout=6.0)
                # Send Proxy Config Blacklist filter so the Mesh Proxy relays all Mesh traffic
                for chunk in self.mesh.build_proxy_set_filter_blacklist(mtu=self._session.mtu):
                    await client.ble_write_gatt(addr_int, h_in, chunk, response=False)
                _LOGGER.info(
                    "Mesh GATT Proxy ready via %s -> %s (RSSI %d dBm, MTU %d)",
                    cand.proxy_key,
                    cand.ble_mac,
                    cand.rssi,
                    self._session.mtu,
                )
                return True
            except (EspHomeApiError, asyncio.TimeoutError, Exception) as exc:  # noqa: BLE001
                _LOGGER.debug("GATT Proxy connect failed (%s -> %s): %s", cand.proxy_key, cand.ble_mac, exc)
                self._session = None
                try:
                    await client.ble_disconnect(addr_int)
                except Exception:  # noqa: BLE001
                    pass
                return False

    async def send_mesh_pdus(self, net_pdus: list[bytes], *, prefer_adv_fallback: bool = True) -> bool:
        """Transmit encrypted Mesh Network PDUs via GATT Proxy `0x2ADD` or optional `0x2B` ADV TX."""
        if not net_pdus:
            return False
        async with self._tx_lock:
            sess = self._session
            if sess is not None:
                client = self._clients.get(sess.proxy_key)
                if client is not None and client.connected:
                    try:
                        for net_pdu in net_pdus:
                            for chunk in sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=sess.mtu):
                                await client.ble_write_gatt(
                                    sess.ble_addr_int,
                                    sess.handle_data_in,
                                    chunk,
                                    response=False,
                                )
                        self.mesh_tx_total += len(net_pdus)
                        return True
                    except Exception as exc:  # noqa: BLE001
                        _LOGGER.warning("GATT Proxy write failed: %s", exc)
                        self._session = None

            # Fallback: use any connected ESPHome proxy with optional `xiaomi_mesh_adv` (`0x2B` ADV TX)
            if prefer_adv_fallback:
                sent_any = False
                for client in list(self._clients.values()):
                    if client.connected and client.supports_adv_tx:
                        for net_pdu in net_pdus:
                            if await client.send_adv_mesh_pdu(net_pdu):
                                sent_any = True
                if sent_any:
                    self.mesh_tx_total += len(net_pdus)
                    return True
            return False

    def snapshot(self) -> dict:
        """Public diagnostics snapshot (never contains Noise PSKs or Mesh keys)."""
        proxies_out = []
        for key, cfg in self._configs.items():
            client = self._clients.get(key)
            proxies_out.append(
                {
                    "key": key,
                    "name": client.name if client else (cfg.name or key),
                    "host": cfg.host,
                    "port": cfg.port,
                    "encrypted": bool(cfg.noise_psk),
                    "connected": bool(client and client.connected),
                    "connections_free": client.connections_free if client else 0,
                    "connections_limit": client.connections_limit if client else 0,
                    "supports_adv_tx": bool(client and client.supports_adv_tx),
                    "adv_count": client.adv_count if client else 0,
                    "esphome_version": client.device_info.esphome_version if client else "",
                    "last_error": client.last_error if client else "",
                }
            )
        sess = self._session
        return {
            "proxies": proxies_out,
            "gatt_session": (
                {
                    "proxy": sess.proxy_key,
                    "ble_mac": sess.ble_mac,
                    "mtu": sess.mtu,
                    "uptime_s": round(time.monotonic() - sess.connected_at, 1),
                }
                if sess is not None
                else None
            ),
            "candidates": len(self._candidates),
            "stats": {
                "adv_total": self.adv_total,
                "mibeacon_total": self.mibeacon_total,
                "mesh_adv_rx": self.mesh_adv_total,
                "mesh_gatt_rx": self.mesh_gatt_rx_total,
                "mesh_tx": self.mesh_tx_total,
            },
        }
