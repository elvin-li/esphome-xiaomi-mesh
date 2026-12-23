from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mibeacon', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class MiBeaconCounterTracker:
    """Bounded LRU replay/dedup tracker isolating authenticated encrypted windows from passive BLE."""

    __slots__ = ("_auth_entries", "_max_entries", "_passive_entries", "_silence_s")

    def __init__(self, *, max_entries: int = 512, silence_s: float = _REBOOT_SILENCE_S) -> None:
        self._auth_entries: collections.OrderedDict[str, _CounterEntry] = collections.OrderedDict()
        self._passive_entries: collections.OrderedDict[str, _CounterEntry] = collections.OrderedDict()
        self._max_entries = max(16, int(max_entries))
        self._silence_s = float(silence_s)

    def _get_or_create(self, mac: str, *, auth: bool = False) -> tuple[_CounterEntry, bool]:
        store = self._auth_entries if auth else self._passive_entries
        st = store.get(mac)
        if st is not None:
            store.move_to_end(mac)
            return st, False
        st = _CounterEntry()
        store[mac] = st
        if len(store) > self._max_entries:
            store.popitem(last=False)
        return st, True

    def accept_passive(self, mac: str, sig: int, now: float, *, ttl_s: float = 25.0) -> bool:
        """Deduplicate multi-proxy passive BLE payloads without colliding with `0xFE95` counters."""
        norm_sig = sig & 0x7FFFFFFFFFFFFFFF
        st, created = self._get_or_create(mac, auth=False)
        if not created and st.passive_sig == norm_sig and 0.0 <= (now - st.passive_seen) < ttl_s:
            return False
        st.passive_sig = norm_sig
        st.passive_seen = now
        return True

    def should_decrypt(
        self,
        mac: str,
        cnt: int,
        now: float,
        *,
        strict_v4: bool,
        payload: bytes | None = None,
    ) -> bool:
        """Fast pre-decrypt check to skip AES-CCM/CTR on duplicate or replayed counters."""
        store = self._auth_entries if strict_v4 else self._passive_entries
        st = store.get(mac)
        if st is None:
            return True

        if not strict_v4:
            if st.last_cnt < 0:
                return True
            silence_elapsed = st.last_seen > 0.0 and (now - st.last_seen) >= self._silence_s
            return silence_elapsed or (st.last_cnt != cnt and ((cnt - st.last_cnt) & 0xFF) <= 192)

        if st.max_cnt is None:
            return True
        if payload is not None and st.reboot_cnt is None and payload in st.auth_payloads:
            return False

        cnt32 = cnt & 0xFFFFFFFF
        max32 = st.max_cnt & 0xFFFFFFFF
        fwd = (cnt32 - max32) & 0xFFFFFFFF
        if 1 <= fwd <= _U32_HALF:
            return True

        bwd = (max32 - cnt32) & 0xFFFFFFFF
        silence_elapsed = st.last_seen > 0.0 and (now - st.last_seen) >= self._silence_s
        if bwd < 64:
            if silence_elapsed and cnt32 in (0, 1):
                return True
            return not (st.cnt_mask & (1 << bwd))

        if silence_elapsed and (cnt32 < max32 or cnt32 in (0, 1)):
            return True
        if cnt32 < 0x0400 and bwd > 64:
            return st.reboot_cnt != cnt32
        return False

    def commit(
        self,
        mac: str,
        cnt: int,
        now: float,
        *,
        strict_v4: bool,
        payload: bytes | None = None,
    ) -> bool:
        """Verify and commit counter after decryption succeeds; returns False on duplicate/replay."""
        st, _created = self._get_or_create(mac, auth=bool(strict_v4))

        if not strict_v4:
            if st.last_cnt >= 0:
                silence_elapsed = st.last_seen > 0.0 and (now - st.last_seen) >= self._silence_s
                if not silence_elapsed and (st.last_cnt == cnt or ((cnt - st.last_cnt) & 0xFF) > 192):
                    return False
            st.last_cnt = cnt
            st.last_seen = now
            return True

        cnt32 = cnt & 0xFFFFFFFF
        if st.max_cnt is None:
            st.max_cnt = cnt32
            st.cnt_mask = 1
            st.last_cnt = cnt32
            st.last_seen = now
            st.reboot_cnt = None
            st.reboot_hits = 0
            if payload is not None:
                st.auth_payloads.append(payload)
            return True

        max32 = st.max_cnt & 0xFFFFFFFF
        fwd = (cnt32 - max32) & 0xFFFFFFFF
        if 1 <= fwd <= _U32_HALF:
            st.cnt_mask = ((st.cnt_mask << fwd) | 1) & _U64_MASK if fwd < 64 else 1
            st.max_cnt = cnt32
            st.last_cnt = cnt32
            st.last_seen = now
            st.reboot_cnt = None
            st.reboot_hits = 0
            if payload is not None:
                st.auth_payloads.append(payload)
            return True

        bwd = (max32 - cnt32) & 0xFFFFFFFF
        silence_elapsed = st.last_seen > 0.0 and (now - st.last_seen) >= self._silence_s
        if bwd < 64:
            if silence_elapsed and cnt32 in (0, 1):
                st.auth_payloads.clear()
                st.max_cnt = cnt32
                st.cnt_mask = 1
                st.last_cnt = cnt32
                st.last_seen = now
                st.reboot_cnt = None
                st.reboot_hits = 0
                if payload is not None:
                    st.auth_payloads.append(payload)
                return True
            if st.cnt_mask & (1 << bwd):
                return False
            st.cnt_mask |= 1 << bwd
            st.last_seen = now
            if payload is not None:
                st.auth_payloads.append(payload)
            return True

        reset_ok = False
        if silence_elapsed and (cnt32 < max32 or cnt32 in (0, 1)):
            reset_ok = True
        elif cnt32 < 0x0400 and bwd > 64:
            if st.reboot_cnt is not None and cnt32 > st.reboot_cnt:
                st.reboot_hits += 1
                st.reboot_cnt = cnt32
                if st.reboot_hits >= 2:
                    reset_ok = True
            else:
                st.reboot_cnt = cnt32
                st.reboot_hits = 1
        if not reset_ok:
            return False

        st.auth_payloads.clear()
        st.reboot_cnt = None
        st.reboot_hits = 0
        st.max_cnt = cnt32
        st.cnt_mask = 1
        st.last_cnt = cnt32
        st.last_seen = now
        if payload is not None:
            st.auth_payloads.append(payload)
        return True

    def discard(self, mac: str) -> None:
        self._auth_entries.pop(mac, None)
        self._passive_entries.pop(mac, None)

    def clear(self) -> None:
        self._auth_entries.clear()
        self._passive_entries.clear()
def is_placeholder_beaconkey(raw: str | bytes | bytearray | memoryview | None) -> bool:
    """Return True if `raw` is a known Xiaomi Cloud all-zero or all-F placeholder beaconkey."""
    return _pc.is_placeholder_beaconkey(raw)
def decrypt_mibeacon(frame: MiBeaconFrame, beaconkey: bytes) -> tuple[bytes, int] | None:
    """Decrypt MiBeacon v2-v5 payload via Rust `xiaomi_mesh_native`."""
    payload = frame.payload
    if not frame.has_object or not payload:
        return b"", frame.frame_cnt
    if not frame.is_encrypted:
        return payload, frame.frame_cnt
    if len(beaconkey) not in (12, 16) or is_placeholder_beaconkey(beaconkey):
        return None
    return _DECRYPT_MIBEACON_PARTS(
        frame.version,
        frame.frame_ctrl,
        frame.pdid,
        frame.frame_cnt,
        bytes(frame.mac_le),
        bytes(payload),
        bytes(beaconkey),
        frame.has_object,
        frame.is_encrypted,
    )
def parse_mibeacon_objects(plaintext: bytes) -> list[MiBeaconObject]:
    """Decode TLV objects `[eid:u16le][len:u8][data:len]` from decrypted payload."""
    return [
        MiBeaconObject(eid=eid, edata=data)
        for eid, data in _pc.parse_mibeacon_objects(plaintext, stop_on_zero_len=False)
    ]
def _emit_temp(out: list[_EID_ITEM], raw_temp: float, *, ndigits: int = 1) -> None:
    if math.isfinite(raw_temp):
        temp = round(raw_temp, ndigits)
        if -60.0 <= temp <= 125.0:
            out.append(("temperature", temp, "sensor", _META_TEMP))
def _emit_hum(out: list[_EID_ITEM], raw_hum: float, *, ndigits: int = 1) -> None:
    if math.isfinite(raw_hum):
        hum = round(raw_hum, ndigits) if ndigits > 0 else raw_hum
        if 0.0 <= hum <= 100.0:
            out.append(("humidity", hum, "sensor", _META_HUM))
def _emit_bat(out: list[_EID_ITEM], val: int) -> None:
    out.append(("battery", min(100, max(0, int(val))), "sensor", _META_BAT))
def _emit_lux(out: list[_EID_ITEM], raw_lux: float, *, ndigits: int = 1) -> None:
    if math.isfinite(raw_lux):
        lux = round(raw_lux, ndigits) if ndigits > 0 else raw_lux
        if 0.0 <= lux <= 200000.0:
            out.append(("illuminance", lux, "sensor", _META_LUX))
def _emit_pressure(out: list[_EID_ITEM], raw_hpa: float, *, ndigits: int = 1) -> None:
    if math.isfinite(raw_hpa):
        p = round(raw_hpa, ndigits)
        if 200.0 <= p <= 1200.0:
            out.append(("pressure", p, "sensor", _META_PRESSURE))
def _emit_voltage_mv(out: list[_EID_ITEM], raw_mv: int) -> None:
    if 0 < raw_mv <= 65000:
        out.append(("voltage", round(raw_mv / 1000.0, 3), "sensor", _META_VOLTAGE))
def _map_native_eid_items(raw_items: list[tuple[str, Any, str, str]]) -> list[_EID_ITEM]:
    return [(k, v, comp, _META_BY_KIND.get(mk, _EMPTY_META)) for k, v, comp, mk in raw_items]
def decode_mibeacon_eid(eid: int, edata: bytes | memoryview, *, model: str = "") -> list[_EID_ITEM]:
    """Decode a MiBeacon `(eid, edata)` object via Rust `xiaomi_mesh_native`."""
    return _map_native_eid_items(_DECODE_MIBEACON_EID(int(eid), bytes(edata), model))
def decode_mibeacon_payload(plaintext: bytes | memoryview, *, model: str = "") -> list[_EID_ITEM]:
    """Single-pass TLV parse and EID decode over decrypted MiBeacon payload bytes via Rust."""
    return _map_native_eid_items(_DECODE_MIBEACON_PAYLOAD(bytes(plaintext), model))
@dataclass(frozen=True, slots=True)
class PassiveBleResult:
    """Decoded multi-brand passive BLE sensor payload."""

    mac: str
    brand: str
    model: str
    protocol: str
    frame_cnt: int | None
    items: list[_EID_ITEM]
    encrypted: bool = False
    need_key: bool = False
_BTHOME_SKIP_SIZES: dict[int, int] = {
    0x09: 1,
    0x0F: 1,
    0x16: 1,
    0x17: 1,
    0x18: 1,
    0x19: 1,
    0x1B: 1,
    0x1D: 1,
    0x22: 1,
    0x24: 1,
    0x25: 1,
    0x26: 1,
    0x27: 1,
    0x28: 1,
    0x2A: 1,
    0x3D: 2,
    0x3E: 4,
    0x3F: 2,
    0x40: 2,
    0x41: 2,
    0x42: 3,
    0x43: 2,
    0x44: 2,
    0x46: 1,
    0x47: 2,
    0x48: 2,
    0x49: 2,
    0x4B: 3,
    0x4C: 4,
    0x4D: 4,
    0x4E: 4,
    0x4F: 4,
    0x50: 4,
}
def decode_qingping_service_data(
    raw: bytes,
    fallback_mac: str = "",
    *,
    counter_tracker: MiBeaconCounterTracker | None = None,
    now: float = 0.0,
) -> PassiveBleResult | None:
    """Decode Qingping (`0xFDCD`) service data."""
    if not raw or len(raw) < 8:
        return None
    fctrl = raw[0]
    mac = _mac_int_to_str_cached(int.from_bytes(raw[2:8], "little"))
    if fallback_mac:
        pair = _fallback_mac_pair(fallback_mac)
        if pair is not None and raw[2:8] == b"\x00\x00\x00\x00\x00\x00":
            mac = pair[0]
    pid = raw[1]
    model = f"CGPD.{pid:02X}"
    if fctrl & 0x01:
        return PassiveBleResult(
            mac=mac, brand="Qingping", model=model, protocol="qingping", frame_cnt=None, items=[], encrypted=True, need_key=True
        )
    if counter_tracker is not None and not counter_tracker.accept_passive(mac, _passive_sig(0xFDCD, raw), now):
        return None
    out: list[_EID_ITEM] = []
    frame_cnt: int | None = None
    pos = 8
    n = len(raw)
    while pos + 2 <= n:
        xid = raw[pos]
        xlen = raw[pos + 1]
        pos += 2
        if pos + xlen > n:
            break
        xdata = raw[pos : pos + xlen]
        pos += xlen
        if xid == 0x01 and xlen >= 4:
            ti, hu = _ST_TEMP_HUM.unpack_from(xdata, 0)
            _emit_temp(out, ti / 10.0)
            _emit_hum(out, hu / 10.0)
        elif xid == 0x02 and xlen >= 1:
            _emit_bat(out, xdata[0])
        elif xid == 0x04 and xlen >= 1:
            code = xdata[0]
            if code in (0, 1, 2):
                out.append(("opening", "ON" if code != 0 else "OFF", "binary_sensor", _META_DOOR))
            if code == 2:
                out.append(("door_left_open", "ON", "binary_sensor", _META_PROBLEM))
        elif xid == 0x07 and xlen >= 2:
            _emit_pressure(out, _ST_U16_LE.unpack_from(xdata, 0)[0] / 10.0)
        elif xid == 0x08 and xlen >= 4:
            out.append(("occupancy", "ON" if xdata[0] != 0 else "OFF", "binary_sensor", _META_OCC))
            out.append(("illuminance", _u24_le(xdata, 1), "sensor", _META_LUX))
        elif xid == 0x09 and xlen >= 4:
            _emit_lux(out, float(_ST_U32_LE.unpack_from(xdata, 0)[0]), ndigits=0)
        elif xid == 0x0F and xlen >= 1:
            frame_cnt = xdata[0]
        elif xid == 0x11 and xlen >= 1:
            out.append(("light", "ON" if xdata[0] != 0 else "OFF", "binary_sensor", _META_LIGHT))
        elif xid == 0x12 and xlen >= 4:
            pm25, pm10 = _ST_U16_LE.unpack_from(xdata, 0)[0], _ST_U16_LE.unpack_from(xdata, 2)[0]
            if pm25 <= 2000:
                out.append(("pm25", pm25, "sensor", _META_PM25))
            if pm10 <= 2000:
                out.append(("pm10", pm10, "sensor", _META_PM10))
        elif xid == 0x13 and xlen >= 2:
            co2 = _ST_U16_LE.unpack_from(xdata, 0)[0]
            if 200 <= co2 <= 10000:
                out.append(("co2", co2, "sensor", _META_CO2))
    if not out:
        return None
    return PassiveBleResult(
        mac=mac, brand="Qingping", model=model, protocol="qingping", frame_cnt=frame_cnt, items=out
    )
def decode_atc_pvvx_service_data(
    raw: bytes,
    fallback_mac: str = "",
    *,
    counter_tracker: MiBeaconCounterTracker | None = None,
    now: float = 0.0,
) -> PassiveBleResult | None:
    """Decode ATC1441 (13B) and PVVX (15-18B) custom thermometer (`0x181A`) service data."""
    if not raw:
        return None
    n = len(raw)
    out: list[_EID_ITEM] = []
    if n == 13:
        mac = _mac_int_to_str_cached(int.from_bytes(raw[0:6], "big"))
        if counter_tracker is not None and not counter_tracker.accept_passive(mac, _passive_sig(0x181A, raw), now):
            return None
        _emit_temp(out, _ST_I16_BE.unpack_from(raw, 6)[0] / 10.0)
        _emit_hum(out, float(raw[8]), ndigits=0)
        _emit_bat(out, raw[9])
        _emit_voltage_mv(out, _ST_U16_BE.unpack_from(raw, 10)[0])
        return PassiveBleResult(
            mac=mac,
            brand="PVVX/ATC",
            model="LYWSD03MMC (ATC1441)",
            protocol="atc1441",
            frame_cnt=raw[12],
            items=out,
        )
    if 15 <= n <= 18:
        mac = _mac_int_to_str_cached(int.from_bytes(raw[0:6], "little"))
        if counter_tracker is not None and not counter_tracker.accept_passive(mac, _passive_sig(0x181A, raw), now):
            return None
        _emit_temp(out, _ST_I16_LE.unpack_from(raw, 6)[0] / 100.0, ndigits=2)
        _emit_hum(out, _ST_U16_LE.unpack_from(raw, 8)[0] / 100.0, ndigits=2)
        _emit_voltage_mv(out, _ST_U16_LE.unpack_from(raw, 10)[0])
        _emit_bat(out, raw[12])
        return PassiveBleResult(
            mac=mac,
            brand="PVVX/ATC",
            model="LYWSD03MMC (PVVX)",
            protocol="pvvx",
            frame_cnt=raw[13],
            items=out,
        )
    if fallback_mac and (pair := _fallback_mac_pair(fallback_mac)) is not None and n in (8, 11, 12, 14):
        return PassiveBleResult(
            mac=pair[0], brand="PVVX/ATC", model="ATC/PVVX Encrypted", protocol="pvvx", frame_cnt=None, items=[], encrypted=True, need_key=True
        )
    return None
def decode_xiaomi_scale_service_data(
    raw: bytes,
    mac: str = "",
    *,
    uuid16: int = 0,
    counter_tracker: MiBeaconCounterTracker | None = None,
    now: float = 0.0,
) -> PassiveBleResult | None:
    """Decode Xiaomi Weight Scale (`0x181D`, 10B) and Mi Body Composition Scale (`0x181B`, 13B)."""
    if not raw or not mac:
        return None
    pair = _fallback_mac_pair(mac)
    if pair is None:
        return None
    norm_mac = pair[0]
    n = len(raw)
    eff_uuid = uuid16
    if eff_uuid == 0:
        if n == 10:
            eff_uuid = 0x181D
        elif n == 13:
            eff_uuid = 0x181B
        else:
            return None

    if eff_uuid == 0x181D:
        if n < 10:
            return None
        ctrl = raw[0]
        is_lbs = bool(ctrl & 0x01)
        stabilized = bool(ctrl & 0x20)
        load_removed = bool(ctrl & 0x80)
        weight_raw = _ST_U16_LE.unpack_from(raw, 1)[0]
        has_imp = False
        imp = 0
        model = "Mi Weight Scale"
    elif eff_uuid == 0x181B:
        if n < 13:
            return None
        ctrl0 = raw[0]
        ctrl1 = raw[1]
        is_lbs = bool(ctrl0 & 0x01)
        has_imp = bool(ctrl1 & 0x02)
        stabilized = bool(ctrl1 & 0x20)
        load_removed = bool(ctrl1 & 0x80)
        imp = _ST_U16_LE.unpack_from(raw, 9)[0]
        weight_raw = _ST_U16_LE.unpack_from(raw, 11)[0]
        model = "Mi Body Composition Scale"
    else:
        return None

    if counter_tracker is not None and not counter_tracker.accept_passive(norm_mac, _passive_sig(eff_uuid, raw), now):
        return None

    out: list[_EID_ITEM] = []
    if load_removed:
        out.append(("stabilized", "OFF", "binary_sensor", _META_STABILIZED))
    else:
        weight_kg = round(weight_raw * 0.0045359237, 2) if is_lbs else round(weight_raw / 200.0, 2)
        if 0.1 <= weight_kg <= 300.0:
            if stabilized:
                out.append(("weight", weight_kg, "sensor", _META_WEIGHT))
                out.append(("stabilized", "ON", "binary_sensor", _META_STABILIZED))
                if eff_uuid == 0x181B and has_imp and 0 < imp < 3000:
                    out.append(("impedance", imp, "sensor", _META_IMPEDANCE))
            else:
                out.append(("weight_non_stabilized", weight_kg, "sensor", _META_WEIGHT_DIAG))
                out.append(("stabilized", "OFF", "binary_sensor", _META_STABILIZED))
    if not out:
        return None
    return PassiveBleResult(
        mac=norm_mac,
        brand="Xiaomi",
        model=model,
        protocol="xiaomi_scale",
        frame_cnt=None,
        items=out,
    )
def decode_hhcc_service_data(
    raw: bytes,
    mac: str = "",
    *,
    counter_tracker: MiBeaconCounterTracker | None = None,
    now: float = 0.0,
) -> PassiveBleResult | None:
    """Decode HHCC Flower Care (`0xFD50`, 9B) plant sensor service data."""
    if not raw or len(raw) != 9 or not mac:
        return None
    pair = _fallback_mac_pair(mac)
    if pair is None:
        return None
    norm_mac = pair[0]
    if counter_tracker is not None and not counter_tracker.accept_passive(norm_mac, _passive_sig(0xFD50, raw), now):
        return None

    out: list[_EID_ITEM] = []
    moist = raw[0]
    if 0 <= moist <= 100:
        out.append(("soil_moisture", moist, "sensor", _META_SOIL_MOISTURE))
    _emit_temp(out, _ST_U16_BE.unpack_from(raw, 1)[0] / 10.0)
    lux = (raw[3] << 16) | (raw[4] << 8) | raw[5]
    if 0 <= lux <= 200000:
        out.append(("illuminance", lux, "sensor", _META_LUX))
    _emit_bat(out, raw[6])
    cond = _ST_U16_BE.unpack_from(raw, 7)[0]
    out.append(("conductivity", cond, "sensor", _META_CONDUCTIVITY))
    return PassiveBleResult(
        mac=norm_mac,
        brand="HHCC",
        model="HHCCJCY10",
        protocol="hhcc",
        frame_cnt=None,
        items=out,
    )
