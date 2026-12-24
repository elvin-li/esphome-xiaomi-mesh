from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.ble_proxy_server', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_LOGGER = logging.getLogger(__name__)
# Additional ESPHome Native API message & feature constants
MSG_BLE_GATT_READ_REQ = 73
MSG_BLE_GATT_READ_RESP = 74
MSG_BLE_GATT_READ_DESC_REQ = 76
MSG_BLE_UNSUB_ADV_REQ = 87
MSG_BLE_CLEAR_CACHE_RESP = 88
MSG_BLE_SCANNER_SET_MODE_REQ = 127
BLE_REQ_CONNECT = 0
BLE_REQ_CLEAR_CACHE = 6
BLE_PROXY_FEATURE_PASSIVE_SCAN = 1 << 0
BLE_PROXY_FEATURE_CACHE_CLEARING = 1 << 4
BLE_PROXY_FEATURE_RAW_ADVERTISEMENTS = 1 << 5
DEFAULT_PROXY_FEATURE_FLAGS = (
    BLE_PROXY_FEATURE_PASSIVE_SCAN
    | BLE_PROXY_FEATURE_ACTIVE_CONNECTIONS
    | BLE_PROXY_FEATURE_REMOTE_CACHING
    | BLE_PROXY_FEATURE_CACHE_CLEARING
    | BLE_PROXY_FEATURE_RAW_ADVERTISEMENTS
    | FEATURE_STATE_AND_MODE
)
SCANNER_STATE_RUNNING = 2
SCANNER_MODE_ACTIVE = 1
SERVICE_ARG_TYPE_STRING = 3
SEND_MESH_PDU_SERVICE_KEY = 0x584D4144  # "XMAD"
_MAX_RAW_AD_BYTES = 62
_MAX_ADV_BATCH = 16
_ADV_FLUSH_INTERVAL_S = 0.05
_MAX_CLIENT_QUEUE = 256
_MAX_SESSION_TASKS = 64
_MAX_TX_BATCH_PDUS = 16
_HANDSHAKE_TIMEOUT_S = 10.0
_IDLE_READ_TIMEOUT_S = 90.0
_PDU_BATCH_SPLIT_RE = re.compile(r"[\s,;]+")
_BT_BASE_SUFFIX = "-0000-1000-8000-00805f9b34fb"
_MAC_PLAIN_RE = re.compile(r"^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")
_HCI_INDEX_RE = re.compile(r"hci(\d+)$", re.IGNORECASE)
_PRIORITY_SVC_UUID_PREFIXES = (
    "0000fe95",
    "0000fcd2",
    "0000fdcd",
    "0000181a",
    "0000fd3d",
    "00001828",
    "00001827",
)
_ST_U16_LE = struct.Struct("<H")
_ST_I8 = struct.Struct("<b")
_ST_NOISE_HDR = struct.Struct(">HH")
_ST_HCI_FILTER = struct.Struct("<IIIH2x")
_ST_HCI_CMD_HDR = struct.Struct("<BHB")
_GATT_PROP_BITS = {
    "broadcast": 0x01,
    "read": 0x02,
    "write-without-response": 0x04,
    "write_without_response": 0x04,
    "write": 0x08,
    "notify": 0x10,
    "indicate": 0x20,
    "authenticated-signed-writes": 0x40,
    "signed_write": 0x40,
    "extended-properties": 0x80,
}
# Standard Linux BlueZ HCI constants
_AF_BLUETOOTH = getattr(socket, "AF_BLUETOOTH", 31)
_BTPROTO_HCI = getattr(socket, "BTPROTO_HCI", 1)
_SOL_HCI = 0
_HCI_FILTER_OPT = 2
_HCI_PKT_COMMAND = 0x01
_HCI_PKT_EVENT = 0x04
_EVT_CMD_COMPLETE = 0x0E
_EVT_LE_META_EVENT = 0x3E
_LE_SUBEVT_ADV_REPORT = 0x02
_LE_SUBEVT_EXT_ADV_REPORT = 0x0D
_HCI_OGF_LE = 0x08
_HCI_OCF_LE_SET_ADV_PARAM = 0x0006
_HCI_OCF_LE_SET_ADV_DATA = 0x0008
_HCI_OCF_LE_SET_ADV_ENABLE = 0x000A
_HCI_OCF_LE_SET_EXT_ADV_PARAM = 0x0036
_HCI_OCF_LE_SET_EXT_ADV_DATA = 0x0037
_HCI_OCF_LE_SET_EXT_ADV_ENABLE = 0x0039
_HCI_OCF_LE_REMOVE_ADV_SET = 0x003C
_HCI_STATUS_COMMAND_DISALLOWED = 0x0C
_DEFAULT_EXT_ADV_HANDLE = 5
_DEFAULT_EXT_ADV_INTERVAL_UNITS = 0x000020  # 20 ms (32 * 0.625 ms)
def _hci_opcode(ogf: int, ocf: int) -> int:
    return ((ogf & 0x3F) << 10) | (ocf & 0x03FF)
_OP_LE_SET_ADV_PARAM = _hci_opcode(_HCI_OGF_LE, _HCI_OCF_LE_SET_ADV_PARAM)
def _hci_cmd(ogf: int, ocf: int, params: bytes) -> bytes:
    return _ST_HCI_CMD_HDR.pack(_HCI_PKT_COMMAND, _hci_opcode(ogf, ocf), len(params)) + params
@dataclass(slots=True)
class ProxyGattDescriptor:
    uuid: str
    handle: int
@dataclass(slots=True)
class ProxyGattCharacteristic:
    uuid: str
    handle: int
    properties: int = 0
    descriptors: list[ProxyGattDescriptor] = field(default_factory=list)
@dataclass(slots=True)
class ProxyGattService:
    uuid: str
    handle: int
    characteristics: list[ProxyGattCharacteristic] = field(default_factory=list)
class BleProxyError(Exception):
    """Raised when a proxy BLE operation fails with an optional HCI/GATT code."""

    def __init__(self, message: str, *, error_code: int = -1) -> None:
        super().__init__(message)
        self.error_code = int(error_code)
class ProxyBackendProtocol(Protocol):
    """Pluggable BLE adapter backend used by `EspHomeProxyServer`."""

    @property
    def adapter_mac(self) -> str: ...

    @property
    def connections_limit(self) -> int: ...

    @property
    def allocated_addresses(self) -> list[int]: ...

    @property
    def supports_adv_tx(self) -> bool: ...

    async def start(
        self,
        *,
        on_raw_adv: Callable[[int, int, int, bytes], None],
        on_gatt_notify: Callable[[int, int, bytes], None],
        on_peripheral_disconnect: Callable[[int, int], None],
    ) -> None: ...

    async def stop(self) -> None: ...

    async def set_scanner_mode(self, mode: int) -> None: ...

    async def connect(self, address: int, *, address_type: int = 0, use_cache: bool = False) -> int: ...

    async def disconnect(self, address: int) -> None: ...

    async def clear_cache(self, address: int) -> bool: ...

    async def get_services(self, address: int) -> list[ProxyGattService]: ...

    async def read_gatt(self, address: int, handle: int) -> bytes: ...

    async def write_gatt(self, address: int, handle: int, data: bytes, *, response: bool = False) -> None: ...

    async def read_descriptor(self, address: int, handle: int) -> bytes: ...

    async def write_descriptor(self, address: int, handle: int, data: bytes) -> None: ...

    async def set_notify(self, address: int, handle: int, *, enable: bool = True) -> None: ...

    async def send_mesh_pdu(self, net_pdu: bytes) -> bool: ...
def resolve_adapter_mac(adapter: str = "") -> str:
    """Resolve the local Bluetooth adapter MAC (`AA:BB:CC:DD:EE:FF`) with deterministic fallback."""
    hci_name = adapter.strip() or "hci0"
    if not hci_name.lower().startswith("hci"):
        hci_name = "hci0"
    sys_path = Path(f"/sys/class/bluetooth/{hci_name}/address")
    with contextlib.suppress(OSError):
        raw = sys_path.read_text(encoding="utf-8").strip().upper()
        if _MAC_PLAIN_RE.fullmatch(raw) and raw != "00:00:00:00:00:00":
            return raw
    node = _uuid_mod.getnode() & 0xFFFFFFFFFFFF
    b = bytearray(node.to_bytes(6, "big"))
    b[0] = (b[0] | 0x02) & 0xFE
    return ":".join(f"{x:02X}" for x in b)
def encode_gatt_properties(props: Iterable[str] | int) -> int:
    """Convert Bleak property names or int bitmask into standard 8-bit GATT properties."""
    if isinstance(props, int):
        return int(props) & 0xFF
    mask = 0
    for item in props:
        mask |= _GATT_PROP_BITS.get(str(item).strip().lower(), 0)
    return mask
def encode_esphome_uuid_fields(uuid_str: str, *, full_field: int, short_field: int) -> bytes:
    """Encode a GATT UUID into ESPHome `short_uuid` (16/32-bit SIG) or repeated `uint64`."""
    clean = str(uuid_str or "").strip().lower()
    if len(clean) in (4, 8) and all(ch in "0123456789abcdef" for ch in clean):
        return pb_field_varint(short_field, int(clean, 16), force=True)
    if clean.endswith(_BT_BASE_SUFFIX) and len(clean) == 36 and clean[:4] == "0000":
        short_val = int(clean[4:8], 16)
        return pb_field_varint(short_field, short_val, force=True)
    raw = _uuid_mod.UUID(clean).bytes
    hi, lo = struct.unpack(">QQ", raw)
    return pb_field_varint(full_field, hi, force=True) + pb_field_varint(full_field, lo, force=True)
def raw_ad_has_mesh_ad(raw_ad: bytes | memoryview) -> bool:
    """Return True if raw Bluetooth AD LTV bytes contain `0x2A` Mesh Message or `0x2B` Mesh Beacon."""
    mv = raw_ad if isinstance(raw_ad, memoryview) else memoryview(raw_ad)
    pos = 0
    n = len(mv)
    while pos < n:
        length = mv[pos]
        pos += 1
        if length == 0 or pos + length > n:
            break
        ad_type = mv[pos]
        if ad_type in (0x2A, 0x2B):
            return True
        pos += length
    return False
def build_raw_ad_from_bleak(adv_data: object, *, include_empty: bool = False) -> bytes:
    """Reconstruct Bluetooth Core Spec LTV AD bytes (`<= 62B`) from a Bleak `AdvertisementData`."""
    out = bytearray()

    def _append_ltv(ad_type: int, payload: bytes) -> None:
        if not payload:
            return
        total = 2 + len(payload)
        if total > 255 or len(out) + total > _MAX_RAW_AD_BYTES:
            return
        out.append(1 + len(payload))
        out.append(ad_type)
        out.extend(payload)

    sd = getattr(adv_data, "service_data", None)
    if isinstance(sd, dict) and sd:
        # Prioritize passive telemetry & SIG Mesh service UUIDs before auxiliary data
        ordered = (
            sorted(
                sd.items(),
                key=lambda kv: (0 if str(kv[0]).lower().startswith(_PRIORITY_SVC_UUID_PREFIXES) else 1),
            )
            if len(sd) > 1
            else sd.items()
        )
        for u_str, data_raw in ordered:
            u = str(u_str).strip().lower()
            raw_bytes = data_raw if isinstance(data_raw, (bytes, bytearray)) else bytes(data_raw or b"")
            if len(u) == 4 or (len(u) == 36 and u.endswith(_BT_BASE_SUFFIX) and u.startswith("0000")):
                if len(out) + 4 + len(raw_bytes) > _MAX_RAW_AD_BYTES:
                    continue
                u16 = int(u[:4], 16) if len(u) == 4 else int(u[4:8], 16)
                _append_ltv(0x16, _ST_U16_LE.pack(u16) + raw_bytes)
            elif len(out) + 18 + len(raw_bytes) <= _MAX_RAW_AD_BYTES:
                with contextlib.suppress(ValueError):
                    u128_le = _uuid_mod.UUID(u).bytes[::-1]
                    _append_ltv(0x21, u128_le + raw_bytes)

    su = getattr(adv_data, "service_uuids", None)
    if su:
        u16_list: list[int] = []
        u128_list: list[bytes] = []
        for u_str in su:
            u = str(u_str).strip().lower()
            if len(u) == 4 or (len(u) == 36 and u.endswith(_BT_BASE_SUFFIX) and u.startswith("0000")):
                with contextlib.suppress(ValueError):
                    u16_list.append(int(u[:4], 16) if len(u) == 4 else int(u[4:8], 16))
            else:
                with contextlib.suppress(ValueError):
                    u128_list.append(_uuid_mod.UUID(u).bytes[::-1])
        if u16_list:
            _append_ltv(0x03, b"".join(_ST_U16_LE.pack(x) for x in u16_list[:8]))
        if u128_list:
            _append_ltv(0x07, b"".join(u128_list[:2]))

    md = getattr(adv_data, "manufacturer_data", None)
    if isinstance(md, dict) and md:
        # Prioritize SwitchBot (0x0969) before other manufacturer frames
        md_ordered = (
            sorted(md.items(), key=lambda kv: (0 if (int(kv[0]) & 0xFFFF) == 0x0969 else 1))
            if len(md) > 1
            else md.items()
        )
        for cid, mbytes in md_ordered:
            raw_m = mbytes if isinstance(mbytes, (bytes, bytearray)) else bytes(mbytes or b"")
            if len(out) + 4 + len(raw_m) > _MAX_RAW_AD_BYTES:
                continue
            with contextlib.suppress(ValueError, TypeError):
                _append_ltv(0xFF, _ST_U16_LE.pack(int(cid) & 0xFFFF) + raw_m)

    lname = str(getattr(adv_data, "local_name", "") or "").strip()
    if lname:
        raw_name = lname.encode("utf-8", errors="ignore")
        avail = _MAX_RAW_AD_BYTES - len(out) - 2
        if avail >= 4 and raw_name:
            if len(raw_name) <= avail:
                _append_ltv(0x09, raw_name)
            else:
                _append_ltv(0x08, raw_name[:avail])

    if not out and not include_empty:
        return b""
    return bytes(out)
def _iter_hci_le_adv_reports(mv: memoryview):
    """Yield `(mac_le_mv, addr_type_bit, rssi, raw_ad_mv)` from an LE Meta Event packet."""
    plen = mv[2]
    if 3 + plen > len(mv) or plen < 2:
        return
    subevt = mv[3]
    num_reports = mv[4]
    if num_reports == 0:
        return
    pos = 5
    mv_len = len(mv)
    if subevt == _LE_SUBEVT_ADV_REPORT:
        for _ in range(num_reports):
            if pos + 9 > mv_len:
                break
            raw_addr_type = mv[pos + 1] & 0xFF
            mac_mv = mv[pos + 2 : pos + 8]
            dlen = mv[pos + 8]
            pos += 9
            if pos + dlen + 1 > mv_len:
                break
            raw_ad_mv = mv[pos : pos + dlen]
            pos += dlen
            rssi = _ST_I8.unpack_from(mv, pos)[0]
            pos += 1
            if dlen == 0 or rssi == 127:
                continue
            yield mac_mv, raw_addr_type & 1, int(rssi), raw_ad_mv
    elif subevt == _LE_SUBEVT_EXT_ADV_REPORT:
        for _ in range(num_reports):
            if pos + 24 > mv_len:
                break
            raw_addr_type = mv[pos + 2] & 0xFF
            mac_mv = mv[pos + 3 : pos + 9]
            rssi = _ST_I8.unpack_from(mv, pos + 13)[0]
            dlen = mv[pos + 23]
            pos += 24
            if pos + dlen > mv_len:
                break
            raw_ad_mv = mv[pos : pos + dlen]
            pos += dlen
            # 0xFF = anonymous Extended Advertising report (no valid advertiser address)
            if raw_addr_type == 0xFF or dlen == 0 or rssi == 127:
                continue
            yield mac_mv, raw_addr_type & 1, int(rssi), raw_ad_mv
def parse_hci_le_adv_event(pkt: bytes | memoryview) -> list[tuple[str, int, int, bytes]]:
    """Parse Linux raw HCI Event packet into `[(mac, addr_type, rssi, raw_ad), ...]`."""
    mv = pkt if isinstance(pkt, memoryview) else memoryview(pkt)
    if len(mv) < 5 or mv[0] != _HCI_PKT_EVENT or mv[1] != _EVT_LE_META_EVENT:
        return []
    out: list[tuple[str, int, int, bytes]] = []
    for mac_mv, addr_type, rssi, raw_ad_mv in _iter_hci_le_adv_reports(mv):
        mac = bytes(mac_mv)[::-1].hex(":").upper()
        out.append((mac, addr_type, rssi, bytes(raw_ad_mv)))
    return out
def build_hci_filter(
    type_mask: int,
    event_mask_lo: int,
    event_mask_hi: int,
    opcode: int = 0,
) -> bytes:
    """Pack Linux `<net/bluetooth/hci.h>` `struct hci_filter` (16 bytes with 2-byte tail alignment)."""
    return _ST_HCI_FILTER.pack(type_mask, event_mask_lo, event_mask_hi, opcode)
def build_hci_le_adv_commands(net_pdu: bytes) -> tuple[bytes, bytes, bytes, bytes]:
    """Build 4 raw HCI commands to broadcast one SIG Mesh `0x2A` ADV-Bearer PDU."""
    if not (14 <= len(net_pdu) <= 29):
        raise ValueError(f"BLE Mesh Network PDU must be 14..29 bytes (got {len(net_pdu)})")
    # Interval 0x00A0 (100ms), ADV_NONCONN_IND (0x03), own_addr=0x00, peer=0x00, ch=0x07, fp=0x00
    params_cmd = _hci_cmd(
        _HCI_OGF_LE,
        _HCI_OCF_LE_SET_ADV_PARAM,
        struct.pack("<HHBBB6sBB", 0x00A0, 0x00A0, 0x03, 0x00, 0x00, b"\x00" * 6, 0x07, 0x00),
    )
    ad_struct = bytes((1 + len(net_pdu), 0x2A)) + net_pdu
    ad_padded = ad_struct.ljust(31, b"\x00")
    data_cmd = _hci_cmd(_HCI_OGF_LE, _HCI_OCF_LE_SET_ADV_DATA, bytes((len(ad_struct),)) + ad_padded)
    enable_on = _hci_cmd(_HCI_OGF_LE, _HCI_OCF_LE_SET_ADV_ENABLE, b"\x01")
    enable_off = _hci_cmd(_HCI_OGF_LE, _HCI_OCF_LE_SET_ADV_ENABLE, b"\x00")
    return params_cmd, data_cmd, enable_on, enable_off
def build_hci_le_ext_adv_commands(
    net_pdu: bytes,
    *,
    handle: int = _DEFAULT_EXT_ADV_HANDLE,
    interval_units: int = _DEFAULT_EXT_ADV_INTERVAL_UNITS,
) -> tuple[bytes, bytes, bytes, bytes]:
    """Build 4 BLE 5.x Extended Advertising HCI commands emitting a legacy `ADV_NONCONN_IND` `0x2A` PDU."""
    if not (14 <= len(net_pdu) <= 29):
        raise ValueError(f"BLE Mesh Network PDU must be 14..29 bytes (got {len(net_pdu)})")
    h = int(handle) & 0xFF
    iv_int = max(0x000020, min(0xFFFFFF, int(interval_units)))
    iv_bytes = struct.pack("<I", iv_int)[:3]
    params_cmd = _hci_cmd(
        _HCI_OGF_LE,
        _HCI_OCF_LE_SET_EXT_ADV_PARAM,
        struct.pack(
            "<BH3s3sBBB6sBbBBBBB",
            h,
            0x0010,  # Legacy non-connectable non-scannable (ADV_NONCONN_IND)
            iv_bytes,
            iv_bytes,
            0x07,  # Primary channels 37, 38, 39
            0x00,  # Public own address
            0x00,
            b"\x00" * 6,
            0x00,  # Filter policy
            0x7F,  # Controller default TX power
            0x01,  # LE 1M primary PHY
            0x00,
            0x01,  # LE 1M secondary PHY
            0x00,
            0x00,
        ),
    )
    ad_struct = bytes((1 + len(net_pdu), 0x2A)) + net_pdu
    data_cmd = _hci_cmd(
        _HCI_OGF_LE,
        _HCI_OCF_LE_SET_EXT_ADV_DATA,
        struct.pack("<BBBB", h, 0x03, 0x01, len(ad_struct)) + ad_struct,
    )
    enable_on = _hci_cmd(
        _HCI_OGF_LE,
        _HCI_OCF_LE_SET_EXT_ADV_ENABLE,
        struct.pack("<BBBHB", 1, 1, h, 0, 0),
    )
    enable_off = _hci_cmd(
        _HCI_OGF_LE,
        _HCI_OCF_LE_SET_EXT_ADV_ENABLE,
        struct.pack("<BBBHB", 0, 1, h, 0, 0),
    )
    return params_cmd, data_cmd, enable_on, enable_off
def _parse_hci_index(adapter: str) -> int:
    m = _HCI_INDEX_RE.search(adapter.strip())
    return int(m.group(1)) if m else 0
