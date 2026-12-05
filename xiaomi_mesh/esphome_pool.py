"""Multi-ESPHome Bluetooth Proxy pool, mDNS auto-discovery & Mesh GATT Proxy manager.

Coordinates 1..N ESPHome `bluetooth_proxy` nodes (`:6053`) simultaneously:
  - Streams raw BLE advertisements (`0xFE95`, `0x1828`, `0x2A`, `0x2B`) from every
    ESP32 in the house into a unified deduplicated pipeline.
  - Tracks all Mesh GATT Proxy (`0x1828`) candidates matching our `NetworkID`,
    ranked by RSSI across all ESPHome proxies with available BLE connection slots.
  - Maintains an active GATT Proxy session (`0x2ADD` write / `0x2ADE` notify)
    with encrypted Proxy Configuration Blacklist filter and automatic failover.
  - Supports active `0x2A` ADV-Bearer TX via any ESPHome node running the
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

try:
    from .esphome_api import EspHomeApiError, EspHomeProxyClient
    from .mesh_crypto import (
        GATT_PROV_DATA_IN_UUID,
        GATT_PROV_DATA_OUT_UUID,
        GATT_PROV_SERVICE_UUID,
        GATT_PROXY_DATA_IN_UUID,
        GATT_PROXY_DATA_OUT_UUID,
        GATT_PROXY_SERVICE_UUID,
        PROXY_MSG_NETWORK,
        PROXY_MSG_PROV,
        MeshEngine,
        ProxySarAssembler,
        sar_encode,
    )
    from .mesh_provisioner import (
        PbGattProvisioner,
        ProvisioningError,
        ProvisioningResult,
        frame_prov_pdu,
        make_prov_sar_assembler,
    )
    from .mibeacon import ParsedBleAdv, mac_int_to_str, mac_str_to_int, parse_mibeacon
except ImportError:
    from ._esphome_api import EspHomeApiError, EspHomeProxyClient
    from ._mesh_crypto import (
        GATT_PROV_DATA_IN_UUID,
        GATT_PROV_DATA_OUT_UUID,
        GATT_PROV_SERVICE_UUID,
        GATT_PROXY_DATA_IN_UUID,
        GATT_PROXY_DATA_OUT_UUID,
        GATT_PROXY_SERVICE_UUID,
        PROXY_MSG_NETWORK,
        PROXY_MSG_PROV,
        MeshEngine,
        ProxySarAssembler,
        sar_encode,
    )
    from ._mesh_provisioner import (
        PbGattProvisioner,
        ProvisioningError,
        ProvisioningResult,
        frame_prov_pdu,
        make_prov_sar_assembler,
    )
    from ._mibeacon import ParsedBleAdv, mac_int_to_str, mac_str_to_int, parse_mibeacon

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
    sar: ProxySarAssembler = field(default_factory=ProxySarAssembler)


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
        on_gatt_connected: Callable[[ActiveGattSession], None] | None = None,
        on_gatt_disconnected: Callable[[], None] | None = None,
        external_gatt_active: Callable[[], bool] | None = None,
        candidate_ttl_s: float = 45.0,
        nearby_ttl_s: float = 120.0,
    ) -> None:
        self.mesh = mesh_engine
        self._on_mesh_event = on_mesh_event
        self._on_mibeacon_adv = on_mibeacon_adv
        self._on_raw_adv = on_raw_adv
        self._on_gatt_connected = on_gatt_connected
        self._on_gatt_disconnected = on_gatt_disconnected
        self._external_gatt_active = external_gatt_active
        self._candidate_ttl_s = candidate_ttl_s
        self._nearby_ttl_s = nearby_ttl_s

        self._configs: dict[str, ProxyConfig] = {}
        self._clients: dict[str, EspHomeProxyClient] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._candidates: dict[tuple[str, str], ProxyCandidate] = {}  # (proxy_key, ble_mac) -> candidate
        self._cand_backoff: dict[tuple[str, str], tuple[int, float]] = {}  # (proxy_key, ble_mac) -> (fails, retry_at)
        self._session: ActiveGattSession | None = None
        self._connect_lock = asyncio.Lock()
        self._prov_lock = asyncio.Lock()
        self._provisioning = False
        self._prov_hook: tuple[str, int, int, asyncio.Queue[bytes], ProxySarAssembler] | None = None
        self._event_waiters: list[tuple[str, int, asyncio.Future[dict]]] = []
        self._running = False
        self._manager_task: asyncio.Task | None = None
        self._tx_lock = asyncio.Lock()

        # Live nearby BLE / Mesh discovery & diagnostics (bounded to 128 entries each)
        self._nearby_proxies: dict[str, dict] = {}
        self._nearby_unprov_sig: dict[str, dict] = {}
        self._nearby_unprov_xiaomi: dict[str, dict] = {}
        self._nearby_mibeacon: dict[str, dict] = {}
        # Track highest-TTL direct 0x2A originator MAC per Mesh src address: src -> (ttl, mac, last_seen)
        self._src_best_ttl: dict[int, tuple[int, str, float]] = {}

        # Stats & diagnostics
        self.adv_total: int = 0
        self.mibeacon_total: int = 0
        self.mesh_adv_total: int = 0
        self.mesh_gatt_rx_total: int = 0
        self.mesh_tx_total: int = 0
        self.last_gatt_error: str = ""

    @property
    def active_session(self) -> ActiveGattSession | None:
        return self._session

    def set_proxies(self, proxies: list[ProxyConfig]) -> None:
        """Replace configured proxies; starts/stops/restarts connection loops if running."""
        old_map = self._configs
        new_map = {p.key: p for p in proxies if p.enabled and p.host}
        removed = set(old_map.keys()) - set(new_map.keys())
        modified = {
            k
            for k, cfg in new_map.items()
            if k in old_map and (old_map[k].noise_psk != cfg.noise_psk or old_map[k].name != cfg.name)
        }
        self._configs = new_map

        if not self._running:
            return
        for key in removed | modified:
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
        tasks: list[asyncio.Task] = []
        if self._manager_task is not None:
            self._manager_task.cancel()
            tasks.append(self._manager_task)
            self._manager_task = None
        for key in list(self._tasks.keys()):
            t = self._tasks.pop(key, None)
            if t is not None and not t.done():
                t.cancel()
                tasks.append(t)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        clients = list(self._clients.values())
        self._clients.clear()
        if clients:
            await asyncio.gather(*(c.close() for c in clients), return_exceptions=True)
        self._session = None

    def _stop_proxy_task(self, key: str) -> None:
        task = self._tasks.pop(key, None)
        if task is not None and not task.done():
            task.cancel()
        client = self._clients.pop(key, None)
        if client is not None:
            try:
                asyncio.get_running_loop().create_task(client.close())
            except RuntimeError:
                pass
        if self._session is not None and self._session.proxy_key == key:
            self._session = None

    async def _proxy_runner(self, cfg: ProxyConfig) -> None:
        backoff = 1.5
        while self._running and self._configs.get(cfg.key) is cfg:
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
                while self._running and client.connected and self._configs.get(cfg.key) is cfg:
                    await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("ESPHome proxy %s error: %s", cfg.key, exc)
            finally:
                if self._clients.get(cfg.key) is client:
                    self._clients.pop(cfg.key, None)
                if self._session is not None and self._session.proxy_key == cfg.key:
                    self._session = None
                try:
                    await client.close()
                except Exception:  # noqa: BLE001
                    pass
            if not self._running or self._configs.get(cfg.key) is not cfg:
                return
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 1.8)

    def _handle_proxy_disconnect(self, proxy_key: str, _reason: str) -> None:
        if self._session is not None and self._session.proxy_key == proxy_key:
            self._session = None

    @staticmethod
    def _cap_dict(store: dict[str, dict], limit: int = 128) -> None:
        if len(store) > limit:
            oldest = sorted(store.items(), key=lambda kv: float(kv[1].get("last_seen", 0.0)))
            for k, _ in oldest[: len(store) - limit]:
                store.pop(k, None)

    def recheck_nearby_network_matches(self) -> None:
        """Re-evaluate nearby `0x1828` nodes after NetKey/AppKey changes."""
        now = time.monotonic()
        self._candidates.clear()
        self._cand_backoff.clear()
        self._src_best_ttl.clear()
        old_sess = self._session
        self._session = None
        if old_sess is not None:
            client = self._clients.get(old_sess.proxy_key)
            if client is not None and client.connected:
                try:
                    asyncio.get_running_loop().create_task(client.ble_disconnect(old_sess.ble_addr_int))
                except RuntimeError:
                    pass
        for mac, rec in list(self._nearby_proxies.items()):
            raw_svc = rec.get("_raw_svc")
            if isinstance(raw_svc, bytes) and self.mesh.keys_ready:
                matched, matched_addr = self.mesh.match_proxy_adv(raw_svc)
            else:
                matched, matched_addr = False, None
            rec["matches_network"] = bool(matched)
            rec["matched_addr"] = matched_addr
            if matched and now - float(rec.get("last_seen", 0.0)) <= self._candidate_ttl_s:
                pk = str(rec.get("proxy") or "")
                if pk:
                    self._candidates[(pk, mac)] = ProxyCandidate(
                        proxy_key=pk,
                        ble_mac=mac,
                        address_type=int(rec.get("address_type", 0)),
                        rssi=int(rec.get("rssi", -75)),
                        last_seen=float(rec.get("last_seen", now)),
                        matched_addr=matched_addr,
                    )

    def recheck_node_identity_matches(self) -> int:
        """Re-check nearby `0x1828` Node Identity ads after new `src` addresses are discovered."""
        if not self.mesh.keys_ready:
            return 0
        now = time.monotonic()
        newly_matched = 0
        for mac, rec in list(self._nearby_proxies.items()):
            if rec.get("matches_network"):
                continue
            raw_svc = rec.get("_raw_svc")
            if not isinstance(raw_svc, bytes) or not raw_svc or raw_svc[0] != 0x01:
                continue
            matched, matched_addr = self.mesh.match_proxy_adv(raw_svc)
            if matched:
                rec["matches_network"] = True
                rec["matched_addr"] = matched_addr
                newly_matched += 1
                if matched_addr is not None:
                    entry = self.mesh.addr_to_dev.get(matched_addr)
                    if entry is not None and not entry[0].mac and mac not in self.mesh.devices_by_mac:
                        entry[0].mac = mac
                        self.mesh.devices_by_mac[mac] = entry[0]
                if now - float(rec.get("last_seen", 0.0)) <= self._candidate_ttl_s:
                    pk = str(rec.get("proxy") or "")
                    if pk:
                        self._candidates[(pk, mac)] = ProxyCandidate(
                            proxy_key=pk,
                            ble_mac=mac,
                            address_type=int(rec.get("address_type", 0)),
                            rssi=int(rec.get("rssi", -75)),
                            last_seen=float(rec.get("last_seen", now)),
                            matched_addr=matched_addr,
                        )
        return newly_matched

    def _handle_raw_adv(self, proxy_key: str, adv: ParsedBleAdv) -> None:
        now = time.monotonic()
        self.adv_total += 1

        if self._on_raw_adv is not None:
            try:
                self._on_raw_adv(proxy_key, adv)
            except Exception:  # noqa: BLE001
                pass

        # 1. Passive AD Type 0x2B Secure Network Beacon -> track IV index
        if self.mesh.keys_ready and adv.mesh_beacons:
            for beacon in adv.mesh_beacons:
                prev_iv = self.mesh.iv_index
                info = self.mesh.ingest_adv_beacon(beacon)
                if info is not None and self.mesh.iv_index != prev_iv:
                    self._emit_mesh_event({"kind": "mesh_beacon", "iv_index": self.mesh.iv_index}, proxy_key)

        # 2. Passive AD Type 0x2A Mesh Message -> instant decryption across ALL ESP32 proxies!
        if self.mesh.keys_ready and adv.mesh_pdus:
            for net_pdu in adv.mesh_pdus:
                events = self.mesh.ingest_adv_mesh_pdu(net_pdu)
                for evt in events:
                    self.mesh_adv_total += 1
                    src = evt.get("src")
                    ttl = int(evt.get("ttl", 0))
                    if isinstance(src, int):
                        prev_t = self._src_best_ttl.get(src)
                        if prev_t is None or (now - prev_t[2] > 600.0) or ttl >= prev_t[0]:
                            self._src_best_ttl[src] = (ttl, adv.mac, now)
                            if len(self._src_best_ttl) > 512:
                                cutoff_ttl = now - 600.0
                                for sk in [k for k, v in self._src_best_ttl.items() if v[2] < cutoff_ttl]:
                                    self._src_best_ttl.pop(sk, None)
                                if len(self._src_best_ttl) > 512:
                                    oldest_sk = min(self._src_best_ttl.items(), key=lambda kv: kv[1][2])[0]
                                    self._src_best_ttl.pop(oldest_sk, None)
                            evt["adv_mac"] = adv.mac
                            evt["adv_rssi"] = adv.rssi
                    self._emit_mesh_event(evt, proxy_key)

        # 3. 0x1828 GATT Proxy Service Data (or Service UUID) -> record ALL nearby proxies & match our NetworkID
        if adv.mesh_proxy_data or (0x1828 in adv.service_uuids_16):
            raw_svc = adv.mesh_proxy_data or b""
            matched, matched_addr = (
                self.mesh.match_proxy_adv(raw_svc) if (self.mesh.keys_ready and raw_svc) else (False, None)
            )
            if matched and matched_addr is not None:
                entry = self.mesh.addr_to_dev.get(matched_addr)
                if entry is not None and not entry[0].mac and adv.mac not in self.mesh.devices_by_mac:
                    entry[0].mac = adv.mac
                    self.mesh.devices_by_mac[adv.mac] = entry[0]
            prev = self._nearby_proxies.get(adv.mac)
            keep_proxy = proxy_key
            keep_rssi = adv.rssi
            if prev is not None and (now - float(prev.get("last_seen", 0.0)) < 15.0) and int(prev.get("rssi", -127)) > adv.rssi:
                prev_pk = str(prev.get("proxy") or "")
                prev_cl = self._clients.get(prev_pk) if prev_pk else None
                if prev_cl is not None and prev_cl.connected:
                    keep_proxy = prev_pk
                    keep_rssi = int(prev.get("rssi", adv.rssi))
            prev_raw = prev.get("_raw_svc") if prev else None
            eff_raw = raw_svc or (prev_raw if isinstance(prev_raw, bytes) else b"")
            if not raw_svc and prev is not None:
                matched = bool(prev.get("matches_network"))
                matched_addr = prev.get("matched_addr")
            self._nearby_proxies[adv.mac] = {
                "mac": adv.mac,
                "proxy": keep_proxy,
                "rssi": keep_rssi,
                "address_type": adv.address_type,
                "id_type": adv.mesh_proxy_id_type if adv.mesh_proxy_id_type is not None else (prev.get("id_type") if prev else None),
                "network_id": adv.mesh_proxy_network_id or (str(prev.get("network_id") or "") if prev else ""),
                "matches_network": bool(matched),
                "matched_addr": matched_addr,
                "last_seen": now,
                "_raw_svc": eff_raw,
            }
            self._cap_dict(self._nearby_proxies)
            if matched:
                self._candidates[(proxy_key, adv.mac)] = ProxyCandidate(
                    proxy_key=proxy_key,
                    ble_mac=adv.mac,
                    address_type=adv.address_type,
                    rssi=adv.rssi,
                    last_seen=now,
                    matched_addr=matched_addr,
                )
                if len(self._candidates) > 256:
                    cutoff_c = now - self._candidate_ttl_s
                    for ck in [k for k, v in self._candidates.items() if v.last_seen < cutoff_c]:
                        self._candidates.pop(ck, None)

        # 4. 0x1827 PB-GATT / 0x2A Unprovisioned Standard SIG Mesh device
        if adv.is_sig_unprovisioned:
            prev_u = self._nearby_unprov_sig.get(adv.mac)
            keep_proxy = proxy_key
            keep_rssi = adv.rssi
            if prev_u is not None and (now - float(prev_u.get("last_seen", 0.0)) < 15.0) and int(prev_u.get("rssi", -127)) > adv.rssi:
                prev_pk = str(prev_u.get("proxy") or "")
                prev_cl = self._clients.get(prev_pk) if prev_pk else None
                if prev_cl is not None and prev_cl.connected:
                    keep_proxy = prev_pk
                    keep_rssi = int(prev_u.get("rssi", adv.rssi))
            self._nearby_unprov_sig[adv.mac] = {
                "mac": adv.mac,
                "proxy": keep_proxy,
                "rssi": keep_rssi,
                "address_type": adv.address_type,
                "uuid": adv.mesh_prov_uuid or (str(prev_u.get("uuid") or "") if prev_u else ""),
                "local_name": adv.local_name or (str(prev_u.get("local_name") or "") if prev_u else ""),
                "last_seen": now,
            }
            self._cap_dict(self._nearby_unprov_sig)

        # 5. 0xFE95 Xiaomi MiBeacon / Unprovisioned Xiaomi Mesh advertisement
        if adv.mibeacon_raw is not None:
            self.mibeacon_total += 1
            frame = parse_mibeacon(adv.mibeacon_raw, rssi=adv.rssi, fallback_mac=adv.mac)
            if frame is not None:
                if frame.is_mesh and frame.is_unprov:
                    self._nearby_unprov_xiaomi[frame.mac] = {
                        "mac": frame.mac,
                        "proxy": proxy_key,
                        "rssi": adv.rssi,
                        "pdid": frame.pdid,
                        "mesh_ver": frame.mesh_ver,
                        "pb_type": frame.pb_type,
                        "local_name": adv.local_name,
                        "last_seen": now,
                    }
                    self._cap_dict(self._nearby_unprov_xiaomi)
                else:
                    self._nearby_mibeacon[frame.mac] = {
                        "mac": frame.mac,
                        "proxy": proxy_key,
                        "rssi": adv.rssi,
                        "pdid": frame.pdid,
                        "version": frame.version,
                        "encrypted": frame.is_encrypted,
                        "has_object": frame.has_object,
                        "local_name": adv.local_name,
                        "last_seen": now,
                    }
                    self._cap_dict(self._nearby_mibeacon)
            if self._on_mibeacon_adv is not None:
                try:
                    self._on_mibeacon_adv(proxy_key, adv)
                except Exception:  # noqa: BLE001
                    pass

    def _handle_gatt_notify(self, proxy_key: str, addr: int, handle: int, data: bytes) -> None:
        # 1. Check active PB-GATT provisioning hook first
        hook = self._prov_hook
        if hook is not None and hook[0] == proxy_key and hook[1] == addr:
            _pk, _addr, h_out, q, asm = hook
            if handle == 0 and not data:
                try:
                    q.put_nowait(b"")  # signal disconnect
                except asyncio.QueueFull:
                    pass
                return
            if handle == h_out and data:
                assembled = asm.feed(data)
                if assembled is not None and assembled[0] == PROXY_MSG_PROV:
                    try:
                        q.put_nowait(assembled[1])
                    except asyncio.QueueFull:
                        pass
                return

        # 2. Active 0x1828 Mesh GATT Proxy session
        sess = self._session
        if sess is None or sess.proxy_key != proxy_key or sess.ble_addr_int != addr:
            return
        if handle == 0 and not data:
            # Peripheral disconnected
            _LOGGER.info("Mesh GATT Proxy %s disconnected from %s", sess.ble_mac, proxy_key)
            self._session = None
            self._notify_gatt_disconnected()
            return
        if handle != sess.handle_data_out or not data:
            return
        assembled = sess.sar.feed(data)
        if assembled is None:
            return
        mtype, payload = assembled
        events = self.mesh.ingest_proxy_pdu(mtype, payload)
        for evt in events:
            self.mesh_gatt_rx_total += 1
            self._emit_mesh_event(evt, proxy_key)

    def _emit_mesh_event(self, evt: dict, proxy_key: str) -> None:
        evt["proxy"] = proxy_key
        kind = str(evt.get("kind") or "")
        src = evt.get("src")
        if self._event_waiters:
            remaining: list[tuple[str, int, asyncio.Future[dict]]] = []
            for w_kind, w_src, fut in self._event_waiters:
                if fut.done():
                    continue
                if w_kind == kind and (w_src == 0 or w_src == src):
                    fut.set_result(evt)
                else:
                    remaining.append((w_kind, w_src, fut))
            self._event_waiters = remaining
        if self._on_mesh_event is not None:
            try:
                self._on_mesh_event(evt)
            except Exception:  # noqa: BLE001
                pass

    async def wait_mesh_event(self, kind: str, src: int = 0, timeout: float = 4.0) -> dict | None:
        """Await the next decoded Mesh event matching `(kind, src)`."""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict] = loop.create_future()
        waiter = (kind, int(src), fut)
        self._event_waiters.append(waiter)
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            if waiter in self._event_waiters:
                self._event_waiters.remove(waiter)

    def _record_cand_failure(self, proxy_key: str, ble_mac: str) -> None:
        now = time.monotonic()
        key = (proxy_key, ble_mac)
        fails, _ = self._cand_backoff.get(key, (0, 0.0))
        fails += 1
        delay = min(120.0, 5.0 * (2 ** min(fails - 1, 5)))
        self._cand_backoff[key] = (fails, now + delay)
        if len(self._cand_backoff) > 256:
            for k in [bk for bk, (_f, ra) in self._cand_backoff.items() if ra <= now]:
                self._cand_backoff.pop(k, None)

    def _clear_cand_failure(self, proxy_key: str, ble_mac: str) -> None:
        self._cand_backoff.pop((proxy_key, ble_mac), None)

    def select_best_candidate(
        self,
        now: float | None = None,
        *,
        ignore_backoff: bool = False,
    ) -> ProxyCandidate | None:
        """Select the strongest-RSSI fresh `0x1828` candidate on an online proxy with free slots."""
        t = time.monotonic() if now is None else now
        cutoff = t - self._candidate_ttl_s
        ready: list[ProxyCandidate] = []
        backed_off: list[tuple[float, int, ProxyCandidate]] = []
        for k, cand in list(self._candidates.items()):
            if cand.last_seen < cutoff:
                self._candidates.pop(k, None)
                continue
            client = self._clients.get(cand.proxy_key)
            if client is None or not client.connected or client.connections_free <= 0:
                continue
            bo = self._cand_backoff.get(k)
            if bo is not None and bo[1] > t:
                if ignore_backoff:
                    backed_off.append((bo[1], -cand.rssi, cand))
                continue
            ready.append(cand)
        if ready:
            ready.sort(key=lambda c: c.rssi, reverse=True)
            return ready[0]
        if ignore_backoff and backed_off:
            backed_off.sort(key=lambda x: (x[0], x[1]))
            return backed_off[0][2]
        return None

    def _notify_gatt_disconnected(self) -> None:
        if self._on_gatt_disconnected is not None:
            try:
                self._on_gatt_disconnected()
            except Exception:  # noqa: BLE001
                pass

    async def _gatt_manager_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(1.5)
                if not self.mesh.keys_ready or self._provisioning:
                    continue
                if self._session is not None:
                    client = self._clients.get(self._session.proxy_key)
                    if client is None or not client.connected:
                        self._session = None
                        self._notify_gatt_disconnected()
                    else:
                        continue
                if self._external_gatt_active is not None and self._external_gatt_active():
                    continue
                cand = self.select_best_candidate()
                if cand is not None:
                    await self.connect_gatt_candidate(cand)
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("GATT manager loop error: %s", exc)

    async def wait_for_gatt_ready(self, timeout: float = 12.0, *, prefer_mac: str = "") -> bool:
        """Wait for (or actively establish) a `0x1828` GATT Proxy session."""
        deadline = time.monotonic() + max(1.0, float(timeout))
        pref = prefer_mac.strip().upper()
        tried_fallback = False
        while time.monotonic() < deadline:
            if self._session is not None:
                client = self._clients.get(self._session.proxy_key)
                if client is not None and client.connected:
                    return True
                self._session = None
            cand: ProxyCandidate | None = None
            now = time.monotonic()
            cutoff = now - self._candidate_ttl_s
            if pref:
                for (pk, mac), c in list(self._candidates.items()):
                    if mac == pref and c.last_seen >= cutoff:
                        cl = self._clients.get(pk)
                        bo = self._cand_backoff.get((pk, mac))
                        if cl is not None and cl.connected and cl.connections_free > 0 and (bo is None or bo[1] <= now):
                            cand = c
                            break
            if cand is None:
                cand = self.select_best_candidate(now=now, ignore_backoff=False)
            if cand is None and not tried_fallback:
                cand = self.select_best_candidate(now=now, ignore_backoff=True)
                tried_fallback = cand is not None
            if cand is not None:
                if await self.connect_gatt_candidate(cand):
                    return True
            await asyncio.sleep(0.35)
        return self._session is not None

    async def provision_pb_gatt(
        self,
        ble_mac: str,
        *,
        pri_address: int,
        proxy_key: str = "",
        address_type: int | None = None,
        step_timeout: float = 10.0,
        resolve_address: Callable[[int, int], int] | None = None,
    ) -> ProvisioningResult:
        """Provision a standard SIG Mesh `0x1827` PB-GATT device via an online ESPHome proxy."""
        if not self.mesh.keys_ready:
            raise ProvisioningError("Mesh NetKey / AppKey 未就绪，请先生成本地离线密钥或导入密钥")
        mac = ble_mac.strip().upper()
        if not mac:
            raise ProvisioningError("BLE MAC 不能为空")
        addr_int = mac_str_to_int(mac)

        async with self._prov_lock:
            self._provisioning = True
            try:
                seen = self._nearby_unprov_sig.get(mac)
                chosen_key = proxy_key.strip() or (str(seen.get("proxy") or "") if seen else "")
                atype = int(address_type) if address_type is not None else (int(seen.get("address_type", 0)) if seen else 0)

                client = self._clients.get(chosen_key) if chosen_key else None
                if client is None or not client.connected or client.connections_free <= 0:
                    # Fallback to any online proxy with free BLE slot
                    client = None
                    for k, cl in self._clients.items():
                        if cl.connected and cl.connections_free > 0:
                            chosen_key = k
                            client = cl
                            break
                if client is None or not client.connected:
                    raise ProvisioningError("当前没有在线且有空闲 BLE 连接槽的 ESPHome 蓝牙代理")

                mtu = await client.ble_connect(addr_int, address_type=atype, timeout=15.0)
                try:
                    services = await client.ble_get_services(addr_int, timeout=10.0)
                    h_in = 0
                    h_out = 0
                    cccd_out = 0
                    for svc in services:
                        if svc.uuid.lower() == GATT_PROV_SERVICE_UUID:
                            for ch in svc.characteristics:
                                u = ch.uuid.lower()
                                if u == GATT_PROV_DATA_IN_UUID:
                                    h_in = ch.handle
                                elif u == GATT_PROV_DATA_OUT_UUID:
                                    h_out = ch.handle
                                    cccd_out = ch.cccd_handle
                    if not h_in or not h_out:
                        raise ProvisioningError(
                            "该设备未暴露标准 SIG Mesh PB-GATT (0x1827 / 0x2ADB / 0x2ADC) 服务；"
                            "如果是小米原厂 Mesh 设备，请先用米家 App / XiaomiHub 入网后再导入密钥"
                        )

                    q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=32)
                    self._prov_hook = (chosen_key, addr_int, h_out, q, make_prov_sar_assembler())
                    await client.ble_start_notify(addr_int, h_out, enable=True, timeout=6.0)
                    if cccd_out:
                        try:
                            await client.ble_write_descriptor(addr_int, cccd_out, b"\x01\x00", timeout=4.0)
                        except Exception:  # noqa: BLE001
                            pass
                    eff_mtu = max(23, int(mtu or 23))

                    async def _write_pdu(pdu: bytes) -> None:
                        for chunk in frame_prov_pdu(pdu, mtu=eff_mtu):
                            await client.ble_write_gatt(addr_int, h_in, chunk, response=False)

                    async def _recv_pdu(tmo: float) -> bytes:
                        try:
                            data = await asyncio.wait_for(q.get(), timeout=tmo)
                        except asyncio.TimeoutError as exc:
                            raise ProvisioningError(f"等待设备 PB-GATT 响应超时 ({tmo:.0f}s)") from exc
                        if not data:
                            raise ProvisioningError("配网过程中蓝牙连接意外断开")
                        return data

                    prov = PbGattProvisioner(
                        net_key=self.mesh.net_key,
                        iv_index=self.mesh.iv_index,
                        pri_address=pri_address,
                        flags=0x02 if self.mesh.iv_update_in_progress else 0x00,
                        step_timeout=step_timeout,
                        resolve_address=resolve_address,
                    )
                    res = await prov.run(_write_pdu, _recv_pdu)
                    self._nearby_unprov_sig.pop(mac, None)
                    return res
                finally:
                    self._prov_hook = None
                    try:
                        await asyncio.shield(client.ble_disconnect(addr_int))
                    except BaseException:  # noqa: BLE001
                        pass
            finally:
                self._provisioning = False

    async def connect_gatt_candidate(self, cand: ProxyCandidate) -> bool:
        """Establish SIG Mesh GATT Proxy (`0x1828`) session through an ESPHome proxy."""
        async with self._connect_lock:
            if self._session is not None:
                cur_cl = self._clients.get(self._session.proxy_key)
                if cur_cl is not None and cur_cl.connected:
                    return True
                self._session = None
            client = self._clients.get(cand.proxy_key)
            if client is None or not client.connected or client.connections_free <= 0:
                return False
            addr_int = mac_str_to_int(cand.ble_mac)
            ble_connected = False
            try:
                mtu = await client.ble_connect(addr_int, address_type=cand.address_type, timeout=15.0)
                ble_connected = True
                services = await client.ble_get_services(addr_int, timeout=10.0)
                h_in = 0
                h_out = 0
                cccd_out = 0
                for svc in services:
                    if svc.uuid.lower() == GATT_PROXY_SERVICE_UUID:
                        for ch in svc.characteristics:
                            u = ch.uuid.lower()
                            if u == GATT_PROXY_DATA_IN_UUID:
                                h_in = ch.handle
                            elif u == GATT_PROXY_DATA_OUT_UUID:
                                h_out = ch.handle
                                cccd_out = ch.cccd_handle
                if not h_in or not h_out:
                    self.last_gatt_error = f"{cand.ble_mac} 缺少 0x1828/0x2ADD/0x2ADE 特征"
                    self._record_cand_failure(cand.proxy_key, cand.ble_mac)
                    await client.ble_disconnect(addr_int)
                    return False

                sess = ActiveGattSession(
                    proxy_key=cand.proxy_key,
                    ble_mac=cand.ble_mac,
                    ble_addr_int=addr_int,
                    mtu=max(23, mtu),
                    handle_data_in=h_in,
                    handle_data_out=h_out,
                    connected_at=time.monotonic(),
                )
                await client.ble_start_notify(addr_int, h_out, enable=True, timeout=6.0)
                if cccd_out:
                    try:
                        await client.ble_write_descriptor(addr_int, cccd_out, b"\x01\x00", timeout=4.0)
                    except Exception:  # noqa: BLE001
                        pass
                # Send Proxy Config Blacklist filter BEFORE publishing session so TX never races
                async with self._tx_lock:
                    for chunk in self.mesh.build_proxy_set_filter_blacklist(mtu=sess.mtu):
                        await client.ble_write_gatt(addr_int, h_in, chunk, response=False)
                self._session = sess
                self._clear_cand_failure(cand.proxy_key, cand.ble_mac)
                self.last_gatt_error = ""
                _LOGGER.info(
                    "Mesh GATT Proxy ready via %s -> %s (RSSI %d dBm, MTU %d)",
                    cand.proxy_key,
                    cand.ble_mac,
                    cand.rssi,
                    sess.mtu,
                )
                if self._on_gatt_connected is not None:
                    try:
                        self._on_gatt_connected(sess)
                    except Exception:  # noqa: BLE001
                        pass
                return True
            except asyncio.CancelledError:
                self._session = None
                if ble_connected:
                    try:
                        await asyncio.shield(client.ble_disconnect(addr_int))
                    except BaseException:  # noqa: BLE001
                        pass
                raise
            except (EspHomeApiError, asyncio.TimeoutError, Exception) as exc:  # noqa: BLE001
                self.last_gatt_error = f"{cand.proxy_key} -> {cand.ble_mac}: {exc}"
                _LOGGER.warning("GATT Proxy connect failed (%s -> %s): %s", cand.proxy_key, cand.ble_mac, exc)
                self._session = None
                self._record_cand_failure(cand.proxy_key, cand.ble_mac)
                if ble_connected:
                    try:
                        await client.ble_disconnect(addr_int)
                    except Exception:  # noqa: BLE001
                        pass
                return False

    async def send_mesh_pdus_detailed(
        self,
        net_pdus: list[bytes],
        *,
        prefer_adv_fallback: bool = True,
    ) -> tuple[bool, str, str]:
        """Transmit encrypted Mesh Network PDUs; returns `(sent, bearer, detail)`."""
        if not net_pdus:
            return False, "none", "无法构造加密 Mesh 指令包（请检查密钥与设备地址）"
        async with self._tx_lock:
            sent_via: list[str] = []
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
                        sent_via.append(f"gatt_proxy({sess.ble_mac})")
                    except Exception as exc:  # noqa: BLE001
                        self.last_gatt_error = f"GATT 写入失败: {exc}"
                        _LOGGER.warning("GATT Proxy write failed: %s", exc)
                        self._session = None
                        self._notify_gatt_disconnected()
                        self._record_cand_failure(sess.proxy_key, sess.ble_mac)
                        try:
                            await client.ble_disconnect(sess.ble_addr_int)
                        except Exception:  # noqa: BLE001
                            pass

            # Use ESPHome `xiaomi_mesh_adv` (AD Type 0x2A TX) if GATT not connected (or as fallback)
            if not sent_via and prefer_adv_fallback:
                adv_proxies: list[str] = []
                for client in list(self._clients.values()):
                    if client.connected and client.supports_adv_tx:
                        try:
                            ok_any = False
                            for net_pdu in net_pdus:
                                if await client.send_adv_mesh_pdu(net_pdu):
                                    ok_any = True
                            if ok_any and client.name not in adv_proxies:
                                adv_proxies.append(client.name)
                        except Exception as exc:  # noqa: BLE001
                            _LOGGER.warning("ESPHome ADV TX failed on %s: %s", client.name, exc)
                if adv_proxies:
                    self.mesh_tx_total += len(net_pdus)
                    sent_via.append(f"adv_0x2a({','.join(adv_proxies)})")

            if sent_via:
                bearer = "gatt_proxy" if sent_via[0].startswith("gatt_proxy") else "adv_0x2a"
                return True, bearer, " + ".join(sent_via)
            return (
                False,
                "none",
                "当前无可用下行通道：未连上 0x1828 GATT Proxy 节点，且 ESP32 未启用 xiaomi_mesh_adv (0x2A TX)",
            )

    async def send_mesh_pdus(self, net_pdus: list[bytes], *, prefer_adv_fallback: bool = True) -> bool:
        """Transmit encrypted Mesh Network PDUs via GATT Proxy `0x2ADD` or optional `0x2A` ADV TX."""
        ok, _bearer, _detail = await self.send_mesh_pdus_detailed(net_pdus, prefer_adv_fallback=prefer_adv_fallback)
        return ok

    def _fresh_nearby(self, store: dict[str, dict], now: float) -> list[dict]:
        cutoff = now - self._nearby_ttl_s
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

    def snapshot(self) -> dict:
        """Public diagnostics snapshot (never contains Noise PSKs or Mesh keys)."""
        now = time.monotonic()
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
        nearby_proxies = self._fresh_nearby(self._nearby_proxies, now)
        own_nid = self.mesh.network_id.hex() if self.mesh.keys_ready else ""
        mismatched_net_ids = sorted(
            {
                str(p["network_id"])
                for p in nearby_proxies
                if p.get("network_id") and not p.get("matches_network") and str(p["network_id"]) != own_nid
            }
        )
        return {
            "proxies": proxies_out,
            "gatt_session": (
                {
                    "proxy": sess.proxy_key,
                    "ble_mac": sess.ble_mac,
                    "mtu": sess.mtu,
                    "uptime_s": round(now - sess.connected_at, 1),
                }
                if sess is not None
                else None
            ),
            "candidates": len(self._candidates),
            "last_gatt_error": self.last_gatt_error,
            "provisioning": self._provisioning,
            "nearby": {
                "mesh_proxies": nearby_proxies,
                "unprov_sig": self._fresh_nearby(self._nearby_unprov_sig, now),
                "unprov_xiaomi": self._fresh_nearby(self._nearby_unprov_xiaomi, now),
                "mibeacon": self._fresh_nearby(self._nearby_mibeacon, now),
            },
            "mismatched_network_ids": mismatched_net_ids,
            "stats": {
                "adv_total": self.adv_total,
                "mibeacon_total": self.mibeacon_total,
                "mesh_adv_rx": self.mesh_adv_total,
                "mesh_adv_rx_unmatched": self.mesh.rx_adv_unmatched,
                "mesh_gatt_rx": self.mesh_gatt_rx_total,
                "mesh_tx": self.mesh_tx_total,
            },
        }
