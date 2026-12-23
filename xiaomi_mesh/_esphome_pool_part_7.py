from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.esphome_pool', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_LOGGER = logging.getLogger(__name__)
_MAX_CANDIDATES = 256
_MAX_BACKOFF_ENTRIES = 256
_MAX_GATT_HANDLE_CACHE = 64
_MAX_DEVICE_RSSI_ENTRIES = 256
_MAX_PROXIES_PER_DEV = 32
_MAX_PROXY_TRACKERS = 256
_DEVICE_RSSI_TTL_S = 600.0
_SRC_TTL_S = 600.0
_RSSI_EWMA_ALPHA = 0.35
_MAX_CONCURRENT_ADV_PROXIES = 2
_STALE_GATT_RETRY_DELAY_S = 0.35
_AFFINITY_HYSTERESIS_DB = 6.0
_AFFINITY_COOLDOWN_S = 30.0
_AFFINITY_STALE_S = 180.0
_MAX_AFFINITY_ENTRIES = 256
_ROAM_HYSTERESIS_DB = 8.0
_ROAM_COOLDOWN_S = 45.0
_ROAM_IDLE_TX_S = 10.0
_ADV_CO_TX_GRACE_S = 0.06
_SECONDARY_GATT_MIN_FREE_SLOTS = 2
_ELECTION_HYSTERESIS = 12.0
_ELECTION_MIN_HOLD_S = 60.0
_CO_TX_STAGGER_S = 0.025
_LOAD_BALANCE_SOFT_CAP = 4
_LOAD_BALANCE_PENALTY_DB = 0.6
_LOAD_BALANCE_MAX_PENALTY_DB = 4.0
_FAKE_IP_NETS = (
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("fdfe:dcba:9876::/64"),
)
_AUTH_MISMATCH_TOKENS: tuple[str, ...] = (
    "plaintext indicator 0x01",
    "noise psk",
    "noise handshake",
    "encryption required",
    "invalid preamble",
    "invalid password",
)
def _is_esphome_auth_mismatch_error(exc: BaseException) -> bool:
    """Return True when an ESPHome disconnect indicates missing/mismatched Noise PSK."""
    msg = str(exc).lower()
    return any(tok in msg for tok in _AUTH_MISMATCH_TOKENS)
def _is_fake_ip(host: str) -> bool:
    """Return True when `host` is a TUN/Clash/Surge Fake-IP (`198.18.0.0/15` or `fdfe:dcba:9876::/64`)."""
    try:
        addr = ipaddress.ip_address(host.strip().split("%", 1)[0])
    except ValueError:
        return False
    return any(addr in net for net in _FAKE_IP_NETS)
def proxy_seeds_within_epsilon(
    cur: Mapping[str, Mapping[str, float]] | None,
    prev: Mapping[str, Mapping[str, float]] | None,
    *,
    rtt_abs_tol_ms: float = 0.5,
    rtt_rel_tol: float = 0.10,
    rssi_tol_db: float = 1.0,
    sr_tol: float = 0.02,
) -> bool:
    """Return True when two `export_health_seeds()` snapshots differ only within negligible jitter."""
    if prev is None:
        return not cur
    if cur is None:
        return not prev
    if len(cur) != len(prev) or cur.keys() != prev.keys():
        return False
    for pk, cur_vals in cur.items():
        prev_vals = prev.get(pk)
        if not isinstance(prev_vals, Mapping) or len(cur_vals) != len(prev_vals) or cur_vals.keys() != prev_vals.keys():
            return False
        for metric, raw_cur in cur_vals.items():
            raw_prev = prev_vals.get(metric)
            if not isinstance(raw_cur, (int, float)) or not isinstance(raw_prev, (int, float)):
                return False
            c_val = float(raw_cur)
            p_val = float(raw_prev)
            if metric == "rtt_ms":
                if abs(c_val - p_val) > max(rtt_abs_tol_ms, abs(p_val) * rtt_rel_tol):
                    return False
            elif metric == "ema_rssi":
                if abs(c_val - p_val) > rssi_tol_db:
                    return False
            elif metric == "success_rate":
                if abs(c_val - p_val) > sr_tol:
                    return False
            elif abs(c_val - p_val) > 1e-6:
                return False
    return True
@functools.lru_cache(maxsize=128)
def _parse_mibeacon_cached(raw: bytes, fallback_mac: str):
    return parse_mibeacon(raw, fallback_mac=fallback_mac)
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

    __slots__ = ("attempt", "factor", "max_s", "min_s", "settle_s", "spread", "stable_s")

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
class BreakerState(enum.StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"
class ProxyCircuitBreaker:
    """Per-proxy circuit breaker (`closed -> open -> half_open`) with exponential cooldown."""

    __slots__ = (
        "_clock",
        "_consecutive",
        "_cur_cooldown",
        "_opened_at",
        "_probe_in_flight",
        "_state",
        "cooldown",
        "failures",
        "max_cooldown",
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
    """Lightweight per-proxy health metrics (EWMA RSSI, ACK latency, rolling success rate, TX counters)."""

    __slots__ = (
        "adv_tx_err",
        "adv_tx_ok",
        "ema_ack_ms",
        "ema_rssi",
        "failures",
        "gatt_tx_err",
        "gatt_tx_ok",
        "successes",
    )

    def __init__(self) -> None:
        self.ema_rssi: float | None = None
        self.ema_ack_ms: float | None = None
        self.successes: float = 0.0
        self.failures: float = 0.0
        self.adv_tx_ok: int = 0
        self.adv_tx_err: int = 0
        self.gatt_tx_ok: int = 0
        self.gatt_tx_err: int = 0

    def observe_rssi(self, rssi: int) -> None:
        val = float(rssi)
        if self.ema_rssi is None:
            self.ema_rssi = val
        else:
            self.ema_rssi = (1.0 - _RSSI_EWMA_ALPHA) * self.ema_rssi + _RSSI_EWMA_ALPHA * val

    def record_ack_latency(self, latency_ms: float) -> None:
        if not math.isfinite(latency_ms):
            return
        val = max(1.0, min(10000.0, float(latency_ms)))
        if self.ema_ack_ms is None:
            self.ema_ack_ms = val
        else:
            self.ema_ack_ms = (1.0 - _RSSI_EWMA_ALPHA) * self.ema_ack_ms + _RSSI_EWMA_ALPHA * val

    def record_outcome(self, ok: bool) -> None:
        if ok:
            self.successes += 1.0
        else:
            self.failures += 1.0
        if (self.successes + self.failures) >= 40.0:
            self.successes *= 0.5
            self.failures *= 0.5

    def record_gatt_tx(self, ok: bool) -> None:
        if ok:
            self.gatt_tx_ok += 1
        else:
            self.gatt_tx_err += 1
        self.record_outcome(ok)

    def record_adv_tx(self, ok: bool) -> None:
        if ok:
            self.adv_tx_ok += 1
        else:
            self.adv_tx_err += 1
        self.record_outcome(ok)

    @property
    def success_rate(self) -> float:
        # Laplace-smoothed prior of 0.75 so a fresh proxy starts healthy without dominating proven links
        return (self.successes + 1.5) / (self.successes + self.failures + 2.0)
class ProxyRssiSample:
    """Bounded per-(device, proxy) EWMA RSSI observation."""

    __slots__ = ("ema_rssi", "last_rssi", "last_seen", "source")

    def __init__(self, rssi: int, now: float, source: str = "gap") -> None:
        self.ema_rssi: float = float(rssi)
        self.last_rssi: int = int(rssi)
        self.last_seen: float = float(now)
        self.source: str = source

    def update(self, rssi: int, now: float, source: str) -> None:
        val = float(rssi)
        self.ema_rssi = (1.0 - _RSSI_EWMA_ALPHA) * self.ema_rssi + _RSSI_EWMA_ALPHA * val
        self.last_rssi = int(rssi)
        self.last_seen = float(now)
        self.source = source
@dataclass(slots=True)
class ProxyConfig:
    host: str
    port: int = 6053
    noise_psk: str = ""
    name: str = ""
    enabled: bool = True
    room: str = ""

    @property
    def key(self) -> str:
        return f"{self.host}:{self.port}"
def _proxy_config_equal(a: ProxyConfig, b: ProxyConfig) -> bool:
    """Return True when two ProxyConfig instances carry identical effective fields."""
    return (
        a.host == b.host
        and a.port == b.port
        and a.noise_psk == b.noise_psk
        and a.name == b.name
        and a.enabled == b.enabled
        and a.room == b.room
    )
def _proxy_config_connection_changed(a: ProxyConfig, b: ProxyConfig) -> bool:
    """Return True when connection/authentication fields require restarting the proxy task."""
    return (
        a.host != b.host
        or a.port != b.port
        or a.noise_psk != b.noise_psk
        or a.name != b.name
    )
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
class DeviceProxyAffinity:
    """Hysteresis-stabilized primary/backup proxy assignment for one Mesh device."""

    owner_proxy: str
    backup_proxy: str = ""
    owner_rssi: float = -100.0
    assigned_at: float = 0.0
    preferred_bearer: str = ""
    ema_ack_ms: float | None = None
    last_ack_at: float = 0.0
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
    rssi: int = -75
    ema_rssi: float = -75.0
    last_tx_at: float = 0.0
    generation: int = 0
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
