"""SIG BLE Mesh 1.0 & Xiaomi Mesh 2.0 Cryptography, GATT Proxy & 0x2A ADV Engine.

Implements standard Bluetooth SIG Mesh Profile v1.0.1 cryptography and Xiaomi
Vendor Model (`0x038F`) MIoT-Spec encoding/decoding:

  - Key derivation: `s1`, `k1`, `k2` (NID / EncryptionKey / PrivacyKey),
    `k3` (NetworkID), `k4` (AID).
  - Proxy advertisement matching: verifies `0x1828` Service Data Network ID
    against `k3(NetKey)` (and Node Identity hash when available).
  - Passive `AD Type 0x2A` (Mesh Message) Network PDU decryption & `AD Type 0x2B`
    Secure Network Beacon IV-index tracking directly from raw BLE advertisements
    forwarded by any ESPHome `bluetooth_proxy`.
  - Active `AD Type 0x2A` Network PDU construction (for optional ESPHome
    `xiaomi_mesh_adv` ADV-Bearer TX component).
  - GATT Proxy (`0x1828` / `0x2ADD` / `0x2ADE`) SAR framing & reassembly,
    encrypted Proxy Configuration Blacklist filter, and segmented/unsegmented
    Lower Transport Access PDUs.
  - SIG Mesh lighting/switch models: Generic OnOff (`0x8201`..`0x8204`),
    Generic Level (`0x8205`..`0x8208`), Light Lightness (`0x824B`..`0x824E`),
    Light CTL (`0x825D`..`0x8260`), Light CTL Temperature (`0x8261`..`0x8266`).
  - Xiaomi `0x038F` Vendor Model MIoT-Spec (`0xC1`/`0xC3`/`0xC4`/`0xC5`/`0xC6`/
    `0xC8`/`0xCA`/`0xCB`) with typed little-endian value encoding/decoding.
"""
from __future__ import annotations

import collections
import functools
import hmac
import math
import os
import re
import struct
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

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
BINDABLE_SIG_SERVER_MODELS = frozenset(
    {
        SIG_MODEL_GEN_ONOFF_SERVER,
        SIG_MODEL_GEN_LEVEL_SERVER,
        SIG_MODEL_LIGHT_LIGHTNESS_SERVER,
        SIG_MODEL_LIGHT_CTL_SERVER,
        SIG_MODEL_LIGHT_CTL_TEMP_SERVER,
    }
)

PROXY_MSG_NETWORK = 0x00
PROXY_MSG_BEACON = 0x01
PROXY_MSG_CONFIG = 0x02
PROXY_MSG_PROV = 0x03

PROXY_CFG_SET_FILTER_TYPE = 0x00
PROXY_CFG_FILTER_STATUS = 0x03
PROXY_FILTER_WHITELIST = 0x00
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
OP_MIOT_ACTION = b"\xca\x8f\x03"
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
OP_CTL_SET = b"\x82\x5e"
OP_CTL_SET_UNACK = b"\x82\x5f"
OP_CTL_STATUS = b"\x82\x60"

OP_CTL_TEMP_GET = b"\x82\x61"
OP_CTL_TEMP_SET = b"\x82\x64"
OP_CTL_TEMP_SET_UNACK = b"\x82\x65"
OP_CTL_TEMP_STATUS = b"\x82\x66"

_MAX_SAR_BYTES = 1024
_MAX_SEG_SESSIONS = 64
_MAX_REPLAY_CACHE = 1024
_SEG_TIMEOUT_S = 15.0
_SEG_PARTIAL_ACK_AFTER_S = 1.2
_TX_SEG_CACHE_MAX = 16
_TX_SEG_TTL_S = 5.0
_MAC_SEP_RE = re.compile(r"[:\-\.\s]")
_HEX12_RE = re.compile(r"[0-9A-F]{12}")
_ST_U8 = struct.Struct("<B")
_ST_I8 = struct.Struct("<b")
_ST_U16_LE = struct.Struct("<H")
_ST_I16_LE = struct.Struct("<h")
_ST_U32_LE = struct.Struct("<I")
_ST_I32_LE = struct.Struct("<i")
_ST_F32_LE = struct.Struct("<f")
_ST_HB_LE = struct.Struct("<HB")
_ST_hB_LE = struct.Struct("<hB")
_ST_HhB_LE = struct.Struct("<HhB")
_ST_HHhB_LE = struct.Struct("<HHhB")
_ST_2H_LE = struct.Struct("<HH")
_ST_5H_LE = struct.Struct("<HHHHH")
_ST_HBB_LE = struct.Struct("<HBB")
_ST_U16_BE = struct.Struct(">H")
_ST_U32_BE = struct.Struct(">I")
_ST_HHI_BE = struct.Struct(">HHI")

_CRYPTO_CACHE: tuple | None = None
_CRYPTO_CHECKED = False


def _crypto():
    global _CRYPTO_CACHE, _CRYPTO_CHECKED
    if not _CRYPTO_CHECKED:
        _CRYPTO_CHECKED = True
        try:
            from cryptography.hazmat.primitives import cmac
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            from cryptography.hazmat.primitives.ciphers.aead import AESCCM

            _CRYPTO_CACHE = (cmac, Cipher, algorithms, modes, AESCCM)
        except Exception:  # noqa: BLE001
            _CRYPTO_CACHE = None
    return _CRYPTO_CACHE


def has_crypto() -> bool:
    """Return True if `cryptography` AES primitives are available."""
    return _crypto() is not None


def mesh_values_match(
    reported: object,
    target: object,
    *,
    category: str = "",
    piid: int = 0,
) -> bool:
    """Return True when a reported Mesh property state satisfies a target write."""
    if reported is None:
        return False
    if isinstance(target, bool):
        if isinstance(reported, bool):
            return reported is target
        if isinstance(reported, (int, float)) and not isinstance(reported, bool) and reported in (0, 1):
            return bool(reported) is target
        return False
    if isinstance(target, (int, float)) and not isinstance(target, bool):
        if isinstance(reported, bool) or not isinstance(reported, (int, float)):
            return False
        tf = float(target)
        rf = float(reported)
        if not (math.isfinite(tf) and math.isfinite(rf)):
            return False
        if rf == tf:
            return True
        if category in ("light", "dimmer", "cct_light"):
            if piid == 2:
                return abs(rf - tf) <= 2.0
            if piid == 3:
                return abs(rf - tf) <= 50.0
        if isinstance(target, float) or isinstance(reported, float):
            return abs(rf - tf) <= 0.1
        return False
    return reported == target


@functools.lru_cache(maxsize=64)
def _ecb_cipher(key: bytes):
    mod = _crypto()
    if mod is None:
        raise RuntimeError("cryptography package is required")
    _cmac, cipher_cls, algorithms, modes, _aesccm = mod
    return cipher_cls(algorithms.AES(key), modes.ECB())


@functools.lru_cache(maxsize=64)
def _aesccm_cipher(key: bytes, tag_length: int):
    mod = _crypto()
    if mod is None:
        raise RuntimeError("cryptography package is required")
    return mod[4](key, tag_length=tag_length)


def _xor6(a: bytes, b: bytes) -> bytes:
    return (int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).to_bytes(6, "big")


def aes_cmac(key: bytes, msg: bytes) -> bytes:
    """Compute AES-128-CMAC."""
    mod = _crypto()
    if mod is None:
        raise RuntimeError("cryptography package is required")
    cmac_mod, _cipher, algorithms, _modes, _aesccm = mod
    c = cmac_mod.CMAC(algorithms.AES(key))
    c.update(msg)
    return c.finalize()


def aes_ecb(key: bytes, block16: bytes) -> bytes:
    """Compute single-block AES-128-ECB encryption."""
    enc = _ecb_cipher(key).encryptor()
    return enc.update(block16) + enc.finalize()


def s1(m: bytes) -> bytes:
    """SIG Mesh s1 salt generation function (Section 3.8.2.4)."""
    return aes_cmac(b"\x00" * 16, m)


def k1(n: bytes, salt: bytes, p: bytes) -> bytes:
    """SIG Mesh k1 derivation function (Section 3.8.2.5)."""
    t = aes_cmac(salt, n)
    return aes_cmac(t, p)


def k2(n: bytes, p: bytes = b"\x00") -> tuple[int, bytes, bytes]:
    """Derive `(NID, EncryptionKey, PrivacyKey)` from 16-byte `NetKey` (Section 3.8.2.6)."""
    salt = s1(b"smk2")
    t = aes_cmac(salt, n)
    t1 = aes_cmac(t, p + b"\x01")
    t2 = aes_cmac(t, t1 + p + b"\x02")
    t3 = aes_cmac(t, t2 + p + b"\x03")
    return t1[15] & 0x7F, t2, t3


def k3(n: bytes) -> bytes:
    """Derive 8-byte `NetworkID` from 16-byte `NetKey` (Section 3.8.2.7)."""
    salt = s1(b"smk3")
    t = aes_cmac(salt, n)
    return aes_cmac(t, b"id64\x01")[-8:]


def k4(n: bytes) -> int:
    """Derive 6-bit `AID` from 16-byte `AppKey` (Section 3.8.2.8)."""
    salt = s1(b"smk4")
    t = aes_cmac(salt, n)
    return aes_cmac(t, b"id6\x01")[15] & 0x3F


def derive_identity_key(net_key: bytes) -> bytes:
    """Derive 16-byte `IdentityKey` for Node Identity matching (Section 3.8.6.3.2)."""
    return k1(net_key, s1(b"nkik"), b"id128\x01")


def derive_beacon_key(net_key: bytes) -> bytes:
    """Derive 16-byte `BeaconKey` for Secure Network Beacon authentication (Section 3.8.6.3.1)."""
    return k1(net_key, s1(b"nkbk"), b"id128\x01")


def match_proxy_service_data(
    service_data: bytes,
    network_id: bytes,
    *,
    identity_key: bytes = b"",
    known_addresses: Iterable[int] | None = None,
    id_ecb: Any = None,
) -> tuple[bool, int | None]:
    """Check if `0x1828` GATT Proxy Service Data belongs to our Mesh network.

    Returns `(matched, matched_unicast_addr_or_None)`.
    Supports Identification Type `0x00` (Network ID) and `0x01` (Node Identity).
    """
    if not service_data or len(network_id) != 8:
        return False, None
    id_type = service_data[0]
    if id_type == 0x00 and len(service_data) >= 9:
        return service_data[1:9] == network_id, None
    if id_type == 0x01 and len(service_data) >= 17 and len(identity_key) == 16 and known_addresses:
        adv_hash = service_data[1:9]
        prefix = b"\x00\x00\x00\x00\x00\x00" + service_data[9:17]
        enc = (id_ecb if id_ecb is not None else _ecb_cipher(identity_key)).encryptor()
        try:
            for addr in known_addresses:
                calc = enc.update(prefix + _ST_U16_BE.pack(addr & 0xFFFF))[8:16]
                if calc == adv_hash:
                    return True, addr
        finally:
            enc.finalize()
    return False, None


@functools.lru_cache(maxsize=64)
def _verify_beacon_cached(beacon22: bytes, network_id: bytes, beacon_key: bytes) -> tuple[int, int] | None:
    if not hmac.compare_digest(beacon22[2:10], network_id):
        return None
    calc = aes_cmac(beacon_key, beacon22[1:14])[:8]
    if not hmac.compare_digest(calc, beacon22[14:22]):
        return None
    return beacon22[1], _ST_U32_BE.unpack_from(beacon22, 10)[0]


def verify_secure_network_beacon(beacon: bytes, network_id: bytes, beacon_key: bytes) -> dict | None:
    """Verify a 22-byte Secure Network Beacon (`0x01 | flags | net_id[8] | iv_index[4] | auth[8]`)."""
    if (
        len(beacon) < 22
        or beacon[0] != 0x01
        or len(beacon_key) != 16
        or len(network_id) != 8
        or not hmac.compare_digest(beacon[2:10], network_id)
    ):
        return None
    verified = _verify_beacon_cached(beacon[:22], network_id, beacon_key)
    if verified is None:
        return None
    flags, iv_index = verified
    return {
        "flags": flags,
        "key_refresh": bool(flags & 0x01),
        "iv_update": bool(flags & 0x02),
        "iv_index": iv_index,
    }


def sar_encode(msg_type: int, payload: bytes, mtu: int = 23) -> list[bytes]:
    """Encode a Proxy PDU into one or more GATT Proxy SAR chunks (Section 6.3.1)."""
    max_chunk = max(4, mtu - 3)
    body_max = max_chunk - 1
    mtype = msg_type & 0x3F
    if len(payload) <= body_max:
        return [bytes([(0b00 << 6) | mtype]) + payload]
    chunks: list[bytes] = []
    pos = 0
    total = len(payload)
    while pos < total:
        end = min(total, pos + body_max)
        if pos == 0:
            sar = 0b01
        elif end >= total:
            sar = 0b11
        else:
            sar = 0b10
        chunks.append(bytes([(sar << 6) | mtype]) + payload[pos:end])
        pos = end
    return chunks


class ProxySarAssembler:
    """Reassemble incoming `0x2ADE` GATT Proxy SAR notifications (with SIG Mesh 20s SAR timeout)."""

    __slots__ = ("_msg_type", "_buf", "_started_at")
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
        now = time.monotonic()
        if self._msg_type is not None and self._started_at > 0.0 and (now - self._started_at) > self._SAR_TIMEOUT_S:
            self.reset()
        sar = (chunk[0] >> 6) & 0x03
        mtype = chunk[0] & 0x3F
        body = chunk[1:]
        if sar == 0b00:
            self.reset()
            return mtype, body
        if sar == 0b01:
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


def _pack_u24(val: int) -> bytes:
    return bytes([(val >> 16) & 0xFF, (val >> 8) & 0xFF, val & 0xFF])


def _unpack_u24(raw: bytes) -> int:
    return (raw[0] << 16) | (raw[1] << 8) | raw[2]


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
) -> bytes:
    """Encrypt & obfuscate a SIG Mesh Network PDU or Proxy Configuration PDU."""
    ctl_ttl = ((1 if ctl else 0) << 7) | (ttl & 0x7F)
    seq_b = _pack_u24(seq & 0xFFFFFF)
    src_b = _ST_U16_BE.pack(src & 0xFFFF)
    dst_b = _ST_U16_BE.pack(dst & 0xFFFF)
    iv_b = _ST_U32_BE.pack(iv_index & 0xFFFFFFFF)

    if is_proxy_config:
        nonce = b"\x03\x00" + seq_b + src_b + b"\x00\x00" + iv_b
        tag_len = 8
    else:
        nonce = bytes([0x00, ctl_ttl]) + seq_b + src_b + b"\x00\x00" + iv_b
        tag_len = 8 if ctl else 4

    ccm = enc_ccm if enc_ccm is not None else _aesccm_cipher(enc_key, tag_len)
    enc_payload = ccm.encrypt(nonce, dst_b + transport_pdu, b"")
    priv_rand = enc_payload[:7].ljust(7, b"\x00")
    ecb = (priv_ecb if priv_ecb is not None else _ecb_cipher(priv_key)).encryptor()
    pec = ecb.update(b"\x00\x00\x00\x00\x00" + iv_b + priv_rand) + ecb.finalize()
    hdr6 = bytes([ctl_ttl]) + seq_b + src_b
    obf6 = _xor6(hdr6, pec[:6])
    ivi_nid = ((iv_index & 1) << 7) | (nid & 0x7F)
    return bytes([ivi_nid]) + obf6 + enc_payload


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
) -> DecryptedNetworkPdu | None:
    """De-obfuscate & decrypt a SIG Mesh Network or Proxy Configuration PDU."""
    if _crypto() is None or len(pdu) < 14:
        return None
    ivi = (pdu[0] >> 7) & 0x01
    pdu_nid = pdu[0] & 0x7F
    if pdu_nid != (nid & 0x7F):
        return None

    # SIG Mesh Profile 3.4.6.3: IVI matches current IV Index or IV Index - 1 (reject IVI=1 at IV=0)
    if (iv_index & 1) == ivi:
        eff_iv = iv_index
    elif iv_index > 0:
        eff_iv = iv_index - 1
    else:
        return None
    iv_b = _ST_U32_BE.pack(eff_iv & 0xFFFFFFFF)
    obf6 = pdu[1:7]
    enc_payload = pdu[7:]
    if len(enc_payload) < 7:
        return None
    ecb = (priv_ecb if priv_ecb is not None else _ecb_cipher(priv_key)).encryptor()
    pec = ecb.update(b"\x00\x00\x00\x00\x00" + iv_b + enc_payload[:7])
    ecb.finalize()
    hdr6 = _xor6(obf6, pec[:6])
    ctl_ttl = hdr6[0]
    ctl = bool(ctl_ttl & 0x80)
    ttl = ctl_ttl & 0x7F
    seq = _unpack_u24(hdr6[1:4])
    src = _ST_U16_BE.unpack_from(hdr6, 4)[0]

    if is_proxy_config:
        nonce = b"\x03\x00" + hdr6[1:6] + b"\x00\x00" + iv_b
        tag_len = 8
    else:
        nonce = bytes([0x00, ctl_ttl]) + hdr6[1:6] + b"\x00\x00" + iv_b
        tag_len = 8 if ctl else 4
    if len(enc_payload) < 2 + tag_len:
        return None
    ccm = (enc_ccm8 if tag_len == 8 else enc_ccm4)
    if ccm is None:
        ccm = _aesccm_cipher(enc_key, tag_len)
    try:
        plain = ccm.decrypt(nonce, enc_payload, b"")
    except Exception:  # noqa: BLE001
        return None
    dst = _ST_U16_BE.unpack_from(plain, 0)[0]
    return DecryptedNetworkPdu(
        iv_index=eff_iv,
        nid=pdu_nid,
        ctl=ctl,
        ttl=ttl,
        seq=seq,
        src=src,
        dst=dst,
        transport_pdu=plain[2:],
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
    """Encrypt Upper Transport Access payload with `AppKey` (0x01) or `DevKey` (0x02)."""
    nonce_type = 0x02 if is_dev_key else 0x01
    nonce = (
        bytes([nonce_type, (aszmic & 1) << 7])
        + _pack_u24(seq & 0xFFFFFF)
        + _ST_HHI_BE.pack(src & 0xFFFF, dst & 0xFFFF, iv_index & 0xFFFFFFFF)
    )
    cipher = ccm if ccm is not None else _aesccm_cipher(app_key, 8 if aszmic else 4)
    return cipher.encrypt(nonce, access_payload, b"")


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
    """Decrypt Upper Transport Access payload with `AppKey` (0x01) or `DevKey` (0x02)."""
    tag_len = 8 if aszmic else 4
    if _crypto() is None or len(enc_access) < tag_len + 1:
        return None
    nonce_type = 0x02 if is_dev_key else 0x01
    nonce = (
        bytes([nonce_type, (aszmic & 1) << 7])
        + _pack_u24(seq & 0xFFFFFF)
        + _ST_HHI_BE.pack(src & 0xFFFF, dst & 0xFFFF, iv_index & 0xFFFFFFFF)
    )
    cipher = ccm if ccm is not None else _aesccm_cipher(app_key, tag_len)
    try:
        return cipher.decrypt(nonce, enc_access, b"")
    except Exception:  # noqa: BLE001
        return None


@dataclass(frozen=True, slots=True)
class MeshSpecRule:
    """One MIoT-Spec <-> Mesh opcode mapping rule."""

    siid: int
    piid: int
    fmt: str  # bool, uint8, int8, uint16, int16, uint32, int32, float, string, hex
    index: int = 0  # element offset from pri_address
    notify: str = "C5"  # uppercase hex: 8204, 824E, 8260, 8266, 8208, C5
    name: str = ""


def is_group_address(addr: int) -> bool:
    """Return True if `addr` is a SIG Mesh group multicast address (`0xC000..0xFEFF`)."""
    try:
        val = int(addr)
    except (TypeError, ValueError):
        return False
    return MESH_GROUP_ADDR_MIN <= val <= MESH_GROUP_ADDR_MAX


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
    if raw is None or isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip().lower()
        if not s:
            return 0
        try:
            val = int(s, 16) if (s.startswith("0x") or any(ch in s for ch in "abcdef")) else int(s, 10)
        except ValueError:
            return 0
    else:
        return 0
    if 1 <= val <= 0x7FFF:
        return val
    if allow_group and is_group_address(val):
        return val
    return 0


@dataclass(slots=True)
class MeshDevice:
    """Known Xiaomi BLE Mesh 1.0 / 2.0 or standard SIG Mesh device."""

    did: str
    name: str = ""
    mac: str = ""
    pdid: int = 0
    model: str = ""
    urn: str = ""
    pri_address: int = 0
    ele_num: int = 1
    mesh_type: int = 0  # 0 = Mesh 1.0, 1 = Mesh 2.0
    category: str = "switch"  # light | switch | dimmer | cct_light | sensor | plug | curtain
    proto: str = "auto"  # auto | sig | miot (0x038F Vendor Model)
    learned_proto: str = ""  # "" | sig | miot (auto-detected from device reports)
    dev_key: str = ""  # Optional 32-hex DeviceKey (never leaked in to_dict)
    saved: bool = True  # False when auto-discovered from live traffic before user saves
    last_rssi: int = -75
    last_seen: float = 0.0
    last_event: str = ""
    last_values: dict[tuple[int, int], object] = field(default_factory=dict)
    learned_rules: dict[tuple[int, int], MeshSpecRule] = field(default_factory=dict)
    seen_addrs: set[int] = field(default_factory=set)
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
            "saved": self.saved,
            "has_dev_key": bool(self.dev_key),
            "last_rssi": self.last_rssi,
            "last_seen": self.last_seen,
            "last_event": self.last_event,
            "values": {f"{s}:{p}": v for (s, p), v in self.last_values.items()},
        }
        if self.category in ("switch", "plug"):
            out["channels"] = self.switch_siids()
        if self.spec is not None:
            out["spec"] = self.spec.to_ui_summary(self.last_values)
        return out


# Built-in default rules by device category so users don't need cloud format tables
CATEGORY_DEFAULT_RULES: dict[str, list[MeshSpecRule]] = {
    "switch": [
        MeshSpecRule(siid=2, piid=1, fmt="bool", index=0, notify="8204", name="on"),
    ],
    "plug": [
        MeshSpecRule(siid=2, piid=1, fmt="bool", index=0, notify="8204", name="on"),
    ],
    "light": [
        MeshSpecRule(siid=2, piid=1, fmt="bool", index=0, notify="8204", name="on"),
        MeshSpecRule(siid=2, piid=2, fmt="uint8", index=0, notify="824E", name="brightness"),
    ],
    "dimmer": [
        MeshSpecRule(siid=2, piid=1, fmt="bool", index=0, notify="8204", name="on"),
        MeshSpecRule(siid=2, piid=2, fmt="uint8", index=0, notify="824E", name="brightness"),
    ],
    "cct_light": [
        MeshSpecRule(siid=2, piid=1, fmt="bool", index=0, notify="8204", name="on"),
        MeshSpecRule(siid=2, piid=2, fmt="uint8", index=0, notify="824E", name="brightness"),
        MeshSpecRule(siid=2, piid=3, fmt="uint16", index=0, notify="8266", name="color_temperature"),
    ],
}


def _parse_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("0", "false", "off", "no", ""):
            return False
        if s in ("1", "true", "on", "yes"):
            return True
    return bool(value)


def encode_miot_value(fmt: str, value: object) -> bytes | None:
    """Encode a Python/JSON MIoT-Spec property value to Xiaomi little-endian wire bytes."""
    f = (fmt or "").strip().lower()
    if not f:
        if isinstance(value, bool):
            f = "bool"
        elif isinstance(value, int):
            if 0 <= value <= 255:
                f = "uint8"
            elif 0 <= value <= 65535:
                f = "uint16"
            elif 0 <= value <= 0xFFFFFFFF:
                f = "uint32"
            else:
                f = "int32"
        elif isinstance(value, float):
            f = "float"
        elif isinstance(value, str):
            f = "string"
    try:
        if f == "bool":
            return b"\x01" if _parse_bool(value) else b"\x00"
        if f == "uint8":
            return _ST_U8.pack(max(0, min(255, int(value))))  # type: ignore[arg-type]
        if f == "int8":
            return _ST_I8.pack(max(-128, min(127, int(value))))  # type: ignore[arg-type]
        if f == "uint16":
            return _ST_U16_LE.pack(max(0, min(65535, int(value))))  # type: ignore[arg-type]
        if f == "int16":
            return _ST_I16_LE.pack(max(-32768, min(32767, int(value))))  # type: ignore[arg-type]
        if f == "uint32":
            return _ST_U32_LE.pack(max(0, min(0xFFFFFFFF, int(value))))  # type: ignore[arg-type]
        if f == "int32":
            return _ST_I32_LE.pack(max(-0x80000000, min(0x7FFFFFFF, int(value))))  # type: ignore[arg-type]
        if f == "float":
            fv = float(value)  # type: ignore[arg-type]
            if not math.isfinite(fv):
                return None
            return _ST_F32_LE.pack(fv)
        if f == "string":
            return str(value).encode("utf-8")[:64]
        if f == "hex":
            return bytes.fromhex(str(value).strip())[:64]
    except (TypeError, ValueError, struct.error):
        return None
    return None


def encode_miot_typed_value(fmt: str, value: object) -> tuple[bytes, int] | None:
    """Encode a MIoT-Spec property value as `(4B+ LE wire bytes, miot_type)` for `miot_payload_t`."""
    f = (fmt or "").strip().lower()
    if not f:
        if isinstance(value, bool):
            f = "bool"
        elif isinstance(value, int):
            f = "int32" if value < 0 else "uint32"
        elif isinstance(value, float):
            f = "float"
        elif isinstance(value, str):
            f = "string"
    try:
        if f == "bool":
            return (b"\x01\x00\x00\x00" if _parse_bool(value) else b"\x00\x00\x00\x00"), MIOT_TYPE_BOOL
        if f == "uint8":
            return _ST_U32_LE.pack(max(0, min(255, int(value)))), MIOT_TYPE_NUMBER  # type: ignore[arg-type]
        if f == "int8":
            return _ST_I32_LE.pack(max(-128, min(127, int(value)))), MIOT_TYPE_NUMBER  # type: ignore[arg-type]
        if f == "uint16":
            return _ST_U32_LE.pack(max(0, min(65535, int(value)))), MIOT_TYPE_NUMBER  # type: ignore[arg-type]
        if f == "int16":
            return _ST_I32_LE.pack(max(-32768, min(32767, int(value)))), MIOT_TYPE_NUMBER  # type: ignore[arg-type]
        if f == "uint32":
            return _ST_U32_LE.pack(max(0, min(0xFFFFFFFF, int(value)))), MIOT_TYPE_NUMBER  # type: ignore[arg-type]
        if f == "int32":
            return _ST_I32_LE.pack(max(-0x80000000, min(0x7FFFFFFF, int(value)))), MIOT_TYPE_NUMBER  # type: ignore[arg-type]
        if f == "float":
            fv = float(value)  # type: ignore[arg-type]
            if not math.isfinite(fv):
                return None
            return _ST_F32_LE.pack(fv), MIOT_TYPE_FLOAT
        if f == "string":
            raw = str(value).encode("utf-8")[:64]
            return (raw.ljust(4, b"\x00") if len(raw) < 4 else raw), MIOT_TYPE_STRING
        if f == "hex":
            raw = bytes.fromhex(str(value).strip())[:64]
            return (raw.ljust(4, b"\x00") if len(raw) < 4 else raw), MIOT_TYPE_STRING
    except (TypeError, ValueError, struct.error):
        return None
    return None


def _looks_like_ieee_float(raw: bytes) -> bool:
    """Heuristically distinguish IEEE-754 float32 (lux/distance/temp) from small uint32 integers."""
    if len(raw) != 4:
        return False
    u32 = _ST_U32_LE.unpack_from(raw, 0)[0]
    exp = (u32 >> 23) & 0xFF
    if not (114 <= exp <= 147):
        return False
    fv = _ST_F32_LE.unpack_from(raw, 0)[0]
    return math.isfinite(fv) and abs(fv) <= 1_000_000.0


def decode_miot_value(fmt: str, raw: bytes) -> object | None:
    """Decode little-endian Xiaomi MIoT wire bytes into a typed Python value."""
    f = (fmt or "").strip().lower()
    if not raw:
        return None
    try:
        if f == "bool":
            return bool(raw[0] != 0)
        if f == "uint8" and len(raw) >= 1:
            return raw[0]
        if f == "int8" and len(raw) >= 1:
            return _ST_I8.unpack_from(raw, 0)[0]
        if f == "uint16" and len(raw) >= 2:
            return _ST_U16_LE.unpack_from(raw, 0)[0]
        if f == "int16" and len(raw) >= 2:
            return _ST_I16_LE.unpack_from(raw, 0)[0]
        if f == "uint32" and len(raw) >= 4:
            return _ST_U32_LE.unpack_from(raw, 0)[0]
        if f == "int32" and len(raw) >= 4:
            return _ST_I32_LE.unpack_from(raw, 0)[0]
        if f == "float" and len(raw) >= 4:
            fv = _ST_F32_LE.unpack_from(raw, 0)[0]
            return round(fv, 4) if math.isfinite(fv) else None
        if f == "string":
            return raw.decode("utf-8", errors="replace").rstrip("\x00")
        if f == "hex":
            return raw.hex()
    except struct.error:
        return None
    if len(raw) == 1:
        return raw[0]
    if len(raw) == 2:
        return _ST_U16_LE.unpack(raw)[0]
    if len(raw) == 4:
        return _ST_U32_LE.unpack(raw)[0]
    return raw.hex()


def _pct_to_lightness(val: int, fmt: str) -> int:
    if fmt in ("uint8", ""):
        pct = max(0, min(100, val))
        return 0 if pct == 0 else max(1, min(65535, int(round(pct * 65535 / 100))))
    return max(0, min(65535, val))


def _lightness_to_spec(raw_u16: int, fmt: str) -> int:
    if fmt in ("uint8", ""):
        return 0 if raw_u16 == 0 else max(1, min(100, int(round(raw_u16 * 100 / 65535))))
    return raw_u16


def encode_miot_get_property(siid: int, piid: int) -> bytes:
    return OP_MIOT_GET + bytes([siid & 0xFF, piid & 0xFF])


def encode_miot_set_property(
    siid: int,
    piid: int,
    value: bytes,
    *,
    ack: bool = True,
    tid: int | None = None,
    miot_type: int = MIOT_TYPE_NUMBER,
) -> bytes:
    """Encode Xiaomi `0x038F` Vendor Model `set_property` (`[siid, piid, value[4], tid, type]`)."""
    op = OP_MIOT_SET if ack else OP_MIOT_SET_UNACK
    val4 = value.ljust(4, b"\x00") if len(value) < 4 else value
    if tid is None and len(val4) == 4:
        return op + bytes([siid & 0xFF, piid & 0xFF]) + val4
    t = 0 if tid is None else (tid & 0xFF)
    return op + bytes([siid & 0xFF, piid & 0xFF]) + val4 + bytes([t, miot_type & 0x03])


def encode_property_get(rule: MeshSpecRule | None, siid: int, piid: int) -> bytes:
    notify = rule.notify.upper() if rule is not None else "C5"
    if notify == "8204":
        return OP_GEN_ONOFF_GET
    if notify == "8208":
        return OP_GEN_LEVEL_GET
    if notify == "824E":
        return OP_LIGHTNESS_GET
    if notify == "8260":
        return OP_CTL_GET
    if notify == "8266":
        return OP_CTL_TEMP_GET
    return encode_miot_get_property(siid, piid)


def encode_property_set(
    rule: MeshSpecRule | None,
    siid: int,
    piid: int,
    value: object,
    tid: int,
    *,
    ack: bool = True,
) -> bytes | None:
    notify = rule.notify.upper() if rule is not None else "C5"
    fmt = rule.fmt if rule is not None else ""
    t = tid & 0xFF
    try:
        if notify == "8204":
            op = OP_GEN_ONOFF_SET if ack else OP_GEN_ONOFF_SET_UNACK
            return op + bytes([1 if _parse_bool(value) else 0, t])
        if notify == "8208":
            op = OP_GEN_LEVEL_SET if ack else OP_GEN_LEVEL_SET_UNACK
            lvl = max(-32768, min(32767, int(value)))  # type: ignore[arg-type]
            return op + _ST_hB_LE.pack(lvl, t)
        if notify == "824E":
            op = OP_LIGHTNESS_SET if ack else OP_LIGHTNESS_SET_UNACK
            u16 = _pct_to_lightness(int(value), fmt)  # type: ignore[arg-type]
            return op + _ST_HB_LE.pack(u16, t)
        if notify in ("8266", "8260"):
            op = OP_CTL_TEMP_SET if ack else OP_CTL_TEMP_SET_UNACK
            kelvin = max(800, min(20000, int(value)))  # type: ignore[arg-type]
            return op + _ST_HhB_LE.pack(kelvin, 0, t)
    except (TypeError, ValueError, struct.error):
        return None

    encoded = encode_miot_typed_value(fmt, value)
    if encoded is None:
        return None
    val_bytes, miot_type = encoded
    return encode_miot_set_property(siid, piid, val_bytes, ack=ack, tid=t, miot_type=miot_type)


def pack_two_key_indexes(first: int, second: int) -> bytes:
    """Pack two 12-bit SIG Mesh key indexes into 3 octets (Section 4.3.1.1)."""
    a = first & 0x0FFF
    b = second & 0x0FFF
    return bytes([a & 0xFF, ((a >> 8) & 0x0F) | ((b & 0x0F) << 4), (b >> 4) & 0xFF])


def encode_config_composition_data_get(page: int = 0) -> bytes:
    """Encode `Config Composition Data Get` (`0x8008`, page 0)."""
    return OP_CFG_COMPOSITION_DATA_GET + bytes([page & 0xFF])


def encode_config_appkey_add(app_key: bytes, *, net_key_idx: int = 0, app_key_idx: int = 0) -> bytes:
    """Encode `Config AppKey Add` (`0x00`, 20 bytes total)."""
    if len(app_key) != 16:
        raise ValueError("app_key must be 16 bytes")
    return OP_CFG_APPKEY_ADD + pack_two_key_indexes(net_key_idx, app_key_idx) + app_key


def encode_config_model_app_bind(
    elem_addr: int,
    model_id: int,
    *,
    app_key_idx: int = 0,
    company_id: int | None = None,
) -> bytes:
    """Encode `Config Model App Bind` (`0x803D`) for a SIG (2B) or Vendor (4B) model."""
    head = OP_CFG_MODEL_APP_BIND + _ST_2H_LE.pack(elem_addr & 0x7FFF, app_key_idx & 0x0FFF)
    if company_id is not None:
        return head + _ST_2H_LE.pack(company_id & 0xFFFF, model_id & 0xFFFF)
    return head + _ST_U16_LE.pack(model_id & 0xFFFF)


def parse_composition_data_page0(data: bytes) -> dict | None:
    """Parse SIG Mesh Composition Data Page 0 (`CID/PID/VID/CRPL/Features/Elements`)."""
    if len(data) < 10:
        return None
    cid, pid, vid, crpl, features = _ST_5H_LE.unpack_from(data, 0)
    pos = 10
    elements: list[dict] = []
    all_sig: set[int] = set()
    while pos + 4 <= len(data):
        loc, num_s, num_v = _ST_HBB_LE.unpack_from(data, pos)
        pos += 4
        if pos + num_s * 2 + num_v * 4 > len(data):
            break
        sig_models: list[int] = []
        for _ in range(num_s):
            mid = _ST_U16_LE.unpack_from(data, pos)[0]
            pos += 2
            sig_models.append(mid)
            all_sig.add(mid)
        vendor_models: list[tuple[int, int]] = []
        for _ in range(num_v):
            vcid, vmid = _ST_2H_LE.unpack_from(data, pos)
            pos += 4
            vendor_models.append((vcid, vmid))
        elements.append({"loc": loc, "sig_models": sig_models, "vendor_models": vendor_models})

    if SIG_MODEL_LIGHT_CTL_SERVER in all_sig or SIG_MODEL_LIGHT_CTL_TEMP_SERVER in all_sig:
        inferred = "cct_light"
    elif SIG_MODEL_LIGHT_LIGHTNESS_SERVER in all_sig:
        inferred = "light"
    else:
        inferred = "switch"
    return {
        "cid": cid,
        "pid": pid,
        "vid": vid,
        "crpl": crpl,
        "features": features,
        "elements": elements,
        "inferred_category": inferred,
    }


def decode_access_message(src: int, dst: int, access: bytes) -> dict | None:
    """Decode Xiaomi `0x038F` MIoT Spec, SIG Mesh models, or Foundation Config status messages."""
    if not access:
        return None
    b0 = access[0]
    if (b0 & 0xC0) == 0xC0 and len(access) >= 3:
        op3 = access[:3]
        params = access[3:]
        if op3[1:3] == XIAOMI_COMPANY_LE:
            if op3 in (OP_MIOT_STATUS, OP_MIOT_INDICATION) and len(params) >= 2:
                if len(params) == 8 and params[7] in (MIOT_TYPE_NUMBER, MIOT_TYPE_BOOL, MIOT_TYPE_FLOAT):
                    raw_val = params[2:6]
                    extra_fields: dict[str, object] = {"tid": params[6], "miot_type": params[7]}
                else:
                    raw_val = params[2:]
                    extra_fields = {}
                out_msg: dict[str, object] = {
                    "kind": "miot_status",
                    "notify": "C5",
                    "src": src,
                    "dst": dst,
                    "siid": params[0],
                    "piid": params[1],
                    "data_hex": raw_val.hex(),
                    "_raw_data": raw_val,
                }
                if extra_fields:
                    out_msg.update(extra_fields)
                if op3 == OP_MIOT_INDICATION:
                    out_msg["indication"] = True
                    out_msg["_raw_params"] = bytes(params[:8])
                return out_msg
            if op3 in (OP_MIOT_EVENT, OP_MIOT_EVENT_IND) and len(params) >= 2:
                return {
                    "kind": "miot_event",
                    "notify": f"{op3[0]:02X}",
                    "src": src,
                    "dst": dst,
                    "siid": params[0],
                    "eiid": params[1],
                    "data_hex": params[2:].hex(),
                }
            if op3 == OP_MIOT_ACTION_ACK and len(params) >= 2:
                return {
                    "kind": "miot_action_ack",
                    "notify": "C6",
                    "src": src,
                    "dst": dst,
                    "siid": params[0],
                    "aiid": params[1],
                    "data_hex": params[2:].hex(),
                }
            return {
                "kind": "miot_vendor",
                "src": src,
                "dst": dst,
                "opcode": op3.hex(),
                "data_hex": params.hex(),
            }
    if (b0 & 0xC0) == 0x80 and len(access) >= 2:
        op2 = access[:2]
        params = access[2:]
        if op2 == OP_CFG_APPKEY_STATUS and len(params) >= 4:
            return {
                "kind": "cfg_appkey_status",
                "src": src,
                "dst": dst,
                "status": params[0],
                "indexes_hex": params[1:4].hex(),
            }
        if op2 == OP_CFG_MODEL_APP_STATUS and len(params) >= 7:
            status = params[0]
            elem_addr, app_idx = _ST_2H_LE.unpack_from(params, 1)
            model_raw = params[5:]
            out_cfg: dict = {
                "kind": "cfg_model_app_status",
                "src": src,
                "dst": dst,
                "status": status,
                "elem_addr": elem_addr,
                "app_key_idx": app_idx,
            }
            if len(model_raw) >= 4:
                vcid, vmid = _ST_2H_LE.unpack_from(model_raw, 0)
                out_cfg["company_id"] = vcid
                out_cfg["model_id"] = vmid
            elif len(model_raw) >= 2:
                out_cfg["model_id"] = _ST_U16_LE.unpack_from(model_raw, 0)[0]
            return out_cfg
        if op2 == OP_CFG_NODE_RESET_STATUS:
            return {"kind": "cfg_node_reset_status", "src": src, "dst": dst}
        if op2 == OP_GEN_ONOFF_STATUS and len(params) >= 1:
            out_onoff: dict = {
                "kind": "gen_onoff_status",
                "notify": "8204",
                "src": src,
                "dst": dst,
                "present_onoff": int(params[0] != 0),
            }
            if len(params) >= 3:
                out_onoff["target_onoff"] = int(params[1] != 0)
                out_onoff["remaining_time"] = params[2]
            return out_onoff
        if op2 == OP_GEN_LEVEL_STATUS and len(params) >= 2:
            return {
                "kind": "gen_level_status",
                "notify": "8208",
                "src": src,
                "dst": dst,
                "present_level": _ST_I16_LE.unpack_from(params, 0)[0],
            }
        if op2 == OP_LIGHTNESS_STATUS and len(params) >= 2:
            return {
                "kind": "lightness_status",
                "notify": "824E",
                "src": src,
                "dst": dst,
                "present_lightness": _ST_U16_LE.unpack_from(params, 0)[0],
            }
        if op2 == OP_CTL_STATUS and len(params) >= 4:
            lightness, temp = _ST_2H_LE.unpack_from(params, 0)
            return {
                "kind": "ctl_status",
                "notify": "8260",
                "src": src,
                "dst": dst,
                "present_lightness": lightness,
                "present_temperature": temp,
            }
        if op2 == OP_CTL_TEMP_STATUS and len(params) >= 2:
            return {
                "kind": "ctl_temp_status",
                "notify": "8266",
                "src": src,
                "dst": dst,
                "present_temperature": _ST_U16_LE.unpack_from(params, 0)[0],
            }
        return {
            "kind": "sig_2b",
            "src": src,
            "dst": dst,
            "opcode": op2.hex(),
            "data_hex": params.hex(),
        }
    if b0 == OP_CFG_COMPOSITION_DATA_STATUS[0] and len(access) >= 12:
        page = access[1]
        parsed = parse_composition_data_page0(access[2:]) if page == 0 else None
        return {
            "kind": "cfg_composition_data_status",
            "src": src,
            "dst": dst,
            "page": page,
            "composition": parsed,
            "data_hex": access[2:].hex(),
        }
    return {
        "kind": "sig_1b",
        "src": src,
        "dst": dst,
        "opcode": f"{b0:02x}",
        "data_hex": access[1:].hex(),
    }


def generate_local_mesh_keys() -> dict:
    """Generate fresh cryptographically random local NetKey + AppKey for zero-cloud mode."""
    return {
        "net_key": os.urandom(16).hex(),
        "app_key": os.urandom(16).hex(),
        "iv_index": 0,
        "unicast_address": 0x0001,
    }


@dataclass(slots=True)
class _SegBuffer:
    src: int
    dst: int
    iv_index: int
    seq_auth: int
    aid: int
    szmic: int
    seg_n: int
    ttl: int = 0
    is_dev_key: bool = False
    created_at: float = field(default_factory=time.monotonic)
    parts: dict[int, bytes] = field(default_factory=dict)
    partial_ack_sent: bool = False


@dataclass(slots=True)
class _TxSegSession:
    segments: tuple[bytes, ...]
    created_at: float = field(default_factory=time.monotonic)
    retries: int = 0


class MeshEngine:
    """Unified SIG BLE Mesh 1.0 / Xiaomi Mesh 2.0 cryptographic & state engine.

    Handles BOTH:
      1. GATT Proxy (`0x1828` / `0x2ADD` / `0x2ADE`) SAR bidirectional PDUs.
      2. Passive `AD Type 0x2A` (Mesh Message) & `AD Type 0x2B` (Secure Network
         Beacon) broadcasts forwarded from any number of ESPHome BLE proxies,
         with `(src, iv_index, seq)` replay deduplication across proxies.
      3. Active `AD Type 0x2A` Network PDU encoding for optional ESPHome ADV-TX.
      4. `DeviceKey`-encrypted SIG Mesh Foundation Configuration Client PDUs.
    """

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self.keys_ready: bool = False
        self.net_key: bytes = b""
        self.app_key: bytes = b""
        self.nid: int = 0
        self.enc_key: bytes = b""
        self.priv_key: bytes = b""
        self.network_id: bytes = b""
        self.identity_key: bytes = b""
        self.beacon_key: bytes = b""
        self.aid: int = 0
        self._priv_ecb: Any = None
        self._id_ecb: Any = None
        self._enc_ccm4: Any = None
        self._enc_ccm8: Any = None
        self._app_ccm4: Any = None
        self._app_ccm8: Any = None
        self.iv_index: int = 0
        self.iv_update_in_progress: bool = False
        self.unicast_address: int = 0x0001
        self.seq: int = 1
        self._tid: int = 1
        self.rx_pdus: int = 0
        self.rx_adv_pdus: int = 0
        self.rx_adv_unmatched: int = 0
        self.tx_pdus: int = 0
        self.last_error: str = ""
        self._sar = ProxySarAssembler()
        self._segs: dict[tuple[int, int], _SegBuffer] = {}
        self._tx_segs: collections.OrderedDict[tuple[int, int], _TxSegSession] = collections.OrderedDict()
        self._pending_seg_acks: collections.deque[bytes] = collections.deque(maxlen=64)
        self._net_dedup: collections.OrderedDict[tuple[int, int, int, bytes], None] = collections.OrderedDict()
        self._raw_adv_dedup: collections.OrderedDict[bytes, None] = collections.OrderedDict()
        self._replay: collections.OrderedDict[int, tuple[int, int]] = collections.OrderedDict()  # src -> (iv_index, max_seq_auth)
        self._registered_spans: dict[str, tuple[int, int, str]] = {}  # did -> (pri_address, ele_num, mac)
        self.devices_by_did: dict[str, MeshDevice] = {}
        self.devices_by_mac: dict[str, MeshDevice] = {}
        self.addr_to_dev: dict[int, tuple[MeshDevice, int]] = {}
        self.dev_keys_by_addr: dict[int, bytes] = {}
        self.rules_by_pdid: dict[int, dict[tuple[int, int], MeshSpecRule]] = {}
        self.rules_by_notify: dict[tuple[int, int, str], MeshSpecRule] = {}
        self._derived_rule_cache: dict[tuple, MeshSpecRule] = {}

    @property
    def controller_addr(self) -> int:
        """Controller unicast address (`0x0001..0x7FFF`)."""
        return self.unicast_address

    @property
    def tx_iv_index(self) -> int:
        """Effective IV Index for outbound TX (SIG Mesh 3.10.5.1: IV-1 while IV Update in Progress)."""
        if self.iv_update_in_progress and self.iv_index > 0:
            return self.iv_index - 1
        return self.iv_index

    def configure(
        self,
        *,
        net_key_hex: str,
        app_key_hex: str,
        iv_index: int = 0,
        unicast_address: int = 0x0001,
        seq: int = 1,
    ) -> bool:
        """Load 16-byte `NetKey` & `AppKey` and derive all SIG Mesh subkeys."""
        if not has_crypto():
            self.last_error = "cryptography package unavailable"
            return False
        try:
            nk = bytes.fromhex(net_key_hex.strip())
            ak = bytes.fromhex(app_key_hex.strip())
        except ValueError:
            self.last_error = "malformed hex key"
            return False
        if len(nk) != 16 or len(ak) != 16:
            self.last_error = "NetKey and AppKey must each be 16 bytes (32 hex chars)"
            return False
        if not (1 <= unicast_address <= 0x7FFF):
            self.last_error = "unicast_address must be in 0x0001..0x7FFF"
            return False

        new_uni = int(unicast_address) & 0x7FFF
        new_iv = int(iv_index) & 0xFFFFFFFF
        new_seq = max(1, int(seq) & 0xFFFFFF)
        identity_changed = (not self.keys_ready) or (nk != self.net_key) or (new_uni != self.unicast_address)

        nid, enc_k, priv_k = k2(nk, b"\x00")
        self.net_key = nk
        self.app_key = ak
        self.nid = nid
        self.enc_key = enc_k
        self.priv_key = priv_k
        self.network_id = k3(nk)
        self.identity_key = derive_identity_key(nk)
        self.beacon_key = derive_beacon_key(nk)
        self.aid = k4(ak)
        self._priv_ecb = _ecb_cipher(priv_k)
        self._id_ecb = _ecb_cipher(self.identity_key)
        self._enc_ccm4 = _aesccm_cipher(enc_k, 4)
        self._enc_ccm8 = _aesccm_cipher(enc_k, 8)
        self._app_ccm4 = _aesccm_cipher(ak, 4)
        self._app_ccm8 = _aesccm_cipher(ak, 8)
        self.iv_index = new_iv
        self.iv_update_in_progress = False
        self.unicast_address = new_uni
        if identity_changed or new_seq > self.seq:
            self.seq = new_seq
        self._replay.clear()
        self._net_dedup.clear()
        self._raw_adv_dedup.clear()
        self._segs.clear()
        self._tx_segs.clear()
        self._pending_seg_acks.clear()
        self._sar.reset()
        self._derived_rule_cache.clear()
        self.keys_ready = True
        self.last_error = ""
        return True

    def next_seq(self, count: int = 1) -> int:
        """Reserve `count` contiguous 24-bit SEQ numbers without wrapping across 0xFFFFFF on the same IV."""
        n = max(1, int(count))
        val = self.seq & 0xFFFFFF
        if val == 0:
            val = 1
        if val + n > 0xFFFFFF:
            # SIG Mesh forbids reusing SEQ on the same IV Index; cap at 0xFFFFFF - n until IV Update
            val = max(1, 0xFFFFFF - n)
        self.seq = min(0xFFFFFF, val + n)
        return val

    def next_tid(self) -> int:
        val = self._tid & 0xFF
        self._tid = (val + 1) & 0xFF
        if self._tid == 0:
            self._tid = 1
        return val

    def set_device_key(self, pri_address: int, dev_key: bytes | str) -> None:
        """Register a node's 16-byte `DeviceKey` for Foundation Configuration messages."""
        if not (1 <= pri_address <= 0x7FFF):
            return
        raw = bytes.fromhex(dev_key.strip()) if isinstance(dev_key, str) else bytes(dev_key)
        if len(raw) == 16:
            self.dev_keys_by_addr[pri_address] = raw
            self._raw_adv_dedup.clear()

    def suggest_next_unicast_address(self, start: int = 0x0010, ele_num: int = 1) -> int:
        """Find the lowest unused contiguous unicast block of `ele_num` addresses."""
        need = max(1, min(16, int(ele_num)))
        used = set(self.addr_to_dev.keys())
        used.add(self.unicast_address)
        cand = max(2, min(0x7FFF, int(start)))
        while cand + need - 1 <= 0x7FFF:
            if all((cand + off) not in used for off in range(need)):
                return cand
            cand += 1
        return 0x0010

    def is_provisioner_address(self, addr: int) -> bool:
        """Return True for gateway provisioner `0x0001`, own controller unicast, or `0x7F00..0x7FFF`."""
        return addr == 0x0001 or addr == self.unicast_address or 0x7F00 <= addr <= 0x7FFF

    def _unlink_device_indexes(self, dev: MeshDevice, span: tuple[int, int, str] | None) -> None:
        old_pri, old_ele, old_mac = span if span is not None else (dev.pri_address, dev.ele_num, dev.mac.upper())
        if 1 <= old_pri <= 0x7FFF:
            for off in range(max(1, min(16, old_ele))):
                addr = old_pri + off
                occ = self.addr_to_dev.get(addr)
                if occ is not None and occ[0] is dev:
                    self.addr_to_dev.pop(addr, None)
            if not any(d is not dev and d.pri_address == old_pri for d in self.devices_by_did.values()):
                self.dev_keys_by_addr.pop(old_pri, None)
        if old_mac and self.devices_by_mac.get(old_mac) is dev:
            self.devices_by_mac.pop(old_mac, None)

    def register_device(self, dev: MeshDevice) -> MeshDevice:
        """Register or update a Mesh device in all lookup tables (safe across in-place address shifts)."""
        prev = self.devices_by_did.get(dev.did)
        prev_span = self._registered_spans.pop(dev.did, None)
        if prev is not None:
            self._unlink_device_indexes(prev, prev_span)
        norm_mac = normalize_mac(dev.mac)
        dev.mac = norm_mac if norm_mac else dev.mac.strip().upper()
        self.devices_by_did[dev.did] = dev
        if norm_mac:
            if dev.saved:
                for other in list(self.devices_by_did.values()):
                    if not other.saved and other.did != dev.did and normalize_mac(other.mac) == norm_mac:
                        if self.is_provisioner_address(other.pri_address):
                            self.remove_device(other.did)
                        else:
                            other.mac = ""
                            self._registered_spans[other.did] = (
                                other.pri_address,
                                max(1, min(16, other.ele_num)),
                                "",
                            )
            existing_mac = self.devices_by_mac.get(norm_mac)
            if existing_mac is None or existing_mac.did == dev.did or dev.saved or not existing_mac.saved:
                self.devices_by_mac[norm_mac] = dev
        eff_ele = max(1, min(16, dev.ele_num))
        if 1 <= dev.pri_address <= 0x7FFF:
            for off in range(eff_ele):
                addr = dev.pri_address + off
                if addr <= 0x7FFF:
                    self.addr_to_dev[addr] = (dev, off)
            if dev.dev_key:
                try:
                    self.set_device_key(dev.pri_address, dev.dev_key)
                except ValueError:
                    pass
        self._registered_spans[dev.did] = (dev.pri_address, eff_ele, dev.mac)
        return dev

    def remove_device(self, did: str) -> bool:
        old = self.devices_by_did.pop(did, None)
        span = self._registered_spans.pop(did, None)
        if old is None:
            return False
        self._unlink_device_indexes(old, span)
        return True

    def add_rule(self, pdid: int, rule: MeshSpecRule) -> None:
        bucket = self.rules_by_pdid.setdefault(pdid, {})
        bucket[(rule.siid, rule.piid)] = rule
        if rule.notify.upper() != "C5":
            self.rules_by_notify[(pdid, rule.index, rule.notify.upper())] = rule

    def get_rule(self, dev: MeshDevice, siid: int, piid: int) -> MeshSpecRule | None:
        rule = self.rules_by_pdid.get(dev.pdid, {}).get((siid, piid))
        if rule is not None:
            return rule
        sp = dev.spec.get_property(siid, piid) if dev.spec is not None else None
        # Explicit user override takes priority over auto-learning; per-property learned rule check
        lrule = dev.learned_rules.get((siid, piid))
        if lrule is not None and not (
            sp is not None
            and (
                sp.entity_kind != "primary"
                or dev.category in ("curtain", "climate")
                or sp.service_type
                in (
                    "curtain",
                    "window-opener",
                    "motor-controller",
                    "air-conditioner",
                    "thermostat",
                    "heater",
                    "ptc-bath-heater",
                    "bath-heater",
                )
                or sp.prop_type == "color"
                or (sp.service_type == "light" and siid != 2)
            )
        ):
            if dev.proto == "miot":
                if sp is None or not sp.fmt:
                    if lrule.notify.upper() == "C5":
                        return lrule
            elif dev.proto == "sig":
                if lrule.notify.upper() != "C5":
                    return lrule
            else:
                if lrule.notify.upper() == "C5" and sp is not None and sp.fmt and lrule.fmt != sp.fmt:
                    return MeshSpecRule(
                        siid=siid,
                        piid=piid,
                        fmt=sp.fmt,
                        index=lrule.index,
                        notify="C5",
                        name=sp.name or lrule.name,
                    )
                return lrule

        cache_key = (id(dev.spec), dev.pdid, dev.category, dev.proto, dev.learned_proto, dev.ele_num, siid, piid)
        cached = self._derived_rule_cache.get(cache_key)
        if cached is not None:
            return cached

        resolved: MeshSpecRule | None = None
        # Extended MIoT-Spec properties, climate/curtain/RGB color, and non-siid=2 lights
        # use Xiaomi 0x038F (C5) with their exact MIoT-Spec wire format.
        if sp is not None and (
            sp.entity_kind != "primary"
            or dev.category in ("curtain", "climate")
            or sp.service_type
            in (
                "curtain",
                "window-opener",
                "motor-controller",
                "air-conditioner",
                "thermostat",
                "heater",
                "ptc-bath-heater",
                "bath-heater",
            )
            or sp.prop_type == "color"
            or (sp.service_type == "light" and siid != 2)
        ):
            resolved = MeshSpecRule(siid=siid, piid=piid, fmt=sp.fmt, index=0, notify="C5", name=sp.name)
        elif dev.proto == "miot":
            if sp is not None and sp.fmt:
                resolved = MeshSpecRule(siid=siid, piid=piid, fmt=sp.fmt, index=0, notify="C5", name=sp.name)
            else:
                fmt = "uint8" if dev.category == "curtain" else ("bool" if piid == 1 else ("uint16" if piid == 3 else "uint8"))
                resolved = MeshSpecRule(siid=siid, piid=piid, fmt=fmt, index=0, notify="C5")
        elif dev.proto != "sig":
            if dev.learned_proto == "miot":
                if sp is not None and sp.fmt:
                    resolved = MeshSpecRule(siid=siid, piid=piid, fmt=sp.fmt, index=0, notify="C5", name=sp.name)
                else:
                    fmt = "uint8" if dev.category == "curtain" else ("bool" if piid == 1 else ("uint16" if piid == 3 else "uint8"))
                    resolved = MeshSpecRule(siid=siid, piid=piid, fmt=fmt, index=0, notify="C5")
            elif dev.category in ("switch", "plug") and piid == 1 and 2 <= siid < 2 + max(1, dev.ele_num):
                resolved = MeshSpecRule(siid=siid, piid=1, fmt="bool", index=siid - 2, notify="8204", name="on")
            else:
                for r in CATEGORY_DEFAULT_RULES.get(dev.category, ()):
                    if r.siid == siid and r.piid == piid:
                        resolved = r
                        break
                if resolved is None and sp is not None and sp.fmt:
                    resolved = MeshSpecRule(siid=siid, piid=piid, fmt=sp.fmt, index=0, notify="C5", name=sp.name)
        else:
            if dev.category in ("switch", "plug") and piid == 1 and 2 <= siid < 2 + max(1, dev.ele_num):
                resolved = MeshSpecRule(siid=siid, piid=1, fmt="bool", index=siid - 2, notify="8204", name="on")
            else:
                for r in CATEGORY_DEFAULT_RULES.get(dev.category, ()):
                    if r.siid == siid and r.piid == piid:
                        resolved = r
                        break
                if resolved is None and sp is not None and sp.fmt:
                    resolved = MeshSpecRule(siid=siid, piid=piid, fmt=sp.fmt, index=0, notify="C5", name=sp.name)

        if resolved is not None:
            if len(self._derived_rule_cache) >= 1024:
                self._derived_rule_cache.clear()
            self._derived_rule_cache[cache_key] = resolved
        return resolved

    def bind_node_identity_mac(self, matched_addr: int | None, mac: str) -> bool:
        """Bind `mac` to the registered device owning `matched_addr` when its MAC is empty."""
        if matched_addr is None or not mac:
            return False
        norm = normalize_mac(mac)
        if not norm or norm in self.devices_by_mac:
            return False
        entry = self.addr_to_dev.get(matched_addr)
        if entry is not None and not entry[0].mac:
            entry[0].mac = norm
            self.devices_by_mac[norm] = entry[0]
            return True
        return False

    def match_proxy_adv(self, service_data: bytes) -> tuple[bool, int | None]:
        """Return `(True, addr)` if `0x1828` Service Data belongs to our Mesh network."""
        if not self.keys_ready or not service_data:
            return False, None
        id_type = service_data[0]
        if id_type == 0x00:
            return (len(service_data) >= 9 and service_data[1:9] == self.network_id), None
        if id_type == 0x01 and self.addr_to_dev:
            return match_proxy_service_data(
                service_data,
                self.network_id,
                identity_key=self.identity_key,
                known_addresses=self.addr_to_dev.keys(),
                id_ecb=self._id_ecb,
            )
        return False, None

    def _build_proxy_set_filter_net_pdu(self, filter_type: int = PROXY_FILTER_BLACKLIST) -> bytes:
        """Build an encrypted Proxy Configuration Set Filter Type PDU using Proxy Nonce (`0x03`)."""
        if not self.keys_ready:
            return b""
        cfg_pdu = bytes([PROXY_CFG_SET_FILTER_TYPE, filter_type & 0xFF])
        net_pdu = encrypt_network_pdu(
            nid=self.nid,
            enc_key=self.enc_key,
            priv_key=self.priv_key,
            iv_index=self.tx_iv_index,
            ctl=True,
            ttl=0,
            seq=self.next_seq(),
            src=self.unicast_address,
            dst=0x0000,
            transport_pdu=cfg_pdu,
            is_proxy_config=True,
            enc_ccm=self._enc_ccm8,
            priv_ecb=self._priv_ecb,
        )
        self.tx_pdus += 1
        return net_pdu

    def build_proxy_set_filter_type_pdu(self, filter_type: int = PROXY_FILTER_BLACKLIST) -> bytes:
        """Build a complete GATT Proxy SAR Type `0x02` Proxy Configuration Set Filter Type PDU."""
        net_pdu = self._build_proxy_set_filter_net_pdu(filter_type)
        if not net_pdu:
            return b""
        return bytes([(0b00 << 6) | PROXY_MSG_CONFIG]) + net_pdu

    def build_proxy_set_filter_blacklist(self, mtu: int = 23) -> list[bytes]:
        """Build GATT Proxy Config PDU setting filter to Blacklist (receive all traffic)."""
        net_pdu = self._build_proxy_set_filter_net_pdu(PROXY_FILTER_BLACKLIST)
        if not net_pdu:
            return []
        return sar_encode(PROXY_MSG_CONFIG, net_pdu, mtu=mtu)

    def build_segment_ack_pdu(
        self,
        dst: int,
        seq_zero: int,
        block_ack: int,
        *,
        obo: bool = False,
        ttl: int = 7,
    ) -> bytes:
        """Build an encrypted SIG Mesh Lower Transport Segment Acknowledgment Network PDU (`CTL=1`)."""
        if not self.keys_ready or not (1 <= dst <= 0x7FFF):
            return b""
        obo_seq_zero = ((1 if obo else 0) << 15) | ((seq_zero & 0x1FFF) << 2)
        lt_pdu = b"\x00" + _ST_U16_BE.pack(obo_seq_zero) + _ST_U32_BE.pack(block_ack & 0xFFFFFFFF)
        net_pdu = encrypt_network_pdu(
            nid=self.nid,
            enc_key=self.enc_key,
            priv_key=self.priv_key,
            iv_index=self.tx_iv_index,
            ctl=True,
            ttl=ttl,
            seq=self.next_seq(),
            src=self.unicast_address,
            dst=dst,
            transport_pdu=lt_pdu,
            is_proxy_config=False,
            enc_ccm=self._enc_ccm8,
            priv_ecb=self._priv_ecb,
        )
        self.tx_pdus += 1
        return net_pdu

    def pop_pending_segment_acks(self) -> list[bytes]:
        """Drain queued inbound Segment Acks and any selective TX segment retransmits."""
        if self._segs:
            self._prune_stale_segments(time.monotonic())
        if not self._pending_seg_acks:
            return []
        out = list(self._pending_seg_acks)
        self._pending_seg_acks.clear()
        return out

    def build_network_pdus_for_access(
        self,
        dst: int,
        access_payload: bytes,
        *,
        ttl: int = 7,
        is_dev_key: bool = False,
        dev_key: bytes = b"",
    ) -> list[bytes]:
        """Encrypt an Access PDU into one or more raw Mesh Network PDUs (usable over GATT Proxy OR `0x2A` ADV)."""
        if not self.keys_ready or not access_payload or not (1 <= dst <= 0xFFFF):
            return []
        if is_group_address(dst):
            is_dev_key = False
        key_bytes = (dev_key or self.dev_keys_by_addr.get(dst, b"")) if is_dev_key else self.app_key
        if len(key_bytes) != 16:
            return []
        tx_iv = self.tx_iv_index
        est_len = len(access_payload) + 4
        seg_count = 1 if est_len <= 15 else (est_len + 11) // 12
        if seg_count > 32:
            return []
        seq0 = self.next_seq(seg_count)
        enc_access = encrypt_access_payload(
            app_key=key_bytes,
            iv_index=tx_iv,
            seq=seq0,
            src=self.unicast_address,
            dst=dst,
            access_payload=access_payload,
            aszmic=0,
            is_dev_key=is_dev_key,
            ccm=None if is_dev_key else self._app_ccm4,
        )
        akf_aid = 0x00 if is_dev_key else (0x40 | (self.aid & 0x3F))
        if len(enc_access) <= 15:
            lt_pdu = bytes([akf_aid]) + enc_access
            net_pdu = encrypt_network_pdu(
                nid=self.nid,
                enc_key=self.enc_key,
                priv_key=self.priv_key,
                iv_index=tx_iv,
                ctl=False,
                ttl=ttl,
                seq=seq0,
                src=self.unicast_address,
                dst=dst,
                transport_pdu=lt_pdu,
                enc_ccm=self._enc_ccm4,
                priv_ecb=self._priv_ecb,
            )
            self.tx_pdus += 1
            return [net_pdu]

        segs = [enc_access[i : i + 12] for i in range(0, len(enc_access), 12)]
        if len(segs) > 32:
            return []
        seg_n = len(segs) - 1
        seq_zero = seq0 & 0x1FFF
        pdus: list[bytes] = []
        for seg_o, seg_body in enumerate(segs):
            seg_seq = (seq0 + seg_o) & 0xFFFFFF
            hdr24 = (0 << 23) | (seq_zero << 10) | ((seg_o & 0x1F) << 5) | (seg_n & 0x1F)
            lt_pdu = bytes([0x80 | akf_aid]) + _pack_u24(hdr24) + seg_body
            net_pdu = encrypt_network_pdu(
                nid=self.nid,
                enc_key=self.enc_key,
                priv_key=self.priv_key,
                iv_index=tx_iv,
                ctl=False,
                ttl=ttl,
                seq=seg_seq,
                src=self.unicast_address,
                dst=dst,
                transport_pdu=lt_pdu,
                enc_ccm=self._enc_ccm4,
                priv_ecb=self._priv_ecb,
            )
            self.tx_pdus += 1
            pdus.append(net_pdu)
        if len(pdus) > 1 and 1 <= dst <= 0x7FFF:
            now = time.monotonic()
            for tk in [k for k, sess in self._tx_segs.items() if (now - sess.created_at) > _TX_SEG_TTL_S]:
                self._tx_segs.pop(tk, None)
            tx_key = (dst, seq_zero)
            self._tx_segs[tx_key] = _TxSegSession(segments=tuple(pdus), created_at=now)
            self._tx_segs.move_to_end(tx_key)
            while len(self._tx_segs) > _TX_SEG_CACHE_MAX:
                self._tx_segs.popitem(last=False)
        return pdus

    def build_mesh_access_tx(
        self,
        dst: int,
        access_payload: bytes,
        *,
        ttl: int = 7,
        mtu: int = 23,
        is_dev_key: bool = False,
        dev_key: bytes = b"",
    ) -> list[bytes]:
        """Build GATT Proxy `0x2ADD` SAR chunks for an Access payload."""
        chunks: list[bytes] = []
        for net_pdu in self.build_network_pdus_for_access(
            dst,
            access_payload,
            ttl=ttl,
            is_dev_key=is_dev_key,
            dev_key=dev_key,
        ):
            chunks.extend(sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=mtu))
        return chunks

    def _dual_fallback_target(
        self,
        dev: MeshDevice,
        siid: int,
        piid: int,
        rule: MeshSpecRule | None,
    ) -> tuple[MeshSpecRule, int] | None:
        """Resolve the complementary protocol `(rule, dst)` for unlearned `auto` devices."""
        if dev.proto != "auto" or rule is None:
            return None
        is_ext_spec = bool(
            dev.spec is not None
            and (sp := dev.spec.get_property(siid, piid)) is not None
            and sp.entity_kind != "primary"
        )
        if (
            is_ext_spec
            or (siid, piid) in dev.learned_rules
            or (siid, piid) in self.rules_by_pdid.get(dev.pdid, {})
        ):
            return None
        if rule.notify.upper() != "C5":
            sp_fb = dev.spec.get_property(siid, piid) if dev.spec is not None else None
            miot_fmt = (sp_fb.fmt if sp_fb is not None and sp_fb.fmt else "") or rule.fmt or (
                "bool" if piid == 1 else "uint8"
            )
            miot_rule = MeshSpecRule(
                siid=siid,
                piid=piid,
                fmt=miot_fmt,
                index=0,
                notify="C5",
                name=sp_fb.name if sp_fb is not None else rule.name,
            )
            return miot_rule, dev.pri_address
        if dev.category in ("switch", "plug") and piid == 1 and 2 <= siid < 2 + max(1, dev.ele_num):
            if dev.is_group:
                return MeshSpecRule(siid=siid, piid=1, fmt="bool", index=0, notify="8204", name="on"), dev.pri_address
            sig_dst = dev.pri_address + (siid - 2)
            owner = self.addr_to_dev.get(sig_dst)
            if sig_dst <= 0x7FFF and (owner is None or owner[0].did == dev.did):
                return MeshSpecRule(siid=siid, piid=1, fmt="bool", index=siid - 2, notify="8204", name="on"), sig_dst
            return None
        for cr in CATEGORY_DEFAULT_RULES.get(dev.category, ()):
            if cr.siid == siid and cr.piid == piid and cr.notify.upper() != "C5":
                fb_dst = dev.pri_address if dev.is_group else (dev.pri_address + cr.index)
                return cr, fb_dst
        return None

    def build_set_property_pdus(
        self,
        did: str,
        siid: int,
        piid: int,
        value: object,
        *,
        ack: bool = True,
        ttl: int = 7,
        dual_fallback: bool = False,
    ) -> list[bytes]:
        """Build raw encrypted Mesh Network PDUs for `set_property` (works over GATT Proxy or 0x2A ADV).

        When `dual_fallback=True` and a device's protocol (`sig` vs Xiaomi `0x038F` `miot`) has
        not yet been learned from status reports, emits BOTH SIG and Xiaomi `0x038F` PDUs so
        both Mesh 1.0 SIG switches and Mesh 2.0 MIoT-only (e.g. Linptech) switches respond
        immediately on first click. Group targets (`0xC000..0xFEFF`) always use unacknowledged
        AppKey multicast (`ack=False`).
        """
        dev = self.devices_by_did.get(did)
        if dev is None or not self.keys_ready or dev.pri_address <= 0:
            return []
        is_grp = dev.is_group
        eff_ack = False if is_grp else ack
        rule = self.get_rule(dev, siid, piid)
        access = encode_property_set(rule, siid, piid, value, self.next_tid(), ack=eff_ack)
        if not access:
            return []
        dst = dev.pri_address if is_grp else (dev.pri_address + (rule.index if rule is not None else 0))
        pdus = self.build_network_pdus_for_access(dst, access, ttl=ttl)
        if dual_fallback:
            fb = self._dual_fallback_target(dev, siid, piid, rule)
            if fb is not None:
                fb_rule, fb_dst = fb
                fb_access = encode_property_set(fb_rule, siid, piid, value, self.next_tid(), ack=eff_ack)
                if fb_access:
                    pdus.extend(self.build_network_pdus_for_access(fb_dst, fb_access, ttl=ttl))
        return pdus

    def build_group_command_pdus(
        self,
        group_addr: int,
        *,
        siid: int = 2,
        piid: int = 1,
        value: Any = True,
        props: list[tuple[int, int, Any]] | None = None,
        onoff: bool | None = None,
        brightness_pct: int | None = None,
        color_temp_k: int | None = None,
        rgb_u32: int | None = None,
        color_piid: int | None = None,
        ttl: int = 7,
    ) -> list[bytes]:
        """Build unacknowledged AppKey-encrypted Mesh Network PDUs for a group address (`0xC000..0xFEFF`)."""
        if not self.keys_ready or not is_group_address(group_addr):
            return []
        pdus: list[bytes] = []
        used_explicit = False
        if onoff is not None:
            used_explicit = True
            access = OP_GEN_ONOFF_SET_UNACK + bytes([1 if _parse_bool(onoff) else 0, self.next_tid()])
            pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        if brightness_pct is not None and color_temp_k is not None:
            used_explicit = True
            lightness_u16 = _pct_to_lightness(int(brightness_pct), "uint8")
            kelvin = max(800, min(20000, int(color_temp_k)))
            access = OP_CTL_SET_UNACK + _ST_HHhB_LE.pack(lightness_u16, kelvin, 0, self.next_tid())
            pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        elif brightness_pct is not None:
            used_explicit = True
            lightness_u16 = _pct_to_lightness(int(brightness_pct), "uint8")
            access = OP_LIGHTNESS_SET_UNACK + _ST_HB_LE.pack(lightness_u16, self.next_tid())
            pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        elif color_temp_k is not None:
            used_explicit = True
            kelvin = max(800, min(20000, int(color_temp_k)))
            access = OP_CTL_TEMP_SET_UNACK + _ST_HhB_LE.pack(kelvin, 0, self.next_tid())
            pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        if rgb_u32 is not None:
            used_explicit = True
            if not isinstance(rgb_u32, bool):
                try:
                    rgb_val = int(rgb_u32)
                except (TypeError, ValueError):
                    rgb_val = -1
                if 0 <= rgb_val <= 0xFFFFFF:
                    c_piid = int(color_piid or 4)
                    rgb_rule = MeshSpecRule(siid=int(siid), piid=c_piid, fmt="uint32", index=0, notify="C5")
                    access = encode_property_set(rgb_rule, int(siid), c_piid, rgb_val, self.next_tid(), ack=False)
                    if access:
                        pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        if props is not None:
            used_explicit = True
            for p_siid, p_piid, p_val in props:
                access = encode_property_set(None, int(p_siid), int(p_piid), p_val, self.next_tid(), ack=False)
                if access:
                    pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        if not used_explicit:
            access = encode_property_set(None, int(siid), int(piid), value, self.next_tid(), ack=False)
            if access:
                pdus.extend(self.build_network_pdus_for_access(group_addr, access, ttl=ttl))
        return pdus

    def build_get_property_pdus(
        self,
        did: str,
        siid: int,
        piid: int,
        *,
        ttl: int = 7,
        dual_fallback: bool = False,
    ) -> list[bytes]:
        dev = self.devices_by_did.get(did)
        if dev is None or not self.keys_ready or dev.pri_address <= 0 or dev.is_group:
            return []
        rule = self.get_rule(dev, siid, piid)
        access = encode_property_get(rule, siid, piid)
        dst = dev.pri_address + (rule.index if rule is not None else 0)
        pdus = self.build_network_pdus_for_access(dst, access, ttl=ttl)
        if dual_fallback:
            fb = self._dual_fallback_target(dev, siid, piid, rule)
            if fb is not None:
                fb_rule, fb_dst = fb
                pdus.extend(
                    self.build_network_pdus_for_access(fb_dst, encode_property_get(fb_rule, siid, piid), ttl=ttl)
                )
        return pdus

    def _check_net_dedup(self, src: int, iv_index: int, seq: int, transport_pdu: bytes) -> bool:
        """Short LRU exact-duplicate filter across multiple ESP32 proxies (immune to tampered PDU poisoning)."""
        k = (iv_index, seq, src, transport_pdu)
        if k in self._net_dedup:
            self._net_dedup.move_to_end(k)
            return False
        self._net_dedup[k] = None
        if len(self._net_dedup) > _MAX_REPLAY_CACHE:
            self._net_dedup.popitem(last=False)
        return True

    def _check_replay(self, src: int, iv_index: int, seq_auth: int) -> bool:
        """Upper Transport RPL check with LRU eviction (called after MIC verification)."""
        prev = self._replay.get(src)
        cur = (iv_index, seq_auth)
        if prev is not None and cur <= prev:
            return False
        self._replay[src] = cur
        self._replay.move_to_end(src)
        if len(self._replay) > _MAX_REPLAY_CACHE:
            self._replay.popitem(last=False)
        return True

    def _prune_stale_segments(self, now: float) -> None:
        if not self._segs:
            return
        # SIG Mesh 3.5.3.3 Incomplete Timer >= 10s; emit one partial ack after 1.2s for incomplete unicast RX
        expired: list[tuple[int, int]] = []
        for k, b in self._segs.items():
            age = now - b.created_at
            if age > _SEG_TIMEOUT_S:
                expired.append(k)
            elif (
                _SEG_PARTIAL_ACK_AFTER_S <= age < _SEG_TIMEOUT_S
                and b.dst == self.unicast_address
                and not is_group_address(b.dst)
                and 1 <= b.src <= 0x7FFF
                and not b.partial_ack_sent
            ):
                b.partial_ack_sent = True
                mask = sum(1 << i for i in b.parts)
                ack_pdu = self.build_segment_ack_pdu(b.src, b.seq_auth & 0x1FFF, mask)
                if ack_pdu:
                    self._pending_seg_acks.append(ack_pdu)
        for k in expired:
            self._segs.pop(k, None)

    def _handle_inbound_segment_ack(self, src: int, seq_zero: int, block_ack: int) -> None:
        now = time.monotonic()
        for tk in [k for k, sess in self._tx_segs.items() if (now - sess.created_at) > _TX_SEG_TTL_S]:
            self._tx_segs.pop(tk, None)
        tx_key = (src, seq_zero)
        tx_sess = self._tx_segs.get(tx_key)
        if tx_sess is None:
            return
        full_mask = (1 << len(tx_sess.segments)) - 1
        if block_ack == full_mask:
            self._tx_segs.pop(tx_key, None)
            return
        if 0 <= block_ack < full_mask and tx_sess.retries < 2:
            tx_sess.retries += 1
            for i, seg_pdu in enumerate(tx_sess.segments):
                if not (block_ack & (1 << i)):
                    self._pending_seg_acks.append(seg_pdu)

    def _process_network_pdu(self, payload: bytes, *, source_bearer: str) -> list[dict]:
        dec = decrypt_network_pdu(
            payload,
            nid=self.nid,
            enc_key=self.enc_key,
            priv_key=self.priv_key,
            iv_index=self.iv_index,
            enc_ccm4=self._enc_ccm4,
            enc_ccm8=self._enc_ccm8,
            priv_ecb=self._priv_ecb,
        )
        if dec is None:
            if source_bearer in ("adv_0x2a", "adv_0x2b"):
                self.rx_adv_unmatched += 1
            return []
        if not dec.transport_pdu or dec.src == self.unicast_address:
            return []
        if dec.ctl:
            if (
                dec.dst == self.unicast_address
                and len(dec.transport_pdu) >= 7
                and (dec.transport_pdu[0] & 0x7F) == 0x00
                and self._check_net_dedup(dec.src, dec.iv_index, dec.seq, dec.transport_pdu)
            ):
                seq_zero = (_ST_U16_BE.unpack_from(dec.transport_pdu, 1)[0] >> 2) & 0x1FFF
                block_ack = _ST_U32_BE.unpack_from(dec.transport_pdu, 3)[0]
                self._handle_inbound_segment_ack(dec.src, seq_zero, block_ack)
            return []
        if not self._check_net_dedup(dec.src, dec.iv_index, dec.seq, dec.transport_pdu):
            return []

        lt0 = dec.transport_pdu[0]
        seg = bool(lt0 & 0x80)
        akf = bool(lt0 & 0x40)
        aid = lt0 & 0x3F
        is_dev_key = False
        upper_key = self.app_key
        if akf:
            if aid != self.aid:
                return []
        else:
            if aid != 0:
                return []
            dkey = self.dev_keys_by_addr.get(dec.src)
            if not dkey:
                return []
            is_dev_key = True
            upper_key = dkey

        if not seg:
            prev_rpl = self._replay.get(dec.src)
            if prev_rpl is not None and (dec.iv_index, dec.seq) <= prev_rpl:
                return []
            access = decrypt_access_payload(
                app_key=upper_key,
                iv_index=dec.iv_index,
                seq=dec.seq,
                src=dec.src,
                dst=dec.dst,
                enc_access=dec.transport_pdu[1:],
                aszmic=0,
                is_dev_key=is_dev_key,
                ccm=None if is_dev_key else self._app_ccm4,
            )
            if access is None:
                return []
            if not self._check_replay(dec.src, dec.iv_index, dec.seq):
                return []
            decoded = decode_access_message(dec.src, dec.dst, access)
            if decoded is not None:
                decoded["bearer"] = source_bearer
                decoded["ttl"] = dec.ttl
                return [decoded]
            return []

        if len(dec.transport_pdu) < 5:
            return []
        hdr24 = _unpack_u24(dec.transport_pdu[1:4])
        szmic = (hdr24 >> 23) & 1
        seq_zero = (hdr24 >> 10) & 0x1FFF
        seg_o = (hdr24 >> 5) & 0x1F
        seg_n = hdr24 & 0x1F
        if seg_o > seg_n:
            return []
        now = time.monotonic()
        if self._segs:
            self._prune_stale_segments(now)
        key = (dec.src, seq_zero)
        buf = self._segs.get(key)
        if buf is None:
            seq_auth = (dec.seq & ~0x1FFF) | seq_zero
            if seq_auth > dec.seq:
                seq_auth -= 0x2000
                if seq_auth < 0:
                    return []
            prev_rpl = self._replay.get(dec.src)
            if prev_rpl is not None and (dec.iv_index, seq_auth) <= prev_rpl:
                return []
            if len(self._segs) >= _MAX_SEG_SESSIONS:
                oldest_k = min(self._segs.items(), key=lambda kv: kv[1].created_at)[0]
                self._segs.pop(oldest_k, None)
            buf = _SegBuffer(
                src=dec.src,
                dst=dec.dst,
                iv_index=dec.iv_index,
                seq_auth=seq_auth,
                aid=aid,
                szmic=szmic,
                seg_n=seg_n,
                ttl=dec.ttl,
                is_dev_key=is_dev_key,
                created_at=now,
            )
            self._segs[key] = buf
        else:
            if (
                buf.iv_index != dec.iv_index
                or buf.dst != dec.dst
                or buf.seg_n != seg_n
                or buf.szmic != szmic
                or buf.aid != aid
                or buf.is_dev_key != is_dev_key
                or seg_o > buf.seg_n
            ):
                return []
        buf.parts[seg_o] = dec.transport_pdu[4:]
        if len(buf.parts) < buf.seg_n + 1 or not all(i in buf.parts for i in range(buf.seg_n + 1)):
            return []
        self._segs.pop(key, None)
        full_enc = b"".join(buf.parts[i] for i in range(buf.seg_n + 1))
        seg_key = self.dev_keys_by_addr.get(buf.src, b"") if buf.is_dev_key else self.app_key
        if len(seg_key) != 16:
            return []
        seg_ccm = None if buf.is_dev_key else (self._app_ccm8 if buf.szmic else self._app_ccm4)
        access = decrypt_access_payload(
            app_key=seg_key,
            iv_index=buf.iv_index,
            seq=buf.seq_auth,
            src=buf.src,
            dst=buf.dst,
            enc_access=full_enc,
            aszmic=buf.szmic,
            is_dev_key=buf.is_dev_key,
            ccm=seg_ccm,
        )
        if access is None:
            return []
        if not self._check_replay(buf.src, buf.iv_index, buf.seq_auth):
            return []
        if buf.dst == self.unicast_address and not is_group_address(buf.dst) and 1 <= buf.src <= 0x7FFF:
            block_ack = (1 << (buf.seg_n + 1)) - 1
            ack_pdu = self.build_segment_ack_pdu(buf.src, buf.seq_auth & 0x1FFF, block_ack)
            if ack_pdu:
                self._pending_seg_acks.append(ack_pdu)
        decoded = decode_access_message(buf.src, buf.dst, access)
        if decoded is not None:
            decoded["bearer"] = source_bearer
            decoded["ttl"] = buf.ttl
            return [decoded]
        return []

    def ingest_adv_mesh_pdu(self, net_pdu: bytes) -> list[dict]:
        """Decrypt a passive `AD Type 0x2A` Mesh Message broadcast received via ESPHome proxy."""
        if not self.keys_ready or not net_pdu:
            return []
        self.rx_adv_pdus += 1
        if len(net_pdu) < 14 or (net_pdu[0] & 0x7F) != (self.nid & 0x7F):
            self.rx_adv_unmatched += 1
            return []
        raw_key = bytes(net_pdu)
        if raw_key in self._raw_adv_dedup:
            self._raw_adv_dedup.move_to_end(raw_key)
            return []
        self._raw_adv_dedup[raw_key] = None
        if len(self._raw_adv_dedup) > 512:
            self._raw_adv_dedup.popitem(last=False)
        return self._process_network_pdu(raw_key, source_bearer="adv_0x2a")

    def ingest_adv_beacon(self, beacon: bytes) -> dict | None:
        """Process a passive `AD Type 0x2B` Secure Network Beacon to track IV Index & IV Update state."""
        if not self.keys_ready:
            return None
        info = verify_secure_network_beacon(beacon, self.network_id, self.beacon_key)
        if info is None:
            return None
        new_iv = int(info["iv_index"])
        iv_upd = bool(info["iv_update"])
        # SIG Mesh 3.10.5.1: ignore beacons behind current IV or >42 steps ahead (IV Recovery bound)
        if new_iv < self.iv_index or new_iv > self.iv_index + 42:
            return info
        if new_iv > self.iv_index:
            self.iv_index = new_iv
            self.iv_update_in_progress = iv_upd
            self._raw_adv_dedup.clear()
            if not iv_upd:
                self.seq = 1
        elif self.iv_update_in_progress and not iv_upd:
            # Transition IV Update in Progress -> Normal Operation resets SEQ on new IV Index
            self.iv_update_in_progress = False
            self.seq = 1
        elif iv_upd:
            self.iv_update_in_progress = True
        return info

    def ingest_proxy_pdu(self, mtype: int, payload: bytes) -> list[dict]:
        """Process one complete reassembled GATT Proxy PDU `(mtype, payload)`."""
        if not self.keys_ready or not payload:
            return []
        self.rx_pdus += 1

        if mtype == PROXY_MSG_BEACON:
            info = self.ingest_adv_beacon(payload)
            if info is not None:
                return [{"kind": "mesh_beacon", "iv_index": self.iv_index, "iv_update": self.iv_update_in_progress}]
            return []

        if mtype == PROXY_MSG_CONFIG:
            dec = decrypt_network_pdu(
                payload,
                nid=self.nid,
                enc_key=self.enc_key,
                priv_key=self.priv_key,
                iv_index=self.iv_index,
                is_proxy_config=True,
                enc_ccm4=self._enc_ccm4,
                enc_ccm8=self._enc_ccm8,
                priv_ecb=self._priv_ecb,
            )
            if dec is not None and len(dec.transport_pdu) >= 4 and dec.transport_pdu[0] == PROXY_CFG_FILTER_STATUS:
                return [
                    {
                        "kind": "proxy_filter_status",
                        "filter_type": dec.transport_pdu[1],
                        "list_size": _ST_U16_BE.unpack_from(dec.transport_pdu, 2)[0],
                    }
                ]
            return []

        if mtype != PROXY_MSG_NETWORK:
            return []
        return self._process_network_pdu(payload, source_bearer="gatt_proxy")

    def ingest_proxy_chunk(self, chunk: bytes) -> list[dict]:
        """Process one incoming `0x2ADE` GATT Proxy notification chunk via default SAR assembler."""
        if not self.keys_ready:
            return []
        assembled = self._sar.feed(chunk)
        if assembled is None:
            return []
        mtype, payload = assembled
        return self.ingest_proxy_pdu(mtype, payload)

    def resolve_decoded_event(self, evt: dict, now: float) -> tuple[MeshDevice | None, list[dict], dict | None]:
        """Translate a decoded Mesh Access event into `(device, property_updates, event_dict)`."""
        dev, props, ev_out, _meta_changed, _removed = self.resolve_decoded_event_with_meta(evt, now)
        return dev, props, ev_out

    def resolve_decoded_event_with_meta(
        self,
        evt: dict,
        now: float,
    ) -> tuple[MeshDevice | None, list[dict], dict | None, bool, tuple[str, ...]]:
        """Translate a decoded Mesh Access event and report `(dev, props, ev_out, meta_changed, removed_dids)`."""
        kind = str(evt.get("kind") or "")
        if kind.startswith("cfg_"):
            return None, [], None, False, ()
        src = evt.get("src")
        if not isinstance(src, int):
            return None, [], None, False, ()
        adv_mac = normalize_mac(str(evt.get("adv_mac") or ""))
        meta_changed = False
        removed_orphans: list[str] = []
        entry = self.addr_to_dev.get(src)
        if entry is None:
            is_prov = self.is_provisioner_address(src)
            # Check if a user already registered this device by MAC (pending unicast auto-binding
            # OR adjacent element of the same multi-gang switch)
            mac_dev = self.devices_by_mac.get(adv_mac) if (adv_mac and not is_prov) else None
            if mac_dev is not None and mac_dev.pri_address == 0:
                mac_dev.pri_address = src
                mac_dev.last_seen = now
                self.register_device(mac_dev)
                dev, elem_idx = mac_dev, 0
                meta_changed = True
            elif (
                mac_dev is not None
                and mac_dev.pri_address > 0
                and mac_dev.category in ("switch", "plug")
                and kind in ("gen_onoff_status", "miot_status", "miot_event")
            ):
                cur_lo = mac_dev.pri_address
                real_hi = max(mac_dev.seen_addrs) if mac_dev.seen_addrs else cur_lo
                new_lo = min(cur_lo, src)
                new_hi = max(real_hi, src)
                new_ele = max(mac_dev.ele_num, new_hi - new_lo + 1)
                span_hi = new_lo + new_ele - 1
                can_merge = new_ele <= 4 and span_hi <= 0x7FFF
                if can_merge:
                    for a in range(new_lo, span_hi + 1):
                        occ = self.addr_to_dev.get(a)
                        if occ is not None and occ[0].did != mac_dev.did:
                            if occ[0].saved or (occ[0].mac and occ[0].mac != adv_mac):
                                can_merge = False
                                break
                if can_merge:
                    # Clean up any stray unsaved duplicates inside the merged address block
                    for a in range(new_lo, span_hi + 1):
                        occ = self.addr_to_dev.get(a)
                        if occ is not None and occ[0].did != mac_dev.did and not occ[0].saved:
                            orphan_did = occ[0].did
                            if self.remove_device(orphan_did):
                                removed_orphans.append(orphan_did)
                    shift = cur_lo - new_lo
                    if shift > 0:
                        if mac_dev.learned_rules:
                            c5_rules = {k: rr for k, rr in mac_dev.learned_rules.items() if rr.notify.upper() == "C5"}
                            shifted_rules: dict[tuple[int, int], MeshSpecRule] = dict(c5_rules)
                            shifted_sig_keys: dict[tuple[int, int], tuple[int, int]] = {}
                            for (rs, rp), rr in mac_dev.learned_rules.items():
                                if rr.notify.upper() != "C5":
                                    ns = rs + shift
                                    if (ns, rp) not in c5_rules:
                                        shifted_rules[(ns, rp)] = MeshSpecRule(
                                            siid=ns,
                                            piid=rp,
                                            fmt=rr.fmt,
                                            index=rr.index + shift,
                                            notify=rr.notify,
                                            name=rr.name,
                                        )
                                        shifted_sig_keys[(rs, rp)] = (ns, rp)
                            mac_dev.learned_rules = shifted_rules
                            if shifted_sig_keys and mac_dev.last_values:
                                new_vals: dict[tuple[int, int], object] = {}
                                for vk, vv in mac_dev.last_values.items():
                                    new_vals[shifted_sig_keys.get(vk, vk)] = vv
                                mac_dev.last_values = new_vals
                    mac_dev.pri_address = new_lo
                    mac_dev.ele_num = max(mac_dev.ele_num, new_ele)
                    mac_dev.last_seen = now
                    self.register_device(mac_dev)
                    dev, elem_idx = mac_dev, src - mac_dev.pri_address
                    meta_changed = True
                else:
                    mac_dev = None
            if mac_dev is None or (mac_dev.pri_address != 0 and src not in self.addr_to_dev):
                if is_prov:
                    return None, [], None, meta_changed, tuple(removed_orphans)
                # Auto-discover unknown Mesh node in our own network, stripping relay-hop MACs
                eff_mac = adv_mac
                if eff_mac:
                    owner = self.devices_by_mac.get(eff_mac)
                    if owner is not None and owner.pri_address > 0:
                        eff_mac = ""
                auto_did = f"mesh_{src:04x}"
                if kind in ("ctl_status", "ctl_temp_status"):
                    inferred_cat = "cct_light"
                elif kind == "lightness_status":
                    inferred_cat = "light"
                elif kind == "miot_event":
                    inferred_cat = "sensor"
                else:
                    inferred_cat = "switch"
                label = f"Mesh {eff_mac[-5:]}" if eff_mac else f"Xiaomi Mesh 0x{src:04X}"
                dev = self.register_device(
                    MeshDevice(
                        did=auto_did,
                        name=label,
                        mac=eff_mac,
                        pri_address=src,
                        ele_num=1,
                        category=inferred_cat,
                        saved=False,
                        last_seen=now,
                    )
                )
                elem_idx = 0
                meta_changed = True
        else:
            dev, elem_idx = entry
            dev.last_seen = now
            if adv_mac and not dev.mac and adv_mac not in self.devices_by_mac:
                dev.mac = adv_mac
                self.devices_by_mac[adv_mac] = dev
                meta_changed = True

        dev.seen_addrs.add(src)
        props: list[dict] = []
        ev_out: dict | None = None

        def _set_learned_rule(key: tuple[int, int], new_rule: MeshSpecRule) -> None:
            nonlocal meta_changed
            if dev.learned_rules.get(key) != new_rule:
                dev.learned_rules[key] = new_rule
                meta_changed = True

        if kind == "miot_status":
            siid = evt.get("siid")
            piid = evt.get("piid")
            raw_b = evt.get("_raw_data")
            raw = bytes(raw_b) if isinstance(raw_b, (bytes, bytearray)) else bytes.fromhex(str(evt.get("data_hex") or ""))
            if isinstance(siid, int) and isinstance(piid, int) and raw:
                spec_prop = dev.spec.get_property(siid, piid) if dev.spec is not None else None
                is_primary_spec = spec_prop is None or spec_prop.entity_kind == "primary"
                # Only mark device-wide learned_proto='miot' on primary switch/light/sensor properties;
                # never let an auxiliary MIoT property (e.g. LED/mode) poison a SIG multi-gang switch
                if is_primary_spec and (
                    (piid == 1 and 2 <= siid <= 9 and dev.learned_proto != "sig")
                    or (not dev.learned_proto and dev.category == "sensor")
                ):
                    if dev.learned_proto != "miot":
                        dev.learned_proto = "miot"
                        meta_changed = True
                known_rule = self.rules_by_pdid.get(dev.pdid, {}).get((siid, piid))
                prev_learned = dev.learned_rules.get((siid, piid))
                inferred_fmt = spec_prop.fmt if (spec_prop is not None and spec_prop.fmt) else ""
                if known_rule is None and not inferred_fmt:
                    m_type = evt.get("miot_type")
                    if m_type == MIOT_TYPE_BOOL:
                        inferred_fmt = "bool"
                    elif m_type == MIOT_TYPE_FLOAT:
                        inferred_fmt = "float"
                    elif m_type == MIOT_TYPE_NUMBER and len(raw) == 4:
                        inferred_fmt = (
                            "int32" if (raw[3] & 0x80) and raw != b"\xff\xff\xff\xff" else "uint32"
                        )
                    elif len(raw) == 1:
                        inferred_fmt = (
                            "bool" if (piid == 1 and raw[0] in (0, 1) and dev.category != "curtain") else "uint8"
                        )
                    elif len(raw) == 2:
                        inferred_fmt = "uint16"
                    elif len(raw) == 4:
                        if prev_learned is not None and prev_learned.fmt == "float" and raw == b"\x00\x00\x00\x00":
                            inferred_fmt = "float"
                        elif piid == 1 and dev.category != "curtain" and raw[0] in (0, 1) and raw[1:] == b"\x00\x00\x00":
                            inferred_fmt = "bool"
                        elif _looks_like_ieee_float(raw):
                            inferred_fmt = "float"
                        else:
                            inferred_fmt = "uint32"
                    else:
                        inferred_fmt = "bool" if (piid == 1 and dev.category != "curtain") else ""
                if known_rule is None:
                    _set_learned_rule(
                        (siid, piid),
                        MeshSpecRule(
                            siid=siid,
                            piid=piid,
                            fmt=inferred_fmt,
                            index=elem_idx,
                            notify="C5",
                            name=spec_prop.name if spec_prop is not None else "",
                        ),
                    )
                if (
                    not dev.saved
                    and dev.category == "switch"
                    and is_primary_spec
                    and piid == 1
                    and inferred_fmt == "bool"
                    and 2 <= siid <= 9
                ):
                    if siid - 1 > dev.ele_num:
                        dev.ele_num = siid - 1
                        meta_changed = True
                decode_fmt = known_rule.fmt if known_rule is not None else inferred_fmt
                val = decode_miot_value(decode_fmt, raw)
                if val is not None:
                    dev.last_values[(siid, piid)] = val
                    props.append({"did": dev.did, "siid": siid, "piid": piid, "value": val, "src": src})
                if (
                    evt.get("indication")
                    and evt.get("dst") == self.unicast_address
                    and 1 <= src <= 0x7FFF
                    and isinstance(evt.get("_raw_params"), (bytes, bytearray))
                ):
                    ack_access = OP_MIOT_INDICATION_ACK + bytes(evt["_raw_params"])
                    self._pending_seg_acks.extend(self.build_network_pdus_for_access(src, ack_access))
        elif kind == "gen_onoff_status":
            if not dev.learned_proto:
                dev.learned_proto = "sig"
                meta_changed = True
            rule = self.rules_by_notify.get((dev.pdid, elem_idx, "8204"))
            siid = rule.siid if rule is not None else (2 + elem_idx)
            piid = rule.piid if rule is not None else 1
            if rule is None:
                _set_learned_rule(
                    (siid, piid),
                    MeshSpecRule(siid=siid, piid=piid, fmt="bool", index=elem_idx, notify="8204", name="on"),
                )
            if (int(evt.get("remaining_time") or 0) & 0x3F) > 0 and "target_onoff" in evt:
                val = bool(evt["target_onoff"])
            else:
                val = bool(evt.get("present_onoff"))
            dev.last_values[(siid, piid)] = val
            props.append({"did": dev.did, "siid": siid, "piid": piid, "value": val, "src": src})
        elif kind == "lightness_status":
            if not dev.learned_proto:
                dev.learned_proto = "sig"
                meta_changed = True
            rule = self.rules_by_notify.get((dev.pdid, elem_idx, "824E"))
            siid = rule.siid if rule is not None else (2 + elem_idx)
            piid = rule.piid if rule is not None else 2
            if rule is None:
                _set_learned_rule(
                    (siid, piid),
                    MeshSpecRule(siid=siid, piid=piid, fmt="uint8", index=elem_idx, notify="824E", name="brightness"),
                )
            val = _lightness_to_spec(int(evt.get("present_lightness") or 0), rule.fmt if rule else "uint8")
            dev.last_values[(siid, piid)] = val
            props.append({"did": dev.did, "siid": siid, "piid": piid, "value": val, "src": src})
        elif kind == "ctl_temp_status":
            if not dev.learned_proto:
                dev.learned_proto = "sig"
                meta_changed = True
            rule = self.rules_by_notify.get((dev.pdid, elem_idx, "8266"))
            siid = rule.siid if rule is not None else (2 + elem_idx)
            piid = rule.piid if rule is not None else 3
            if rule is None:
                _set_learned_rule(
                    (siid, piid),
                    MeshSpecRule(siid=siid, piid=piid, fmt="uint16", index=elem_idx, notify="8266", name="color_temp"),
                )
            val = int(evt.get("present_temperature") or 0)
            dev.last_values[(siid, piid)] = val
            props.append({"did": dev.did, "siid": siid, "piid": piid, "value": val, "src": src})
        elif kind == "ctl_status":
            if not dev.learned_proto:
                dev.learned_proto = "sig"
                meta_changed = True
            r_l = self.rules_by_notify.get((dev.pdid, elem_idx, "824E"))
            r_t = self.rules_by_notify.get((dev.pdid, elem_idx, "8266")) or self.rules_by_notify.get(
                (dev.pdid, elem_idx, "8260")
            )
            siid_l, piid_l = (r_l.siid, r_l.piid) if r_l else (2 + elem_idx, 2)
            siid_t, piid_t = (r_t.siid, r_t.piid) if r_t else (2 + elem_idx, 3)
            if r_l is None:
                _set_learned_rule(
                    (siid_l, piid_l),
                    MeshSpecRule(siid=siid_l, piid=piid_l, fmt="uint8", index=elem_idx, notify="824E", name="brightness"),
                )
            if r_t is None:
                _set_learned_rule(
                    (siid_t, piid_t),
                    MeshSpecRule(siid=siid_t, piid=piid_t, fmt="uint16", index=elem_idx, notify="8266", name="color_temp"),
                )
            lv = _lightness_to_spec(int(evt.get("present_lightness") or 0), r_l.fmt if r_l else "uint8")
            tv = int(evt.get("present_temperature") or 0)
            dev.last_values[(siid_l, piid_l)] = lv
            dev.last_values[(siid_t, piid_t)] = tv
            props.append({"did": dev.did, "siid": siid_l, "piid": piid_l, "value": lv, "src": src})
            props.append({"did": dev.did, "siid": siid_t, "piid": piid_t, "value": tv, "src": src})
        elif kind == "gen_level_status":
            if not dev.learned_proto:
                dev.learned_proto = "sig"
                meta_changed = True
            rule = self.rules_by_notify.get((dev.pdid, elem_idx, "8208"))
            siid = rule.siid if rule else (2 + elem_idx)
            piid = rule.piid if rule else 2
            if rule is None:
                _set_learned_rule(
                    (siid, piid),
                    MeshSpecRule(siid=siid, piid=piid, fmt="int16", index=elem_idx, notify="8208", name="level"),
                )
            lv = int(evt.get("present_level") or 0)
            dev.last_values[(siid, piid)] = lv
            props.append({"did": dev.did, "siid": siid, "piid": piid, "value": lv, "src": src})
        elif kind == "miot_event":
            siid = evt.get("siid")
            eiid = evt.get("eiid")
            if isinstance(siid, int) and isinstance(eiid, int):
                dhex = str(evt.get("data_hex") or "")
                spec_ev = dev.spec.get_event(siid, eiid) if dev.spec is not None else None
                if spec_ev is not None:
                    dev.last_event = spec_ev.name + (f" ({dhex})" if dhex else "")
                else:
                    dev.last_event = f"{siid}:{eiid}" + (f"({dhex})" if dhex else "")
                ev_out = {
                    "did": dev.did,
                    "src": src,
                    "siid": siid,
                    "eiid": eiid,
                    "data_hex": dhex,
                }
                if spec_ev is not None:
                    ev_out["event_slug"] = spec_ev.slug
                    ev_out["event_name"] = spec_ev.name
                    ev_out["service_type"] = spec_ev.service_type
        return dev, props, ev_out, meta_changed, tuple(removed_orphans)
