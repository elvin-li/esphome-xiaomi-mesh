from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mibeacon', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_NATIVE = load_native()
_AES128_CCM_DECRYPT = _NATIVE.aes128_ccm_decrypt
_BTHOME_PARSE_SERVICE_DATA = getattr(_NATIVE, "bthome_parse_service_data", None)
_HAS_RELEVANT_BLE_AD = _NATIVE.has_relevant_ble_ad
_PARSE_RAW_BLE_ADV = _NATIVE.parse_raw_ble_adv
_PARSE_MIBEACON = _NATIVE.parse_mibeacon
_DECRYPT_MIBEACON_PARTS = _NATIVE.decrypt_mibeacon_parts
_DECODE_MIBEACON_EID = _NATIVE.decode_mibeacon_eid
_DECODE_MIBEACON_PAYLOAD = _NATIVE.decode_mibeacon_payload
PASSIVE_BLE_SVC_UUIDS: tuple[int, ...] = (
    0xFCD2,
    0x181C,
    0x181E,
    0xFDCD,
    0x181A,
    0xFD3D,
    0x181D,
    0x181B,
    0xFD50,
)
PASSIVE_BLE_UUID_META: tuple[tuple[str, str, int], ...] = (
    ("0000fcd2-0000-1000-8000-00805f9b34fb", "fcd2", 0xFCD2),
    ("0000181c-0000-1000-8000-00805f9b34fb", "181c", 0x181C),
    ("0000181e-0000-1000-8000-00805f9b34fb", "181e", 0x181E),
    ("0000fdcd-0000-1000-8000-00805f9b34fb", "fdcd", 0xFDCD),
    ("0000181a-0000-1000-8000-00805f9b34fb", "181a", 0x181A),
    ("0000fd3d-0000-1000-8000-00805f9b34fb", "fd3d", 0xFD3D),
    ("0000181d-0000-1000-8000-00805f9b34fb", "181d", 0x181D),
    ("0000181b-0000-1000-8000-00805f9b34fb", "181b", 0x181B),
    ("0000fd50-0000-1000-8000-00805f9b34fb", "fd50", 0xFD50),
)
_BTHOME_BUTTON_NAMES = {
    1: "single",
    2: "double",
    3: "triple",
    4: "long",
    5: "long_double",
    6: "long_triple",
    0x80: "hold",
    0x81: "hold_release",
}
_PASSIVE_SVC_SET = frozenset((0xFE95, *PASSIVE_BLE_SVC_UUIDS))
_REBOOT_SILENCE_S = 600.0
_U32_HALF = 0x7FFFFFFF
_U64_MASK = 0xFFFFFFFFFFFFFFFF
_EMPTY_DICT: Mapping[int, bytes] = MappingProxyType({})
_ST_U16_LE = struct.Struct("<H")
_ST_I16_LE = struct.Struct("<h")
_ST_U16_BE = struct.Struct(">H")
_ST_I16_BE = struct.Struct(">h")
_ST_U32_LE = struct.Struct("<I")
_ST_F32_LE = struct.Struct("<f")
_ST_F16_LE = struct.Struct("<e")
_ST_TEMP_HUM = struct.Struct("<hH")
_ST_TLV_HDR = struct.Struct("<HB")
_ST_NONCE_BTHOME = struct.Struct("<6sHB4s")
_ST_NONCE_BTHOME_V1 = struct.Struct("<6sH4s")
_META_TEMP = MappingProxyType({"device_class": "temperature", "unit_of_measurement": "°C", "state_class": "measurement"})
_META_HUM = MappingProxyType({"device_class": "humidity", "unit_of_measurement": "%", "state_class": "measurement"})
_META_BAT = MappingProxyType({"device_class": "battery", "unit_of_measurement": "%", "state_class": "measurement"})
_META_BAT_LOW = MappingProxyType({"device_class": "battery"})
_META_LUX = MappingProxyType({"device_class": "illuminance", "unit_of_measurement": "lx", "state_class": "measurement"})
_META_DUR = MappingProxyType({"device_class": "duration", "unit_of_measurement": "s", "state_class": "measurement"})
_META_PRESSURE = MappingProxyType(
    {"device_class": "atmospheric_pressure", "unit_of_measurement": "hPa", "state_class": "measurement"}
)
_META_VOLTAGE = MappingProxyType(
    {
        "device_class": "voltage",
        "unit_of_measurement": "V",
        "state_class": "measurement",
        "entity_category": "diagnostic",
    }
)
_META_PM25 = MappingProxyType({"device_class": "pm25", "unit_of_measurement": "µg/m³", "state_class": "measurement"})
_META_PM10 = MappingProxyType({"device_class": "pm10", "unit_of_measurement": "µg/m³", "state_class": "measurement"})
_META_TVOC = MappingProxyType(
    {"device_class": "volatile_organic_compounds", "unit_of_measurement": "µg/m³", "state_class": "measurement"}
)
_META_POWER = MappingProxyType({"device_class": "power", "unit_of_measurement": "W", "state_class": "measurement"})
_META_POWER_BIN = MappingProxyType({"device_class": "power"})
_META_ENERGY = MappingProxyType(
    {"device_class": "energy", "unit_of_measurement": "kWh", "state_class": "total_increasing"}
)
_META_OCC = MappingProxyType({"device_class": "occupancy"})
_META_LIGHT = MappingProxyType({"device_class": "light"})
_META_DOOR = MappingProxyType({"device_class": "door"})
_META_MOISTURE = MappingProxyType({"device_class": "moisture"})
_META_SOIL_MOISTURE = MappingProxyType(
    {"device_class": "moisture", "unit_of_measurement": "%", "state_class": "measurement"}
)
_META_CONDUCTIVITY = MappingProxyType(
    {"device_class": "conductivity", "unit_of_measurement": "µS/cm", "state_class": "measurement"}
)
_META_FORMALDEHYDE = MappingProxyType(
    {"unit_of_measurement": "mg/m³", "state_class": "measurement", "icon": "mdi:molecule"}
)
_META_SMOKE = MappingProxyType({"device_class": "smoke"})
_META_GAS = MappingProxyType({"device_class": "gas"})
_META_ACTION = MappingProxyType({"icon": "mdi:gesture-tap-button"})
_META_CO2 = MappingProxyType({"device_class": "carbon_dioxide", "unit_of_measurement": "ppm", "state_class": "measurement"})
_META_DIST = MappingProxyType({"device_class": "distance", "unit_of_measurement": "m", "state_class": "measurement"})
_META_ZONES = MappingProxyType({"icon": "mdi:radar"})
_META_PROBLEM = MappingProxyType({"device_class": "problem"})
_META_VIBRATION = MappingProxyType({"device_class": "vibration"})
_META_TAMPER = MappingProxyType({"device_class": "tamper"})
_META_LOCK = MappingProxyType({"device_class": "lock", "payload_on": "OFF", "payload_off": "ON"})
_META_LOCK_INFO = MappingProxyType({"icon": "mdi:lock"})
_META_WEIGHT = MappingProxyType({"device_class": "weight", "unit_of_measurement": "kg", "state_class": "measurement"})
_META_WEIGHT_LB = MappingProxyType({"device_class": "weight", "unit_of_measurement": "lb", "state_class": "measurement"})
_META_WEIGHT_DIAG = MappingProxyType(
    {
        "device_class": "weight",
        "unit_of_measurement": "kg",
        "state_class": "measurement",
        "entity_category": "diagnostic",
    }
)
_META_STABILIZED = MappingProxyType({"icon": "mdi:scale-bathroom"})
_META_IMPEDANCE = MappingProxyType({"unit_of_measurement": "Ω", "state_class": "measurement", "icon": "mdi:omega"})
_META_HEART_RATE = MappingProxyType({"unit_of_measurement": "bpm", "state_class": "measurement", "icon": "mdi:heart-pulse"})
_META_PERCENT = MappingProxyType({"unit_of_measurement": "%", "state_class": "measurement", "icon": "mdi:percent"})
_META_TOOTHBRUSH = MappingProxyType({"device_class": "running"})
_META_COUNTER = MappingProxyType({"icon": "mdi:counter", "state_class": "total_increasing"})
_META_SCORE = MappingProxyType({"icon": "mdi:star-outline", "state_class": "measurement"})
_META_CHARGING = MappingProxyType({"icon": "mdi:battery-charging"})
_EMPTY_META: Mapping[str, Any] = MappingProxyType({})
_META_BY_KIND: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {
        "": _EMPTY_META,
        "sensor": _EMPTY_META,
        "temp": _META_TEMP,
        "hum": _META_HUM,
        "bat": _META_BAT,
        "bat_low": _META_BAT_LOW,
        "lux": _META_LUX,
        "dur": _META_DUR,
        "pressure": _META_PRESSURE,
        "voltage": _META_VOLTAGE,
        "pm25": _META_PM25,
        "pm10": _META_PM10,
        "tvoc": _META_TVOC,
        "power": _META_POWER,
        "power_bin": _META_POWER_BIN,
        "energy": _META_ENERGY,
        "occ": _META_OCC,
        "light": _META_LIGHT,
        "door": _META_DOOR,
        "moisture": _META_MOISTURE,
        "soil_moisture": _META_SOIL_MOISTURE,
        "conductivity": _META_CONDUCTIVITY,
        "formaldehyde": _META_FORMALDEHYDE,
        "smoke": _META_SMOKE,
        "gas": _META_GAS,
        "action": _META_ACTION,
        "co2": _META_CO2,
        "dist": _META_DIST,
        "zones": _META_ZONES,
        "problem": _META_PROBLEM,
        "vibration": _META_VIBRATION,
        "tamper": _META_TAMPER,
        "lock": _META_LOCK,
        "lock_info": _META_LOCK_INFO,
        "weight": _META_WEIGHT,
        "weight_lb": _META_WEIGHT_LB,
        "weight_diag": _META_WEIGHT_DIAG,
        "stabilized": _META_STABILIZED,
        "impedance": _META_IMPEDANCE,
        "heart_rate": _META_HEART_RATE,
        "percent": _META_PERCENT,
        "toothbrush": _META_TOOTHBRUSH,
        "counter": _META_COUNTER,
        "score": _META_SCORE,
        "charging": _META_CHARGING,
    }
)
_EID_ITEM = tuple[str, object, str, Mapping[str, Any]]
def _decrypt_bthome_ccm(bindkey: bytes, nonce: bytes, ct_payload: bytes, tag: bytes) -> bytes | None:
    if len(bindkey) != 16 or len(tag) != 4:
        return None
    return _AES128_CCM_DECRYPT(bytes(bindkey), nonce, b"", bytes(ct_payload), bytes(tag))
def _unprov_beacon_uuid(beacons: Sequence[bytes]) -> str:
    for b in beacons:
        if len(b) >= 17 and b[0] == 0x00:
            return b[1:17].hex()
    return ""
def _passive_sig(proto_id: int, raw: bytes) -> int:
    return zlib.crc32(raw, proto_id) & 0x7FFFFFFFFFFFFFFF
def _empty_int_bytes_map() -> Mapping[int, bytes]:
    return _EMPTY_DICT
@dataclass(frozen=True, slots=True)
class ParsedBleAdv:
    """Extracted passive BLE & SIG Mesh fields from raw BLE advertising bytes."""

    mac: str
    rssi: int
    address_type: int = 0
    address: int = 0
    local_name: str = ""
    service_data_16: Mapping[int, bytes] = field(default_factory=_empty_int_bytes_map)
    mesh_pdus: Sequence[bytes] = ()  # AD Type 0x2A (Mesh Message)
    mesh_beacons: Sequence[bytes] = ()  # AD Type 0x2B (Mesh Beacon)
    service_uuids_16: tuple[int, ...] = ()
    manufacturer_data: Mapping[int, bytes] = field(default_factory=_empty_int_bytes_map)

    @property
    def mibeacon_raw(self) -> bytes | None:
        return self.service_data_16.get(0xFE95)

    @property
    def passive_ble_raw(self) -> tuple[int, bytes] | None:
        """Return `(uuid16_or_company_id, payload)` for non-MiBeacon passive BLE protocols."""
        svc = self.service_data_16
        if svc:
            for uid in PASSIVE_BLE_SVC_UUIDS:
                if (raw := svc.get(uid)) is not None:
                    return uid, raw
        if (mfr := self.manufacturer_data.get(0x0969)) is not None:
            return 0x0969, mfr
        return None

    @property
    def has_passive_ble(self) -> bool:
        """True if advertisement carries MiBeacon (`0xFE95`) or another passive BLE payload."""
        svc = self.service_data_16
        if svc:
            if len(svc) < len(_PASSIVE_SVC_SET):
                if any(k in _PASSIVE_SVC_SET for k in svc):
                    return True
            else:
                if 0xFE95 in svc:
                    return True
                for uid in PASSIVE_BLE_SVC_UUIDS:
                    if uid in svc:
                        return True
        return 0x0969 in self.manufacturer_data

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
        return _unprov_beacon_uuid(self.mesh_beacons)

    @property
    def is_sig_unprovisioned(self) -> bool:
        if 0x1828 in self.service_data_16 or 0x1828 in self.service_uuids_16:
            return False
        return (
            0x1827 in self.service_data_16
            or 0x1827 in self.service_uuids_16
            or bool(_unprov_beacon_uuid(self.mesh_beacons))
        )
@functools.lru_cache(maxsize=256)
def _mac_int_to_str_cached(address: int) -> str:
    return address.to_bytes(6, "big").hex(":").upper()
def mac_int_to_str(address: int) -> str:
    """Convert ESPHome uint64 BLE address to `AA:BB:CC:DD:EE:FF`."""
    addr = int(address)
    if not (0 <= addr <= 0xFFFFFFFFFFFF):
        raise ValueError(f"BLE address out of 48-bit range: {addr:#x}")
    return _mac_int_to_str_cached(addr)
@functools.lru_cache(maxsize=256)
def _fallback_mac_pair(text: str) -> tuple[str, bytes] | None:
    s = text.strip()
    if len(s) != 17 or s[2::3] != ":::::":
        return None
    try:
        raw6 = bytes.fromhex(s.replace(":", ""))
    except ValueError:
        return None
    if len(raw6) != 6:
        return None
    return s.upper(), raw6[::-1]
@functools.lru_cache(maxsize=256)
def _fallback_mac_triple(text: str) -> tuple[str, bytes, bytes] | None:
    s = text.strip()
    if len(s) != 17 or s[2::3] != ":::::":
        return None
    try:
        raw6 = bytes.fromhex(s.replace(":", ""))
    except ValueError:
        return None
    if len(raw6) != 6:
        return None
    return s.upper(), raw6[::-1], raw6
def mac_str_to_int(mac: str) -> int:
    """Convert `AA:BB:CC:DD:EE:FF` to uint64 BLE address."""
    clean = mac.strip().replace(":", "").replace("-", "")
    if len(clean) != 12:
        raise ValueError(f"invalid MAC address: {mac}")
    return int(clean, 16)
def _has_relevant_ble_ad(mv: bytes | bytearray | memoryview) -> bool:
    """Delegate raw BLE AD relevance screening to Rust."""
    return bool(mv) and bool(_HAS_RELEVANT_BLE_AD(bytes(mv)))
def _parsed_adv_from_native(
    raw_ad: bytes | bytearray | memoryview,
    *,
    mac: str,
    rssi: int,
    address_type: int,
    address: int,
    require_relevant: bool,
) -> ParsedBleAdv | None:
    data = _PARSE_RAW_BLE_ADV(bytes(raw_ad), require_relevant=require_relevant)
    if data is None:
        return None
    svc16 = data.get("service_data_16") or _EMPTY_DICT
    mfr = data.get("manufacturer_data") or _EMPTY_DICT
    mesh_pdus = data.get("mesh_message")
    mesh_beacons = data.get("mesh_beacon")
    return ParsedBleAdv(
        mac=mac,
        rssi=int(rssi),
        address_type=int(address_type),
        address=int(address),
        local_name=str(data.get("local_name") or ""),
        service_data_16=svc16,
        mesh_pdus=list(mesh_pdus or ()) if not require_relevant else (mesh_pdus or ()),
        mesh_beacons=list(mesh_beacons or ()) if not require_relevant else (mesh_beacons or ()),
        service_uuids_16=tuple(data.get("uuids_16") or ()),
        manufacturer_data=mfr,
    )
def parse_raw_ble_adv(
    mac: str,
    rssi: int,
    raw_ad: bytes | memoryview,
    *,
    address_type: int = 0,
) -> ParsedBleAdv:
    """Parse Bluetooth Core Spec LTV AD structures via Rust `xiaomi_mesh_native`."""
    adv = _parsed_adv_from_native(
        raw_ad,
        mac=mac.strip().upper(),
        rssi=rssi,
        address_type=address_type,
        address=0,
        require_relevant=False,
    )
    assert adv is not None
    return adv
def parse_raw_ble_adv_fast(
    address: int,
    rssi: int,
    raw_ad: bytes | memoryview,
    *,
    address_type: int = 0,
) -> ParsedBleAdv | None:
    """Single-pass Rust LTV parser rejecting unrelated BLE ads."""
    if not raw_ad:
        return None
    addr_int = int(address)
    return _parsed_adv_from_native(
        raw_ad,
        mac=mac_int_to_str(addr_int),
        rssi=rssi,
        address_type=address_type,
        address=addr_int,
        require_relevant=True,
    )
def parse_mesh_raw_ad(raw_ad: bytes | memoryview) -> tuple[list[bytes], list[bytes]]:
    """Extract only `0x2A` Mesh PDUs and `0x2B` Mesh Beacons via Rust."""
    data = _PARSE_RAW_BLE_ADV(bytes(raw_ad), require_relevant=False)
    if not data:
        return [], []
    return list(data.get("mesh_message") or ()), list(data.get("mesh_beacon") or ())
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
    pb_type: int = 0
    mesh_ver: int = 0
    is_unprov: bool = False
    is_registered: bool = False
@dataclass(frozen=True, slots=True)
class MiBeaconObject:
    """One decoded MiBeacon TLV object `(eid, edata)`."""

    eid: int
    edata: bytes
def parse_mibeacon(raw: bytes, rssi: int = -70, fallback_mac: str = "") -> MiBeaconFrame | None:
    """Parse raw Xiaomi `0xFE95` service data bytes via Rust `xiaomi_mesh_native`."""
    if not raw:
        return None
    info = _PARSE_MIBEACON(bytes(raw), fallback_mac)
    if info is None:
        return None
    version = int(info["version"])
    fctrl = int(info["frame_ctrl"])
    is_encrypted = bool(info["encrypted"])
    is_mesh = bool(info["is_mesh"])
    is_registered = bool(info["registered"])
    mesh_info = int(info["mesh_info"])
    payload_bytes = bytes(info["payload"])
    pb_type = 0
    mesh_ver = 0
    is_unprov = False
    if version == 5 and is_mesh:
        hdr_pos = 5 + (6 if (fctrl & 0x0010) else 0)
        if (fctrl & 0x0020) and len(raw) > hdr_pos:
            cap_b = raw[hdr_pos]
            hdr_pos += (
                1
                + (2 if ((cap_b >> 3) & 0x03) == 3 else 0)
                + ((2 if version >= 4 else 1) if (cap_b & 0x20) else 0)
            )
        has_mi = len(raw) >= hdr_pos + len(payload_bytes) + 2
        if not has_mi and not (fctrl & 0x0040) and not is_encrypted and len(raw) == hdr_pos + 1:
            mesh_info = raw[hdr_pos]
            payload_bytes = b""
            has_mi = True
        if has_mi:
            pb_type = mesh_info & 0x0003
            mesh_ver = (mesh_info >> 4) & 0x000F
            is_unprov = (not is_registered) and (
                ((mesh_info & 0xFFFC) == 0)
                or ((not is_encrypted) and (((mesh_info >> 2) & 0x0003) == 0))
            )

    rval = int(rssi)
    if rval >= 0 or rval < -127:
        rval = -75
    return MiBeaconFrame(
        version=version,
        frame_ctrl=fctrl,
        pdid=int(info["product_id"]),
        frame_cnt=int(info["frame_cnt"]),
        mac=str(info["mac"]),
        mac_le=bytes(info["mac_le"]),
        is_encrypted=is_encrypted,
        has_object=bool(info["has_object"]),
        is_mesh=is_mesh,
        payload=payload_bytes,
        rssi=rval,
        pb_type=pb_type,
        mesh_ver=mesh_ver,
        is_unprov=is_unprov,
        is_registered=is_registered,
    )
def _u24_le(buf: bytes | memoryview, off: int = 0) -> int:
    return buf[off] | (buf[off + 1] << 8) | (buf[off + 2] << 16)
def _full_frame_cnt(low8: int, buf: bytes | memoryview, off: int) -> int:
    return low8 | (_u24_le(buf, off) << 8)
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
        return _full_frame_cnt(frame.frame_cnt, payload, len(payload) - 7)
    if len(payload) < 7:
        return None
    return _full_frame_cnt(frame.frame_cnt, payload, len(payload) - 4)
@dataclass(slots=True)
class _CounterEntry:
    last_cnt: int = -1
    last_seen: float = 0.0
    max_cnt: int | None = None
    cnt_mask: int = 0
    reboot_cnt: int | None = None
    reboot_hits: int = 0
    auth_payloads: collections.deque[bytes] = field(default_factory=lambda: collections.deque(maxlen=16))
    passive_sig: int = -1
    passive_seen: float = 0.0
