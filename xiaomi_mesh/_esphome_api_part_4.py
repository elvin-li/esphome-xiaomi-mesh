from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.esphome_api', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

def _parse_legacy_adv_msg(raw: bytes | memoryview, *, collect_adv: bool = True) -> tuple[bool, ParsedBleAdv | None]:
    """Decode legacy `BluetoothLEAdvertisementResponse` (msg 67) into synthetic raw AD bytes."""
    addr = 0
    rssi = -75
    addr_type = 0
    name_bytes = b""
    uuids16: list[int] = []
    svc_data: list[tuple[int, bytes]] = []
    mfr_data: list[tuple[int, bytes]] = []

    for fnum, wtype, val in pb_iter_views(raw):
        if fnum == 1 and wtype == 0:
            addr = int(val)  # type: ignore[arg-type]
        elif fnum == 2 and wtype == 2:
            name_bytes = bytes(val)  # type: ignore[arg-type]
        elif fnum == 3 and wtype == 0:
            v = int(val)  # type: ignore[arg-type]
            rssi = (v >> 1) ^ -(v & 1)
        elif fnum == 4 and wtype == 2:
            u16 = _parse_uuid16_str(_decode_utf8(val))  # type: ignore[arg-type]
            if u16 is not None:
                uuids16.append(u16)
        elif fnum == 5 and wtype == 2:
            u_str, payload = _parse_legacy_service_data(val)  # type: ignore[arg-type]
            u16 = _parse_uuid16_str(u_str)
            if u16 is not None and payload:
                svc_data.append((u16, payload))
        elif fnum == 6 and wtype == 2:
            u_str, payload = _parse_legacy_service_data(val)  # type: ignore[arg-type]
            cid = _parse_uuid16_str(u_str)
            if cid is not None:
                mfr_data.append((cid, payload))
        elif fnum == 7 and wtype == 0:
            addr_type = int(val)  # type: ignore[arg-type]

    if addr == 0:
        return False, None
    if not collect_adv:
        return True, None

    out = bytearray()

    def _append_ltv(ad_type: int, payload: bytes) -> None:
        if not payload or (1 + len(payload)) > 255:
            return
        out.append(1 + len(payload))
        out.append(ad_type)
        out.extend(payload)

    for u16, payload in svc_data:
        _append_ltv(0x16, _ST_U16_LE.pack(u16) + payload)
    if uuids16:
        _append_ltv(0x03, b"".join(_ST_U16_LE.pack(u) for u in uuids16[:12]))
    for cid, payload in mfr_data:
        _append_ltv(0xFF, _ST_U16_LE.pack(cid) + payload)
    if name_bytes:
        _append_ltv(0x09, name_bytes[:60])

    if not out:
        return True, None
    return True, parse_raw_ble_adv_fast(addr, rssi, out, address_type=addr_type)
