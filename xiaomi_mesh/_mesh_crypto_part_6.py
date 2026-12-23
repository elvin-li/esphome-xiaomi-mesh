from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mesh_crypto', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_NATIVE = load_native()
_MATCH_PROXY_SERVICE_DATA = _NATIVE.match_proxy_service_data
_ENCRYPT_NETWORK_PDU = _NATIVE.encrypt_network_pdu
_DECRYPT_NETWORK_PDU = _NATIVE.decrypt_network_pdu
_ENCRYPT_ACCESS_PAYLOAD = _NATIVE.encrypt_access_payload
_DECRYPT_ACCESS_PAYLOAD = _NATIVE.decrypt_access_payload
_PACK_TWO_KEY_INDEXES = _NATIVE.pack_two_key_indexes
_ENCODE_CONFIG_COMPOSITION_DATA_GET = _NATIVE.encode_config_composition_data_get
_ENCODE_CONFIG_APPKEY_ADD = _NATIVE.encode_config_appkey_add
_ENCODE_CONFIG_MODEL_APP_BIND = _NATIVE.encode_config_model_app_bind
_PARSE_COMPOSITION_DATA_PAGE0 = _NATIVE.parse_composition_data_page0
_DECODE_ACCESS_MESSAGE = _NATIVE.decode_access_message
GATT_PROV_SERVICE_UUID = "00001827-0000-1000-8000-00805f9b34fb"
GATT_PROV_DATA_IN_UUID = "00002adb-0000-1000-8000-00805f9b34fb"
GATT_PROV_DATA_OUT_UUID = "00002adc-0000-1000-8000-00805f9b34fb"
GATT_PROXY_SERVICE_UUID = "00001828-0000-1000-8000-00805f9b34fb"
GATT_PROXY_DATA_IN_UUID = "00002add-0000-1000-8000-00805f9b34fb"
GATT_PROXY_DATA_OUT_UUID = "00002ade-0000-1000-8000-00805f9b34fb"
# SIG Mesh Foundation Configuration Model opcodes (Section 4.3.4)
OP_CFG_APPKEY_ADD = b"\x00"
OP_CFG_COMPOSITION_DATA_STATUS = b"\x02"
OP_CFG_APPKEY_STATUS = b"\x80\x03"
OP_CFG_COMPOSITION_DATA_GET = b"\x80\x08"
OP_CFG_MODEL_APP_BIND = b"\x80\x3d"
OP_CFG_MODEL_APP_STATUS = b"\x80\x3e"
OP_CFG_NODE_RESET_STATUS = b"\x80\x4a"
# Common SIG Mesh server model IDs for auto-binding & category inference
SIG_MODEL_GEN_ONOFF_SERVER = 0x1000
SIG_MODEL_GEN_LEVEL_SERVER = 0x1002
SIG_MODEL_LIGHT_LIGHTNESS_SERVER = 0x1300
SIG_MODEL_LIGHT_CTL_SERVER = 0x1303
SIG_MODEL_LIGHT_CTL_TEMP_SERVER = 0x1306
SIG_MODEL_LIGHT_HSL_SERVER = 0x1307
SIG_MODEL_LIGHT_HSL_HUE_SERVER = 0x130A
SIG_MODEL_LIGHT_HSL_SAT_SERVER = 0x130B
BINDABLE_SIG_SERVER_MODELS = frozenset(
    {
        SIG_MODEL_GEN_ONOFF_SERVER,
        SIG_MODEL_GEN_LEVEL_SERVER,
        SIG_MODEL_LIGHT_LIGHTNESS_SERVER,
        SIG_MODEL_LIGHT_CTL_SERVER,
        SIG_MODEL_LIGHT_CTL_TEMP_SERVER,
        SIG_MODEL_LIGHT_HSL_SERVER,
        SIG_MODEL_LIGHT_HSL_HUE_SERVER,
        SIG_MODEL_LIGHT_HSL_SAT_SERVER,
    }
)
PROXY_MSG_NETWORK = 0x00
PROXY_MSG_BEACON = 0x01
PROXY_MSG_CONFIG = 0x02
PROXY_MSG_PROV = 0x03
PROXY_CFG_SET_FILTER_TYPE = 0x00
PROXY_CFG_FILTER_STATUS = 0x03
PROXY_FILTER_BLACKLIST = 0x01
MESH_GROUP_ADDR_MIN = 0xC000
MESH_GROUP_ADDR_MAX = 0xFEFF
# Xiaomi Vendor Model (Company ID 0x038F -> LE bytes 0x8F 0x03)
XIAOMI_COMPANY_LE = b"\x8f\x03"
OP_MIOT_GET = b"\xc1\x8f\x03"
OP_MIOT_SET = b"\xc3\x8f\x03"
OP_MIOT_SET_UNACK = b"\xc4\x8f\x03"
OP_MIOT_STATUS = b"\xc5\x8f\x03"
OP_MIOT_ACTION_ACK = b"\xc6\x8f\x03"
OP_MIOT_EVENT = b"\xc8\x8f\x03"
OP_MIOT_EVENT_IND = b"\xcb\x8f\x03"
OP_MIOT_INDICATION = b"\xce\x8f\x03"
OP_MIOT_INDICATION_ACK = b"\xcf\x8f\x03"
# Vendor Model miot_payload_t type field (vendor_mesh_state_t.type)
MIOT_TYPE_NUMBER = 0
MIOT_TYPE_BOOL = 1
MIOT_TYPE_FLOAT = 2
MIOT_TYPE_STRING = 3
# Standard SIG Mesh 2-byte big-endian opcodes (Mesh 1.0 & Mesh 2.0)
OP_GEN_ONOFF_GET = b"\x82\x01"
OP_GEN_ONOFF_SET = b"\x82\x02"
OP_GEN_ONOFF_SET_UNACK = b"\x82\x03"
OP_GEN_ONOFF_STATUS = b"\x82\x04"
OP_GEN_LEVEL_GET = b"\x82\x05"
OP_GEN_LEVEL_SET = b"\x82\x06"
OP_GEN_LEVEL_SET_UNACK = b"\x82\x07"
OP_GEN_LEVEL_STATUS = b"\x82\x08"
OP_LIGHTNESS_GET = b"\x82\x4b"
OP_LIGHTNESS_SET = b"\x82\x4c"
OP_LIGHTNESS_SET_UNACK = b"\x82\x4d"
OP_LIGHTNESS_STATUS = b"\x82\x4e"
OP_CTL_GET = b"\x82\x5d"
OP_CTL_SET_UNACK = b"\x82\x5f"
OP_CTL_STATUS = b"\x82\x60"
OP_CTL_TEMP_GET = b"\x82\x61"
OP_CTL_TEMP_SET = b"\x82\x64"
OP_CTL_TEMP_SET_UNACK = b"\x82\x65"
OP_CTL_TEMP_STATUS = b"\x82\x66"
OP_LIGHT_HSL_GET = b"\x82\x6d"
OP_LIGHT_HSL_SET = b"\x82\x76"
OP_LIGHT_HSL_SET_UNACK = b"\x82\x77"
OP_LIGHT_HSL_STATUS = b"\x82\x78"
_MAX_SAR_BYTES = 1024
_MAX_SEG_SESSIONS = 64
_MAX_REPLAY_CACHE = 1024
_MAX_RAW_ADV_DEDUP = 512
_SEG_TIMEOUT_S = 15.0
_SEG_PARTIAL_ACK_AFTER_S = 1.2
_TX_SEG_CACHE_MAX = 16
_TX_SEG_TTL_S = 5.0
_UNKNOWN_SOURCES_MAX = 64
_LIGHT_CATEGORIES = frozenset({"light", "dimmer", "cct_light", "rgb_light"})
_CATEGORY_PRIORITY: dict[str, int] = {
    "rgb_light": 6,
    "cct_light": 5,
    "light": 4,
    "dimmer": 3,
    "sensor": 2,
    "curtain": 2,
    "climate": 2,
    "plug": 1,
    "switch": 0,
}
def _categories_compatible(cat_a: str, cat_b: str, *, same_mac: bool) -> bool:
    if cat_a == cat_b:
        return True
    if cat_a in ("switch", "plug") and cat_b in ("switch", "plug"):
        return True
    if cat_a in _LIGHT_CATEGORIES and cat_b in _LIGHT_CATEGORIES:
        return True
    return bool(
        same_mac
        and cat_a not in ("sensor", "curtain", "climate")
        and cat_b not in ("sensor", "curtain", "climate")
    )
_MAC_SEP_RE = re.compile(r"[:\-\.\s]")
_HEX12_RE = re.compile(r"[0-9A-F]{12}")
_ST_I8 = struct.Struct("<b")
_ST_U16_LE = struct.Struct("<H")
_ST_U16_BE = struct.Struct(">H")
_ST_I16_LE = struct.Struct("<h")
_ST_U32_LE = struct.Struct("<I")
_ST_U32_BE = struct.Struct(">I")
_ST_I32_LE = struct.Struct("<i")
_ST_F32_LE = struct.Struct("<f")
_ST_HB_LE = struct.Struct("<HB")
_ST_hB_LE = struct.Struct("<hB")
_ST_HhB_LE = struct.Struct("<HhB")
_ST_HHhB_LE = struct.Struct("<HHhB")
_ST_2H_LE = struct.Struct("<HH")
_ST_3H_LE = struct.Struct("<HHH")
_ST_3HB_LE = struct.Struct("<HHHB")
_ST_5H_LE = struct.Struct("<HHHHH")
_ST_HBB_LE = struct.Struct("<HBB")
def has_crypto() -> bool:
    """Return True if the compiled Rust crypto engine is available."""
    return _pc.has_crypto()
def mesh_values_match(
    reported: object,
    target: object,
    *,
    category: str = "",
    piid: int = 0,
) -> bool:
    """Return True when a reported Mesh property state satisfies a target write."""
    return _pc.mesh_values_match(reported, target, category=category, piid=piid)
def aes_cmac(key: bytes, msg: bytes) -> bytes:
    """Compute AES-128-CMAC."""
    return _pc.aes_cmac(key, msg)
def s1(m: bytes) -> bytes:
    """SIG Mesh s1 salt generation function (Section 3.8.2.4)."""
    return _pc.s1(m)
def k1(n: bytes, salt: bytes, p: bytes) -> bytes:
    """SIG Mesh k1 derivation function (Section 3.8.2.5)."""
    return _pc.k1(n, salt, p)
def k2(n: bytes, p: bytes = b"\x00") -> tuple[int, bytes, bytes]:
    """Derive `(NID, EncryptionKey, PrivacyKey)` from 16-byte `NetKey` (Section 3.8.2.6)."""
    return _pc.k2(n, p)
def k3(n: bytes) -> bytes:
    """Derive 8-byte `NetworkID` from 16-byte `NetKey` (Section 3.8.2.7)."""
    return _pc.k3(n)
def k4(n: bytes) -> int:
    """Derive 6-bit `AID` from 16-byte `AppKey` (Section 3.8.2.8)."""
    return _pc.k4(n)
def derive_identity_key(net_key: bytes) -> bytes:
    """Derive 16-byte `IdentityKey` for Node Identity matching (Section 3.8.6.3.2)."""
    return _pc.derive_identity_key(net_key)
def derive_beacon_key(net_key: bytes) -> bytes:
    """Derive 16-byte `BeaconKey` for Secure Network Beacon authentication (Section 3.8.6.3.1)."""
    return _pc.derive_beacon_key(net_key)
def match_proxy_service_data(
    service_data: bytes,
    network_id: bytes,
    *,
    identity_key: bytes = b"",
    known_addresses: Iterable[int] | None = None,
    id_ecb: Any = None,
    id_enc: Any = None,
    scratch_in: bytearray | None = None,
    scratch_out: bytearray | None = None,
) -> tuple[bool, int | None]:
    """Check if `0x1828` GATT Proxy Service Data belongs to our Mesh network."""
    del id_ecb, id_enc, scratch_in, scratch_out
    if not service_data or len(network_id) != 8:
        return False, None
    ik = identity_key if len(identity_key) == 16 else None
    addrs = [int(a) & 0xFFFF for a in known_addresses] if known_addresses else None
    return _MATCH_PROXY_SERVICE_DATA(bytes(service_data), bytes(network_id), ik, addrs)
@functools.lru_cache(maxsize=64)
def _verify_beacon_cached(beacon22: bytes, beacon_key: bytes) -> tuple[int, int] | None:
    calc = aes_cmac(beacon_key, beacon22[1:14])[:8]
    if not hmac.compare_digest(calc, beacon22[14:22]):
        return None
    return beacon22[1], _ST_U32_BE.unpack_from(beacon22, 10)[0]
def verify_secure_network_beacon(beacon: bytes, network_id: bytes, beacon_key: bytes) -> dict | None:
    """Verify a 22-byte Secure Network Beacon (`0x01 | flags | net_id[8] | iv_index[4] | auth[8]`)."""
    return _pc.verify_secure_network_beacon(beacon, network_id, beacon_key)
def sar_encode(msg_type: int, payload: bytes, mtu: int = 23) -> list[bytes]:
    """Encode a Proxy PDU into one or more GATT Proxy SAR chunks (Section 6.3.1)."""
    return _pc.sar_encode(msg_type, payload, mtu=mtu)
class ProxySarAssembler:
    """Reassemble incoming `0x2ADE` GATT Proxy SAR notifications (with SIG Mesh 20s SAR timeout)."""

    __slots__ = ("_buf", "_msg_type", "_started_at")
    _SAR_TIMEOUT_S = 20.0

    def __init__(self) -> None:
        self._msg_type: int | None = None
        self._buf = bytearray()
        self._started_at: float = 0.0

    def reset(self) -> None:
        self._msg_type = None
        self._buf.clear()
        self._started_at = 0.0

    def feed(self, chunk: bytes) -> tuple[int, bytes] | None:
        if not chunk:
            return None
        b0 = chunk[0]
        sar = (b0 >> 6) & 0x03
        mtype = b0 & 0x3F
        if sar == 0b00:
            if self._msg_type is not None:
                self.reset()
            return mtype, chunk[1:]
        now = time.monotonic()
        if self._msg_type is not None and self._started_at > 0.0 and (now - self._started_at) > self._SAR_TIMEOUT_S:
            self.reset()
        body = memoryview(chunk)[1:]
        if sar == 0b01:
            if len(body) > _MAX_SAR_BYTES:
                self.reset()
                return None
            self._msg_type = mtype
            self._buf = bytearray(body)
            self._started_at = now
            return None
        if self._msg_type != mtype:
            self.reset()
            return None
        if len(self._buf) + len(body) > _MAX_SAR_BYTES:
            self.reset()
            return None
        self._buf.extend(body)
        if sar == 0b11:
            out = (mtype, bytes(self._buf))
            self.reset()
            return out
        return None
def encrypt_network_pdu(
    *,
    nid: int,
    enc_key: bytes,
    priv_key: bytes,
    iv_index: int,
    ctl: bool,
    ttl: int,
    seq: int,
    src: int,
    dst: int,
    transport_pdu: bytes,
    is_proxy_config: bool = False,
    enc_ccm: Any = None,
    priv_ecb: Any = None,
    priv_enc: Any = None,
    scratch_in: bytearray | None = None,
    scratch_out: bytearray | None = None,
) -> bytes:
    """Encrypt & obfuscate a SIG Mesh Network PDU or Proxy Configuration PDU via Rust."""
    del enc_ccm, priv_ecb, priv_enc, scratch_in, scratch_out
    return _ENCRYPT_NETWORK_PDU(
        nid & 0x7F,
        enc_key,
        priv_key,
        iv_index & 0xFFFFFFFF,
        bool(ctl),
        ttl & 0x7F,
        seq & 0xFFFFFF,
        src & 0xFFFF,
        dst & 0xFFFF,
        bytes(transport_pdu),
        bool(is_proxy_config),
    )
@dataclass(frozen=True, slots=True)
class DecryptedNetworkPdu:
    iv_index: int
    nid: int
    ctl: bool
    ttl: int
    seq: int
    src: int
    dst: int
    transport_pdu: bytes
def decrypt_network_pdu(
    pdu: bytes,
    *,
    nid: int,
    enc_key: bytes,
    priv_key: bytes,
    iv_index: int,
    is_proxy_config: bool = False,
    enc_ccm4: Any = None,
    enc_ccm8: Any = None,
    priv_ecb: Any = None,
    priv_enc: Any = None,
    scratch_in: bytearray | None = None,
    scratch_out: bytearray | None = None,
) -> DecryptedNetworkPdu | None:
    """De-obfuscate & decrypt a SIG Mesh Network or Proxy Configuration PDU via Rust."""
    del enc_ccm4, enc_ccm8, priv_ecb, priv_enc, scratch_in, scratch_out
    res = _DECRYPT_NETWORK_PDU(
        bytes(pdu),
        nid & 0x7F,
        enc_key,
        priv_key,
        iv_index & 0xFFFFFFFF,
        bool(is_proxy_config),
    )
    if res is None:
        return None
    return DecryptedNetworkPdu(
        iv_index=res["iv_index"],
        nid=res["nid"],
        ctl=res["ctl"],
        ttl=res["ttl"],
        seq=res["seq"],
        src=res["src"],
        dst=res["dst"],
        transport_pdu=res["transport_pdu"],
    )
def encrypt_access_payload(
    *,
    app_key: bytes,
    iv_index: int,
    seq: int,
    src: int,
    dst: int,
    access_payload: bytes,
    aszmic: int = 0,
    is_dev_key: bool = False,
    ccm: Any = None,
) -> bytes:
    """Encrypt Upper Transport Access payload with `AppKey` (0x01) or `DevKey` (0x02) via Rust."""
    del ccm
    return _ENCRYPT_ACCESS_PAYLOAD(
        app_key,
        iv_index & 0xFFFFFFFF,
        seq & 0xFFFFFF,
        src & 0xFFFF,
        dst & 0xFFFF,
        bytes(access_payload),
        int(aszmic) & 1,
        bool(is_dev_key),
    )
def decrypt_access_payload(
    *,
    app_key: bytes,
    iv_index: int,
    seq: int,
    src: int,
    dst: int,
    enc_access: bytes,
    aszmic: int = 0,
    is_dev_key: bool = False,
    ccm: Any = None,
) -> bytes | None:
    """Decrypt Upper Transport Access payload with `AppKey` (0x01) or `DevKey` (0x02) via Rust."""
    del ccm
    return _DECRYPT_ACCESS_PAYLOAD(
        app_key,
        iv_index & 0xFFFFFFFF,
        seq & 0xFFFFFF,
        src & 0xFFFF,
        dst & 0xFFFF,
        bytes(enc_access),
        int(aszmic) & 1,
        bool(is_dev_key),
    )
@dataclass(frozen=True, slots=True)
class MeshSpecRule:
    """One MIoT-Spec <-> Mesh opcode mapping rule."""

    siid: int
    piid: int
    fmt: str  # bool, uint8, int8, uint16, int16, uint32, int32, float, string, hex
    index: int = 0  # element offset from pri_address
    notify: str = "C5"  # uppercase hex: 8204, 824E, 8260, 8266, 8278, 8208, C5
    name: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "notify", self.notify.upper())
def is_group_address(addr: int) -> bool:
    """Return True if `addr` is a SIG Mesh group multicast address (`0xC000..0xFEFF`)."""
    return _pc.is_group_address(addr)
@functools.lru_cache(maxsize=256)
def _normalize_mac_cached(text: str) -> str:
    clean = _MAC_SEP_RE.sub("", text).upper()
    if not _HEX12_RE.fullmatch(clean):
        return ""
    return ":".join(clean[i : i + 2] for i in range(0, 12, 2))
def normalize_mac(raw: str) -> str:
    """Normalize a BLE MAC address to `AA:BB:CC:DD:EE:FF`, or return `""` if invalid."""
    text = str(raw or "").strip()
    if not text:
        return ""
    return _normalize_mac_cached(text)
def parse_mesh_address(raw: object, *, allow_group: bool = False) -> int:
    """Parse a Mesh unicast (`0x0001..0x7FFF`) or group (`0xC000..0xFEFF`) address; return `0` if invalid."""
    return _pc.parse_mesh_address(raw, allow_group=allow_group)
@dataclass(slots=True)
class MeshDevice:
    """BLE Mesh 1.0 / 2.0 / SIG Mesh device record."""

    did: str
    name: str = ""
    mac: str = ""
    pdid: int = 0
    model: str = ""
    urn: str = ""
    pri_address: int = 0
    ele_num: int = 1
    mesh_type: int = 0  # 0 = Mesh 1.0, 1 = Mesh 2.0
    category: str = "switch"  # light | switch | dimmer | cct_light | rgb_light | sensor | plug | curtain | climate
    proto: str = "auto"  # auto | sig | miot (0x038F Vendor Model)
    learned_proto: str = ""  # "" | sig | miot (auto-detected from device reports)
    sig_lightness_scale: str = ""  # "" | "pct" (auto-detected 0..100 SIG lightness)
    dev_key: str = ""  # Optional 32-hex DeviceKey (never leaked in to_dict)
    room: str = ""
    saved: bool = True  # False when auto-discovered from live traffic before user saves
    last_rssi: int = -75
    last_seen: float = 0.0
    last_bearer: str = ""
    last_proxy: str = ""
    last_event: str = ""
    last_values: dict[tuple[int, int], object] = field(default_factory=dict)
    learned_rules: dict[tuple[int, int], MeshSpecRule] = field(default_factory=dict)
    seen_addrs: set[int] = field(default_factory=set)
    restore_prefs: dict[str, Any] = field(default_factory=dict)
    factory_reset_pending: bool = False
    factory_reset_at: float = 0.0
    member_dids: tuple[str, ...] = ()
    spec: Any = field(default=None, repr=False, compare=False)

    @property
    def is_group(self) -> bool:
        """True when `pri_address` is a SIG Mesh group multicast address (`0xC000..0xFEFF`)."""
        return is_group_address(self.pri_address)

    def switch_siids(self) -> list[int]:
        """Return ordered controllable `siid` channels for switch/plug devices (including non-consecutive MIoT siids)."""
        if self.category in ("switch", "plug") and self.spec is not None and getattr(self.spec, "switch_siids", ()):
            return list(self.spec.switch_siids)
        base = [2 + i for i in range(max(1, min(16, self.ele_num)))]
        if self.category not in ("switch", "plug"):
            return base
        extra: set[int] = set()
        for (s, p), r in self.learned_rules.items():
            if p == 1 and 2 <= s <= 12 and r.fmt == "bool" and s not in base:
                extra.add(s)
        for (s, p), v in self.last_values.items():
            if p == 1 and 2 <= s <= 12 and isinstance(v, bool) and s not in base:
                extra.add(s)
        if not extra:
            return base
        return base + sorted(extra)

    def to_dict(self) -> dict:
        out = {
            "did": self.did,
            "name": self.name,
            "mac": self.mac,
            "pdid": self.pdid,
            "model": self.model,
            "urn": self.urn,
            "pri_address": self.pri_address,
            "is_group": self.is_group,
            "ele_num": self.ele_num,
            "mesh_type": self.mesh_type,
            "category": self.category,
            "proto": self.proto,
            "learned_proto": self.learned_proto,
            "room": self.room,
            "saved": self.saved,
            "factory_reset_pending": self.factory_reset_pending,
            "has_dev_key": bool(self.dev_key),
            "last_rssi": self.last_rssi,
            "last_seen": self.last_seen,
            "last_bearer": self.last_bearer,
            "last_proxy": self.last_proxy,
            "age_s": round(max(0.0, time.monotonic() - self.last_seen), 1) if self.last_seen > 0 else None,
            "last_event": self.last_event,
            "values": {f"{s}:{p}": v for (s, p), v in self.last_values.items()},
        }
        if self.category in ("switch", "plug"):
            out["channels"] = self.switch_siids()
        if self.spec is not None:
            out["spec"] = self.spec.to_ui_summary(self.last_values)
        return out
