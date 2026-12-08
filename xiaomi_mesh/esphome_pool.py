"""Multi-ESPHome Bluetooth Proxy pool, mDNS auto-discovery & Mesh GATT Proxy manager.

Coordinates 1..N ESPHome `bluetooth_proxy` nodes (`:6053`) simultaneously:
  - Streams raw BLE advertisements (`0xFE95`, `0x1828`, `0x2A`, `0x2B`) from every
    ESP32 in the house into a unified deduplicated pipeline.
  - Ranks Mesh GATT Proxy (`0x1828`) candidates across online proxies by circuit
    breaker health, free BLE slot headroom, EWMA RSSI, rolling success rate, and RTT.
  - Maintains an active GATT Proxy session (`0x2ADD` write / `0x2ADE` notify)
    with encrypted Proxy Configuration Blacklist filter, service-handle caching,
    and automatic failover.
  - Supports active `0x2A` ADV-Bearer TX via ESPHome nodes running the
    optional `xiaomi_mesh_adv` external component (`send_mesh_pdu` service).
  - Includes lightweight stdlib-only mDNS (`_esphomelib._tcp.local.`) scanner with
    QU unicast-response and multicast fallback to auto-discover proxies on the LAN.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import enum
import logging
import math
import random
import socket
import struct
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

try:
    from .esphome_api import (
        BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH,
        EspHomeApiError,
        EspHomeProxyClient,
        finish_cleanup,
    )
    from .mesh_crypto import (
        GATT_PROV_DATA_IN_UUID,
        GATT_PROV_DATA_OUT_UUID,
        GATT_PROV_SERVICE_UUID,
        GATT_PROXY_DATA_IN_UUID,
        GATT_PROXY_DATA_OUT_UUID,
        GATT_PROXY_SERVICE_UUID,
        PROXY_FILTER_BLACKLIST,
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
    from .mibeacon import ParsedBleAdv, mac_str_to_int, parse_mibeacon
except ImportError:
    from ..mesh._mesh_crypto import (
        GATT_PROV_DATA_IN_UUID,
        GATT_PROV_DATA_OUT_UUID,
        GATT_PROV_SERVICE_UUID,
        GATT_PROXY_DATA_IN_UUID,
        GATT_PROXY_DATA_OUT_UUID,
        GATT_PROXY_SERVICE_UUID,
        PROXY_FILTER_BLACKLIST,
        PROXY_MSG_NETWORK,
        PROXY_MSG_PROV,
        MeshEngine,
        ProxySarAssembler,
        sar_encode,
    )
    from ..mesh._mesh_provisioner import (
        PbGattProvisioner,
        ProvisioningError,
        ProvisioningResult,
        frame_prov_pdu,
        make_prov_sar_assembler,
    )
    from ..mesh._mibeacon import ParsedBleAdv, mac_str_to_int, parse_mibeacon
    from ._esphome_api import (
        BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH,
        EspHomeApiError,
        EspHomeProxyClient,
        finish_cleanup,
    )

_LOGGER = logging.getLogger(__name__)

_MAX_CANDIDATES = 256
_MAX_BACKOFF_ENTRIES = 256
_MAX_GATT_HANDLE_CACHE = 64
_RSSI_EWMA_ALPHA = 0.35
_MAX_CONCURRENT_ADV_PROXIES = 2
_STALE_GATT_RETRY_DELAY_S = 0.35
_STALE_BLE_CONNECT_ERR_CODES = frozenset(
    {
        BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH,  # 0x3E (62): Connection Failed to be Established
        0x0B,  # 11: ACL Connection Already Exists
        0x0D,  # 13: Connection Rejected due to Limited Resources
        0x0E,  # 14: Connection Rejected due to Security Reasons
        0x0F,  # 15: Connection Rejected due to Unacceptable BD_ADDR
        0x16,  # 22: Connection Terminated by Local Host
        0x22,  # 34: LMP Response Timeout
        0x2A,  # 42: Different Transaction Collision
    }
)


def _is_stale_gatt_connect_error(exc: Exception, client: EspHomeProxyClient) -> bool:
    """Return True when a BLE connect failure indicates HCI 0x3E or a stale/refused session."""
    code = int(getattr(exc, "error_code", 0) or getattr(client, "last_ble_error", 0) or 0)
    if code in _STALE_BLE_CONNECT_ERR_CODES or (code & 0xFF) == BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH:
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in ("0x3e", "err=62", "already connected", "already exists", "connection refused", "refused")
    )


# ---------------------------------------------------------------------------
# Shared Connection Resilience Primitives (zero external dependencies)
# ---------------------------------------------------------------------------

def put_lru(store: collections.OrderedDict, key: object, value: object, limit: int = 128) -> None:
    """Insert or refresh `key` in a bounded LRU `OrderedDict`."""
    store[key] = value
    store.move_to_end(key)
    while len(store) > limit:
        store.popitem(last=False)


class ConnectionBackoff:
    """Exponential reconnect backoff with spread jitter and short-session storm guard."""

    __slots__ = ("min_s", "max_s", "factor", "spread", "stable_s", "settle_s", "attempt")

    def __init__(
        self,
        min_s: float = 1.5,
        max_s: float = 30.0,
        *,
        factor: float = 1.8,
        spread: float = 0.2,
        stable_s: float = 15.0,
        settle_s: float = 1.0,
    ) -> None:
        self.min_s = float(min_s)
        self.max_s = max(self.min_s, float(max_s))
        self.factor = float(factor)
        self.spread = float(spread)
        self.stable_s = float(stable_s)
        self.settle_s = float(settle_s)
        self.attempt: int = 0

    def delay(self, attempt: int) -> float:
        base = min(self.max_s, self.min_s * (self.factor ** min(max(attempt, 0), 20)))
        if self.spread > 0.0:
            return base * (1.0 - self.spread + 2.0 * self.spread * random.random())
        return base

    def next(self) -> float:
        wait = self.delay(self.attempt)
        self.attempt += 1
        return wait

    def reset(self) -> None:
        self.attempt = 0

    def after_session(self, lasted: float) -> float:
        """Reset backoff only after a stable session; flapping sessions keep escalating."""
        if lasted >= self.stable_s:
            self.reset()
            return self.settle_s
        return self.next()

    @staticmethod
    def cand_delay(fails: int, *, base_s: float = 5.0, max_s: float = 120.0, spread: float = 0.2) -> float:
        """Compute jittered retry delay for a failing BLE GATT candidate."""
        base = min(max_s, base_s * (2 ** min(max(fails - 1, 0), 5)))
        if spread > 0.0:
            return base * (1.0 - spread + 2.0 * spread * random.random())
        return base


class BreakerState(str, enum.Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class ProxyCircuitBreaker:
    """Per-proxy circuit breaker (`closed -> open -> half_open`) with exponential cooldown."""

    __slots__ = (
        "failures",
        "cooldown",
        "max_cooldown",
        "_clock",
        "_state",
        "_consecutive",
        "_opened_at",
        "_cur_cooldown",
        "_probe_in_flight",
        "trips",
    )

    def __init__(
        self,
        failures: int = 3,
        cooldown: float = 10.0,
        max_cooldown: float = 120.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failures = max(1, int(failures))
        self.cooldown = float(cooldown)
        self.max_cooldown = max(self.cooldown, float(max_cooldown))
        self._clock = clock
        self._state = BreakerState.CLOSED
        self._consecutive = 0
        self._opened_at = 0.0
        self._cur_cooldown = self.cooldown
        self._probe_in_flight = False
        self.trips = 0

    @property
    def state(self) -> BreakerState:
        if self._state is BreakerState.OPEN and (self._clock() - self._opened_at) >= self._cur_cooldown:
            self._state = BreakerState.HALF_OPEN
            self._probe_in_flight = False
        return self._state

    @property
    def healthy(self) -> bool:
        return self.state is BreakerState.CLOSED

    def acquire(self) -> bool:
        st = self.state
        if st is BreakerState.CLOSED:
            return True
        if st is BreakerState.HALF_OPEN and not self._probe_in_flight:
            self._probe_in_flight = True
            return True
        return False

    def release(self) -> None:
        self._probe_in_flight = False

    def record_success(self) -> None:
        self._state = BreakerState.CLOSED
        self._consecutive = 0
        self._cur_cooldown = self.cooldown
        self._probe_in_flight = False

    def record_failure(self) -> None:
        st = self.state
        self._probe_in_flight = False
        if st is BreakerState.HALF_OPEN:
            self._cur_cooldown = min(self._cur_cooldown * 2.0, self.max_cooldown)
            self._trip()
            return
        if st is BreakerState.OPEN:
            return
        self._consecutive += 1
        if self._consecutive >= self.failures:
            self._cur_cooldown = self.cooldown
            self._trip()

    def force_open(self) -> None:
        if self._state is not BreakerState.OPEN:
            self._cur_cooldown = self.cooldown
            self._trip()

    def _trip(self) -> None:
        self._state = BreakerState.OPEN
        self._opened_at = self._clock()
        self._consecutive = 0
        self.trips += 1


class ProxyHealth:
    """Lightweight per-proxy health metrics (EWMA RSSI, rolling success rate, EWMA RTT)."""

    __slots__ = ("ema_rssi", "successes", "failures", "last_ok")

    def __init__(self) -> None:
        self.ema_rssi: float | None = None
        self.successes: float = 0.0
        self.failures: float = 0.0
        self.last_ok: float = 0.0

    def observe_rssi(self, rssi: int) -> None:
        val = float(rssi)
        if self.ema_rssi is None:
            self.ema_rssi = val
        else:
            self.ema_rssi = (1.0 - _RSSI_EWMA_ALPHA) * self.ema_rssi + _RSSI_EWMA_ALPHA * val

    def record_outcome(self, ok: bool) -> None:
        if ok:
            self.successes += 1.0
            self.last_ok = time.monotonic()
        else:
            self.failures += 1.0
        if (self.successes + self.failures) >= 40.0:
            self.successes *= 0.5
            self.failures *= 0.5

    @property
    def success_rate(self) -> float:
        # Laplace-smoothed prior of 0.75 so a fresh proxy starts healthy without dominating proven links
        return (self.successes + 1.5) / (self.successes + self.failures + 2.0)


@dataclass(slots=True)
class ProxyConfig:
    host: str
    port: int = 6053
    noise_psk: str = ""
    name: str = ""
    enabled: bool = True

    @property
    def key(self) -> str:
        return f"{self.host}:{self.port}"


@dataclass(slots=True)
class ProxyCandidate:
    proxy_key: str
    ble_mac: str
    address_type: int
    rssi: int
    last_seen: float
    matched_addr: int | None = None
    ema_rssi: float | None = None


@dataclass(slots=True)
class ActiveGattSession:
    proxy_key: str
    ble_mac: str
    ble_addr_int: int
    mtu: int
    handle_data_in: int
    handle_data_out: int
    connected_at: float
    sar: ProxySarAssembler = field(default_factory=ProxySarAssembler)


@dataclass(slots=True)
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


def _build_mdns_ptr_query(service: str = "_esphomelib._tcp.local", *, unicast_response: bool = True) -> bytes:
    hdr = struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0)
    qname = b"".join(bytes([len(p)]) + p.encode("ascii") for p in service.strip(".").split(".")) + b"\x00"
    qclass = 0x8001 if unicast_response else 0x0001  # QU bit (RFC 6762 Section 5.4)
    return hdr + qname + struct.pack(">HH", 12, qclass)  # PTR, IN (+ QU)


def discover_esphome_mdns(timeout: float = 2.0) -> list[DiscoveredEspHome]:
    """Send a one-shot mDNS PTR query for `_esphomelib._tcp.local.` (QU + multicast listener)."""
    mcast_grp = "224.0.0.251"
    mcast_port = 5353
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with contextlib.suppress(AttributeError, OSError):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        # Join multicast group on port 5353 when permitted so multicast-only responders are captured too
        joined_mcast = False
        try:
            sock.bind(("", mcast_port))
            mreq = socket.inet_aton(mcast_grp) + socket.inet_aton("0.0.0.0")
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            joined_mcast = True
        except OSError:
            pass
        sock.settimeout(0.25)
        sock.sendto(_build_mdns_ptr_query(unicast_response=True), (mcast_grp, mcast_port))
        if joined_mcast:
            with contextlib.suppress(OSError):
                sock.sendto(_build_mdns_ptr_query(unicast_response=False), (mcast_grp, mcast_port))

        srv_map: dict[str, tuple[str, int]] = {}  # instance -> (target_host, port)
        a_map: dict[str, str] = {}  # target_host -> ipv4
        txt_map: dict[str, dict[str, str]] = {}  # instance -> kv

        deadline = time.monotonic() + max(0.3, min(10.0, timeout))
        while time.monotonic() < deadline:
            try:
                pkt, _addr = sock.recvfrom(4096)
            except TimeoutError:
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

    _put_lru = staticmethod(put_lru)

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
        self._bg_tasks: set[asyncio.Task] = set()
        self._breakers: dict[str, ProxyCircuitBreaker] = {}
        self._proxy_health: dict[str, ProxyHealth] = {}
        self._health_seeds: dict[str, dict[str, float]] = {}
        self._gatt_handle_cache: collections.OrderedDict[str, tuple[int, int, int]] = collections.OrderedDict()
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
        self._gatt_wake: asyncio.Event | None = None
        self._tx_lock = asyncio.Lock()

        # Live nearby BLE / Mesh discovery & diagnostics (O(1) LRU, bounded to 128 entries each)
        self._nearby_proxies: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self._nearby_unprov_sig: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self._nearby_unprov_xiaomi: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self._nearby_mibeacon: collections.OrderedDict[str, dict] = collections.OrderedDict()
        # Track highest-TTL direct 0x2A originator MAC per Mesh src address: src -> (ttl, mac, last_seen)
        self._src_best_ttl: collections.OrderedDict[int, tuple[int, str, float]] = collections.OrderedDict()

        # Stats & diagnostics
        self.adv_total: int = 0
        self.mibeacon_total: int = 0
        self.mesh_adv_total: int = 0
        self.mesh_gatt_rx_total: int = 0
        self.mesh_tx_total: int = 0
        self.last_gatt_error: str = ""

    # ------------------------------------------------------------------
    # Public inspection properties & helpers (no private attribute poking)
    # ------------------------------------------------------------------

    @property
    def engine(self) -> MeshEngine:
        return self.mesh

    @property
    def running(self) -> bool:
        return self._running

    @property
    def active_session(self) -> ActiveGattSession | None:
        return self._session

    @property
    def has_active_gatt(self) -> bool:
        sess = self._session
        if sess is None:
            return False
        cl = self._clients.get(sess.proxy_key)
        return bool(cl is not None and cl.connected)

    @property
    def connected_proxy_keys(self) -> list[str]:
        return [k for k, cl in self._clients.items() if cl.connected]

    @property
    def subscription_conflicts(self) -> list[str]:
        """Return proxy keys currently reporting a BLE advertisement single-subscriber conflict."""
        return [k for k, cl in self._clients.items() if bool(getattr(cl, "subscription_conflict", False))]

    @property
    def candidate_count(self) -> int:
        return len(self._candidates)

    def get_nearby_unprov_sig(self) -> dict[str, dict]:
        return dict(self._nearby_unprov_sig)

    def get_nearby_unprov_xiaomi(self) -> dict[str, dict]:
        return dict(self._nearby_unprov_xiaomi)

    def get_nearby_mibeacon(self) -> dict[str, dict]:
        return dict(self._nearby_mibeacon)

    def get_mismatched_network_ids(self) -> set[str]:
        if not self.mesh.keys_ready:
            return set()
        own = self.mesh.network_id.hex()
        out: set[str] = set()
        for p in self._nearby_proxies.values():
            nid = str(p.get("network_id") or "")
            if nid and not p.get("matches_network") and nid != own:
                out.add(nid)
        return out

    def find_srcs_for_mac(self, mac: str) -> list[int]:
        """Return Mesh unicast `src` addresses recently observed originating from `mac`."""
        target = mac.strip().upper()
        if not target:
            return []
        return [
            src
            for src, (_ttl, seen_mac, _ts) in list(self._src_best_ttl.items())
            if seen_mac.strip().upper() == target and 1 <= src <= 0x7FFF
        ]

    def _breaker_for(self, proxy_key: str) -> ProxyCircuitBreaker:
        br = self._breakers.get(proxy_key)
        if br is None:
            br = ProxyCircuitBreaker(failures=3, cooldown=10.0, max_cooldown=120.0)
            self._breakers[proxy_key] = br
        return br

    def _health_for(self, proxy_key: str) -> ProxyHealth:
        h = self._proxy_health.get(proxy_key)
        if h is None:
            h = ProxyHealth()
            self._proxy_health[proxy_key] = h
        return h

    def _effective_rtt(self, proxy_key: str, client: EspHomeProxyClient | None) -> float | None:
        rtt = getattr(client, "rtt_ms", None) if client is not None else None
        if isinstance(rtt, (int, float)) and not isinstance(rtt, bool) and math.isfinite(float(rtt)):
            return float(rtt)
        seed_rtt = self._health_seeds.get(proxy_key, {}).get("rtt_ms")
        if isinstance(seed_rtt, (int, float)) and math.isfinite(float(seed_rtt)):
            return float(seed_rtt)
        return None

    def _snapshot_client_rtt(self, proxy_key: str, client: EspHomeProxyClient | None) -> None:
        rtt = getattr(client, "rtt_ms", None) if client is not None else None
        if isinstance(rtt, (int, float)) and not isinstance(rtt, bool) and math.isfinite(float(rtt)):
            clamped = round(max(1.0, min(2000.0, float(rtt))), 2)
            self._health_seeds.setdefault(proxy_key, {})["rtt_ms"] = clamped

    def export_health_seeds(self) -> dict[str, dict[str, float]]:
        """Export bounded per-proxy RTT, RSSI, and success-rate hints for fast restart warm-up."""
        out: dict[str, dict[str, float]] = {}
        for key in set(self._proxy_health) | set(self._clients) | set(self._health_seeds):
            entry: dict[str, float] = {}
            seed = self._health_seeds.get(key, {})
            rtt = self._effective_rtt(key, self._clients.get(key))
            if rtt is not None:
                entry["rtt_ms"] = round(max(1.0, min(2000.0, rtt)), 2)
            h = self._proxy_health.get(key)
            ema_rssi = h.ema_rssi if (h is not None and h.ema_rssi is not None) else seed.get("ema_rssi")
            if isinstance(ema_rssi, (int, float)) and math.isfinite(float(ema_rssi)):
                entry["ema_rssi"] = round(max(-127.0, min(0.0, float(ema_rssi))), 2)
            if h is not None and (h.successes > 0.0 or h.failures > 0.0):
                entry["success_rate"] = round(max(0.0, min(1.0, h.success_rate)), 4)
            elif isinstance(seed.get("success_rate"), (int, float)) and math.isfinite(float(seed["success_rate"])):
                entry["success_rate"] = round(max(0.0, min(1.0, float(seed["success_rate"]))), 4)
            if entry:
                out[key] = entry
        return out

    def import_health_seeds(self, seeds: Mapping[str, Any]) -> None:
        """Restore persisted per-proxy RTT, RSSI, and success-rate hints before ranking."""
        if not isinstance(seeds, Mapping):
            return
        for raw_key, raw_vals in seeds.items():
            key = str(raw_key or "").strip()
            if not key or not isinstance(raw_vals, Mapping):
                continue
            if len(self._health_seeds) >= 64 and key not in self._health_seeds:
                break
            cleaned: dict[str, float] = {}
            raw_rtt = raw_vals.get("rtt_ms")
            if isinstance(raw_rtt, (int, float)) and not isinstance(raw_rtt, bool) and math.isfinite(float(raw_rtt)):
                rtt = round(max(1.0, min(2000.0, float(raw_rtt))), 2)
                cleaned["rtt_ms"] = rtt
                cl = self._clients.get(key)
                if cl is not None and getattr(cl, "rtt_ms", None) is None:
                    cl.rtt_ms = rtt
            raw_rssi = raw_vals.get("ema_rssi")
            if isinstance(raw_rssi, (int, float)) and not isinstance(raw_rssi, bool) and math.isfinite(float(raw_rssi)):
                rssi = round(max(-127.0, min(0.0, float(raw_rssi))), 2)
                cleaned["ema_rssi"] = rssi
                h = self._health_for(key)
                if h.ema_rssi is None:
                    h.ema_rssi = rssi
            raw_sr = raw_vals.get("success_rate")
            if isinstance(raw_sr, (int, float)) and not isinstance(raw_sr, bool) and math.isfinite(float(raw_sr)):
                sr = round(max(0.0, min(1.0, float(raw_sr))), 4)
                cleaned["success_rate"] = sr
                h = self._health_for(key)
                if h.successes == 0.0 and h.failures == 0.0:
                    h.successes = sr * 6.0
                    h.failures = (1.0 - sr) * 6.0
            if cleaned:
                self._health_seeds[key] = cleaned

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

    def _wake_gatt_manager(self) -> None:
        if self._gatt_wake is not None:
            self._gatt_wake.set()

    def _clear_session(
        self,
        *,
        proxy_key: str | None = None,
        notify: bool = True,
    ) -> ActiveGattSession | None:
        sess = self._session
        if sess is None:
            return None
        if proxy_key is not None and sess.proxy_key != proxy_key:
            return None
        self._session = None
        self._wake_gatt_manager()
        if notify:
            self._notify_gatt_disconnected()
        return sess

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

        for key in removed:
            self._breakers.pop(key, None)
            self._proxy_health.pop(key, None)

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
        self._gatt_wake = asyncio.Event()
        for key, cfg in list(self._configs.items()):
            self._tasks[key] = asyncio.create_task(
                self._proxy_runner(cfg), name=f"proxy-run-{key}"
            )
        self._manager_task = asyncio.create_task(self._gatt_manager_loop(), name="mesh-gatt-mgr")

    async def stop(self) -> None:
        self._running = False
        self._wake_gatt_manager()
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
        for bg in list(self._bg_tasks):
            if not bg.done():
                bg.cancel()
            tasks.append(bg)
        self._bg_tasks.clear()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for k, cl in self._clients.items():
            self._snapshot_client_rtt(k, cl)
        clients = list(self._clients.values())
        self._clients.clear()
        if clients:
            await asyncio.gather(*(c.close() for c in clients), return_exceptions=True)
        self._clear_session(notify=False)
        self._gatt_wake = None

    def _stop_proxy_task(self, key: str) -> None:
        task = self._tasks.pop(key, None)
        if task is not None and not task.done():
            task.cancel()
        client = self._clients.pop(key, None)
        if client is not None:
            self._spawn_bg(client.close(), name=f"proxy-close-{key}")
        self._clear_session(proxy_key=key, notify=True)

    async def _proxy_runner(self, cfg: ProxyConfig) -> None:
        backoff = ConnectionBackoff(min_s=1.5, max_s=30.0, factor=1.8, spread=0.2, stable_s=15.0, settle_s=1.0)
        breaker = self._breaker_for(cfg.key)
        while self._running and self._configs.get(cfg.key) is cfg:
            disc_ev = asyncio.Event()
            connected_at: float | None = None
            client = EspHomeProxyClient(
                cfg.host,
                cfg.port,
                noise_psk=cfg.noise_psk,
                name=cfg.name or cfg.key,
                on_raw_adv=lambda _pname, adv, k=cfg.key: self._handle_raw_adv(k, adv),
                on_gatt_notify=lambda _pname, addr, handle, data, k=cfg.key: self._handle_gatt_notify(k, addr, handle, data),
                on_disconnect=lambda _pname, reason, k=cfg.key, ev=disc_ev: self._handle_proxy_disconnect(k, reason, ev),
            )
            seed_rtt = self._health_seeds.get(cfg.key, {}).get("rtt_ms")
            if isinstance(seed_rtt, (int, float)):
                client.rtt_ms = float(seed_rtt)
            self._clients[cfg.key] = client
            try:
                await client.connect(timeout=10.0)
                await client.subscribe_bluetooth()
                connected_at = time.monotonic()
                breaker.record_success()
                self._wake_gatt_manager()
                _LOGGER.info("Connected to ESPHome proxy %s (%s)", client.name, cfg.key)
                if self._running and client.connected and self._configs.get(cfg.key) is cfg:
                    await disc_ev.wait()
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                breaker.record_failure()
                _LOGGER.warning("ESPHome proxy %s error: %s", cfg.key, exc)
            finally:
                self._snapshot_client_rtt(cfg.key, client)
                if self._clients.get(cfg.key) is client:
                    self._clients.pop(cfg.key, None)
                self._clear_session(proxy_key=cfg.key, notify=True)
                with contextlib.suppress(Exception):
                    await client.close()
            if not self._running or self._configs.get(cfg.key) is not cfg:
                return
            if connected_at is not None:
                lasted = time.monotonic() - connected_at
                if lasted < backoff.stable_s:
                    breaker.force_open()
                delay = backoff.after_session(lasted)
            else:
                delay = backoff.next()
            await asyncio.sleep(delay)

    def _handle_proxy_disconnect(
        self,
        proxy_key: str,
        _reason: str,
        disc_ev: asyncio.Event | None = None,
    ) -> None:
        if disc_ev is not None:
            disc_ev.set()
        self._breaker_for(proxy_key).force_open()
        self._clear_session(proxy_key=proxy_key, notify=True)

    def _prefer_stronger_proxy(
        self, prev: dict | None, proxy_key: str, rssi: int, now: float
    ) -> tuple[str, int]:
        if prev is not None and (now - float(prev.get("last_seen", 0.0)) < 15.0) and int(prev.get("rssi", -127)) > rssi:
            prev_pk = str(prev.get("proxy") or "")
            prev_cl = self._clients.get(prev_pk) if prev_pk else None
            if prev_cl is not None and prev_cl.connected:
                return prev_pk, int(prev.get("rssi", rssi))
        return proxy_key, rssi

    def _prune_candidates(self, now: float) -> None:
        if len(self._candidates) <= _MAX_CANDIDATES:
            return
        cutoff_c = now - self._candidate_ttl_s
        for ck in [k for k, v in self._candidates.items() if v.last_seen < cutoff_c]:
            self._candidates.pop(ck, None)
        if len(self._candidates) > _MAX_CANDIDATES:
            oldest = sorted(self._candidates.items(), key=lambda kv: kv[1].last_seen)
            for ck, _ in oldest[: len(self._candidates) - _MAX_CANDIDATES]:
                self._candidates.pop(ck, None)

    def _upsert_candidate(
        self,
        proxy_key: str,
        ble_mac: str,
        address_type: int,
        rssi: int,
        now: float,
        matched_addr: int | None,
    ) -> None:
        key = (proxy_key, ble_mac)
        prev = self._candidates.get(key)
        if prev is not None:
            prev_ema = prev.ema_rssi if prev.ema_rssi is not None else float(prev.rssi)
            ema = (1.0 - _RSSI_EWMA_ALPHA) * prev_ema + _RSSI_EWMA_ALPHA * float(rssi)
            prev.address_type = address_type
            prev.rssi = rssi
            prev.last_seen = now
            prev.matched_addr = matched_addr if matched_addr is not None else prev.matched_addr
            prev.ema_rssi = ema
        else:
            self._candidates[key] = ProxyCandidate(
                proxy_key=proxy_key,
                ble_mac=ble_mac,
                address_type=address_type,
                rssi=rssi,
                last_seen=now,
                matched_addr=matched_addr,
                ema_rssi=float(rssi),
            )
            self._prune_candidates(now)
            if self._session is None:
                self._wake_gatt_manager()

    def _bind_node_identity_mac(self, matched_addr: int | None, mac: str) -> None:
        self.mesh.bind_node_identity_mac(matched_addr, mac)

    def recheck_nearby_network_matches(self) -> None:
        """Re-evaluate nearby `0x1828` nodes after NetKey/AppKey changes."""
        now = time.monotonic()
        self._candidates.clear()
        self._cand_backoff.clear()
        self._src_best_ttl.clear()
        old_sess = self._clear_session(notify=True)
        if old_sess is not None:
            client = self._clients.get(old_sess.proxy_key)
            if client is not None and client.connected:
                self._spawn_bg(
                    client.ble_disconnect(old_sess.ble_addr_int),
                    name=f"ble-disc-{old_sess.ble_mac}",
                )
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
                    self._upsert_candidate(
                        pk,
                        mac,
                        int(rec.get("address_type", 0)),
                        int(rec.get("rssi", -75)),
                        float(rec.get("last_seen", now)),
                        matched_addr,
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
                self._bind_node_identity_mac(matched_addr, mac)
                if now - float(rec.get("last_seen", 0.0)) <= self._candidate_ttl_s:
                    pk = str(rec.get("proxy") or "")
                    if pk:
                        self._upsert_candidate(
                            pk,
                            mac,
                            int(rec.get("address_type", 0)),
                            int(rec.get("rssi", -75)),
                            float(rec.get("last_seen", now)),
                            matched_addr,
                        )
        return newly_matched

    def _handle_raw_adv(self, proxy_key: str, adv: ParsedBleAdv) -> None:
        now = time.monotonic()
        self.adv_total += 1
        self._health_for(proxy_key).observe_rssi(adv.rssi)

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

        # 2. Passive AD Type 0x2A Mesh Message -> instant decryption across all ESP32 proxies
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
                            put_lru(self._src_best_ttl, src, (ttl, adv.mac, now), limit=512)
                            evt["adv_mac"] = adv.mac
                            evt["adv_rssi"] = adv.rssi
                    self._emit_mesh_event(evt, proxy_key)
            self._schedule_pending_segment_acks()

        # 3. 0x1828 GATT Proxy Service Data (or Service UUID) -> record nearby proxies & match our NetworkID
        if adv.mesh_proxy_data or (0x1828 in adv.service_uuids_16):
            raw_svc = adv.mesh_proxy_data or b""
            matched, matched_addr = (
                self.mesh.match_proxy_adv(raw_svc) if (self.mesh.keys_ready and raw_svc) else (False, None)
            )
            if matched:
                self._bind_node_identity_mac(matched_addr, adv.mac)
            prev = self._nearby_proxies.get(adv.mac)
            keep_proxy, keep_rssi = self._prefer_stronger_proxy(prev, proxy_key, adv.rssi, now)
            if prev is not None:
                if not raw_svc:
                    matched = bool(prev.get("matches_network"))
                    matched_addr = prev.get("matched_addr")
                else:
                    prev["_raw_svc"] = raw_svc
                prev["proxy"] = keep_proxy
                prev["rssi"] = keep_rssi
                prev["address_type"] = adv.address_type
                if adv.mesh_proxy_id_type is not None:
                    prev["id_type"] = adv.mesh_proxy_id_type
                if adv.mesh_proxy_network_id:
                    prev["network_id"] = adv.mesh_proxy_network_id
                prev["matches_network"] = bool(matched)
                prev["matched_addr"] = matched_addr
                prev["last_seen"] = now
                self._nearby_proxies.move_to_end(adv.mac)
            else:
                put_lru(
                    self._nearby_proxies,
                    adv.mac,
                    {
                        "mac": adv.mac,
                        "proxy": keep_proxy,
                        "rssi": keep_rssi,
                        "address_type": adv.address_type,
                        "id_type": adv.mesh_proxy_id_type,
                        "network_id": adv.mesh_proxy_network_id or "",
                        "matches_network": bool(matched),
                        "matched_addr": matched_addr,
                        "last_seen": now,
                        "_raw_svc": raw_svc,
                    },
                )
            if matched:
                self._upsert_candidate(proxy_key, adv.mac, adv.address_type, adv.rssi, now, matched_addr)

        # 4. 0x1827 PB-GATT / 0x2A Unprovisioned Standard SIG Mesh device
        if adv.is_sig_unprovisioned:
            prev_u = self._nearby_unprov_sig.get(adv.mac)
            keep_proxy, keep_rssi = self._prefer_stronger_proxy(prev_u, proxy_key, adv.rssi, now)
            if prev_u is not None:
                prev_u["proxy"] = keep_proxy
                prev_u["rssi"] = keep_rssi
                prev_u["address_type"] = adv.address_type
                if adv.mesh_prov_uuid:
                    prev_u["uuid"] = adv.mesh_prov_uuid
                if adv.local_name:
                    prev_u["local_name"] = adv.local_name
                prev_u["last_seen"] = now
                self._nearby_unprov_sig.move_to_end(adv.mac)
            else:
                put_lru(
                    self._nearby_unprov_sig,
                    adv.mac,
                    {
                        "mac": adv.mac,
                        "proxy": keep_proxy,
                        "rssi": keep_rssi,
                        "address_type": adv.address_type,
                        "uuid": adv.mesh_prov_uuid or "",
                        "local_name": adv.local_name or "",
                        "last_seen": now,
                    },
                )

        # 5. 0xFE95 Xiaomi MiBeacon / Unprovisioned Xiaomi Mesh advertisement
        if adv.mibeacon_raw is not None:
            self.mibeacon_total += 1
            frame = parse_mibeacon(adv.mibeacon_raw, rssi=adv.rssi, fallback_mac=adv.mac)
            if frame is not None:
                if frame.is_mesh and frame.is_unprov:
                    prev_ux = self._nearby_unprov_xiaomi.get(frame.mac)
                    if prev_ux is not None:
                        prev_ux["proxy"] = proxy_key
                        prev_ux["rssi"] = adv.rssi
                        prev_ux["pdid"] = frame.pdid
                        prev_ux["mesh_ver"] = frame.mesh_ver
                        prev_ux["pb_type"] = frame.pb_type
                        prev_ux["local_name"] = adv.local_name
                        prev_ux["last_seen"] = now
                        self._nearby_unprov_xiaomi.move_to_end(frame.mac)
                    else:
                        put_lru(
                            self._nearby_unprov_xiaomi,
                            frame.mac,
                            {
                                "mac": frame.mac,
                                "proxy": proxy_key,
                                "rssi": adv.rssi,
                                "pdid": frame.pdid,
                                "mesh_ver": frame.mesh_ver,
                                "pb_type": frame.pb_type,
                                "local_name": adv.local_name,
                                "last_seen": now,
                            },
                        )
                else:
                    prev_mb = self._nearby_mibeacon.get(frame.mac)
                    if prev_mb is not None:
                        prev_mb["proxy"] = proxy_key
                        prev_mb["rssi"] = adv.rssi
                        prev_mb["pdid"] = frame.pdid
                        prev_mb["version"] = frame.version
                        prev_mb["encrypted"] = frame.is_encrypted
                        prev_mb["has_object"] = frame.has_object
                        prev_mb["local_name"] = adv.local_name
                        prev_mb["last_seen"] = now
                        self._nearby_mibeacon.move_to_end(frame.mac)
                    else:
                        put_lru(
                            self._nearby_mibeacon,
                            frame.mac,
                            {
                                "mac": frame.mac,
                                "proxy": proxy_key,
                                "rssi": adv.rssi,
                                "pdid": frame.pdid,
                                "version": frame.version,
                                "encrypted": frame.is_encrypted,
                                "has_object": frame.has_object,
                                "local_name": adv.local_name,
                                "last_seen": now,
                            },
                        )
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
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(b"")
                return
            if handle == h_out and data:
                assembled = asm.feed(data)
                if assembled is not None and assembled[0] == PROXY_MSG_PROV:
                    with contextlib.suppress(asyncio.QueueFull):
                        q.put_nowait(assembled[1])
                return

        # 2. Active 0x1828 Mesh GATT Proxy session
        sess = self._session
        if sess is None or sess.proxy_key != proxy_key or sess.ble_addr_int != addr:
            return
        if handle == 0 and not data:
            _LOGGER.info("Mesh GATT Proxy %s disconnected from %s", sess.ble_mac, proxy_key)
            self._clear_session(notify=True)
            return
        if handle != sess.handle_data_out or not data:
            return
        assembled = sess.sar.feed(data)
        if assembled is None:
            return
        mtype, payload = assembled
        events = self.mesh.ingest_proxy_pdu(mtype, payload)
        self._schedule_pending_segment_acks()
        for evt in events:
            self.mesh_gatt_rx_total += 1
            self._emit_mesh_event(evt, proxy_key)

    def _schedule_pending_segment_acks(self) -> None:
        if not self.has_active_gatt:
            return
        acks = self.mesh.pop_pending_segment_acks()
        if not acks:
            return
        self._spawn_bg(self._send_segment_acks(acks), name="mesh-seg-ack")

    async def _send_segment_acks(self, ack_pdus: list[bytes]) -> None:
        async with self._tx_lock:
            sess = self._session
            if sess is None:
                return
            client = self._clients.get(sess.proxy_key)
            if client is None or not client.connected:
                return
            try:
                await self._write_gatt_pdus_locked(sess, client, ack_pdus)
                self.mesh_tx_total += len(ack_pdus)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("Best-effort Segment Ack TX failed on %s: %s", sess.ble_mac, exc)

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
        except TimeoutError:
            return None
        finally:
            if waiter in self._event_waiters:
                self._event_waiters.remove(waiter)

    def _record_cand_failure(self, proxy_key: str, ble_mac: str) -> None:
        now = time.monotonic()
        key = (proxy_key, ble_mac)
        fails, _ = self._cand_backoff.get(key, (0, 0.0))
        fails += 1
        delay = ConnectionBackoff.cand_delay(fails)
        self._cand_backoff[key] = (fails, now + delay)
        if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
            for k in [bk for bk, (_f, ra) in self._cand_backoff.items() if ra <= now]:
                self._cand_backoff.pop(k, None)
            if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
                by_retry = sorted(self._cand_backoff.items(), key=lambda kv: kv[1][1])
                for bk, _ in by_retry[: len(self._cand_backoff) - _MAX_BACKOFF_ENTRIES]:
                    self._cand_backoff.pop(bk, None)

    def _clear_cand_failure(self, proxy_key: str, ble_mac: str) -> None:
        self._cand_backoff.pop((proxy_key, ble_mac), None)

    def _client_slot_tier(self, client: EspHomeProxyClient) -> int:
        """Return 2 for confirmed free slots, 1 for unreported active BLE, 0 for full/inactive."""
        free = int(getattr(client, "connections_free", 0) or 0)
        if free > 0:
            return 2
        reported = getattr(client, "connections_reported", True)
        if not reported and getattr(client, "supports_active_ble", False):
            return 1
        return 0

    def _candidate_score(self, cand: ProxyCandidate, client: EspHomeProxyClient) -> tuple[int, int, float]:
        """Composite ranking key: `(breaker_tier, slot_tier, score)` (higher is better)."""
        br = self._breakers.get(cand.proxy_key)
        if br is None:
            br_tier = 2
        else:
            st = br.state
            br_tier = 2 if st is BreakerState.CLOSED else (1 if st is BreakerState.HALF_OPEN else 0)
        slot_tier = self._client_slot_tier(client)
        eff_rssi = cand.ema_rssi if cand.ema_rssi is not None else float(cand.rssi)
        free = max(0, int(getattr(client, "connections_free", 0) or 0))
        health = self._proxy_health.get(cand.proxy_key)
        sr = health.success_rate if health is not None else 0.75
        rtt = self._effective_rtt(cand.proxy_key, client)
        rtt_penalty = min(float(rtt), 200.0) * 0.05 if isinstance(rtt, (int, float)) else 0.0
        score = eff_rssi + min(free, 3) * 4.0 + (sr - 0.5) * 16.0 - rtt_penalty
        return (br_tier, slot_tier, score)

    def select_best_candidate(
        self,
        now: float | None = None,
        *,
        ignore_backoff: bool = False,
        prefer_mac: str = "",
        exclude: tuple[str, str] | None = None,
    ) -> ProxyCandidate | None:
        """Select the best fresh `0x1828` candidate ranked by breaker health, free slots, RSSI, and RTT."""
        t = time.monotonic() if now is None else now
        cutoff = t - self._candidate_ttl_s
        pref = prefer_mac.strip().upper()
        ready: list[tuple[int, tuple[int, int, float], ProxyCandidate]] = []
        backed_off: list[tuple[int, float, tuple[int, int, float], ProxyCandidate]] = []
        saw_zero_slots = False

        for k, cand in list(self._candidates.items()):
            if cand.last_seen < cutoff:
                self._candidates.pop(k, None)
                continue
            if exclude is not None and k == exclude:
                continue
            client = self._clients.get(cand.proxy_key)
            if client is None or not client.connected:
                continue
            slot_tier = self._client_slot_tier(client)
            if slot_tier <= 0:
                saw_zero_slots = True
                continue
            rank = self._candidate_score(cand, client)
            pref_hit = 1 if (pref and cand.ble_mac == pref) else 0
            bo = self._cand_backoff.get(k)
            is_open = rank[0] == 0
            if (bo is not None and bo[1] > t) or is_open:
                if ignore_backoff:
                    retry_at = bo[1] if bo is not None else t
                    backed_off.append((pref_hit, -retry_at, rank, cand))
                continue
            ready.append((pref_hit, rank, cand))

        if ready:
            ready.sort(key=lambda item: (item[0], item[1]), reverse=True)
            return ready[0][2]
        if ignore_backoff and backed_off:
            backed_off.sort(key=lambda item: (item[0], item[2], item[1]), reverse=True)
            return backed_off[0][3]
        if saw_zero_slots and not self._session:
            self.last_gatt_error = "所有在线 ESPHome 代理均无空闲 BLE 连接槽 (connections_free=0)"
        return None

    def _notify_gatt_disconnected(self) -> None:
        if self._on_gatt_disconnected is not None:
            try:
                self._on_gatt_disconnected()
            except Exception:  # noqa: BLE001
                pass

    async def _gatt_manager_loop(self) -> None:
        wake = self._gatt_wake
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
                if not self._running:
                    return
                if not self.mesh.keys_ready or self._provisioning:
                    wait_s = 30.0
                    continue
                if self._session is not None:
                    client = self._clients.get(self._session.proxy_key)
                    if client is None or not client.connected:
                        self._clear_session(notify=True)
                    else:
                        wait_s = 60.0
                        continue
                if self._external_gatt_active is not None and self._external_gatt_active():
                    wait_s = 15.0
                    continue
                cand = self.select_best_candidate()
                if cand is not None:
                    await self.connect_gatt_candidate(cand, timeout=15.0)
                    wait_s = 60.0 if self._session is not None else 1.0
                else:
                    now = time.monotonic()
                    next_bo = [ra - now for _f, ra in self._cand_backoff.values() if ra > now]
                    wait_s = max(0.5, min(30.0, min(next_bo))) if next_bo else 30.0
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("GATT manager loop error: %s", exc)
                wait_s = 2.0

    async def wait_for_gatt_ready(self, timeout: float = 12.0, *, prefer_mac: str = "") -> bool:
        """Wait for (or actively establish) a `0x1828` GATT Proxy session within `timeout`."""
        deadline = time.monotonic() + max(1.0, float(timeout))
        pref = prefer_mac.strip().upper()
        tried_fallback = False
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0.0:
                break
            if self._session is not None:
                client = self._clients.get(self._session.proxy_key)
                if client is not None and client.connected:
                    return True
                self._clear_session(notify=True)
            now = time.monotonic()
            cand = self.select_best_candidate(now=now, ignore_backoff=False, prefer_mac=pref)
            if cand is None and not tried_fallback:
                cand = self.select_best_candidate(now=now, ignore_backoff=True, prefer_mac=pref)
                tried_fallback = cand is not None
            if cand is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.15:
                    break
                try:
                    ok = await asyncio.wait_for(self.connect_gatt_candidate(cand, timeout=rem), timeout=rem)
                except TimeoutError:
                    ok = False
                if ok:
                    return True
            sleep_s = min(0.35, max(0.0, deadline - time.monotonic()))
            if sleep_s <= 0.0:
                break
            await asyncio.sleep(sleep_s)
        return self.has_active_gatt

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
                if client is None or not client.connected or self._client_slot_tier(client) <= 0:
                    # Fallback to best online proxy with free BLE slot
                    ranked = sorted(
                        (
                            (self._client_slot_tier(cl), cl.connections_free, k, cl)
                            for k, cl in self._clients.items()
                            if cl.connected and self._client_slot_tier(cl) > 0
                        ),
                        key=lambda x: (x[0], x[1]),
                        reverse=True,
                    )
                    if ranked:
                        chosen_key, client = ranked[0][2], ranked[0][3]
                    else:
                        client = None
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
                    # ESPHome v3 REMOTE_CACHING proxies require an explicit CCCD 0x2902 write;
                    # tolerate missing CCCD or rejected writes after ble_start_notify succeeds.
                    if cccd_out and getattr(client, "supports_remote_caching", True):
                        try:
                            await client.ble_write_descriptor(addr_int, cccd_out, b"\x01\x00", timeout=4.0)
                        except Exception as exc:  # noqa: BLE001
                            _LOGGER.debug(
                                "Ignoring PB-GATT CCCD 0x2902 write error on %s handle %d: %s",
                                mac,
                                cccd_out,
                                exc,
                            )
                    elif not cccd_out:
                        _LOGGER.debug("PB-GATT 0x2ADC on %s has no CCCD 0x2902 descriptor; continuing", mac)
                    eff_mtu = max(23, int(mtu or 23))

                    async def _write_pdu(pdu: bytes) -> None:
                        for chunk in frame_prov_pdu(pdu, mtu=eff_mtu):
                            await client.ble_write_gatt(addr_int, h_in, chunk, response=False)

                    async def _recv_pdu(tmo: float) -> bytes:
                        try:
                            data = await asyncio.wait_for(q.get(), timeout=tmo)
                        except TimeoutError as exc:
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
                    with contextlib.suppress(BaseException):
                        await finish_cleanup(client.ble_disconnect(addr_int), grace=3.0)
            finally:
                self._provisioning = False

    async def _setup_gatt_session(
        self,
        client: EspHomeProxyClient,
        cand: ProxyCandidate,
        addr_int: int,
        *,
        use_cache: bool,
        cached_handles: tuple[int, int, int] | None,
        deadline: float,
    ) -> ActiveGattSession | None:
        """Connect, discover/reuse handles, enable notify, and apply Blacklist filter."""
        def _budget(cap: float) -> float:
            rem = deadline - time.monotonic()
            if rem <= 0.2:
                raise TimeoutError("GATT connect budget exhausted")
            return min(cap, rem)

        ble_connected = False
        try:
            mtu = await client.ble_connect(
                addr_int,
                address_type=cand.address_type,
                use_cache=use_cache,
                timeout=_budget(10.0),
            )
            ble_connected = True
            if use_cache and cached_handles is not None:
                h_in, h_out, cccd_out = cached_handles
            else:
                services = await client.ble_get_services(addr_int, timeout=_budget(8.0))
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
                    await client.ble_disconnect(addr_int)
                    return None
                put_lru(self._gatt_handle_cache, cand.ble_mac, (h_in, h_out, cccd_out), limit=_MAX_GATT_HANDLE_CACHE)

            sess = ActiveGattSession(
                proxy_key=cand.proxy_key,
                ble_mac=cand.ble_mac,
                ble_addr_int=addr_int,
                mtu=max(23, mtu),
                handle_data_in=h_in,
                handle_data_out=h_out,
                connected_at=time.monotonic(),
            )
            await client.ble_start_notify(addr_int, h_out, enable=True, timeout=_budget(5.0))
            # ESPHome v3 REMOTE_CACHING proxies require client-side CCCD 0x2902 write;
            # tolerate missing CCCD or descriptor write failures once ble_start_notify succeeds.
            if cccd_out and getattr(client, "supports_remote_caching", True):
                try:
                    await client.ble_write_descriptor(addr_int, cccd_out, b"\x01\x00", timeout=_budget(4.0))
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.debug(
                        "Ignoring CCCD 0x2902 write error on %s handle %d: %s",
                        cand.ble_mac,
                        cccd_out,
                        exc,
                    )
            elif not cccd_out:
                _LOGGER.debug("GATT Proxy 0x2ADE on %s has no CCCD 0x2902 descriptor; continuing", cand.ble_mac)

            # Initialize Mesh Proxy Filter to Blacklist (accept all) on 0x2ADD (best-effort, non-fatal)
            filter_pdu = self.mesh.build_proxy_set_filter_type_pdu(PROXY_FILTER_BLACKLIST)
            if filter_pdu:
                async with self._tx_lock:
                    try:
                        await asyncio.wait_for(
                            client.ble_write_gatt(addr_int, h_in, filter_pdu, response=False),
                            timeout=_budget(4.0),
                        )
                    except Exception as exc:  # noqa: BLE001
                        _LOGGER.debug(
                            "Proxy Config Blacklist filter write ignored on %s: %s",
                            cand.ble_mac,
                            exc,
                        )
            return sess
        except asyncio.CancelledError:
            if ble_connected:
                with contextlib.suppress(BaseException):
                    await finish_cleanup(client.ble_disconnect(addr_int), grace=3.0)
            raise
        except Exception:
            if ble_connected:
                with contextlib.suppress(Exception):
                    await client.ble_disconnect(addr_int)
            raise

    async def connect_gatt_candidate(self, cand: ProxyCandidate, *, timeout: float | None = None) -> bool:
        """Establish SIG Mesh GATT Proxy (`0x1828`) session through an ESPHome proxy."""
        budget = 18.0 if timeout is None else max(1.0, float(timeout))
        deadline = time.monotonic() + budget
        async with self._connect_lock:
            if self._session is not None:
                cur_cl = self._clients.get(self._session.proxy_key)
                if cur_cl is not None and cur_cl.connected:
                    return True
                self._clear_session(notify=True)
            client = self._clients.get(cand.proxy_key)
            if client is None or not client.connected or self._client_slot_tier(client) <= 0:
                return False

            breaker = self._breaker_for(cand.proxy_key)
            health = self._health_for(cand.proxy_key)
            if not breaker.acquire():
                return False

            addr_int = mac_str_to_int(cand.ble_mac)
            cached = self._gatt_handle_cache.get(cand.ble_mac)
            can_use_cache = bool(cached is not None and getattr(client, "supports_remote_caching", False))
            try:
                async def _attempt_setup(use_cache_flag: bool) -> ActiveGattSession | None:
                    return await self._setup_gatt_session(
                        client,
                        cand,
                        addr_int,
                        use_cache=use_cache_flag,
                        cached_handles=cached if use_cache_flag else None,
                        deadline=deadline,
                    )

                async def _disconnect_and_wait() -> None:
                    with contextlib.suppress(Exception):
                        await client.ble_disconnect(addr_int)
                    await asyncio.sleep(_STALE_GATT_RETRY_DELAY_S)

                sess: ActiveGattSession | None = None
                if can_use_cache:
                    try:
                        sess = await _attempt_setup(True)
                    except EspHomeApiError as exc:
                        self._gatt_handle_cache.pop(cand.ble_mac, None)
                        if (
                            _is_stale_gatt_connect_error(exc, client)
                            and (deadline - time.monotonic()) > (_STALE_GATT_RETRY_DELAY_S + 0.25)
                        ):
                            _LOGGER.debug(
                                "Stale GATT connect error on %s -> %s (%s); disconnecting and retrying once",
                                cand.proxy_key,
                                cand.ble_mac,
                                exc,
                            )
                            await _disconnect_and_wait()
                        sess = await _attempt_setup(False)
                else:
                    try:
                        sess = await _attempt_setup(False)
                    except EspHomeApiError as exc:
                        if (
                            _is_stale_gatt_connect_error(exc, client)
                            and (deadline - time.monotonic()) > (_STALE_GATT_RETRY_DELAY_S + 0.25)
                        ):
                            _LOGGER.debug(
                                "Stale GATT connect error on %s -> %s (%s); disconnecting and retrying once",
                                cand.proxy_key,
                                cand.ble_mac,
                                exc,
                            )
                            await _disconnect_and_wait()
                            sess = await _attempt_setup(False)
                        else:
                            raise

                if sess is None:
                    self._record_cand_failure(cand.proxy_key, cand.ble_mac)
                    health.record_outcome(False)
                    breaker.record_failure()
                    return False

                self._session = sess
                self._clear_cand_failure(cand.proxy_key, cand.ble_mac)
                health.record_outcome(True)
                breaker.record_success()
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
                self._clear_session(notify=False)
                breaker.release()
                raise
            except (TimeoutError, EspHomeApiError, Exception) as exc:  # noqa: BLE001
                self.last_gatt_error = f"{cand.proxy_key} -> {cand.ble_mac}: {exc}"
                _LOGGER.warning("GATT Proxy connect failed (%s -> %s): %s", cand.proxy_key, cand.ble_mac, exc)
                self._clear_session(notify=False)
                self._record_cand_failure(cand.proxy_key, cand.ble_mac)
                health.record_outcome(False)
                breaker.record_failure()
                return False

    async def _write_gatt_pdus_locked(self, sess: ActiveGattSession, client: EspHomeProxyClient, net_pdus: list[bytes]) -> None:
        chunks = [chunk for net_pdu in net_pdus for chunk in sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=sess.mtu)]
        for idx, chunk in enumerate(chunks):
            if idx > 0:
                await asyncio.sleep(0.012)
            await asyncio.wait_for(
                client.ble_write_gatt(
                    sess.ble_addr_int,
                    sess.handle_data_in,
                    chunk,
                    response=False,
                ),
                timeout=5.0,
            )

    def _select_adv_tx_clients(self) -> list[tuple[str, EspHomeProxyClient]]:
        """Select up to `_MAX_CONCURRENT_ADV_PROXIES` healthiest ADV-capable connected proxies."""
        ranked: list[tuple[int, float, str, EspHomeProxyClient]] = []
        for k, cl in list(self._clients.items()):
            if not (cl.connected and cl.supports_adv_tx):
                continue
            br = self._breakers.get(k)
            br_tier = 2 if (br is None or br.healthy) else (1 if br.state is BreakerState.HALF_OPEN else 0)
            health = self._proxy_health.get(k)
            sr = health.success_rate if health is not None else 0.75
            rtt = self._effective_rtt(k, cl)
            rtt_pen = min(float(rtt), 200.0) * 0.05 if isinstance(rtt, (int, float)) else 0.0
            ranked.append((br_tier, sr * 20.0 - rtt_pen, k, cl))
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [(k, cl) for _, _, k, cl in ranked[:_MAX_CONCURRENT_ADV_PROXIES]]

    async def send_mesh_pdus_detailed(
        self,
        net_pdus: list[bytes],
        *,
        prefer_adv_fallback: bool = True,
    ) -> tuple[bool, str, str]:
        """Transmit encrypted Mesh Network PDUs; returns `(sent, bearer, detail)`."""
        if not net_pdus:
            return False, "none", "无法构造加密 Mesh 指令包（请检查密钥与设备地址）"

        sent_via: list[str] = []
        failed_cand: tuple[str, str] | None = None

        # 1. GATT Proxy TX under `_tx_lock`
        async with self._tx_lock:
            sess = self._session
            if sess is not None:
                client = self._clients.get(sess.proxy_key)
                if client is not None and client.connected:
                    try:
                        await self._write_gatt_pdus_locked(sess, client, net_pdus)
                        self.mesh_tx_total += len(net_pdus)
                        self._health_for(sess.proxy_key).record_outcome(True)
                        sent_via.append(f"gatt_proxy({sess.ble_mac})")
                    except Exception as exc:  # noqa: BLE001
                        self.last_gatt_error = f"GATT 写入失败: {exc}"
                        _LOGGER.warning("GATT Proxy write failed: %s", exc)
                        failed_cand = (sess.proxy_key, sess.ble_mac)
                        self._clear_session(notify=True)
                        self._record_cand_failure(sess.proxy_key, sess.ble_mac)
                        self._health_for(sess.proxy_key).record_outcome(False)
                        self._breaker_for(sess.proxy_key).record_failure()
                        if hasattr(client, "ble_disconnect"):
                            self._spawn_bg(client.ble_disconnect(sess.ble_addr_int), name=f"ble-disc-{sess.ble_mac}")
                else:
                    self._clear_session(notify=True)

        # 1b. Fast GATT failover to next candidate if the active GATT link failed mid-write
        if not sent_via and failed_cand is not None:
            alt = self.select_best_candidate(ignore_backoff=False, exclude=failed_cand)
            if alt is not None and await self.connect_gatt_candidate(alt, timeout=4.0):
                async with self._tx_lock:
                    sess2 = self._session
                    cl2 = self._clients.get(sess2.proxy_key) if sess2 is not None else None
                    if sess2 is not None and cl2 is not None and cl2.connected:
                        try:
                            await self._write_gatt_pdus_locked(sess2, cl2, net_pdus)
                            self.mesh_tx_total += len(net_pdus)
                            self._health_for(sess2.proxy_key).record_outcome(True)
                            sent_via.append(f"gatt_proxy({sess2.ble_mac})")
                        except Exception as exc:  # noqa: BLE001
                            self.last_gatt_error = f"GATT 切换写入失败: {exc}"
                            self._clear_session(notify=True)
                            self._record_cand_failure(sess2.proxy_key, sess2.ble_mac)
                            if hasattr(cl2, "ble_disconnect"):
                                self._spawn_bg(cl2.ble_disconnect(sess2.ble_addr_int), name=f"ble-disc-{sess2.ble_mac}")

        # 2. Parallel ADV 0x2A TX fallback (runs outside `_tx_lock` so slow proxies never stall GATT)
        if not sent_via and prefer_adv_fallback:
            adv_targets = self._select_adv_tx_clients()
            if adv_targets:
                async def _send_one_adv(pk: str, cl: EspHomeProxyClient) -> str | None:
                    try:
                        ok_any = False
                        for net_pdu in net_pdus:
                            if await asyncio.wait_for(cl.send_adv_mesh_pdu(net_pdu), timeout=4.0):
                                ok_any = True
                        if ok_any:
                            self._health_for(pk).record_outcome(True)
                            return cl.name
                        return None
                    except Exception as exc:  # noqa: BLE001
                        self._health_for(pk).record_outcome(False)
                        self._breaker_for(pk).record_failure()
                        _LOGGER.warning("ESPHome ADV TX failed on %s: %s", cl.name, exc)
                        return None

                results = await asyncio.gather(*(_send_one_adv(k, c) for k, c in adv_targets))
                adv_proxies = [name for name in results if name]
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

    def proxy_status(self) -> list[dict]:
        """Return per-proxy status summaries including `subscription_conflict`."""
        proxies_out: list[dict] = []
        for key, cfg in self._configs.items():
            client = self._clients.get(key)
            br = self._breakers.get(key)
            rtt = getattr(client, "rtt_ms", None) if client else None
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
                    "rtt_ms": round(rtt, 1) if isinstance(rtt, (int, float)) else None,
                    "breaker": br.state.value if br is not None else "closed",
                    "subscription_confirmed": bool(getattr(client, "subscription_confirmed", False)) if client else False,
                    "subscription_conflict": bool(getattr(client, "subscription_conflict", False)) if client else False,
                    "scanner_state": getattr(client, "scanner_state", None) if client else None,
                    "scanner_mode": getattr(client, "scanner_mode", None) if client else None,
                    "last_error": client.last_error if client else "",
                }
            )
        return proxies_out

    def snapshot(self) -> dict:
        """Public diagnostics snapshot (never contains Noise PSKs or Mesh keys)."""
        now = time.monotonic()
        proxies_out = self.proxy_status()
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
            "subscription_conflicts": [str(p["key"]) for p in proxies_out if p.get("subscription_conflict")],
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
