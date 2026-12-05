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

import functools
import re
import struct
from dataclasses import dataclass, field

_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$")
_BUTTON_NAMES = {0: "single", 1: "double", 2: "long", 3: "triple"}
_ACTION_EID_MAP = {0x4E01: "single", 0x4E02: "double", 0x4E0C: "single", 0x4E0D: "double", 0x4E0E: "long"}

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


@functools.lru_cache(maxsize=64)
def _aesccm_v4(beaconkey: bytes):
    mod = _mb_crypto()
    if mod is None:
        return None
    return mod[0](beaconkey, tag_length=4)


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
    def mesh_prov_data(self) -> bytes | None:
        return self.service_data_16.get(0x1827)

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


def mac_int_to_str(address: int) -> str:
    """Convert ESPHome uint64 BLE address to `AA:BB:CC:DD:EE:FF`."""
    raw = int(address).to_bytes(6, "big")
    return ":".join(f"{b:02X}" for b in raw)


def mac_str_to_int(mac: str) -> int:
    """Convert `AA:BB:CC:DD:EE:FF` to uint64 BLE address."""
    clean = mac.strip().replace(":", "").replace("-", "")
    if len(clean) != 12:
        raise ValueError(f"invalid MAC address: {mac}")
    return int(clean, 16)


def parse_raw_ble_adv(
    mac: str,
    rssi: int,
    raw_ad: bytes,
    *,
    address_type: int = 0,
) -> ParsedBleAdv:
    """Parse Bluetooth Core Spec LTV AD structures from a raw advertisement payload."""
    svc16: dict[int, bytes] = {}
    uuids16: list[int] = []
    mesh_pdus: list[bytes] = []
    mesh_beacons: list[bytes] = []
    local_name = ""

    pos = 0
    n = len(raw_ad)
    while pos < n:
        length = raw_ad[pos]
        pos += 1
        if length == 0 or pos + length > n:
            break
        ad_type = raw_ad[pos]
        ad_val = raw_ad[pos + 1 : pos + length]
        pos += length

        if ad_type == 0x16 and len(ad_val) >= 2:
            uuid16 = _ST_U16_LE.unpack_from(ad_val, 0)[0]
            svc16[uuid16] = ad_val[2:]
        elif ad_type in (0x02, 0x03) and len(ad_val) >= 2:
            for off in range(0, len(ad_val) - 1, 2):
                u16 = _ST_U16_LE.unpack_from(ad_val, off)[0]
                if u16 not in uuids16:
                    uuids16.append(u16)
        elif ad_type == 0x2A:
            # Bluetooth Assigned Numbers: 0x2A = Mesh Message (encrypted Network PDU)
            if len(ad_val) >= 14:
                mesh_pdus.append(ad_val)
        elif ad_type == 0x2B:
            # Bluetooth Assigned Numbers: 0x2B = Mesh Beacon (0x00 Unprovisioned / 0x01 Secure Network)
            v0 = ad_val[0] if ad_val else 0xFF
            if v0 == 0x00 and len(ad_val) >= 17:
                mesh_beacons.append(ad_val)
            elif v0 == 0x01 and len(ad_val) >= 22 and ad_val[1] <= 0x03:
                mesh_beacons.append(ad_val)
            elif len(ad_val) >= 14:
                # Non-standard 0x2B Mesh PDU frames fall back to network PDU handling
                mesh_pdus.append(ad_val)
        elif ad_type in (0x08, 0x09) and not local_name:
            local_name = ad_val.decode("utf-8", errors="replace").strip("\x00 ")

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
        mac = ":".join(f"{b:02X}" for b in mac_le[::-1])
        pos += 6
    elif fallback_mac and _MAC_RE.fullmatch(fallback_mac.strip()):
        mac = fallback_mac.strip().upper()
        mac_le = bytes(int(x, 16) for x in mac.split(":"))[::-1]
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


def decrypt_mibeacon(frame: MiBeaconFrame, beaconkey: bytes) -> tuple[bytes, int] | None:
    """Decrypt MiBeacon v2-v5 payload. Returns `(plaintext, full_frame_cnt)` or None."""
    payload = frame.payload
    if not frame.has_object or not payload:
        return b"", frame.frame_cnt
    if not frame.is_encrypted:
        return payload, frame.frame_cnt
    if len(beaconkey) not in (12, 16):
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
        try:
            plain = _aesccm_v4(beaconkey).decrypt(nonce, ciphertext + mic, b"\x11")
            return plain, full_cnt
        except Exception:  # noqa: BLE001
            return None

    # MiBeacon v2/v3: 4-byte trailer = 3B ext_cnt + 1B truncated MIC, AES-128-CTR stream
    if len(payload) < 7:
        return None
    key16 = beaconkey[:6] + b"\x8d\x3d\x3c\x97" + beaconkey[6:12] if len(beaconkey) == 12 else beaconkey
    try:
        _aesccm, cipher_cls, algorithms, modes = mod
        ct = payload[:-4]
        ext = payload[-4:-1]
        nonce = _ST_MIBEACON_HDR.pack(frame.frame_ctrl, frame.pdid, frame.frame_cnt) + ext + frame.mac_le[:-1]
        full_cnt = frame.frame_cnt | (ext[0] << 8) | (ext[1] << 16) | (ext[2] << 24)
        # AES-CCM CTR counter block A_1: [flags=0x01][13-byte nonce][counter=0x0001]
        iv = b"\x01" + nonce + b"\x00\x01"
        dec_ctx = cipher_cls(algorithms.AES(key16), modes.CTR(iv)).decryptor()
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
        out.append(("temperature", temp, "sensor", _META_TEMP))
    elif eid == 0x4C01 and n >= 4:
        temp = round(_ST_F32_LE.unpack_from(edata, 0)[0], 1)
        if -60.0 <= temp <= 125.0:
            out.append(("temperature", temp, "sensor", _META_TEMP))
    elif eid == 0x1006 and n >= 2:
        hum = round(_ST_U16_LE.unpack_from(edata, 0)[0] / 10.0, 1)
        out.append(("humidity", hum, "sensor", _META_HUM))
    elif eid == 0x4C02 and n in (1, 4):
        hum = float(edata[0]) if n == 1 else round(_ST_F32_LE.unpack_from(edata, 0)[0], 1)
        if 0.0 <= hum <= 100.0:
            out.append(("humidity", hum, "sensor", _META_HUM))
    elif eid == 0x100D and n >= 4:
        temp, hum_raw = _ST_TEMP_HUM.unpack_from(edata, 0)
        out.append(("temperature", round(temp / 10.0, 1), "sensor", _META_TEMP))
        out.append(("humidity", round(hum_raw / 10.0, 1), "sensor", _META_HUM))
    elif eid in (0x100A, 0x4803, 0x4C03) and n >= 1:
        bat = min(100, max(0, int(edata[0])))
        out.append(("battery", bat, "sensor", _META_BAT))
    elif eid == 0x1007 and n >= 3:
        lux = int.from_bytes(edata[:3], "little")
        out.append(("illuminance", lux, "sensor", _META_LUX))
    elif eid == 0x1018 and n >= 1:
        out.append(("light", "ON" if edata[0] != 0 else "OFF", "binary_sensor", _META_LIGHT))
    elif eid == 0x4807 and n >= 4:
        lux_f = round(_ST_F32_LE.unpack_from(edata, 0)[0], 1)
        if 0.0 <= lux_f <= 200000.0:
            out.append(("illuminance", lux_f, "sensor", _META_LUX))
    elif eid == 0x1019 and n >= 1:
        is_open = edata[0] != 1
        out.append(("opening", "ON" if is_open else "OFF", "binary_sensor", _META_DOOR))
    elif eid == 0x4A08 and n >= 1:
        if n >= 4:
            # Xiaomi Motion 2S / Human Presence: 4-byte float lux implies motion/presence detected
            lux_f = round(_ST_F32_LE.unpack_from(edata, 0)[0], 1)
            out.append(("occupancy", "ON", "binary_sensor", _META_OCC))
            if 0.0 <= lux_f <= 200000.0:
                out.append(("illuminance", lux_f, "sensor", _META_LUX))
        else:
            out.append(("occupancy", "ON" if edata[0] != 0 else "OFF", "binary_sensor", _META_OCC))
    elif eid == 0x000F and n >= 3:
        # Motion detected with 24-bit LE lux (edata[0] == 0 can occur at lux=0 or multiples of 256)
        lux = int.from_bytes(edata[:3], "little")
        out.append(("occupancy", "ON", "binary_sensor", _META_OCC))
        out.append(("illuminance", lux, "sensor", _META_LUX))
    elif eid in (0x100F, 0x4A01) and n >= 1:
        occ = edata[0] != 0
        out.append(("occupancy", "ON" if occ else "OFF", "binary_sensor", _META_OCC))
        if eid == 0x100F and n >= 4:
            lux = int.from_bytes(edata[1:4], "little")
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
    elif eid in (0x1014, 0x4A12) and n >= 1:
        out.append(("moisture", "ON" if edata[0] != 0 else "OFF", "binary_sensor", _META_MOISTURE))
    elif eid == 0x1015 and n >= 1:
        out.append(("smoke", "ON" if edata[0] != 0 else "OFF", "binary_sensor", _META_SMOKE))
    elif eid == 0x1016 and n >= 1:
        out.append(("gas", "ON" if edata[0] != 0 else "OFF", "binary_sensor", _META_GAS))
    elif eid == 0x1001 and n >= 3:
        btn_idx = edata[0]
        btn_type = _BUTTON_NAMES.get(edata[2], f"type_{edata[2]}")
        act = f"button_{btn_idx}_{btn_type}" if btn_idx > 0 else btn_type
        out.append(("action", act, "sensor", _META_ACTION))
    elif eid in _ACTION_EID_MAP:
        suffix = f"_{edata[0]}" if n >= 1 and edata[0] not in (0, 1) else ""
        out.append(("action", f"{_ACTION_EID_MAP[eid]}{suffix}", "sensor", _META_ACTION))
    return out
