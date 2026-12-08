"""Xiaomi 0xFE95 MiBeacon v2-v5 passive decryptor & raw BLE AD parser.

Parses raw BLE Advertisement data (`BluetoothLERawAdvertisement.data` from
ESPHome proxies or local BLE scanners) into structured AD elements:
  - `0x16` Service Data `0xFE95`: Xiaomi MiBeacon v2-v5 (decrypted via AES-CCM)
  - `0x16` Service Data `0x1828`: SIG BLE Mesh GATT Proxy advertisement
  - `0x16` Service Data `0x1827`: SIG BLE Mesh PB-GATT Provisioning advertisement
  - `0x2A` Mesh Message: Raw encrypted SIG BLE Mesh Network PDU (Bluetooth Assigned Numbers)
  - `0x2B` Mesh Beacon: SIG BLE Mesh Secure Network Beacon / Unprovisioned Beacon
  - `0x08`/`0x09` Complete/Shortened Local Name
"""
from __future__ import annotations

import collections
import functools
import math
import re
import struct
from dataclasses import dataclass, field

_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$")
_BUTTON_NAMES = {0: "single", 1: "double", 2: "long", 3: "triple", 4: "rotate", 5: "hold"}
_ACTION_EID_MAP = {
    0x4E01: "single",
    0x4E02: "double",
    0x4E0C: "single",
    0x4E0D: "double",
    0x4E0E: "long",
    0x4A0C: "single",
    0x4A0D: "double",
    0x4A0E: "long",
    0x560C: "single",
    0x560D: "double",
    0x560E: "long",
}
_RELEVANT_SVC_UUIDS = frozenset((0xFE95, 0x1828, 0x1827))
_RELEVANT_LIST_UUIDS = frozenset((0x1828, 0x1827))
_REBOOT_SILENCE_S = 600.0

_ST_U16_LE = struct.Struct("<H")
_ST_I16_LE = struct.Struct("<h")
_ST_U32_LE = struct.Struct("<I")
_ST_F32_LE = struct.Struct("<f")
_ST_TEMP_HUM = struct.Struct("<hH")
_ST_MIBEACON_HDR = struct.Struct("<HHB")
_ST_TLV_HDR = struct.Struct("<HB")

_META_TEMP = {"device_class": "temperature", "unit_of_measurement": "°C", "state_class": "measurement"}
_META_HUM = {"device_class": "humidity", "unit_of_measurement": "%", "state_class": "measurement"}
_META_BAT = {"device_class": "battery", "unit_of_measurement": "%", "state_class": "measurement"}
_META_LUX = {"device_class": "illuminance", "unit_of_measurement": "lx", "state_class": "measurement"}
_META_DUR = {"device_class": "duration", "unit_of_measurement": "s", "state_class": "measurement"}
_META_OCC = {"device_class": "occupancy"}
_META_LIGHT = {"device_class": "light"}
_META_DOOR = {"device_class": "door"}
_META_MOISTURE = {"device_class": "moisture"}
_META_SMOKE = {"device_class": "smoke"}
_META_GAS = {"device_class": "gas"}
_META_ACTION = {"icon": "mdi:gesture-tap-button"}
_META_CO2 = {"device_class": "carbon_dioxide", "unit_of_measurement": "ppm", "state_class": "measurement"}
_META_DIST = {"device_class": "distance", "unit_of_measurement": "m", "state_class": "measurement"}
_META_ZONES = {"icon": "mdi:radar"}
_META_PROBLEM = {"device_class": "problem"}
_META_VIBRATION = {"device_class": "vibration"}
_META_TAMPER = {"device_class": "tamper"}
_META_LOCK = {"device_class": "lock", "payload_on": "OFF", "payload_off": "ON"}
_META_LOCK_INFO = {"icon": "mdi:lock"}

_MB_CRYPTO_CACHE: tuple | None = None
_MB_CRYPTO_CHECKED = False


def _mb_crypto():
    global _MB_CRYPTO_CACHE, _MB_CRYPTO_CHECKED
    if not _MB_CRYPTO_CHECKED:
        _MB_CRYPTO_CHECKED = True
        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            from cryptography.hazmat.primitives.ciphers.aead import AESCCM

            _MB_CRYPTO_CACHE = (AESCCM, Cipher, algorithms, modes)
        except Exception:  # noqa: BLE001
            _MB_CRYPTO_CACHE = None
    return _MB_CRYPTO_CACHE


@functools.lru_cache(maxsize=256)
def _aesccm_v4(beaconkey: bytes):
    mod = _mb_crypto()
    if mod is None:
        return None
    return mod[0](beaconkey, tag_length=4)


@functools.lru_cache(maxsize=256)
def _aes_algo_v2(beaconkey: bytes):
    """Expand 12-byte v2/v3 bindkey to 16-byte AES algorithm object (cached)."""
    mod = _mb_crypto()
    if mod is None:
        return None
    key16 = beaconkey[:6] + b"\x8d\x3d\x3c\x97" + beaconkey[6:12] if len(beaconkey) == 12 else beaconkey
    return mod[2].AES(key16)


@dataclass(frozen=True, slots=True)
class ParsedBleAdv:
    """Extracted Xiaomi & SIG Mesh fields from raw BLE advertising bytes."""

    mac: str
    rssi: int
    address_type: int = 0
    local_name: str = ""
    service_data_16: dict[int, bytes] = field(default_factory=dict)
    mesh_pdus: list[bytes] = field(default_factory=list)  # AD Type 0x2A (Mesh Message)
    mesh_beacons: list[bytes] = field(default_factory=list)  # AD Type 0x2B (Mesh Beacon)
    service_uuids_16: tuple[int, ...] = ()

    @property
    def mibeacon_raw(self) -> bytes | None:
        return self.service_data_16.get(0xFE95)

    @property
    def mesh_proxy_data(self) -> bytes | None:
        return self.service_data_16.get(0x1828)

    @property
    def mesh_proxy_id_type(self) -> int | None:
        d = self.service_data_16.get(0x1828)
        return d[0] if d else None

    @property
    def mesh_proxy_network_id(self) -> str:
        d = self.service_data_16.get(0x1828)
        if d and len(d) >= 9 and d[0] == 0x00:
            return d[1:9].hex()
        return ""

    @property
    def mesh_prov_uuid(self) -> str:
        d = self.service_data_16.get(0x1827)
        if d and len(d) >= 16:
            return d[:16].hex()
        for b in self.mesh_beacons:
            if len(b) >= 17 and b[0] == 0x00:
                return b[1:17].hex()
        return ""

    @property
    def is_sig_unprovisioned(self) -> bool:
        if 0x1827 in self.service_data_16 or 0x1827 in self.service_uuids_16:
            return True
        return any(len(b) >= 17 and b[0] == 0x00 for b in self.mesh_beacons)


@functools.lru_cache(maxsize=256)
def _mac_int_to_str_cached(address: int) -> str:
    return address.to_bytes(6, "big").hex(":").upper()


def mac_int_to_str(address: int) -> str:
    """Convert ESPHome uint64 BLE address to `AA:BB:CC:DD:EE:FF`."""
    return _mac_int_to_str_cached(int(address))


@functools.lru_cache(maxsize=256)
def _fallback_mac_pair(text: str) -> tuple[str, bytes] | None:
    s = text.strip()
    if not s or not _MAC_RE.fullmatch(s):
        return None
    mac = s.upper()
    return mac, bytes.fromhex(mac.replace(":", ""))[::-1]


def mac_str_to_int(mac: str) -> int:
    """Convert `AA:BB:CC:DD:EE:FF` to uint64 BLE address."""
    clean = mac.strip().replace(":", "").replace("-", "")
    if len(clean) != 12:
        raise ValueError(f"invalid MAC address: {mac}")
    return int(clean, 16)


def _has_relevant_ble_ad(mv: memoryview) -> bool:
    """Zero-allocation scan checking if raw BLE AD bytes carry Xiaomi or SIG Mesh data."""
    pos = 0
    n = len(mv)
    while pos < n:
        length = mv[pos]
        pos += 1
        if length == 0 or pos + length > n:
            break
        ad_type = mv[pos]
        val_len = length - 1
        val_start = pos + 1
        pos += length

        if ad_type == 0x16 and val_len >= 2:
            if _ST_U16_LE.unpack_from(mv, val_start)[0] in _RELEVANT_SVC_UUIDS:
                return True
        elif ad_type == 0x2A and val_len >= 14:
            return True
        elif ad_type == 0x2B and val_len >= 14:
            return True
        elif ad_type in (0x02, 0x03) and val_len >= 2:
            for off in range(0, val_len - 1, 2):
                if _ST_U16_LE.unpack_from(mv, val_start + off)[0] in _RELEVANT_LIST_UUIDS:
                    return True
    return False


def _parse_ad_structures(mv: memoryview) -> tuple[dict[int, bytes], list[int], list[bytes], list[bytes], str]:
    """Extract structured Xiaomi/SIG Mesh AD fields from a raw AD `memoryview`."""
    svc16: dict[int, bytes] = {}
    uuids16: list[int] = []
    mesh_pdus: list[bytes] = []
    mesh_beacons: list[bytes] = []
    local_name = ""

    pos = 0
    n = len(mv)
    while pos < n:
        length = mv[pos]
        pos += 1
        if length == 0 or pos + length > n:
            break
        ad_type = mv[pos]
        val_start = pos + 1
        val_len = length - 1
        val_end = pos + length
        pos = val_end

        if ad_type == 0x16 and val_len >= 2:
            uuid16 = _ST_U16_LE.unpack_from(mv, val_start)[0]
            svc16[uuid16] = bytes(mv[val_start + 2 : val_end])
        elif ad_type in (0x02, 0x03) and val_len >= 2:
            for off in range(0, val_len - 1, 2):
                u16 = _ST_U16_LE.unpack_from(mv, val_start + off)[0]
                if u16 not in uuids16:
                    uuids16.append(u16)
        elif ad_type == 0x2A:
            # Bluetooth Assigned Numbers: 0x2A = Mesh Message (encrypted Network PDU)
            if val_len >= 14:
                mesh_pdus.append(bytes(mv[val_start:val_end]))
        elif ad_type == 0x2B:
            # Bluetooth Assigned Numbers: 0x2B = Mesh Beacon (0x00 Unprovisioned / 0x01 Secure Network)
            if val_len >= 14:
                v0 = mv[val_start]
                raw_slice = bytes(mv[val_start:val_end])
                if v0 == 0x00 and val_len >= 17:
                    mesh_beacons.append(raw_slice)
                elif v0 == 0x01 and val_len >= 22 and mv[val_start + 1] <= 0x03:
                    mesh_beacons.append(raw_slice)
                else:
                    # Non-beacon 0x2B Mesh PDU frames route to network PDU handling
                    mesh_pdus.append(raw_slice)
        elif ad_type in (0x08, 0x09) and not local_name and val_len > 0:
            local_name = bytes(mv[val_start:val_end]).decode("utf-8", errors="replace").strip("\x00 ")

    return svc16, uuids16, mesh_pdus, mesh_beacons, local_name


def parse_raw_ble_adv(
    mac: str,
    rssi: int,
    raw_ad: bytes | memoryview,
    *,
    address_type: int = 0,
) -> ParsedBleAdv:
    """Parse Bluetooth Core Spec LTV AD structures from a raw advertisement payload."""
    mv = raw_ad if isinstance(raw_ad, memoryview) else memoryview(raw_ad)
    svc16, uuids16, mesh_pdus, mesh_beacons, local_name = _parse_ad_structures(mv)
    return ParsedBleAdv(
        mac=mac.strip().upper(),
        rssi=int(rssi),
        address_type=int(address_type),
        local_name=local_name,
        service_data_16=svc16,
        mesh_pdus=mesh_pdus,
        mesh_beacons=mesh_beacons,
        service_uuids_16=tuple(uuids16),
    )


def parse_raw_ble_adv_fast(
    address: int,
    rssi: int,
    raw_ad: bytes | memoryview,
    *,
    address_type: int = 0,
) -> ParsedBleAdv | None:
    """Fast-reject unrelated BLE ads before formatting MAC strings or allocating `ParsedBleAdv`."""
    mv = raw_ad if isinstance(raw_ad, memoryview) else memoryview(raw_ad)
    if not mv or not _has_relevant_ble_ad(mv):
        return None
    svc16, uuids16, mesh_pdus, mesh_beacons, local_name = _parse_ad_structures(mv)
    return ParsedBleAdv(
        mac=mac_int_to_str(address),
        rssi=int(rssi),
        address_type=int(address_type),
        local_name=local_name,
        service_data_16=svc16,
        mesh_pdus=mesh_pdus,
        mesh_beacons=mesh_beacons,
        service_uuids_16=tuple(uuids16),
    )


def parse_mesh_raw_ad(raw_ad: bytes | memoryview) -> tuple[list[bytes], list[bytes]]:
    """Extract only `0x2A` Mesh PDUs and `0x2B` Mesh Beacons from raw BLE AD bytes."""
    mv = raw_ad if isinstance(raw_ad, memoryview) else memoryview(raw_ad)
    mesh_pdus: list[bytes] = []
    mesh_beacons: list[bytes] = []
    pos = 0
    n = len(mv)
    while pos < n:
        length = mv[pos]
        pos += 1
        if length == 0 or pos + length > n:
            break
        ad_type = mv[pos]
        val_start = pos + 1
        val_len = length - 1
        val_end = pos + length
        pos = val_end
        if ad_type == 0x2A and val_len >= 14:
            mesh_pdus.append(bytes(mv[val_start:val_end]))
        elif ad_type == 0x2B and val_len >= 14:
            v0 = mv[val_start]
            raw_slice = bytes(mv[val_start:val_end])
            if v0 == 0x00 and val_len >= 17:
                mesh_beacons.append(raw_slice)
            elif v0 == 0x01 and val_len >= 22 and mv[val_start + 1] <= 0x03:
                mesh_beacons.append(raw_slice)
            else:
                mesh_pdus.append(raw_slice)
    return mesh_pdus, mesh_beacons


@dataclass(frozen=True, slots=True)
class MiBeaconFrame:
    """Parsed 0xFE95 MiBeacon service-data frame."""

    version: int
    frame_ctrl: int
    pdid: int
    frame_cnt: int
    mac: str
    mac_le: bytes
    is_encrypted: bool
    has_object: bool
    is_mesh: bool
    payload: bytes
    rssi: int = -70
    auth_mode: int = 0
    bond_ability: int = 0
    mesh_info: int = 0
    pb_type: int = 0
    mesh_ver: int = 0
    is_unprov: bool = False


@dataclass(frozen=True, slots=True)
class MiBeaconObject:
    """One decoded MiBeacon TLV object `(eid, edata)`."""

    eid: int
    edata: bytes


def parse_mibeacon(raw: bytes, rssi: int = -70, fallback_mac: str = "") -> MiBeaconFrame | None:
    """Parse raw Xiaomi `0xFE95` service data bytes into a `MiBeaconFrame`."""
    if not raw or len(raw) < 5 or len(raw) > 256:
        return None
    fctrl, pdid, frame_cnt = _ST_MIBEACON_HDR.unpack_from(raw, 0)
    version = (fctrl >> 12) & 0x0F
    is_encrypted = bool(fctrl & 0x0008)
    has_mac = bool(fctrl & 0x0010)
    has_cap = bool(fctrl & 0x0020)
    has_obj = bool(fctrl & 0x0040)
    is_mesh = bool(fctrl & 0x0080)

    pos = 5
    mac = ""
    mac_le = b""
    if has_mac:
        if pos + 6 > len(raw):
            return None
        mac_le = raw[pos : pos + 6]
        mac = mac_le[::-1].hex(":").upper()
        pos += 6
    elif fallback_mac:
        pair = _fallback_mac_pair(fallback_mac)
        if pair is None:
            return None
        mac, mac_le = pair
    else:
        return None

    bond_ability = 0
    if has_cap:
        if pos + 1 > len(raw):
            return None
        cap = raw[pos]
        pos += 1
        bond_ability = (cap >> 3) & 0x03
        if bond_ability == 3:
            if pos + 2 > len(raw):
                return None
            pos += 2
        if version >= 4 and (cap & 0x20):
            if pos + 2 > len(raw):
                return None
            pos += 2

    end = len(raw)
    mesh_info = 0
    pb_type = 0
    mesh_ver = 0
    is_unprov = False
    if version == 5 and is_mesh and (end - pos) >= 2:
        mesh_info = _ST_U16_LE.unpack_from(raw, end - 2)[0]
        end -= 2
        pb_type = mesh_info & 0x0003
        mesh_ver = (mesh_info >> 4) & 0x000F
        # Mesh state occupies bits 2..3 (0 = unprovisioned, 1 = provisioning, 2 = provisioned)
        is_unprov = ((mesh_info >> 2) & 0x0003) == 0

    rval = int(rssi)
    if rval >= 0 or rval < -127:
        rval = -75
    return MiBeaconFrame(
        version=version,
        frame_ctrl=fctrl,
        pdid=pdid,
        frame_cnt=frame_cnt,
        mac=mac,
        mac_le=mac_le,
        is_encrypted=is_encrypted,
        has_object=has_obj,
        is_mesh=is_mesh,
        payload=raw[pos:end],
        rssi=rval,
        auth_mode=(fctrl >> 10) & 0x03,
        bond_ability=bond_ability,
        mesh_info=mesh_info,
        pb_type=pb_type,
        mesh_ver=mesh_ver,
        is_unprov=is_unprov,
    )


def extract_mibeacon_frame_counter(frame_or_raw: MiBeaconFrame | bytes | memoryview) -> int | None:
    """Extract full 8-bit or 32-bit MiBeacon frame counter BEFORE AES-CCM/CTR decryption."""
    if isinstance(frame_or_raw, MiBeaconFrame):
        frame = frame_or_raw
    else:
        parsed = parse_mibeacon(bytes(frame_or_raw), fallback_mac="00:00:00:00:00:00")
        if parsed is None:
            return None
        frame = parsed

    payload = frame.payload
    if not frame.has_object or not payload or not frame.is_encrypted:
        return frame.frame_cnt
    if frame.version >= 4:
        if len(payload) < 10:
            return None
        ext_cnt = payload[-7:-4]
        return frame.frame_cnt | (ext_cnt[0] << 8) | (ext_cnt[1] << 16) | (ext_cnt[2] << 24)
    if len(payload) < 7:
        return None
    ext = payload[-4:-1]
    return frame.frame_cnt | (ext[0] << 8) | (ext[1] << 16) | (ext[2] << 24)


@dataclass(slots=True)
class _CounterEntry:
    last_cnt: int
    last_seen: float
    reboot_cnt: int | None = None
    reboot_hits: int = 0


class MiBeaconCounterTracker:
    """Bounded LRU replay/dedup tracker with reboot-safe v4/v5 counter reset."""

    __slots__ = ("_entries", "_max_entries", "_silence_s")

    def __init__(self, *, max_entries: int = 512, silence_s: float = _REBOOT_SILENCE_S) -> None:
        self._entries: collections.OrderedDict[str, _CounterEntry] = collections.OrderedDict()
        self._max_entries = max(16, int(max_entries))
        self._silence_s = float(silence_s)

    def should_decrypt(self, mac: str, cnt: int, now: float, *, strict_v4: bool) -> bool:
        """Fast pre-decrypt check to skip AES-CCM on unchanged/duplicate counters."""
        st = self._entries.get(mac)
        if st is None:
            return True
        if not strict_v4:
            return st.last_cnt != cnt
        if cnt > st.last_cnt:
            return True
        if cnt == st.last_cnt:
            return st.last_seen > 0.0 and (now - st.last_seen) >= self._silence_s and cnt in (0, 1)
        # cnt < st.last_cnt: skip identical repeat of an already-seen reboot candidate
        return st.reboot_cnt != cnt

    def commit(self, mac: str, cnt: int, now: float, *, strict_v4: bool) -> bool:
        """Verify and commit counter after decryption succeeds; returns False on duplicate/replay."""
        st = self._entries.get(mac)
        if st is None:
            self._entries[mac] = _CounterEntry(last_cnt=cnt, last_seen=now)
            self._entries.move_to_end(mac)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
            return True

        self._entries.move_to_end(mac)
        if not strict_v4:
            if st.last_cnt == cnt:
                return False
            st.last_cnt = cnt
            st.last_seen = now
            return True

        if cnt <= st.last_cnt:
            reset_ok = False
            if (
                st.last_seen > 0.0
                and (now - st.last_seen) >= self._silence_s
                and (cnt < st.last_cnt or cnt in (0, 1))
            ):
                reset_ok = True
            elif st.reboot_cnt is not None and cnt > st.reboot_cnt:
                st.reboot_hits += 1
                st.reboot_cnt = cnt
                if st.reboot_hits >= 2:
                    reset_ok = True
            elif cnt < st.last_cnt:
                st.reboot_cnt = cnt
                st.reboot_hits = 1
            if not reset_ok:
                return False

        st.reboot_cnt = None
        st.reboot_hits = 0
        st.last_cnt = cnt
        st.last_seen = now
        return True

    def discard(self, mac: str) -> None:
        self._entries.pop(mac, None)


def is_placeholder_beaconkey(raw: str | bytes | bytearray | memoryview | None) -> bool:
    """Return True if `raw` is a known Xiaomi Cloud all-zero or all-F placeholder beaconkey."""
    if raw is None:
        return False
    if isinstance(raw, (bytes, bytearray, memoryview)):
        b = bytes(raw)
        if len(b) not in (12, 16):
            return False
        first = b[0]
        return first in (0x00, 0xFF) and all(x == first for x in b)
    if isinstance(raw, str):
        s = raw.strip().lower()
        if len(s) not in (24, 32):
            return False
        first_c = s[0]
        return first_c in ("0", "f") and all(ch == first_c for ch in s)
    return False


def decrypt_mibeacon(frame: MiBeaconFrame, beaconkey: bytes) -> tuple[bytes, int] | None:
    """Decrypt MiBeacon v2-v5 payload. Returns `(plaintext, full_frame_cnt)` or None."""
    payload = frame.payload
    if not frame.has_object or not payload:
        return b"", frame.frame_cnt
    if not frame.is_encrypted:
        return payload, frame.frame_cnt
    if len(beaconkey) not in (12, 16) or is_placeholder_beaconkey(beaconkey):
        return None
    mod = _mb_crypto()
    if mod is None:
        return None

    if frame.version >= 4:
        if len(payload) < 10 or len(beaconkey) != 16:
            return None
        ciphertext = payload[:-7]
        ext_cnt = payload[-7:-4]
        mic = payload[-4:]
        full_cnt = frame.frame_cnt | (ext_cnt[0] << 8) | (ext_cnt[1] << 16) | (ext_cnt[2] << 24)
        nonce = frame.mac_le + _ST_TLV_HDR.pack(frame.pdid, frame.frame_cnt) + ext_cnt
        ccm = _aesccm_v4(beaconkey)
        if ccm is None:
            return None
        try:
            plain = ccm.decrypt(nonce, ciphertext + mic, b"\x11")
            return plain, full_cnt
        except Exception:  # noqa: BLE001
            return None

    # MiBeacon v2/v3: 4-byte trailer = 3B ext_cnt + 1B truncated MIC, AES-128-CTR stream
    if len(payload) < 7:
        return None
    aes_algo = _aes_algo_v2(beaconkey)
    if aes_algo is None:
        return None
    try:
        _aesccm, cipher_cls, _algorithms, modes = mod
        ct = payload[:-4]
        ext = payload[-4:-1]
        nonce = _ST_MIBEACON_HDR.pack(frame.frame_ctrl, frame.pdid, frame.frame_cnt) + ext + frame.mac_le[:-1]
        full_cnt = frame.frame_cnt | (ext[0] << 8) | (ext[1] << 16) | (ext[2] << 24)
        # AES-CCM CTR counter block A_1: [flags=0x01][13-byte nonce][counter=0x0001]
        iv = b"\x01" + nonce + b"\x00\x01"
        dec_ctx = cipher_cls(aes_algo, modes.CTR(iv)).decryptor()
        plain = dec_ctx.update(ct) + dec_ctx.finalize()
        # Verify TLV structure cleanly consumes all decrypted bytes to reject wrong keys
        pos = 0
        objs_ok = 0
        while pos + 3 <= len(plain):
            _eid, elen = _ST_TLV_HDR.unpack_from(plain, pos)
            pos += 3 + elen
            objs_ok += 1
        if objs_ok == 0 or pos != len(plain):
            return None
        return plain, full_cnt
    except Exception:  # noqa: BLE001
        return None


def parse_mibeacon_objects(plaintext: bytes) -> list[MiBeaconObject]:
    """Decode TLV objects `[eid:u16le][len:u8][data:len]` from decrypted payload."""
    out: list[MiBeaconObject] = []
    pos = 0
    n = len(plaintext)
    while pos + 3 <= n:
        eid, elen = _ST_TLV_HDR.unpack_from(plaintext, pos)
        pos += 3
        if pos + elen > n:
            break
        out.append(MiBeaconObject(eid=eid, edata=plaintext[pos : pos + elen]))
        pos += elen
    return out


def decode_mibeacon_eid(eid: int, edata: bytes) -> list[tuple[str, object, str, dict]]:
    """Decode a MiBeacon `(eid, edata)` object into `(key, value, ha_component, meta)` entries."""
    out: list[tuple[str, object, str, dict]] = []
    n = len(edata)
    if eid == 0x1004 and n >= 2:
        temp = round(_ST_I16_LE.unpack_from(edata, 0)[0] / 10.0, 1)
        if -60.0 <= temp <= 125.0:
            out.append(("temperature", temp, "sensor", _META_TEMP))
    elif eid in (0x4801, 0x4C01) and n >= 4:
        raw_t = _ST_F32_LE.unpack_from(edata, 0)[0]
        if math.isfinite(raw_t):
            temp = round(raw_t, 1)
            if -60.0 <= temp <= 125.0:
                out.append(("temperature", temp, "sensor", _META_TEMP))
    elif eid == 0x1006 and n >= 2:
        hum = round(_ST_U16_LE.unpack_from(edata, 0)[0] / 10.0, 1)
        if 0.0 <= hum <= 100.0:
            out.append(("humidity", hum, "sensor", _META_HUM))
    elif eid in (0x4802, 0x4C02) and n in (1, 4):
        raw_h = float(edata[0]) if n == 1 else _ST_F32_LE.unpack_from(edata, 0)[0]
        if math.isfinite(raw_h):
            hum = raw_h if n == 1 else round(raw_h, 1)
            if 0.0 <= hum <= 100.0:
                out.append(("humidity", hum, "sensor", _META_HUM))
    elif eid in (0x4808, 0x4C08) and n >= 4:
        raw_h = _ST_F32_LE.unpack_from(edata, 0)[0]
        if math.isfinite(raw_h):
            hum = round(raw_h, 1)
            if 0.0 <= hum <= 100.0:
                out.append(("humidity", hum, "sensor", _META_HUM))
    elif eid == 0x100D and n >= 4:
        temp_i, hum_raw = _ST_TEMP_HUM.unpack_from(edata, 0)
        temp = round(temp_i / 10.0, 1)
        hum = round(hum_raw / 10.0, 1)
        if -60.0 <= temp <= 125.0:
            out.append(("temperature", temp, "sensor", _META_TEMP))
        if 0.0 <= hum <= 100.0:
            out.append(("humidity", hum, "sensor", _META_HUM))
    elif eid in (0x100A, 0x4803, 0x4C03, 0x5003) and n >= 1:
        bat = min(100, max(0, int(edata[0])))
        out.append(("battery", bat, "sensor", _META_BAT))
    elif eid == 0x1007 and n >= 3:
        lux = edata[0] | (edata[1] << 8) | (edata[2] << 16)
        out.append(("illuminance", lux, "sensor", _META_LUX))
    elif eid == 0x1018 and n >= 1:
        out.append(("light", "ON" if edata[0] != 0 else "OFF", "binary_sensor", _META_LIGHT))
    elif eid in (0x4805, 0x4807) and n >= 4:
        raw_l = _ST_F32_LE.unpack_from(edata, 0)[0]
        if math.isfinite(raw_l):
            lux_f = round(raw_l, 1)
            if 0.0 <= lux_f <= 200000.0:
                out.append(("illuminance", lux_f, "sensor", _META_LUX))
    elif eid == 0x1019 and n >= 1:
        # 0 = open, 1 = closed, 2 = open too long, >2 = unknown/reset (ignored)
        code = edata[0]
        if code == 0:
            out.append(("opening", "ON", "binary_sensor", _META_DOOR))
        elif code == 1:
            out.append(("opening", "OFF", "binary_sensor", _META_DOOR))
            out.append(("door_left_open", "OFF", "binary_sensor", _META_PROBLEM))
        elif code == 2:
            out.append(("opening", "ON", "binary_sensor", _META_DOOR))
            out.append(("door_left_open", "ON", "binary_sensor", _META_PROBLEM))
    elif eid == 0x4804 and n >= 1:
        code = edata[0]
        if code == 1:
            out.append(("opening", "ON", "binary_sensor", _META_DOOR))
        elif code == 2:
            out.append(("opening", "OFF", "binary_sensor", _META_DOOR))
            out.append(("door_left_open", "OFF", "binary_sensor", _META_PROBLEM))
            out.append(("tamper", "OFF", "binary_sensor", _META_TAMPER))
    elif eid == 0x480C and n >= 1:
        code = edata[0]
        if code == 0:
            out.append(("opening", "ON", "binary_sensor", _META_DOOR))
        elif code == 1:
            out.append(("opening", "OFF", "binary_sensor", _META_DOOR))
    elif eid == 0x4A0F and n >= 1:
        if edata[0] == 1:
            out.append(("opening", "ON", "binary_sensor", _META_DOOR))
            out.append(("tamper", "ON", "binary_sensor", _META_TAMPER))
    elif eid == 0x4A1A and n >= 1:
        if edata[0] == 1:
            out.append(("opening", "ON", "binary_sensor", _META_DOOR))
            out.append(("door_left_open", "ON", "binary_sensor", _META_PROBLEM))
    elif eid == 0x0006 and n >= 5:
        if edata[4] == 0x00:
            out.append(("lock_key_id", _ST_U32_LE.unpack_from(edata, 0)[0], "sensor", _META_LOCK_INFO))
            out.append(("lock_method", 1, "sensor", _META_LOCK_INFO))
    elif eid == 0x0007 and n >= 1:
        code = edata[0]
        if code == 0x00:
            out.append(("opening", "ON", "binary_sensor", _META_DOOR))
            out.append(("door_stuck", "OFF", "binary_sensor", _META_PROBLEM))
            out.append(("knock", "OFF", "binary_sensor", _META_VIBRATION))
        elif code == 0x01:
            out.append(("opening", "OFF", "binary_sensor", _META_DOOR))
            out.append(("door_stuck", "OFF", "binary_sensor", _META_PROBLEM))
        elif code == 0x02:
            out.append(("opening", "ON", "binary_sensor", _META_DOOR))
            out.append(("door_left_open", "ON", "binary_sensor", _META_PROBLEM))
        elif code == 0x03:
            out.append(("knock", "ON", "binary_sensor", _META_VIBRATION))
        elif code == 0x04:
            out.append(("tamper", "ON", "binary_sensor", _META_TAMPER))
        elif code == 0x05:
            out.append(("door_stuck", "ON", "binary_sensor", _META_PROBLEM))
    elif eid == 0x0008 and n >= 1:
        out.append(("armed", "ON" if edata[0] == 0 else "OFF", "binary_sensor", _META_LOCK_INFO))
    elif eid == 0x000B and n >= 9:
        action = edata[0] & 0x0F
        method = (edata[0] >> 4) & 0x0F
        key_id = _ST_U32_LE.unpack_from(edata, 1)[0]
        out.append(("lock_action", action, "sensor", _META_LOCK_INFO))
        out.append(("lock_method", method, "sensor", _META_LOCK_INFO))
        out.append(("lock_key_id", key_id, "sensor", _META_LOCK_INFO))
        if action in (0x00, 0x04):
            out.append(("locked", "OFF", "binary_sensor", _META_LOCK))
        elif action in (0x01, 0x02, 0x05, 0x06, 0x07, 0x08):
            out.append(("locked", "ON", "binary_sensor", _META_LOCK))
    elif eid == 0x100E and n >= 1:
        out.append(("locked", "ON" if (edata[0] & 0x01) else "OFF", "binary_sensor", _META_LOCK))
    elif eid == 0x484E and n >= 1:
        mask = edata[0]
        out.append(("occupancy", "ON" if mask > 0 else "OFF", "binary_sensor", _META_OCC))
        out.append(("occupancy_zones_mask", mask, "sensor", _META_ZONES))
        if mask > 0:
            low_bit = (mask & -mask).bit_length() - 1
            dist_m = round((low_bit + 1) * 0.75, 2)
            if math.isfinite(dist_m) and 0.0 < dist_m <= 10.0:
                out.append(("occupancy_distance_m", dist_m, "sensor", _META_DIST))
    elif eid == 0x483C and n >= 1:
        out.append(("occupancy", "ON" if edata[0] > 0 else "OFF", "binary_sensor", _META_OCC))
    elif eid in (0x5412, 0x5413) and n >= 1:
        out.append(("occupancy_close_range", "ON" if edata[0] > 0 else "OFF", "binary_sensor", _META_OCC))
    elif eid == 0x4C1D and n >= 2:
        co2 = _ST_U16_LE.unpack_from(edata, 0)[0]
        if 200 <= co2 <= 10000:
            out.append(("co2", co2, "sensor", _META_CO2))
    elif eid == 0x4A08 and n >= 1:
        if n >= 4:
            # Xiaomi Motion 2S / Human Presence: 4-byte float lux implies motion/presence detected
            out.append(("occupancy", "ON", "binary_sensor", _META_OCC))
            raw_l = _ST_F32_LE.unpack_from(edata, 0)[0]
            if math.isfinite(raw_l):
                lux_f = round(raw_l, 1)
                if 0.0 <= lux_f <= 200000.0:
                    out.append(("illuminance", lux_f, "sensor", _META_LUX))
        else:
            out.append(("occupancy", "ON" if edata[0] != 0 else "OFF", "binary_sensor", _META_OCC))
    elif eid == 0x0003:
        out.append(("occupancy", "ON", "binary_sensor", _META_OCC))
    elif eid == 0x000F and n >= 3:
        # Motion detected with 24-bit LE lux (edata[0] == 0 can occur at lux=0 or multiples of 256)
        lux = edata[0] | (edata[1] << 8) | (edata[2] << 16)
        out.append(("occupancy", "ON", "binary_sensor", _META_OCC))
        out.append(("illuminance", lux, "sensor", _META_LUX))
    elif eid in (0x100F, 0x4A01) and n >= 1:
        occ = edata[0] != 0
        out.append(("occupancy", "ON" if occ else "OFF", "binary_sensor", _META_OCC))
        if eid == 0x100F and n >= 4:
            lux = edata[1] | (edata[2] << 8) | (edata[3] << 16)
            out.append(("illuminance", lux, "sensor", _META_LUX))
    elif eid == 0x4818 and n >= 2:
        idle_s = _ST_U32_LE.unpack_from(edata, 0)[0] if n >= 4 else _ST_U16_LE.unpack_from(edata, 0)[0]
        out.append(("no_motion_seconds", idle_s, "sensor", _META_DUR))
        out.append(("occupancy", "ON" if idle_s == 0 else "OFF", "binary_sensor", _META_OCC))
    elif eid == 0x1017 and n >= 4:
        idle_s = _ST_U32_LE.unpack_from(edata, 0)[0]
        out.append(("no_motion_seconds", idle_s, "sensor", _META_DUR))
        if idle_s > 0:
            out.append(("occupancy", "OFF", "binary_sensor", _META_OCC))
    elif eid == 0x4E16:
        occ = True if n == 0 else (edata[0] != 0)
        out.append(("occupancy", "ON" if occ else "OFF", "binary_sensor", _META_OCC))
    elif eid == 0x4E17:
        out.append(("occupancy", "OFF", "binary_sensor", _META_OCC))
    elif eid in (0x1014, 0x4A12, 0x4806, 0x487B) and n >= 1:
        out.append(("moisture", "ON" if edata[0] != 0 else "OFF", "binary_sensor", _META_MOISTURE))
    elif eid == 0x1015 and n >= 1:
        out.append(("smoke", "ON" if edata[0] != 0 else "OFF", "binary_sensor", _META_SMOKE))
    elif eid == 0x1016 and n >= 1:
        out.append(("gas", "ON" if edata[0] != 0 else "OFF", "binary_sensor", _META_GAS))
    elif eid == 0x1001 and n >= 3:
        btn_type = _BUTTON_NAMES.get(edata[2])
        btn_idx = edata[0]
        if btn_type is not None and btn_idx <= 16:
            act = f"button_{btn_idx}_{btn_type}" if btn_idx > 0 else btn_type
            out.append(("action", act, "sensor", _META_ACTION))
    elif eid in _ACTION_EID_MAP:
        suffix = f"_{edata[0]}" if n >= 1 and edata[0] not in (0, 1) else ""
        out.append(("action", f"{_ACTION_EID_MAP[eid]}{suffix}", "sensor", _META_ACTION))
    return out
