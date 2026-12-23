from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mibeacon', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

def _decode_bthome_common_object(
    oid: int,
    raw_val: int | float,
    out: list[_EID_ITEM],
    *,
    allow_packet_id: bool,
) -> int | None:
    """Map BTHome object ID and decoded scalar value to HA telemetry items."""
    if oid == 0x00 and isinstance(raw_val, int):
        return raw_val if allow_packet_id else None
    if oid == 0x01 and isinstance(raw_val, (int, float)):
        _emit_bat(out, int(raw_val))
    elif oid == 0x02:
        _emit_temp(out, float(raw_val) * 0.01, ndigits=2)
    elif oid == 0x45:
        _emit_temp(out, float(raw_val) * 0.1, ndigits=1)
    elif oid == 0x03:
        _emit_hum(out, float(raw_val) * 0.01, ndigits=2)
    elif oid == 0x2E:
        _emit_hum(out, float(raw_val), ndigits=0)
    elif oid == 0x04:
        _emit_pressure(out, float(raw_val) * 0.01, ndigits=2)
    elif oid == 0x05:
        _emit_lux(out, float(raw_val) * 0.01, ndigits=2)
    elif oid == 0x06:
        w_kg = round(float(raw_val) * 0.01, 2)
        if 0.0 <= w_kg <= 500.0:
            out.append(("weight", w_kg, "sensor", _META_WEIGHT))
    elif oid == 0x07:
        w_lb = round(float(raw_val) * 0.01, 2)
        if 0.0 <= w_lb <= 1100.0:
            out.append(("weight", w_lb, "sensor", _META_WEIGHT_LB))
    elif oid == 0x08:
        dp = round(float(raw_val) * 0.01, 2)
        if -60.0 <= dp <= 100.0:
            out.append(("dewpoint", dp, "sensor", _META_TEMP))
    elif oid == 0x0A:
        out.append(("energy", round(float(raw_val) * 0.001, 3), "sensor", _META_ENERGY))
    elif oid == 0x0B:
        out.append(("power", round(float(raw_val) * 0.01, 2), "sensor", _META_POWER))
    elif oid == 0x0C:
        _emit_voltage_mv(out, round(float(raw_val)))
    elif oid == 0x4A:
        _emit_voltage_mv(out, round(float(raw_val) * 100))
    elif oid == 0x0D:
        pm25 = round(float(raw_val))
        if 0 <= pm25 <= 2000:
            out.append(("pm25", pm25, "sensor", _META_PM25))
    elif oid == 0x0E:
        pm10 = round(float(raw_val))
        if 0 <= pm10 <= 2000:
            out.append(("pm10", pm10, "sensor", _META_PM10))
    elif oid == 0x10:
        out.append(("power_switch", "ON" if raw_val != 0 else "OFF", "binary_sensor", _META_POWER_BIN))
    elif oid in (0x11, 0x1A, 0x2D):
        out.append(("opening", "ON" if raw_val != 0 else "OFF", "binary_sensor", _META_DOOR))
    elif oid == 0x12:
        co2 = round(float(raw_val))
        if 200 <= co2 <= 10000:
            out.append(("co2", co2, "sensor", _META_CO2))
    elif oid == 0x13:
        tvoc = round(float(raw_val))
        if 0 <= tvoc <= 65000:
            out.append(("tvoc", tvoc, "sensor", _META_TVOC))
    elif oid == 0x14:
        moist = round(float(raw_val) * 0.01, 2)
        if 0.0 <= moist <= 100.0:
            out.append(("soil_moisture", moist, "sensor", _META_SOIL_MOISTURE))
    elif oid == 0x2F:
        moist_i = round(float(raw_val))
        if 0 <= moist_i <= 100:
            out.append(("soil_moisture", moist_i, "sensor", _META_SOIL_MOISTURE))
    elif oid == 0x15:
        out.append(("battery_low", "ON" if raw_val != 0 else "OFF", "binary_sensor", _META_BAT_LOW))
    elif oid == 0x1C:
        out.append(("gas", "ON" if raw_val != 0 else "OFF", "binary_sensor", _META_GAS))
    elif oid == 0x1E:
        out.append(("light", "ON" if raw_val != 0 else "OFF", "binary_sensor", _META_LIGHT))
    elif oid == 0x1F:
        out.append(("lock_open", "ON" if raw_val != 0 else "OFF", "binary_sensor", _META_LOCK_INFO))
    elif oid == 0x20:
        out.append(("moisture", "ON" if raw_val != 0 else "OFF", "binary_sensor", _META_MOISTURE))
    elif oid in (0x21, 0x23):
        out.append(("occupancy", "ON" if raw_val != 0 else "OFF", "binary_sensor", _META_OCC))
    elif oid == 0x29:
        out.append(("smoke", "ON" if raw_val != 0 else "OFF", "binary_sensor", _META_SMOKE))
    elif oid == 0x2B:
        out.append(("tamper", "ON" if raw_val != 0 else "OFF", "binary_sensor", _META_TAMPER))
    elif oid == 0x2C:
        out.append(("vibration", "ON" if raw_val != 0 else "OFF", "binary_sensor", _META_VIBRATION))
    elif oid == 0x3A and isinstance(raw_val, int):
        act = _BTHOME_BUTTON_NAMES.get(raw_val)
        if act is not None:
            out.append(("action", act, "sensor", _META_ACTION))
    return None
