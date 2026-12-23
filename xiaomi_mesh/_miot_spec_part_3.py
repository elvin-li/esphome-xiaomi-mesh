from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.miot_spec', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

def is_sleepy_mesh_device(
    model: str = "",
    category: str = "",
    urn: str = "",
    prop_types: Iterable[str] = (),
) -> bool:
    """Return True for battery/sleepy Mesh devices that ignore unsolicited active RX GETs."""
    m_raw = str(model or "")
    c_raw = str(category or "")
    u_raw = str(urn or "")
    has_bat_only = False
    if prop_types:
        pt_set = {str(p).strip().lower() for p in prop_types if p}
        if "battery" in pt_set or "battery-level" in pt_set:
            if not ({"on", "brightness", "color-temperature", "motor-control"} & pt_set):
                has_bat_only = True
    if _NATIVE_IS_MAINS_OCCUPANCY is not None and _NATIVE_IS_MAINS_OCCUPANCY(m_raw):
        return False
    if _NATIVE_IS_SLEEPY_MESH is not None and _NATIVE_IS_SLEEPY_MESH(m_raw, c_raw, u_raw, has_bat_only):
        return True
    m = m_raw.strip().lower()
    if m in _MAINS_OCCUPANCY_MODELS or m.startswith(_MAINS_OCCUPANCY_PREFIXES):
        return False
    cat = c_raw.strip().lower()
    if cat in ("sensor", "binary_sensor", "button", "event", "lock", "remote"):
        return True
    if cat in ("light", "dimmer", "cct_light", "rgb_light", "curtain", "climate", "plug"):
        return False
    u = u_raw.strip().lower()
    if ".remote." in m or ".sensor_" in m or ":remote:" in u:
        return True
    if ".wireless" in m or "_wireless" in m or "knob" in m:
        return True
    if any(k in m for k in _MAINS_KEYWORDS) or any(k in u for k in _MAINS_KEYWORDS):
        return False
    if any(k in m for k in _SLEEPY_KEYWORDS) or any(k in u for k in _SLEEPY_KEYWORDS):
        return True
    return has_bat_only
def clean_float(
    val: Any,
    *,
    precision: int | None = None,
    device_class: str | None = None,
) -> Any:
    """Snap IEEE-754 float32 noise (e.g. `24.700001 -> 24.7`), skipping cumulative energy counters."""
    if isinstance(val, float) and not isinstance(val, bool) and math.isfinite(val):
        if isinstance(precision, int) and not isinstance(precision, bool) and precision >= 0:
            if device_class == "energy":
                return round(val, max(precision, 2))
            return round(val) if precision == 0 else round(val, precision)
        if device_class != "energy" and abs(val) >= 0.01 and abs(val - round(val, 3)) < 2e-5:
            return round(val, 3)
    return val
def _norm_desc(raw: Any, *, clean: bool = False) -> str:
    s = str(raw or "").strip()
    if not s or _PLACEHOLDER_DESC_RE.fullmatch(s):
        return ""
    if clean:
        s = clean_spec_label(s)
        if not s or _PLACEHOLDER_DESC_RE.fullmatch(s):
            return ""
    return s
def _short_urn_type(raw: str) -> str:
    s = str(raw or "").strip()
    if s.count(":") >= 3:
        return s.split(":")[3].strip().lower()
    return s.lower()
def _humanize_slug(slug: str) -> str:
    return " ".join(w.capitalize() for w in _NON_ALNUM_RE.split(slug.strip()) if w)
def _normalize_event_slug(raw: str) -> str:
    s = raw.strip().lower().replace("-", "_").replace(" ", "_")
    s = _SLUG_RE.sub("_", s).strip("_")
    if s in ("", "na", "n_a"):
        return "event"
    return s
def _friendly_service_label(stype: str, sdesc: str, siid: int, multi_same_type: bool) -> str:
    desc = _norm_desc(sdesc)
    if desc:
        cleaned = _SERVICE_SUFFIX_RE.sub("", desc).strip()
        if cleaned and cleaned.lower() not in ("vendor", "vandor", "config", "gateway"):
            return cleaned
    base = _humanize_slug(stype)
    if multi_same_type:
        return f"{base} {siid}"
    return base
def _friendly_prop_name(
    stype: str,
    sdesc: str,
    ptype: str,
    pdesc: str,
    siid: int,
    multi_same_type: bool,
) -> str:
    svc_label = _friendly_service_label(stype, sdesc, siid, multi_same_type)
    if stype == "indicator-light" and ptype == "on":
        return "Indicator Light"
    raw_pd = _norm_desc(pdesc)
    if raw_pd and _ASCII_SLUG_RE.fullmatch(raw_pd):
        prop_label = _humanize_slug(raw_pd)
    else:
        prop_label = raw_pd if raw_pd else _humanize_slug(ptype)
    if stype in ("vendor", "vandor", "config", "gateway"):
        return prop_label
    if prop_label.lower() in ("switch status", "on") and ptype == "on":
        return svc_label
    if prop_label.lower().startswith(svc_label.lower()):
        return prop_label
    return f"{svc_label} {prop_label}"
def _disambiguate_value_list(items: tuple[tuple[int, str], ...] | list[tuple[int, str]]) -> tuple[tuple[int, str], ...]:
    if not items:
        return ()
    seen: set[str] = set()
    has_dup = False
    for _val, lbl in items:
        if lbl in seen:
            has_dup = True
            break
        seen.add(lbl)
    if not has_dup:
        return tuple(items)
    used: set[str] = set()
    out: list[tuple[int, str]] = []
    for val, lbl in items:
        cand = lbl if lbl not in used else f"{lbl} ({val})"
        if cand in used:
            idx = 2
            while f"{cand} #{idx}" in used:
                idx += 1
            cand = f"{cand} #{idx}"
        used.add(cand)
        out.append((val, cand))
    return tuple(out)
def _clean_value_list(raw_vl: Any) -> tuple[tuple[int, str], ...]:
    if not isinstance(raw_vl, list) or not raw_vl:
        return ()
    parsed: list[tuple[int, str]] = []
    for item in raw_vl:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            val, lbl = int(item[0]), _norm_desc(item[1])
        elif isinstance(item, dict) and "value" in item:
            val = int(item["value"])
            lbl = _norm_desc(item.get("comment") or item.get("description") or "")
        else:
            continue
        parsed.append((val, lbl or str(val)))
    if not parsed:
        return ()
    non_reserved = [(v, lbl) for v, lbl in parsed if not _RESERVED_RE.fullmatch(lbl)]
    chosen = non_reserved if len(non_reserved) >= 2 else parsed
    return _disambiguate_value_list(chosen)
def _map_unit_and_class(
    raw_unit: Any,
    ptype: str,
    kind: str,
    has_value_list: bool,
) -> tuple[str, str | None]:
    """Normalize MIoT unit, resolve HA `device_class`, and validate compatibility."""
    if has_value_list:
        return ("", "enum" if kind == "sensor" else None)

    u_str = str(raw_unit or "").strip().replace("\u00b5", "\u03bc")
    if u_str.lower() in ("", "none", "na", "n/a"):
        mapped_unit, unit_dc = "", None
    elif u_str in _UNIT_CASE_MAP:
        mapped_unit, unit_dc = _UNIT_CASE_MAP[u_str]
    else:
        mapped_unit, unit_dc = _UNIT_MAP.get(u_str.lower(), ("", None))

    dc: str | None = _PROP_DEVICE_CLASS.get(ptype, unit_dc)
    if dc == "volatile_organic_compounds" and mapped_unit in ("ppb", "ppm"):
        dc = "volatile_organic_compounds_parts"

    if kind not in ("sensor", "number", "primary"):
        return (mapped_unit, None)

    if dc is not None and dc in _CLASS_UNITS:
        if not mapped_unit and dc in _DEFAULT_CLASS_UNIT:
            mapped_unit = _DEFAULT_CLASS_UNIT[dc]
        if mapped_unit not in _CLASS_UNITS[dc]:
            dc = None
    return (mapped_unit, dc)
def _step_precision(step: float, ptype: str) -> int | None:
    if ptype in ("co2-density", "co2") and step >= 1:
        return None
    if not math.isfinite(step) or step <= 0:
        return None
    if step >= 1 and float(step).is_integer():
        return 0
    s = f"{step:.6f}".rstrip("0")
    if "." in s:
        return min(len(s.split(".")[1]), 4)
    return 0
def _infer_binary_device_class(stype: str, ptype: str) -> str:
    combined = f"{stype}:{ptype}"
    if any(k in ptype for k in ("occupy", "occupancy", "someone", "presence", "human")):
        return "occupancy"
    if any(k in ptype for k in ("motion", "move", "pir", "approach")):
        return "motion"
    if "door" in combined:
        return "door"
    if "window" in combined:
        return "window"
    if any(k in ptype for k in ("contact", "opening", "magnet")):
        return "opening"
    if any(k in ptype for k in ("moisture", "water", "leak", "flood", "rain")):
        return "moisture"
    if "smoke" in combined:
        return "smoke"
    if "gas" in combined:
        return "gas"
    if "battery" in ptype:
        return "battery"
    if any(k in ptype for k in ("fault", "error", "problem", "abnormal")):
        return "problem"
    if any(k in ptype for k in ("tamper", "pry")):
        return "tamper"
    if any(k in ptype for k in ("plug", "outlet")):
        return "plug"
    if "lock" in ptype:
        return "lock"
    if any(k in ptype for k in ("vibration", "tilt", "shake")):
        return "vibration"
    if any(k in ptype for k in ("safety", "alarm")):
        return "safety"
    if any(k in combined for k in ("backlight", "back-light", "light", "illumination")):
        return "light"
    if "power" in ptype:
        return "power"
    return ""
def _infer_event_device_class(stype: str, etype: str) -> str:
    if "doorbell" in stype or "doorbell" in etype or "ring" in etype:
        return "doorbell"
    if stype in ("occupancy-sensor", "motion-sensor", "occupancy-service", "radar-sensing") or any(
        k in etype
        for k in (
            "motion",
            "occupy",
            "someone",
            "hasone",
            "noone",
            "approach",
            "away",
            "ir-reaction",
            "ir-noninduction",
        )
    ):
        return "motion"
    if (
        stype in ("switch-sensor", "switch-sensor-for-ble", "switch", "gateway")
        or (stype == "indicator-light" and any(k in etype for k in ("click", "press", "button", "switch")))
        or any(k in etype for k in ("click", "double-click", "long-press", "key-pressed", "rotate", "button"))
    ):
        return "button"
    return ""
def _infer_entity_category(
    *,
    stype: str,
    ptype: str,
    kind: str,
    writable: bool,
    dc: str | None,
    binary_dc: str,
) -> str:
    if not kind or kind == "primary":
        return ""
    is_diag_prop = (
        ptype in _DIAGNOSTIC_PROP_TYPES
        or dc in ("battery", "voltage", "signal_strength")
        or any(tok in ptype for tok in _DIAGNOSTIC_KEYWORDS)
    )
    if is_diag_prop:
        return "diagnostic"
    is_cfg_match = (
        stype in _CONFIG_SERVICE_TYPES
        or ptype in _CONFIG_PROP_TYPES
        or ptype.startswith(_CONFIG_PROP_PREFIXES)
        or ptype.endswith(_CONFIG_PROP_SUFFIXES)
    )
    if is_cfg_match:
        if writable and kind in ("switch", "select", "number"):
            return "config"
        if kind in ("sensor", "binary_sensor"):
            if dc in _PRIMARY_TELEMETRY_CLASSES or binary_dc in _PRIMARY_BINARY_CLASSES:
                return ""
            return "diagnostic"
    return ""
def _infer_icon(stype: str, ptype: str, dc: str | None, binary_dc: str) -> str:
    if dc or binary_dc:
        return ""
    if stype == "indicator-light":
        return "mdi:led-on"
    return _ICON_BY_PROP.get(ptype, "")
def _infer_number_mode(vr: tuple[float, float, float] | None) -> str:
    if vr is None:
        return "box"
    lo, hi, step = vr
    span = abs(hi - lo)
    steps = span / step if step > 0 else span
    return "box" if (steps > 100 or span > 1000) else "slider"
def _is_q16_power_protect(
    stype: str,
    ptype: str,
    fmt: str,
    raw_unit: object,
    vr: object,
) -> bool:
    """Detect Q16.16 fixed-point watt limit properties such as `zimi.plug.zncz01` `power-protect.power-value`."""
    if fmt not in ("uint32", "int32"):
        return False
    if str(raw_unit or "").strip().lower() not in ("", "none"):
        return False
    st = stype.strip().lower()
    pt = ptype.strip().lower()
    if pt != "power-value" and "power-protect" not in st and "power-protect" not in pt:
        return False
    if not isinstance(vr, (list, tuple)) or len(vr) < 2:
        return False
    try:
        lo = float(vr[0])
        hi = float(vr[1])
    except (ValueError, TypeError):
        return False
    return (
        math.isfinite(lo)
        and math.isfinite(hi)
        and lo >= 0.0
        and hi >= 6_553_600.0
        and round(hi) % 65536 == 0
    )
def _infer_prop_scale(
    ptype: str,
    fmt: str,
    raw_unit: object,
    comment: object,
    vr: object,
    *,
    stype: str = "",
) -> float:
    """Detect non-unity MIoT-Spec scaling factors (0.01W plugs and Q16.16 power limits)."""
    if _is_q16_power_protect(stype, ptype, fmt, raw_unit, vr):
        return 1.0 / 65536.0
    cmt = str(comment or "").lower()
    unit_low = str(raw_unit or "").strip().lower()
    if (
        cmt
        and (ptype == "electric-power" or unit_low in ("w", "watt") or "power" in cmt or "功率" in cmt)
        and ("0.01w" in cmt or "0.01 w" in cmt or "100倍" in cmt)
    ):
        return 0.01
    if ptype == "electric-power" and fmt in _INT_FORMATS and unit_low in ("w", "watt") and isinstance(vr, (list, tuple)) and len(vr) >= 2:
        with contextlib.suppress(ValueError, TypeError):
            lo = float(vr[0])
            hi = float(vr[1])
            if math.isfinite(lo) and math.isfinite(hi) and lo >= 0.0 and hi >= 100000.0:
                return 0.01
    return 1.0
def compact_raw_spec(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a full `miot-spec.org` instance JSON into compact cache format."""
    svcs_out: list[dict[str, Any]] = []
    for svc in raw.get("services", []):
        if not isinstance(svc, dict):
            continue
        stype = _short_urn_type(str(svc.get("type") or ""))
        if not stype or stype == "device-information":
            continue
        siid = int(svc.get("iid") or 0)
        if siid <= 0:
            continue
        props_out: list[dict[str, Any]] = []
        for p in svc.get("properties", []):
            if not isinstance(p, dict):
                continue
            acc_raw = p.get("access") or []
            acc = "".join(str(a)[0].lower() for a in acc_raw if a)
            if not acc:
                continue
            ptype = _short_urn_type(str(p.get("type") or ""))
            item: dict[str, Any] = {
                "i": int(p.get("iid") or 0),
                "t": ptype,
                "f": str(p.get("format") or "").strip().lower(),
                "a": acc,
            }
            if item["i"] <= 0:
                continue
            desc = _norm_desc(p.get("description"))
            if desc and desc.lower() != ptype.replace("-", " ").lower():
                item["d"] = desc
            unit = str(p.get("unit") or "").strip()
            if unit and unit.lower() != "none":
                item["u"] = unit
            vl = p.get("value-list")
            if isinstance(vl, list) and vl:
                item["vl"] = [
                    [int(v["value"]), _norm_desc(v.get("comment") or v.get("description")) or str(v["value"])]
                    for v in vl
                    if isinstance(v, dict) and "value" in v
                ]
            vr = p.get("value-range")
            if isinstance(vr, list) and len(vr) >= 2:
                item["vr"] = vr[:3]
            k_scale = _infer_prop_scale(ptype, item["f"], unit, p.get("comment"), vr, stype=stype)
            if k_scale != 1.0:
                item["k"] = k_scale
            props_out.append(item)

        evts_out: list[dict[str, Any]] = []
        for e in svc.get("events", []):
            if not isinstance(e, dict):
                continue
            eiid = int(e.get("iid") or 0)
            if eiid <= 0:
                continue
            etype = _short_urn_type(str(e.get("type") or ""))
            ev_item: dict[str, Any] = {"i": eiid, "t": etype}
            desc = _norm_desc(e.get("description"))
            if desc and desc.lower() != etype.replace("-", " ").lower():
                ev_item["d"] = desc
            raw_args = e.get("arguments")
            if isinstance(raw_args, list) and raw_args:
                arg_ids: list[int] = []
                for arg in raw_args:
                    try:
                        aid = int(arg["piid"] if isinstance(arg, dict) else arg)
                        if aid > 0:
                            arg_ids.append(aid)
                    except (ValueError, TypeError, KeyError):
                        continue
                if arg_ids:
                    ev_item["arg"] = arg_ids
            evts_out.append(ev_item)

        if not props_out and not evts_out:
            continue
        s_obj: dict[str, Any] = {"i": siid, "t": stype}
        sdesc = _norm_desc(svc.get("description"))
        if sdesc and sdesc.lower() != stype.replace("-", " ").lower():
            s_obj["d"] = sdesc
        if props_out:
            s_obj["p"] = props_out
        if evts_out:
            s_obj["e"] = evts_out
        svcs_out.append(s_obj)
    return {"s": svcs_out}
