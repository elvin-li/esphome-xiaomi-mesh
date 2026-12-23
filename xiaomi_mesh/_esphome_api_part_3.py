from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.esphome_api', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_NATIVE = load_native()
_DECODE_ESPHOME_RAW_ADVS = _NATIVE.decode_esphome_raw_advs
_NATIVE_STREAM_CODEC = getattr(_NATIVE, "EsphomeStreamCodec", None)
_EMPTY_DICT: MappingProxyType[int, bytes] = MappingProxyType({})
_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")
# ESPHome Native API message IDs (esphome/components/api/api.proto)
MSG_HELLO_REQ = 1
MSG_HELLO_RESP = 2
MSG_CONNECT_REQ = 3
MSG_CONNECT_RESP = 4
MSG_DISCONNECT_REQ = 5
MSG_DISCONNECT_RESP = 6
MSG_PING_REQ = 7
MSG_PING_RESP = 8
MSG_DEVICE_INFO_REQ = 9
MSG_DEVICE_INFO_RESP = 10
MSG_LIST_ENTITIES_REQ = 11
MSG_LIST_ENTITIES_DONE = 19
MSG_LIST_ENTITIES_SERVICE_RESP = 41
MSG_EXECUTE_SERVICE_REQ = 42
MSG_BLE_SUB_ADV_REQ = 66
MSG_BLE_ADV_RESP = 67
MSG_BLE_DEVICE_REQ = 68
MSG_BLE_DEVICE_CONN_RESP = 69
MSG_BLE_GATT_SERVICES_REQ = 70
MSG_BLE_GATT_SERVICES_RESP = 71
MSG_BLE_GATT_SERVICES_DONE = 72
MSG_BLE_GATT_WRITE_REQ = 75
MSG_BLE_GATT_WRITE_DESC_REQ = 77
MSG_BLE_GATT_NOTIFY_REQ = 78
MSG_BLE_GATT_NOTIFY_DATA_RESP = 79
MSG_BLE_CONN_FREE_SUB_REQ = 80
MSG_BLE_CONN_FREE_RESP = 81
MSG_BLE_GATT_ERROR_RESP = 82
MSG_BLE_GATT_WRITE_RESP = 83
MSG_BLE_GATT_NOTIFY_RESP = 84
MSG_BLE_RAW_ADV_RESP = 93
MSG_BLE_SCANNER_STATE_RESP = 126
MSG_EXECUTE_SERVICE_RESP = 131
# BluetoothDeviceRequestType enum
BLE_REQ_DISCONNECT = 1
BLE_REQ_CONNECT_V3_WITH_CACHE = 4
BLE_REQ_CONNECT_V3_WITHOUT_CACHE = 5
# Common BLE HCI connection error codes
BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH = 0x3E  # 62
# BluetoothProxyFeature flags (esphome/components/bluetooth_proxy/bluetooth_proxy.h)
BLE_PROXY_FEATURE_ACTIVE_CONNECTIONS = 1 << 1  # 0x02
BLE_PROXY_FEATURE_REMOTE_CACHING = 1 << 2  # 0x04
FEATURE_STATE_AND_MODE = 1 << 6  # 0x40
# SubscribeBluetoothLEAdvertisementsRequest flags
BLE_ADV_FLAG_RAW = 1
NOISE_PROTOCOL_NAME = b"Noise_NNpsk0_25519_ChaChaPoly_SHA256"
NOISE_PROLOGUE = b"NoiseAPIInit\x00\x00"
NOISE_CLIENT_HELLO = b"\x01\x00\x00"
_NOISE_INIT_CK = hashlib.sha256(NOISE_PROTOCOL_NAME).digest()
_NOISE_DEFAULT_H = hashlib.sha256(_NOISE_INIT_CK + NOISE_PROLOGUE).digest()
_PING_INTERVAL_S = 15.0
_PING_TIMEOUT_S = 8.0
_RTT_EWMA_ALPHA = 0.3
_SUBSCRIPTION_RETRY_DELAYS = (10.0, 30.0, 60.0)
_SINGLE_BYTE_VARINTS = tuple(bytes([i]) for i in range(128))
_ST_U16_LE = struct.Struct("<H")
_ST_U32_LE = struct.Struct("<I")
_ST_NOISE_NONCE = struct.Struct("<IQ")
_ST_NOISE_DATA_HDR = struct.Struct(">HH")
_ST_NOISE_FRAME_HDR = struct.Struct(">BH")
_LARGE_BYTEARRAY_BYTES = 65536
def _decode_utf8(raw: bytes | bytearray | memoryview) -> str:
    return codecs.utf_8_decode(raw, "replace", True)[0]
def pb_decode_int32(val: int) -> int:
    v = int(val) & 0xFFFFFFFF
    return v - 0x100000000 if v >= 0x80000000 else v
def shrink_drained_bytearray(buf: object) -> None:
    """Release excess backing storage on drained >64 KiB `bytearray` buffers."""
    if isinstance(buf, bytearray) and not buf and sys.getsizeof(buf) > _LARGE_BYTEARRAY_BYTES:
        buf.clear()
_CLEANUPS: set[asyncio.Future[object]] = set()
def _retrieve_cleanup(fut: asyncio.Future[object]) -> None:
    _CLEANUPS.discard(fut)
    if not fut.cancelled():
        with contextlib.suppress(BaseException):
            fut.exception()
async def finish_cleanup(aw: Awaitable[_T], *, grace: float = 5.0) -> _T:
    """Await a cleanup coroutine shielded against a first cancellation."""
    fut: asyncio.Future[_T] = asyncio.ensure_future(aw)
    if not fut.done():
        _CLEANUPS.add(fut)  # type: ignore[arg-type]
    fut.add_done_callback(_retrieve_cleanup)  # type: ignore[arg-type]
    try:
        return await asyncio.shield(fut)
    except asyncio.CancelledError:
        if not fut.done():
            await asyncio.wait({fut}, timeout=grace)
        raise
def configure_tcp_socket(writer: asyncio.StreamWriter) -> None:
    """Enable `TCP_NODELAY` and `SO_KEEPALIVE` on a `StreamWriter` socket (best effort)."""
    sock = writer.get_extra_info("socket")
    if sock is None:
        return
    with contextlib.suppress(OSError, AttributeError):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    with contextlib.suppress(OSError, AttributeError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
# ---------------------------------------------------------------------------
# Minimal Protobuf Wire Codec (varint, zigzag, fixed32, length-delimited)
# ---------------------------------------------------------------------------

def pb_encode_varint(val: int) -> bytes:
    if 0 <= val < 128:
        return _SINGLE_BYTE_VARINTS[val]
    if 128 <= val < 0x4000:
        return bytes(((val & 0x7F) | 0x80, val >> 7))
    if val < 0:
        val &= 0xFFFFFFFFFFFFFFFF
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)
def pb_decode_varint(buf: bytes | memoryview, pos: int) -> tuple[int, int]:
    n = len(buf)
    if pos < n:
        b0 = buf[pos]
        if b0 < 0x80:
            return b0, pos + 1
        if pos + 1 < n:
            b1 = buf[pos + 1]
            if b1 < 0x80:
                return (b0 & 0x7F) | (b1 << 7), pos + 2
    result = 0
    shift = 0
    while pos < n:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("protobuf varint overflow")
    raise ValueError("truncated protobuf varint")
def pb_zigzag_decode(val: int) -> int:
    return (val >> 1) ^ -(val & 1)
def pb_zigzag_encode(val: int) -> int:
    return (val << 1) ^ (val >> 31)
def pb_tag(field_num: int, wire_type: int) -> bytes:
    return pb_encode_varint((field_num << 3) | wire_type)
def pb_field_varint(field_num: int, val: int, *, force: bool = False) -> bytes:
    if not val and not force:
        return b""
    return pb_tag(field_num, 0) + pb_encode_varint(val)
def pb_field_sint32(field_num: int, val: int, *, force: bool = False) -> bytes:
    if not val and not force:
        return b""
    return pb_tag(field_num, 0) + pb_encode_varint(pb_zigzag_encode(val) & 0xFFFFFFFF)
def pb_field_fixed32(field_num: int, val: int, *, force: bool = False) -> bytes:
    if not val and not force:
        return b""
    return pb_tag(field_num, 5) + _ST_U32_LE.pack(val & 0xFFFFFFFF)
def pb_field_bytes(field_num: int, data: bytes | bytearray | memoryview, *, force: bool = False) -> bytes:
    if not data and not force:
        return b""
    return b"".join((pb_tag(field_num, 2), pb_encode_varint(len(data)), data))
def pb_field_str(field_num: int, text: str, *, force: bool = False) -> bytes:
    return pb_field_bytes(field_num, text.encode("utf-8"), force=force)
def pb_iter_views(data: bytes | memoryview) -> Iterator[tuple[int, int, int | memoryview]]:
    """Yield `(field_num, wire_type, value)` using zero-copy `memoryview` slices."""
    mv = data if isinstance(data, memoryview) else memoryview(data)
    pos = 0
    n = len(mv)
    while pos < n:
        b0 = mv[pos]
        if b0 < 0x80:
            tag = b0
            pos += 1
        else:
            tag, pos = pb_decode_varint(mv, pos)
        fnum = tag >> 3
        wtype = tag & 0x07
        if wtype == 0:
            if pos < n and mv[pos] < 0x80:
                val = mv[pos]
                pos += 1
            else:
                val, pos = pb_decode_varint(mv, pos)
            yield fnum, wtype, val
        elif wtype == 1:
            if pos + 8 > n:
                break
            yield fnum, wtype, mv[pos : pos + 8]
            pos += 8
        elif wtype == 2:
            if pos < n and mv[pos] < 0x80:
                length = mv[pos]
                pos += 1
            else:
                length, pos = pb_decode_varint(mv, pos)
            if pos + length > n:
                break
            yield fnum, wtype, mv[pos : pos + length]
            pos += length
        elif wtype == 5:
            if pos + 4 > n:
                break
            yield fnum, wtype, mv[pos : pos + 4]
            pos += 4
        else:
            break
def pb_iter_fields(data: bytes | memoryview) -> list[tuple[int, int, object]]:
    """Decode all `(field_num, wire_type, value)` tuples from a protobuf message."""
    return [
        (fnum, wtype, val if wtype == 0 else bytes(val))  # type: ignore[arg-type]
        for fnum, wtype, val in pb_iter_views(data)
    ]
# ---------------------------------------------------------------------------
# Pure-Python Noise_NNpsk0_25519_ChaChaPoly_SHA256 (Noise Spec Revision 34)
# ---------------------------------------------------------------------------

def _hmac_sha256(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()
def _noise_hkdf2(chaining_key: bytes, ikm: bytes) -> tuple[bytes, bytes]:
    temp_key = _hmac_sha256(chaining_key, ikm)
    out1 = _hmac_sha256(temp_key, b"\x01")
    out2 = _hmac_sha256(temp_key, out1 + b"\x02")
    return out1, out2
def _noise_hkdf3(chaining_key: bytes, ikm: bytes) -> tuple[bytes, bytes, bytes]:
    temp_key = _hmac_sha256(chaining_key, ikm)
    out1 = _hmac_sha256(temp_key, b"\x01")
    out2 = _hmac_sha256(temp_key, out1 + b"\x02")
    out3 = _hmac_sha256(temp_key, out2 + b"\x03")
    return out1, out2, out3
def decode_noise_psk(psk_b64: str) -> bytes:
    raw = base64.b64decode(psk_b64.strip())
    if len(raw) != 32:
        raise ValueError(f"ESPHome Noise PSK must decode to 32 bytes (got {len(raw)})")
    return raw
class NoiseCipherState:
    """Noise ChaChaPoly CipherState with 64-bit little-endian counter nonce."""

    __slots__ = ("_aead", "n")
    _MAX_NONCE = (1 << 64) - 1

    def __init__(self, key: bytes | None = None) -> None:
        self._aead = ChaCha20Poly1305(key) if key is not None else None
        self.n: int = 0

    def initialize_key(self, key: bytes) -> None:
        self._aead = ChaCha20Poly1305(key)
        self.n = 0

    def encrypt_with_ad(self, ad: bytes, plaintext: bytes) -> bytes:
        aead = self._aead
        if aead is None:
            return plaintext
        n = self.n
        if n >= self._MAX_NONCE:
            raise ValueError("Noise cipher nonce exhausted; reconnect required")
        ct = aead.encrypt(_ST_NOISE_NONCE.pack(0, n), plaintext, ad)
        self.n = n + 1
        return ct

    def decrypt_with_ad(self, ad: bytes, ciphertext: bytes | memoryview) -> bytes:
        aead = self._aead
        if aead is None:
            return bytes(ciphertext) if isinstance(ciphertext, memoryview) else ciphertext
        n = self.n
        if n >= self._MAX_NONCE:
            raise ValueError("Noise cipher nonce exhausted; reconnect required")
        pt = aead.decrypt(_ST_NOISE_NONCE.pack(0, n), ciphertext, ad)
        self.n = n + 1
        return pt
class NoiseNNpsk0Handshake:
    """Noise_NNpsk0_25519_ChaChaPoly_SHA256 handshake (initiator and responder)."""

    __slots__ = ("_ck", "_cs", "_e_priv", "_h", "_initiator", "_psk", "_re_pub")

    def __init__(self, psk: bytes, *, initiator: bool = True, prologue: bytes = NOISE_PROLOGUE) -> None:
        if len(psk) != 32:
            raise ValueError("Noise PSK must be 32 bytes")
        self._psk = psk
        self._initiator = initiator
        self._e_priv: X25519PrivateKey | None = None
        self._re_pub: X25519PublicKey | None = None
        self._ck = _NOISE_INIT_CK
        self._cs = NoiseCipherState()
        if prologue == NOISE_PROLOGUE:
            self._h = _NOISE_DEFAULT_H
        else:
            self._h = _NOISE_INIT_CK
            self._mix_hash(prologue)

    def _mix_hash(self, data: bytes | memoryview) -> None:
        h = hashlib.sha256(self._h)
        h.update(data)
        self._h = h.digest()

    def _mix_key(self, ikm: bytes) -> None:
        self._ck, temp_k = _noise_hkdf2(self._ck, ikm)
        self._cs.initialize_key(temp_k)

    def _mix_key_and_hash(self, ikm: bytes) -> None:
        self._ck, temp_h, temp_k = _noise_hkdf3(self._ck, ikm)
        self._mix_hash(temp_h)
        self._cs.initialize_key(temp_k)

    def _encrypt_and_hash(self, plaintext: bytes) -> bytes:
        ct = self._cs.encrypt_with_ad(self._h, plaintext)
        self._mix_hash(ct)
        return ct

    def _decrypt_and_hash(self, ciphertext: bytes | memoryview) -> bytes:
        pt = self._cs.decrypt_with_ad(self._h, ciphertext)
        self._mix_hash(ciphertext)
        return pt

    def _split(self) -> tuple[NoiseCipherState, NoiseCipherState]:
        k1, k2 = _noise_hkdf2(self._ck, b"")
        c1 = NoiseCipherState(k1)
        c2 = NoiseCipherState(k2)
        return (c1, c2) if self._initiator else (c2, c1)

    def write_message_1(self, payload: bytes = b"") -> bytes:
        """Initiator message 1: `-> psk, e` (returns 48 bytes for empty payload)."""
        if not self._initiator:
            raise RuntimeError("only initiator writes message 1")
        self._mix_key_and_hash(self._psk)
        self._e_priv = X25519PrivateKey.generate()
        e_pub_bytes = self._e_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self._mix_hash(e_pub_bytes)
        self._mix_key(e_pub_bytes)
        ct = self._encrypt_and_hash(payload)
        return e_pub_bytes + ct

    def read_message_1(self, message: bytes) -> bytes:
        """Responder reads message 1 (`-> psk, e`)."""
        if self._initiator:
            raise RuntimeError("only responder reads message 1")
        if len(message) < 48:
            raise ValueError("truncated Noise message 1")
        self._mix_key_and_hash(self._psk)
        re_pub_bytes = message[:32]
        self._re_pub = X25519PublicKey.from_public_bytes(re_pub_bytes)
        self._mix_hash(re_pub_bytes)
        self._mix_key(re_pub_bytes)
        return self._decrypt_and_hash(message[32:])

    def write_message_2(self, payload: bytes = b"") -> tuple[bytes, NoiseCipherState, NoiseCipherState]:
        """Responder writes message 2 (`<- e, ee`) and splits `(encrypt_cs, decrypt_cs)`."""
        if self._initiator or self._re_pub is None:
            raise RuntimeError("invalid state for message 2")
        self._e_priv = X25519PrivateKey.generate()
        e_pub_bytes = self._e_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self._mix_hash(e_pub_bytes)
        self._mix_key(e_pub_bytes)
        dh_out = self._e_priv.exchange(self._re_pub)
        self._mix_key(dh_out)
        ct = self._encrypt_and_hash(payload)
        enc_cs, dec_cs = self._split()
        return e_pub_bytes + ct, enc_cs, dec_cs

    def read_message_2(self, message: bytes | memoryview) -> tuple[bytes, NoiseCipherState, NoiseCipherState]:
        """Initiator reads message 2 (`<- e, ee`) and splits `(encrypt_cs, decrypt_cs)`."""
        if not self._initiator or self._e_priv is None:
            raise RuntimeError("invalid state for message 2")
        if len(message) < 48:
            raise ValueError("truncated Noise message 2")
        mv = message if isinstance(message, memoryview) else memoryview(message)
        re_pub_bytes = bytes(mv[:32])
        re_pub = X25519PublicKey.from_public_bytes(re_pub_bytes)
        self._mix_hash(re_pub_bytes)
        self._mix_key(re_pub_bytes)
        dh_out = self._e_priv.exchange(re_pub)
        self._mix_key(dh_out)
        pt = self._decrypt_and_hash(mv[32:])
        enc_cs, dec_cs = self._split()
        return pt, enc_cs, dec_cs
# ---------------------------------------------------------------------------
# GATT Schema Structures
# ---------------------------------------------------------------------------

def _decode_esphome_uuid(parts: list[int], short_uuid: int) -> str:
    if short_uuid:
        return f"{short_uuid:08x}-0000-1000-8000-00805f9b34fb"
    if len(parts) == 2:
        h = f"{parts[0]:016x}{parts[1]:016x}"
        return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"
    if len(parts) == 1:
        return f"{parts[0]:08x}-0000-1000-8000-00805f9b34fb"
    return ""
@dataclass(frozen=True, slots=True)
class GattDescriptor:
    uuid: str
    handle: int
@dataclass(frozen=True, slots=True)
class GattCharacteristic:
    uuid: str
    handle: int
    properties: int = 0
    descriptors: list[GattDescriptor] = field(default_factory=list)

    @property
    def cccd_handle(self) -> int:
        for d in self.descriptors:
            du = d.uuid.lower()
            if du.startswith("00002902-") or du in ("2902", "0x2902"):
                return d.handle
        return 0
@dataclass(frozen=True, slots=True)
class GattService:
    uuid: str
    handle: int
    characteristics: list[GattCharacteristic] = field(default_factory=list)
@dataclass(frozen=True, slots=True)
class EspHomeDeviceInfo:
    name: str = ""
    mac_address: str = ""
    esphome_version: str = ""
    bluetooth_proxy_feature_flags: int = 0
    bluetooth_mac_address: str = ""
    api_version_major: int = 1
    api_version_minor: int = 10
@dataclass(frozen=True, slots=True)
class EspHomeServiceDef:
    name: str
    key: int
    args: tuple[tuple[str, int], ...] = ()
    supports_response: int = 0
def _append_pb_uuids(uuids: list[int], wtype: int, val: int | memoryview) -> None:
    if wtype == 0:
        uuids.append(int(val))  # type: ignore[arg-type]
    elif wtype == 2:
        sub = val  # type: ignore[assignment]
        p = 0
        while p < len(sub):
            v, p = pb_decode_varint(sub, p)
            uuids.append(v)
def _parse_gatt_descriptor(raw: bytes | memoryview) -> GattDescriptor:
    uuids: list[int] | None = None
    handle = 0
    short_uuid = 0
    for fnum, wtype, val in pb_iter_views(raw):
        if fnum == 1:
            if uuids is None:
                uuids = []
            _append_pb_uuids(uuids, wtype, val)
        elif fnum == 2 and wtype == 0:
            handle = int(val)  # type: ignore[arg-type]
        elif fnum == 3 and wtype == 0:
            short_uuid = int(val)  # type: ignore[arg-type]
    return GattDescriptor(uuid=_decode_esphome_uuid(uuids or (), short_uuid), handle=handle)
def _parse_gatt_characteristic(raw: bytes | memoryview) -> GattCharacteristic:
    uuids: list[int] | None = None
    handle = 0
    props = 0
    descs: list[GattDescriptor] = []
    short_uuid = 0
    for fnum, wtype, val in pb_iter_views(raw):
        if fnum == 1:
            if uuids is None:
                uuids = []
            _append_pb_uuids(uuids, wtype, val)
        elif fnum == 2 and wtype == 0:
            handle = int(val)  # type: ignore[arg-type]
        elif fnum == 3 and wtype == 0:
            props = int(val)  # type: ignore[arg-type]
        elif fnum == 4 and wtype == 2:
            descs.append(_parse_gatt_descriptor(val))  # type: ignore[arg-type]
        elif fnum == 5 and wtype == 0:
            short_uuid = int(val)  # type: ignore[arg-type]
    return GattCharacteristic(
        uuid=_decode_esphome_uuid(uuids or (), short_uuid),
        handle=handle,
        properties=props,
        descriptors=descs,
    )
def _parse_gatt_service(raw: bytes | memoryview) -> GattService:
    uuids: list[int] | None = None
    handle = 0
    chars: list[GattCharacteristic] = []
    short_uuid = 0
    for fnum, wtype, val in pb_iter_views(raw):
        if fnum == 1:
            if uuids is None:
                uuids = []
            _append_pb_uuids(uuids, wtype, val)
        elif fnum == 2 and wtype == 0:
            handle = int(val)  # type: ignore[arg-type]
        elif fnum == 3 and wtype == 2:
            chars.append(_parse_gatt_characteristic(val))  # type: ignore[arg-type]
        elif fnum == 4 and wtype == 0:
            short_uuid = int(val)  # type: ignore[arg-type]
    return GattService(uuid=_decode_esphome_uuid(uuids or (), short_uuid), handle=handle, characteristics=chars)
def _parse_uuid16_str(raw_uuid: str) -> int | None:
    clean = raw_uuid.strip().lower()
    if clean.startswith("0x"):
        clean = clean[2:]
    if 1 <= len(clean) <= 4:
        with contextlib.suppress(ValueError):
            return int(clean, 16)
        return None
    if len(clean) == 36 and clean.startswith("0000") and clean.endswith("-0000-1000-8000-00805f9b34fb"):
        with contextlib.suppress(ValueError):
            return int(clean[4:8], 16)
    return None
def _parse_legacy_service_data(raw: bytes | memoryview) -> tuple[str, bytes]:
    uuid_str = ""
    legacy_data = b""
    data = b""
    for fnum, wtype, val in pb_iter_views(raw):
        if fnum == 1 and wtype == 2:
            uuid_str = _decode_utf8(val)  # type: ignore[arg-type]
        elif fnum == 2 and wtype == 2:
            legacy_data = bytes(val)  # type: ignore[arg-type]
        elif fnum == 3 and wtype == 2:
            data = bytes(val)  # type: ignore[arg-type]
    return uuid_str, data or legacy_data
