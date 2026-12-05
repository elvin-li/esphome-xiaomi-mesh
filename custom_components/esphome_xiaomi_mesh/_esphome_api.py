"""Pure-Python ESPHome Native API (:6053) client with Bluetooth Proxy & Noise NNpsk0.

Implements the official ESPHome Native API wire protocol (`esphome/components/api/api.proto`)
using only Python stdlib + `cryptography` (X25519 + ChaCha20Poly1305) — zero
`protobuf`, `aioesphomeapi`, or `noiseprotocol` native extension dependencies.

Supported transport modes:
  - Plaintext (`0x00` preamble): `[0x00][varint_len][varint_msg_type][protobuf]`
  - Noise Encryption (`0x01` preamble): `Noise_NNpsk0_25519_ChaChaPoly_SHA256`
    with ESPHome prologue `b"NoiseAPIInit\\x00\\x00"`, ServerHello parsing, and
    encrypted transport frames `[0x01][len_u16be][AEAD(u16be_type || u16be_len || pb)]`.

Supported Bluetooth Proxy & Service RPCs:
  - `HelloRequest` (1) / `HelloResponse` (2)
  - `PingRequest` (7) / `PingResponse` (8)
  - `DeviceInfoRequest` (9) / `DeviceInfoResponse` (10)
  - `ListEntitiesRequest` (11) -> `ListEntitiesServicesResponse` (41) / `Done` (19)
  - `ExecuteServiceRequest` (42) (for optional `xiaomi_mesh_adv.send_mesh_pdu`)
  - `SubscribeBluetoothLEAdvertisementsRequest` (66, `flags=1`) ->
    `BluetoothLERawAdvertisementsResponse` (93)
  - `BluetoothDeviceRequest` (68: CONNECT_V3 / DISCONNECT) ->
    `BluetoothDeviceConnectionResponse` (69)
  - `BluetoothGATTGetServicesRequest` (70) -> `ServicesResponse` (71) / `Done` (72)
  - `BluetoothGATTWriteRequest` (75) -> `WriteResponse` (83)
  - `BluetoothGATTNotifyRequest` (78) -> `NotifyResponse` (84) + `NotifyDataResponse` (79)
  - `SubscribeBluetoothConnectionsFreeRequest` (80) -> `ConnectionsFreeResponse` (81)
  - `BluetoothGATTErrorResponse` (82)
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import struct
from dataclasses import dataclass, field
from typing import Callable

try:
    from .mibeacon import ParsedBleAdv, mac_int_to_str, parse_raw_ble_adv
except ImportError:
    from ._mibeacon import ParsedBleAdv, mac_int_to_str, parse_raw_ble_adv

_LOGGER = logging.getLogger(__name__)

# ESPHome Native API Message IDs (verified against esphome/components/api/api.proto)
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
MSG_BLE_DEVICE_REQ = 68
MSG_BLE_DEVICE_CONN_RESP = 69
MSG_BLE_GATT_SERVICES_REQ = 70
MSG_BLE_GATT_SERVICES_RESP = 71
MSG_BLE_GATT_SERVICES_DONE = 72
MSG_BLE_GATT_READ_REQ = 73
MSG_BLE_GATT_READ_RESP = 74
MSG_BLE_GATT_WRITE_REQ = 75
MSG_BLE_GATT_WRITE_DESC_REQ = 77
MSG_BLE_GATT_NOTIFY_REQ = 78
MSG_BLE_GATT_NOTIFY_DATA_RESP = 79
MSG_BLE_CONN_FREE_SUB_REQ = 80
MSG_BLE_CONN_FREE_RESP = 81
MSG_BLE_GATT_ERROR_RESP = 82
MSG_BLE_GATT_WRITE_RESP = 83
MSG_BLE_GATT_NOTIFY_RESP = 84
MSG_BLE_UNSUB_ADV_REQ = 87
MSG_BLE_RAW_ADV_RESP = 93

# BluetoothDeviceRequestType enum
BLE_REQ_CONNECT = 0
BLE_REQ_DISCONNECT = 1
BLE_REQ_PAIR = 2
BLE_REQ_UNPAIR = 3
BLE_REQ_CONNECT_V3_WITH_CACHE = 4
BLE_REQ_CONNECT_V3_WITHOUT_CACHE = 5
BLE_REQ_CLEAR_CACHE = 6

# SubscribeBluetoothLEAdvertisementsRequest flags
BLE_ADV_FLAG_RAW = 1

NOISE_PROTOCOL_NAME = b"Noise_NNpsk0_25519_ChaChaPoly_SHA256"
NOISE_PROLOGUE = b"NoiseAPIInit\x00\x00"
NOISE_CLIENT_HELLO = b"\x01\x00\x00"


# ---------------------------------------------------------------------------
# Minimal Protobuf Wire Codec (varint, zigzag, fixed32, length-delimited)
# ---------------------------------------------------------------------------

def pb_encode_varint(val: int) -> bytes:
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
    result = 0
    shift = 0
    n = len(buf)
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
    return pb_tag(field_num, 5) + struct.pack("<I", val & 0xFFFFFFFF)


def pb_field_bytes(field_num: int, data: bytes, *, force: bool = False) -> bytes:
    if not data and not force:
        return b""
    return pb_tag(field_num, 2) + pb_encode_varint(len(data)) + data


def pb_field_str(field_num: int, text: str, *, force: bool = False) -> bytes:
    return pb_field_bytes(field_num, text.encode("utf-8"), force=force)


def pb_iter_fields(data: bytes | memoryview) -> list[tuple[int, int, object]]:
    """Decode all `(field_num, wire_type, value)` tuples from a protobuf message."""
    out: list[tuple[int, int, object]] = []
    pos = 0
    n = len(data)
    while pos < n:
        tag, pos = pb_decode_varint(data, pos)
        fnum = tag >> 3
        wtype = tag & 0x07
        if wtype == 0:
            val, pos = pb_decode_varint(data, pos)
            out.append((fnum, wtype, val))
        elif wtype == 1:
            if pos + 8 > n:
                break
            out.append((fnum, wtype, bytes(data[pos : pos + 8])))
            pos += 8
        elif wtype == 2:
            length, pos = pb_decode_varint(data, pos)
            if pos + length > n:
                break
            out.append((fnum, wtype, bytes(data[pos : pos + length])))
            pos += length
        elif wtype == 5:
            if pos + 4 > n:
                break
            out.append((fnum, wtype, bytes(data[pos : pos + 4])))
            pos += 4
        else:
            break
    return out


# ---------------------------------------------------------------------------
# Pure-Python Noise_NNpsk0_25519_ChaChaPoly_SHA256 (Noise Spec Revision 34)
# ---------------------------------------------------------------------------

def _sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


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

    _MAX_NONCE = (1 << 64) - 1

    def __init__(self, key: bytes | None = None) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

        self._cls = ChaCha20Poly1305
        self._aead = ChaCha20Poly1305(key) if key is not None else None
        self.n: int = 0

    @property
    def has_key(self) -> bool:
        return self._aead is not None

    def initialize_key(self, key: bytes) -> None:
        self._aead = self._cls(key)
        self.n = 0

    def _nonce(self) -> bytes:
        if self.n >= self._MAX_NONCE:
            raise ValueError("Noise cipher nonce exhausted; reconnect required")
        return struct.pack("<IQ", 0, self.n)

    def encrypt_with_ad(self, ad: bytes, plaintext: bytes) -> bytes:
        if self._aead is None:
            return plaintext
        ct = self._aead.encrypt(self._nonce(), plaintext, ad)
        self.n += 1
        return ct

    def decrypt_with_ad(self, ad: bytes, ciphertext: bytes) -> bytes:
        if self._aead is None:
            return ciphertext
        pt = self._aead.decrypt(self._nonce(), ciphertext, ad)
        self.n += 1
        return pt


class NoiseNNpsk0Handshake:
    """Exact Noise_NNpsk0_25519_ChaChaPoly_SHA256 handshake (both initiator & responder)."""

    def __init__(self, psk: bytes, *, initiator: bool = True, prologue: bytes = NOISE_PROLOGUE) -> None:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

        if len(psk) != 32:
            raise ValueError("Noise PSK must be 32 bytes")
        self._psk = psk
        self._initiator = initiator
        self._x25519_cls = X25519PrivateKey
        self._e_priv = None
        self._re_pub = None

        # SymmetricState.InitializeSymmetric(protocol_name)
        if len(NOISE_PROTOCOL_NAME) <= 32:
            self._h = NOISE_PROTOCOL_NAME.ljust(32, b"\x00")
        else:
            self._h = _sha256(NOISE_PROTOCOL_NAME)
        self._ck = self._h
        self._cs = NoiseCipherState()
        # MixHash(prologue)
        self._mix_hash(prologue)

    def _mix_hash(self, data: bytes) -> None:
        self._h = _sha256(self._h + data)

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

    def _decrypt_and_hash(self, ciphertext: bytes) -> bytes:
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
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        if not self._initiator:
            raise RuntimeError("only initiator writes message 1")
        # psk
        self._mix_key_and_hash(self._psk)
        # e (in PSK mode, MixHash(e_pub) AND MixKey(e_pub)!)
        self._e_priv = self._x25519_cls.generate()
        e_pub_bytes = self._e_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self._mix_hash(e_pub_bytes)
        self._mix_key(e_pub_bytes)
        ct = self._encrypt_and_hash(payload)
        return e_pub_bytes + ct

    def read_message_1(self, message: bytes) -> bytes:
        """Responder reads message 1 (`-> psk, e`)."""
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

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
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        if self._initiator or self._re_pub is None:
            raise RuntimeError("invalid state for message 2")
        self._e_priv = self._x25519_cls.generate()
        e_pub_bytes = self._e_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self._mix_hash(e_pub_bytes)
        self._mix_key(e_pub_bytes)
        dh_out = self._e_priv.exchange(self._re_pub)
        self._mix_key(dh_out)
        ct = self._encrypt_and_hash(payload)
        enc_cs, dec_cs = self._split()
        return e_pub_bytes + ct, enc_cs, dec_cs

    def read_message_2(self, message: bytes) -> tuple[bytes, NoiseCipherState, NoiseCipherState]:
        """Initiator reads message 2 (`<- e, ee`) and splits `(encrypt_cs, decrypt_cs)`."""
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

        if not self._initiator or self._e_priv is None:
            raise RuntimeError("invalid state for message 2")
        if len(message) < 48:
            raise ValueError("truncated Noise message 2")
        re_pub_bytes = message[:32]
        re_pub = X25519PublicKey.from_public_bytes(re_pub_bytes)
        self._mix_hash(re_pub_bytes)
        self._mix_key(re_pub_bytes)
        dh_out = self._e_priv.exchange(re_pub)
        self._mix_key(dh_out)
        pt = self._decrypt_and_hash(message[32:])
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


@dataclass(frozen=True)
class GattDescriptor:
    uuid: str
    handle: int


@dataclass(frozen=True)
class GattCharacteristic:
    uuid: str
    handle: int
    properties: int = 0
    descriptors: list[GattDescriptor] = field(default_factory=list)

    @property
    def cccd_handle(self) -> int:
        for d in self.descriptors:
            if d.uuid.lower().startswith("00002902-"):
                return d.handle
        return 0


@dataclass(frozen=True)
class GattService:
    uuid: str
    handle: int
    characteristics: list[GattCharacteristic] = field(default_factory=list)


@dataclass(frozen=True)
class EspHomeDeviceInfo:
    name: str = ""
    mac_address: str = ""
    esphome_version: str = ""
    bluetooth_proxy_feature_flags: int = 0
    bluetooth_mac_address: str = ""
    api_version_major: int = 1
    api_version_minor: int = 10


@dataclass(frozen=True)
class EspHomeServiceDef:
    name: str
    key: int


def _parse_gatt_descriptor(raw: bytes) -> GattDescriptor:
    uuids: list[int] = []
    handle = 0
    short_uuid = 0
    for fnum, wtype, val in pb_iter_fields(raw):
        if fnum == 1 and wtype == 0:
            uuids.append(int(val))  # type: ignore[arg-type]
        elif fnum == 1 and wtype == 2:
            sub = val  # type: ignore[assignment]
            p = 0
            while p < len(sub):
                v, p = pb_decode_varint(sub, p)
                uuids.append(v)
        elif fnum == 2 and wtype == 0:
            handle = int(val)  # type: ignore[arg-type]
        elif fnum == 3 and wtype == 0:
            short_uuid = int(val)  # type: ignore[arg-type]
    return GattDescriptor(uuid=_decode_esphome_uuid(uuids, short_uuid), handle=handle)


def _parse_gatt_characteristic(raw: bytes) -> GattCharacteristic:
    uuids: list[int] = []
    handle = 0
    props = 0
    descs: list[GattDescriptor] = []
    short_uuid = 0
    for fnum, wtype, val in pb_iter_fields(raw):
        if fnum == 1 and wtype == 0:
            uuids.append(int(val))  # type: ignore[arg-type]
        elif fnum == 1 and wtype == 2:
            # Packed repeated uint64
            sub = val  # type: ignore[assignment]
            p = 0
            while p < len(sub):
                v, p = pb_decode_varint(sub, p)
                uuids.append(v)
        elif fnum == 2 and wtype == 0:
            handle = int(val)  # type: ignore[arg-type]
        elif fnum == 3 and wtype == 0:
            props = int(val)  # type: ignore[arg-type]
        elif fnum == 4 and wtype == 2:
            descs.append(_parse_gatt_descriptor(val))  # type: ignore[arg-type]
        elif fnum == 5 and wtype == 0:
            short_uuid = int(val)  # type: ignore[arg-type]
    return GattCharacteristic(
        uuid=_decode_esphome_uuid(uuids, short_uuid),
        handle=handle,
        properties=props,
        descriptors=descs,
    )


def _parse_gatt_service(raw: bytes) -> GattService:
    uuids: list[int] = []
    handle = 0
    chars: list[GattCharacteristic] = []
    short_uuid = 0
    for fnum, wtype, val in pb_iter_fields(raw):
        if fnum == 1 and wtype == 0:
            uuids.append(int(val))  # type: ignore[arg-type]
        elif fnum == 1 and wtype == 2:
            sub = val  # type: ignore[assignment]
            p = 0
            while p < len(sub):
                v, p = pb_decode_varint(sub, p)
                uuids.append(v)
        elif fnum == 2 and wtype == 0:
            handle = int(val)  # type: ignore[arg-type]
        elif fnum == 3 and wtype == 2:
            chars.append(_parse_gatt_characteristic(val))  # type: ignore[arg-type]
        elif fnum == 4 and wtype == 0:
            short_uuid = int(val)  # type: ignore[arg-type]
    return GattService(uuid=_decode_esphome_uuid(uuids, short_uuid), handle=handle, characteristics=chars)


def _parse_raw_adv_msg(raw: bytes) -> ParsedBleAdv | None:
    addr = 0
    rssi = -75
    addr_type = 0
    data = b""
    for fnum, wtype, val in pb_iter_fields(raw):
        if fnum == 1 and wtype == 0:
            addr = int(val)  # type: ignore[arg-type]
        elif fnum == 2 and wtype == 0:
            rssi = pb_zigzag_decode(int(val))  # type: ignore[arg-type]
        elif fnum == 3 and wtype == 0:
            addr_type = int(val)  # type: ignore[arg-type]
        elif fnum == 4 and wtype == 2:
            data = val  # type: ignore[assignment]
    if addr == 0:
        return None
    return parse_raw_ble_adv(mac_int_to_str(addr), rssi, data, address_type=addr_type)


# ---------------------------------------------------------------------------
# Async ESPHome Native API Client
# ---------------------------------------------------------------------------

class EspHomeApiError(Exception):
    """Raised on ESPHome API connection, handshake, or GATT errors."""


class EspHomeProxyClient:
    """Async client for one ESPHome node (`:6053`) with Bluetooth Proxy support."""

    def __init__(
        self,
        host: str,
        port: int = 6053,
        *,
        noise_psk: str = "",
        name: str = "",
        client_info: str = "esphome-xiaomi-mesh",
        on_raw_adv: Callable[[str, ParsedBleAdv], None] | None = None,
        on_gatt_notify: Callable[[str, int, int, bytes], None] | None = None,
        on_disconnect: Callable[[str, str], None] | None = None,
    ) -> None:
        self.host = host.strip()
        self.port = int(port)
        self.noise_psk = noise_psk.strip()
        self.name = name.strip() or f"{self.host}:{self.port}"
        self.client_info = client_info
        self._on_raw_adv = on_raw_adv
        self._on_gatt_notify = on_gatt_notify
        self._on_disconnect = on_disconnect

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._enc_cs: NoiseCipherState | None = None
        self._dec_cs: NoiseCipherState | None = None
        self._rx_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._write_lock = asyncio.Lock()
        self._connected = False
        self._closing = False

        self.device_info = EspHomeDeviceInfo(name=self.name)
        self.services: dict[str, EspHomeServiceDef] = {}
        self.connections_free: int = 0
        self.connections_limit: int = 0
        self.adv_count: int = 0
        self.last_error: str = ""

        # Pending request futures
        self._pending_one: dict[int, asyncio.Future] = {}
        self._pending_conn: dict[int, asyncio.Future] = {}
        self._pending_services: dict[int, tuple[list[GattService], asyncio.Future]] = {}
        self._pending_write: dict[tuple[int, int], asyncio.Future] = {}
        self._pending_notify: dict[tuple[int, int], asyncio.Future] = {}
        self._pending_list_services: asyncio.Future | None = None

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def supports_adv_tx(self) -> bool:
        """True if ESPHome node exposes `send_mesh_pdu` service (optional 0x2A ADV component)."""
        return "send_mesh_pdu" in self.services

    async def connect(self, timeout: float = 10.0) -> EspHomeDeviceInfo:
        """Connect, perform optional Noise NNpsk0 handshake, Hello, DeviceInfo & service list."""
        self._closing = False
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port),
                timeout=timeout,
            )
            if self.noise_psk:
                await asyncio.wait_for(self._noise_handshake(), timeout=timeout)
            else:
                self._enc_cs = None
                self._dec_cs = None

            self._connected = True
            self._rx_task = asyncio.create_task(self._rx_loop(), name=f"esphome-rx-{self.name}")

            # 1. HelloRequest -> HelloResponse
            hello_pb = (
                pb_field_str(1, self.client_info)
                + pb_field_varint(2, 1)
                + pb_field_varint(3, 10)
            )
            hello_resp = await self._request_one(MSG_HELLO_REQ, hello_pb, MSG_HELLO_RESP, timeout=timeout)
            api_maj, api_min, server_name = 1, 10, self.name
            for fnum, wtype, val in pb_iter_fields(hello_resp):
                if fnum == 1 and wtype == 0:
                    api_maj = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    api_min = int(val)  # type: ignore[arg-type]
                elif fnum == 4 and wtype == 2:
                    server_name = val.decode("utf-8", errors="replace") or server_name  # type: ignore[union-attr]

            # Legacy ESPHome API < 1.10 expects empty ConnectRequest (ID 3) -> ConnectResponse (ID 4)
            if (api_maj, api_min) < (1, 10):
                try:
                    await self._request_one(MSG_CONNECT_REQ, b"", MSG_CONNECT_RESP, timeout=3.0)
                except asyncio.TimeoutError:
                    pass

            # 2. DeviceInfoRequest -> DeviceInfoResponse
            info_raw = await self._request_one(MSG_DEVICE_INFO_REQ, b"", MSG_DEVICE_INFO_RESP, timeout=timeout)
            name, mac, ver, bt_flags, bt_mac = server_name, "", "", 0, ""
            for fnum, wtype, val in pb_iter_fields(info_raw):
                if fnum == 2 and wtype == 2:
                    name = val.decode("utf-8", errors="replace") or name  # type: ignore[union-attr]
                elif fnum == 3 and wtype == 2:
                    mac = val.decode("utf-8", errors="replace")  # type: ignore[union-attr]
                elif fnum == 4 and wtype == 2:
                    ver = val.decode("utf-8", errors="replace")  # type: ignore[union-attr]
                elif fnum == 15 and wtype == 0:
                    bt_flags = int(val)  # type: ignore[arg-type]
                elif fnum == 18 and wtype == 2:
                    bt_mac = val.decode("utf-8", errors="replace")  # type: ignore[union-attr]

            self.name = name or self.name
            self.device_info = EspHomeDeviceInfo(
                name=self.name,
                mac_address=mac,
                esphome_version=ver,
                bluetooth_proxy_feature_flags=bt_flags,
                bluetooth_mac_address=bt_mac,
                api_version_major=api_maj,
                api_version_minor=api_min,
            )
            # ESPHome BluetoothProxyFeature::FEATURE_ACTIVE_CONNECTIONS = 1 << 1 (0x02)
            if bt_flags & 0x02:
                self.connections_free = 3
                self.connections_limit = 3
            else:
                self.connections_free = 0
                self.connections_limit = 0

            # 3. Discover optional user-defined services (e.g. `send_mesh_pdu`)
            await self._discover_services(timeout=min(timeout, 5.0))

            # 4. Start periodic Ping keepalive
            self._ping_task = asyncio.create_task(self._ping_loop(), name=f"esphome-ping-{self.name}")
            self.last_error = ""
            return self.device_info
        except Exception as exc:
            self.last_error = str(exc)
            await self.close()
            raise EspHomeApiError(f"{self.name}: {exc}") from exc

    async def _noise_handshake(self) -> None:
        assert self._reader is not None and self._writer is not None
        psk = decode_noise_psk(self.noise_psk)
        hs = NoiseNNpsk0Handshake(psk, initiator=True)
        msg1 = hs.write_message_1(b"")
        frame1_len = len(msg1) + 1
        frame1_hdr = bytes((0x01, (frame1_len >> 8) & 0xFF, frame1_len & 0xFF))
        self._writer.write(NOISE_CLIENT_HELLO + frame1_hdr + b"\x00" + msg1)
        await self._writer.drain()

        # Frame 1 from server: ServerHello
        srv_hello = await self._read_noise_raw_frame()
        if not srv_hello or srv_hello[0] != 0x01:
            raise EspHomeApiError("invalid Noise ServerHello from ESPHome")

        # Frame 2 from server: Handshake response
        srv_hs = await self._read_noise_raw_frame()
        if not srv_hs:
            raise EspHomeApiError("empty Noise handshake response")
        if srv_hs[0] != 0x00:
            reason = srv_hs[1:].decode("utf-8", errors="replace")
            raise EspHomeApiError(f"Noise handshake rejected: {reason}")
        _, self._enc_cs, self._dec_cs = hs.read_message_2(srv_hs[1:])

    async def _read_noise_raw_frame(self) -> bytes:
        assert self._reader is not None
        hdr = await self._reader.readexactly(3)
        if hdr[0] == 0x00:
            raise EspHomeApiError("device uses plaintext API; clear noise_psk to connect")
        if hdr[0] != 0x01:
            raise EspHomeApiError(f"unexpected Noise indicator byte: 0x{hdr[0]:02x}")
        length = (hdr[1] << 8) | hdr[2]
        return await self._reader.readexactly(length)

    async def _read_varint_stream(self) -> int:
        assert self._reader is not None
        result = 0
        shift = 0
        for _ in range(4):
            b = (await self._reader.readexactly(1))[0]
            result |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                return result
            shift += 7
        raise EspHomeApiError("plaintext varint overflow")

    async def _read_packet(self) -> tuple[int, bytes]:
        assert self._reader is not None
        if self._dec_cs is not None:
            ct = await self._read_noise_raw_frame()
            plain = self._dec_cs.decrypt_with_ad(b"", ct)
            if len(plain) < 4:
                raise EspHomeApiError("decrypted Noise frame too short")
            msg_type = (plain[0] << 8) | plain[1]
            msg_len = (plain[2] << 8) | plain[3]
            if 4 + msg_len > len(plain):
                raise EspHomeApiError(f"truncated Noise payload ({len(plain) - 4} < {msg_len})")
            return msg_type, plain[4 : 4 + msg_len]

        preamble = (await self._reader.readexactly(1))[0]
        if preamble == 0x01:
            raise EspHomeApiError("device requires Noise encryption key")
        if preamble != 0x00:
            raise EspHomeApiError(f"invalid plaintext preamble: 0x{preamble:02x}")
        msg_len = await self._read_varint_stream()
        msg_type = await self._read_varint_stream()
        if msg_len > 65535:
            raise EspHomeApiError(f"frame too large: {msg_len}")
        payload = await self._reader.readexactly(msg_len) if msg_len else b""
        return msg_type, payload

    def _send_packet(self, msg_type: int, payload: bytes) -> None:
        if not self._connected or self._writer is None:
            raise EspHomeApiError("not connected")
        if len(payload) > 65500:
            raise EspHomeApiError(f"payload too large: {len(payload)}")
        if self._enc_cs is not None:
            data_hdr = struct.pack(">HH", msg_type & 0xFFFF, len(payload) & 0xFFFF)
            ct = self._enc_cs.encrypt_with_ad(b"", data_hdr + payload)
            hdr = bytes((0x01, (len(ct) >> 8) & 0xFF, len(ct) & 0xFF))
            self._writer.write(hdr + ct)
        else:
            frame = b"\x00" + pb_encode_varint(len(payload)) + pb_encode_varint(msg_type) + payload
            self._writer.write(frame)

    async def _write_and_drain(self, packets: list[tuple[int, bytes]], *, timeout: float = 10.0) -> None:
        async with self._write_lock:
            if not self._connected or self._writer is None:
                raise EspHomeApiError("not connected")
            for msg_type, payload in packets:
                self._send_packet(msg_type, payload)
            await asyncio.wait_for(self._writer.drain(), timeout=timeout)

    async def _request_one(self, req_type: int, payload: bytes, resp_type: int, timeout: float = 5.0) -> bytes:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bytes] = loop.create_future()
        self._pending_one[resp_type] = fut
        try:
            await self._write_and_drain([(req_type, payload)], timeout=timeout)
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            if self._pending_one.get(resp_type) is fut:
                self._pending_one.pop(resp_type, None)

    async def _discover_services(self, timeout: float = 5.0) -> None:
        loop = asyncio.get_running_loop()
        self.services.clear()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending_list_services = fut
        try:
            await self._write_and_drain([(MSG_LIST_ENTITIES_REQ, b"")], timeout=timeout)
            await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            if self._pending_list_services is fut:
                self._pending_list_services = None

    async def subscribe_bluetooth(self) -> None:
        """Subscribe to raw BLE advertisements (`flags=1`) and connection slot counts."""
        await self._write_and_drain(
            [
                (MSG_BLE_CONN_FREE_SUB_REQ, b""),
                (MSG_BLE_SUB_ADV_REQ, pb_field_varint(1, BLE_ADV_FLAG_RAW)),
            ],
            timeout=10.0,
        )

    async def ble_connect(
        self,
        address: int,
        *,
        address_type: int = 0,
        use_cache: bool = False,
        timeout: float = 15.0,
    ) -> int:
        """Connect to a BLE peripheral via this ESPHome proxy. Returns negotiated MTU."""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[bool, int, int]] = loop.create_future()
        self._pending_conn[address] = fut
        req_type = BLE_REQ_CONNECT_V3_WITH_CACHE if use_cache else BLE_REQ_CONNECT_V3_WITHOUT_CACHE
        payload = (
            pb_field_varint(1, address)
            + pb_field_varint(2, req_type)
            + pb_field_varint(3, 1)
            + pb_field_varint(4, address_type, force=True)
        )
        try:
            await self._write_and_drain([(MSG_BLE_DEVICE_REQ, payload)], timeout=min(timeout, 10.0))
            connected, mtu, err = await asyncio.wait_for(fut, timeout=timeout)
            if not connected or err != 0:
                raise EspHomeApiError(f"BLE connect failed (connected={connected}, err={err})")
            return mtu or 23
        finally:
            if self._pending_conn.get(address) is fut:
                self._pending_conn.pop(address, None)

    async def ble_disconnect(self, address: int) -> None:
        """Disconnect a BLE peripheral on this proxy."""
        if not self._connected:
            return
        payload = pb_field_varint(1, address) + pb_field_varint(2, BLE_REQ_DISCONNECT)
        try:
            await self._write_and_drain([(MSG_BLE_DEVICE_REQ, payload)], timeout=5.0)
        except Exception:  # noqa: BLE001
            pass

    async def ble_get_services(self, address: int, timeout: float = 10.0) -> list[GattService]:
        """Fetch GATT services & characteristics for a connected BLE peripheral."""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[list[GattService]] = loop.create_future()
        self._pending_services[address] = ([], fut)
        try:
            await self._write_and_drain([(MSG_BLE_GATT_SERVICES_REQ, pb_field_varint(1, address))], timeout=timeout)
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            entry = self._pending_services.get(address)
            if entry is not None and entry[1] is fut:
                self._pending_services.pop(address, None)

    async def ble_start_notify(self, address: int, handle: int, *, enable: bool = True, timeout: float = 6.0) -> None:
        """Enable or disable GATT notifications on `handle`."""
        loop = asyncio.get_running_loop()
        key = (address, handle)
        fut: asyncio.Future[None] = loop.create_future()
        self._pending_notify[key] = fut
        payload = (
            pb_field_varint(1, address)
            + pb_field_varint(2, handle)
            + pb_field_varint(3, 1 if enable else 0)
        )
        try:
            await self._write_and_drain([(MSG_BLE_GATT_NOTIFY_REQ, payload)], timeout=timeout)
            await asyncio.wait_for(fut, timeout=timeout)
        finally:
            if self._pending_notify.get(key) is fut:
                self._pending_notify.pop(key, None)

    async def ble_write_gatt(
        self,
        address: int,
        handle: int,
        data: bytes,
        *,
        response: bool = False,
        timeout: float = 6.0,
    ) -> None:
        """Write bytes to a GATT characteristic handle."""
        payload = (
            pb_field_varint(1, address)
            + pb_field_varint(2, handle)
            + pb_field_varint(3, 1 if response else 0)
            + pb_field_bytes(4, data, force=True)
        )
        if not response:
            await self._write_and_drain([(MSG_BLE_GATT_WRITE_REQ, payload)], timeout=timeout)
            return

        loop = asyncio.get_running_loop()
        key = (address, handle)
        fut: asyncio.Future[None] = loop.create_future()
        self._pending_write[key] = fut
        try:
            await self._write_and_drain([(MSG_BLE_GATT_WRITE_REQ, payload)], timeout=timeout)
            await asyncio.wait_for(fut, timeout=timeout)
        finally:
            if self._pending_write.get(key) is fut:
                self._pending_write.pop(key, None)

    async def ble_write_descriptor(
        self,
        address: int,
        handle: int,
        data: bytes,
        *,
        timeout: float = 6.0,
    ) -> None:
        """Write bytes to a GATT descriptor handle (e.g. `0x2902` CCCD)."""
        payload = (
            pb_field_varint(1, address)
            + pb_field_varint(2, handle)
            + pb_field_bytes(3, data, force=True)
        )
        loop = asyncio.get_running_loop()
        key = (address, handle)
        fut: asyncio.Future[None] = loop.create_future()
        self._pending_write[key] = fut
        try:
            await self._write_and_drain([(MSG_BLE_GATT_WRITE_DESC_REQ, payload)], timeout=timeout)
            await asyncio.wait_for(fut, timeout=timeout)
        finally:
            if self._pending_write.get(key) is fut:
                self._pending_write.pop(key, None)

    async def send_adv_mesh_pdu(self, net_pdu: bytes) -> bool:
        """Invoke optional ESPHome `send_mesh_pdu` service to transmit raw `0x2A` Mesh ADV."""
        svc = self.services.get("send_mesh_pdu")
        if svc is None or not self._connected:
            return False
        arg_pb = pb_field_str(4, net_pdu.hex(), force=True)
        req_pb = pb_field_fixed32(1, svc.key, force=True) + pb_field_bytes(2, arg_pb)
        await self._write_and_drain([(MSG_EXECUTE_SERVICE_REQ, req_pb)], timeout=5.0)
        return True

    async def _ping_loop(self) -> None:
        try:
            while self._connected and not self._closing:
                await asyncio.sleep(20.0)
                if not self._connected:
                    break
                await self._request_one(MSG_PING_REQ, b"", MSG_PING_RESP, timeout=10.0)
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            reason = f"ping timeout: {exc}"
            self.last_error = reason
            self._connected = False
            if self._on_disconnect is not None and not self._closing:
                try:
                    self._on_disconnect(self.name, reason)
                except Exception:  # noqa: BLE001
                    pass
            await self.close()

    async def _rx_loop(self) -> None:
        reason = "closed"
        try:
            while self._connected and not self._closing:
                msg_type, payload = await self._read_packet()
                self._dispatch_packet(msg_type, payload)
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            reason = str(exc) or exc.__class__.__name__
            self.last_error = reason
        finally:
            self._connected = False
            self._fail_pending(EspHomeApiError(f"disconnected: {reason}"))
            if self._on_disconnect is not None and not self._closing:
                try:
                    self._on_disconnect(self.name, reason)
                except Exception:  # noqa: BLE001
                    pass

    def _dispatch_packet(self, msg_type: int, payload: bytes) -> None:
        if msg_type == MSG_PING_REQ:
            try:
                self._send_packet(MSG_PING_RESP, b"")
            except Exception:  # noqa: BLE001
                pass
            return

        if msg_type == MSG_DISCONNECT_REQ:
            try:
                self._send_packet(MSG_DISCONNECT_RESP, b"")
            except Exception:  # noqa: BLE001
                pass
            self._connected = False
            return

        if msg_type in self._pending_one:
            fut = self._pending_one.pop(msg_type)
            if not fut.done():
                fut.set_result(payload)
            return

        if msg_type == MSG_LIST_ENTITIES_SERVICE_RESP:
            sname, skey = "", 0
            for fnum, wtype, val in pb_iter_fields(payload):
                if fnum == 1 and wtype == 2:
                    sname = val.decode("utf-8", errors="replace")  # type: ignore[union-attr]
                elif fnum == 2 and wtype == 5:
                    skey = struct.unpack("<I", val)[0]  # type: ignore[arg-type]
            if sname:
                self.services[sname] = EspHomeServiceDef(name=sname, key=skey)
            return

        if msg_type == MSG_LIST_ENTITIES_DONE:
            if self._pending_list_services is not None and not self._pending_list_services.done():
                self._pending_list_services.set_result(True)
            return

        if msg_type == MSG_BLE_RAW_ADV_RESP:
            for fnum, wtype, val in pb_iter_fields(payload):
                if fnum == 1 and wtype == 2:
                    adv = _parse_raw_adv_msg(val)  # type: ignore[arg-type]
                    if adv is not None:
                        self.adv_count += 1
                        if self._on_raw_adv is not None:
                            self._on_raw_adv(self.name, adv)
            return

        if msg_type == MSG_BLE_CONN_FREE_RESP:
            for fnum, wtype, val in pb_iter_fields(payload):
                if fnum == 1 and wtype == 0:
                    self.connections_free = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    self.connections_limit = int(val)  # type: ignore[arg-type]
            return

        if msg_type == MSG_BLE_DEVICE_CONN_RESP:
            addr, conn, mtu, err = 0, False, 23, 0
            for fnum, wtype, val in pb_iter_fields(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    conn = bool(val)
                elif fnum == 3 and wtype == 0:
                    mtu = int(val)  # type: ignore[arg-type]
                elif fnum == 4 and wtype == 0:
                    err = int(val) & 0xFFFFFFFF  # type: ignore[arg-type]
                    if err >= 0x80000000:
                        err -= 0x100000000
            fut = self._pending_conn.pop(addr, None)
            if not conn:
                self._fail_pending_addr(addr, EspHomeApiError(f"BLE peripheral disconnected (err={err})"))
            if fut is not None and not fut.done():
                fut.set_result((conn, mtu, err))
            elif not conn and self._on_gatt_notify is not None:
                # Signal peripheral disconnect with empty handle=0 data=b""
                self._on_gatt_notify(self.name, addr, 0, b"")
            return

        if msg_type == MSG_BLE_GATT_SERVICES_RESP:
            addr = 0
            svcs: list[GattService] = []
            for fnum, wtype, val in pb_iter_fields(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 2:
                    svcs.append(_parse_gatt_service(val))  # type: ignore[arg-type]
            entry = self._pending_services.get(addr)
            if entry is not None:
                entry[0].extend(svcs)
            return

        if msg_type == MSG_BLE_GATT_SERVICES_DONE:
            addr = 0
            for fnum, wtype, val in pb_iter_fields(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
            entry = self._pending_services.pop(addr, None)
            if entry is not None and not entry[1].done():
                entry[1].set_result(entry[0])
            return

        if msg_type == MSG_BLE_GATT_NOTIFY_DATA_RESP:
            addr, handle, data = 0, 0, b""
            for fnum, wtype, val in pb_iter_fields(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    handle = int(val)  # type: ignore[arg-type]
                elif fnum == 3 and wtype == 2:
                    data = val  # type: ignore[assignment]
            if self._on_gatt_notify is not None and addr and handle:
                self._on_gatt_notify(self.name, addr, handle, data)
            return

        if msg_type == MSG_BLE_GATT_WRITE_RESP:
            addr, handle = 0, 0
            for fnum, wtype, val in pb_iter_fields(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    handle = int(val)  # type: ignore[arg-type]
            fut = self._pending_write.pop((addr, handle), None)
            if fut is not None and not fut.done():
                fut.set_result(None)
            return

        if msg_type == MSG_BLE_GATT_NOTIFY_RESP:
            addr, handle = 0, 0
            for fnum, wtype, val in pb_iter_fields(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    handle = int(val)  # type: ignore[arg-type]
            fut = self._pending_notify.pop((addr, handle), None)
            if fut is not None and not fut.done():
                fut.set_result(None)
            return

        if msg_type == MSG_BLE_GATT_ERROR_RESP:
            addr, handle, err = 0, 0, 0
            for fnum, wtype, val in pb_iter_fields(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    handle = int(val)  # type: ignore[arg-type]
                elif fnum == 3 and wtype == 0:
                    err = int(val) & 0xFFFFFFFF  # type: ignore[arg-type]
                    if err >= 0x80000000:
                        err -= 0x100000000
            exc = EspHomeApiError(f"GATT error {err} on handle {handle}")
            for mapping in (self._pending_write, self._pending_notify):
                fut = mapping.pop((addr, handle), None)
                if fut is not None and not fut.done():
                    fut.set_exception(exc)
            svc_entry = self._pending_services.pop(addr, None)
            if svc_entry is not None and not svc_entry[1].done():
                svc_entry[1].set_exception(exc)

    def _fail_pending_addr(self, addr: int, exc: Exception) -> None:
        svc_entry = self._pending_services.pop(addr, None)
        if svc_entry is not None and not svc_entry[1].done():
            svc_entry[1].set_exception(exc)
        for mapping in (self._pending_write, self._pending_notify):
            for key in [k for k in mapping if k[0] == addr]:
                fut = mapping.pop(key, None)
                if fut is not None and not fut.done():
                    fut.set_exception(exc)

    def _fail_pending(self, exc: Exception) -> None:
        for d in (self._pending_one, self._pending_conn, self._pending_write, self._pending_notify):
            for fut in list(d.values()):
                if not fut.done():
                    fut.set_exception(exc)
            d.clear()
        for _svcs, fut in list(self._pending_services.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending_services.clear()
        if self._pending_list_services is not None and not self._pending_list_services.done():
            self._pending_list_services.set_exception(exc)

    async def close(self) -> None:
        self._closing = True
        self._connected = False
        self._fail_pending(EspHomeApiError("connection closed"))
        for task in (self._ping_task, self._rx_task):
            if task is not None and not task.done() and task is not asyncio.current_task():
                task.cancel()
        self._ping_task = None
        self._rx_task = None
        if self._writer is not None:
            writer = self._writer
            self._writer = None
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
        self._reader = None
