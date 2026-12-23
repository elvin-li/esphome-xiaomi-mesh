from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mesh_crypto', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

# Default SIG Mesh property rules by device category.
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
    "rgb_light": [
        MeshSpecRule(siid=2, piid=1, fmt="bool", index=0, notify="8204", name="on"),
        MeshSpecRule(siid=2, piid=2, fmt="uint8", index=0, notify="824E", name="brightness"),
        MeshSpecRule(siid=2, piid=3, fmt="uint16", index=0, notify="8266", name="color_temperature"),
        MeshSpecRule(siid=2, piid=4, fmt="uint32", index=0, notify="8278", name="color"),
    ],
}
_MIOT_INT_SPECS: dict[str, tuple[int, int, struct.Struct]] = {
    "uint8": (0, 255, _ST_U32_LE),
    "int8": (-128, 127, _ST_I32_LE),
    "uint16": (0, 65535, _ST_U32_LE),
    "int16": (-32768, 32767, _ST_I32_LE),
    "uint32": (0, 0xFFFFFFFF, _ST_U32_LE),
    "int32": (-0x80000000, 0x7FFFFFFF, _ST_I32_LE),
}
def _infer_miot_fmt(fmt: str, value: object) -> str:
    f = (fmt or "").strip().lower()
    if f:
        return f
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int32" if value < 0 else "uint32"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "string"
    return ""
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
def encode_miot_typed_value(fmt: str, value: object) -> tuple[bytes, int] | None:
    """Encode a MIoT-Spec property value as `(4B+ LE wire bytes, miot_type)` for `miot_payload_t`."""
    return _pc.encode_miot_typed_value(fmt, value, strict_float=False)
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
    return _pc.decode_miot_value(fmt, raw, strict_len=False)
_LOGGER = logging.getLogger(__name__)
_SIG_LIGHTNESS_PCT_MODELS = frozenset({
    "lemesh.light.wy0c09",
    "lemesh.light.wy0c15",
    "lemesh.light.wy0d02",
    "trzn.light.wy0a01",
})
def _is_pct_sig_lightness_model(model: str) -> bool:
    """Return True for OEM BLE Mesh light models whose 0x824C/0x824E uses 0..100."""
    m = (model or "").strip().lower()
    return m in _SIG_LIGHTNESS_PCT_MODELS
def _pct_to_lightness(val: int, fmt: str, *, pct_scale: bool = False) -> int:
    if fmt in ("uint8", ""):
        pct = max(0, min(100, val))
        if pct_scale:
            return pct
        return 0 if pct == 0 else max(1, min(65535, round(pct * 65535 / 100)))
    return max(0, min(65535, val))
def _lightness_to_spec(raw_u16: int, fmt: str, *, pct_scale: bool = False) -> int:
    if fmt in ("uint8", ""):
        if pct_scale:
            if raw_u16 <= 100:
                return max(0, raw_u16)
            return max(1, min(100, round(raw_u16 * 100 / 65535)))
        return 0 if raw_u16 == 0 else max(1, min(100, round(raw_u16 * 100 / 65535)))
    return raw_u16
def rgb_to_hsl16(r: int, g: int, b: int) -> tuple[int, int, int]:
    """Convert 8-bit `(r, g, b)` into SIG Mesh `(hue16, sat16, light16)`."""
    return _pc.rgb_to_hsl16(r, g, b)
def hsl16_to_rgb(hue16: int, sat16: int, light16: int) -> tuple[int, int, int]:
    """Convert SIG Mesh `(hue16, sat16, light16)` into 8-bit `(r, g, b)`."""
    return _pc.hsl16_to_rgb(hue16, sat16, light16)
def rgb24_to_hsl16(rgb24: int) -> tuple[int, int, int]:
    """Convert packed 24-bit `0xRRGGBB` into SIG Mesh `(hue16, sat16, light16)`."""
    return _pc.rgb24_to_hsl16(rgb24)
def hsl16_to_rgb24(hue16: int, sat16: int, light16: int) -> int:
    """Convert SIG Mesh `(hue16, sat16, light16)` into packed 24-bit `0xRRGGBB`."""
    return _pc.hsl16_to_rgb24(hue16, sat16, light16)
def encode_hsl_set(lightness: int, hue: int, saturation: int, tid: int, *, ack: bool = True) -> bytes:
    """Encode SIG Mesh `Light HSL Set` (`0x8276`) or `Light HSL Set Unacknowledged` (`0x8277`)."""
    return _pc.encode_hsl_set(lightness, hue, saturation, tid, ack=ack)
def encode_miot_get_property(siid: int, piid: int) -> bytes:
    return _pc.encode_miot_get_property(siid, piid)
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
    return _pc.encode_miot_set_property(
        siid,
        piid,
        value,
        ack=ack,
        tid=tid,
        miot_type=miot_type,
        pad_to_4=True,
        omit_tail_when_no_tid=True,
    )
def encode_property_get(rule: MeshSpecRule | None, siid: int, piid: int) -> bytes:
    notify = rule.notify if rule is not None else "C5"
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
    if notify == "8278":
        return OP_LIGHT_HSL_GET
    return encode_miot_get_property(siid, piid)
def encode_property_set(
    rule: MeshSpecRule | None,
    siid: int,
    piid: int,
    value: object,
    tid: int,
    *,
    ack: bool = True,
    pct_lightness: bool = False,
) -> bytes | None:
    notify = rule.notify if rule is not None else "C5"
    fmt = rule.fmt if rule is not None else ""
    t = tid & 0xFF
    try:
        if notify == "8204":
            op = OP_GEN_ONOFF_SET if ack else OP_GEN_ONOFF_SET_UNACK
            return op + bytes((1 if _parse_bool(value) else 0, t))
        if notify == "8208":
            op = OP_GEN_LEVEL_SET if ack else OP_GEN_LEVEL_SET_UNACK
            lvl = max(-32768, min(32767, int(value)))  # type: ignore[arg-type]
            return op + _ST_hB_LE.pack(lvl, t)
        if notify == "824E":
            op = OP_LIGHTNESS_SET if ack else OP_LIGHTNESS_SET_UNACK
            u16 = _pct_to_lightness(int(value), fmt, pct_scale=pct_lightness)  # type: ignore[arg-type]
            return op + _ST_HB_LE.pack(u16, t)
        if notify in ("8266", "8260"):
            op = OP_CTL_TEMP_SET if ack else OP_CTL_TEMP_SET_UNACK
            kelvin = max(800, min(20000, int(value)))  # type: ignore[arg-type]
            return op + _ST_HhB_LE.pack(kelvin, 0, t)
        if notify == "8278":
            if isinstance(value, (tuple, list)) and len(value) >= 3:
                hue16, sat16, light16 = rgb_to_hsl16(int(value[0]), int(value[1]), int(value[2]))
            else:
                hue16, sat16, light16 = rgb24_to_hsl16(int(value))  # type: ignore[arg-type]
            return encode_hsl_set(light16, hue16, sat16, t, ack=ack)
    except (TypeError, ValueError, struct.error):
        return None

    encoded = encode_miot_typed_value(fmt, value)
    if encoded is None:
        return None
    val_bytes, miot_type = encoded
    return encode_miot_set_property(siid, piid, val_bytes, ack=ack, tid=t, miot_type=miot_type)
def pack_two_key_indexes(first: int, second: int) -> bytes:
    """Pack two 12-bit SIG Mesh key indexes into 3 octets (Section 4.3.1.1)."""
    return _PACK_TWO_KEY_INDEXES(first & 0x0FFF, second & 0x0FFF)
def encode_config_composition_data_get(page: int = 0) -> bytes:
    """Encode `Config Composition Data Get` (`0x8008`, page 0)."""
    return _ENCODE_CONFIG_COMPOSITION_DATA_GET(page & 0xFF)
def encode_config_appkey_add(app_key: bytes, *, net_key_idx: int = 0, app_key_idx: int = 0) -> bytes:
    """Encode `Config AppKey Add` (`0x00`, 20 bytes total)."""
    if len(app_key) != 16:
        raise ValueError("app_key must be 16 bytes")
    return _ENCODE_CONFIG_APPKEY_ADD(bytes(app_key), net_key_idx & 0x0FFF, app_key_idx & 0x0FFF)
def encode_config_model_app_bind(
    elem_addr: int,
    model_id: int,
    *,
    app_key_idx: int = 0,
    company_id: int | None = None,
) -> bytes:
    """Encode `Config Model App Bind` (`0x803D`) for a SIG (2B) or Vendor (4B) model."""
    return _ENCODE_CONFIG_MODEL_APP_BIND(
        elem_addr & 0x7FFF,
        model_id & 0xFFFF,
        app_key_idx & 0x0FFF,
        None if company_id is None else (company_id & 0xFFFF),
    )
def parse_composition_data_page0(data: bytes) -> dict | None:
    """Parse SIG Mesh Composition Data Page 0 (`CID/PID/VID/CRPL/Features/Elements`)."""
    return _PARSE_COMPOSITION_DATA_PAGE0(bytes(data))
def decode_access_message(src: int, dst: int, access: bytes) -> dict | None:
    """Decode Xiaomi `0x038F` MIoT Spec, SIG Mesh models, or Foundation Config status messages."""
    return _DECODE_ACCESS_MESSAGE(src & 0xFFFF, dst & 0xFFFF, bytes(access))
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
_C5_ONLY_SERVICE_TYPES = frozenset(
    {
        "curtain",
        "window-opener",
        "motor-controller",
        "air-conditioner",
        "thermostat",
        "heater",
        "ptc-bath-heater",
        "bath-heater",
    }
)
def _requires_miot_c5_rule(dev: MeshDevice, sp: Any, siid: int) -> bool:
    if sp is None:
        return False
    return bool(
        sp.entity_kind != "primary"
        or dev.category in ("curtain", "climate")
        or sp.service_type in _C5_ONLY_SERVICE_TYPES
        or sp.prop_type == "color"
        or (sp.service_type == "light" and siid != 2)
    )
_SINGLE_LIGHT_SIG_NOTIFIES = frozenset({"824E", "8260", "8266", "8278"})
def _single_light_sig_target(dev: MeshDevice, notify: str, default_piid: int) -> tuple[int, int] | None:
    """Return `(siid, piid)` when a SIG lighting opcode maps onto a single exposed light service."""
    notify_u = notify.upper()
    if notify_u not in _SINGLE_LIGHT_SIG_NOTIFIES:
        return None
    if dev.spec is not None:
        lspecs = dev.spec.light_specs()
        if len(lspecs) != 1:
            return None
        ls0 = lspecs[0]
        if notify_u == "824E":
            p_id = ls0.brightness_piid or default_piid
        elif notify_u in ("8260", "8266"):
            p_id = ls0.color_temp_piid or default_piid
        else:
            p_id = ls0.color_piid or default_piid
        return (ls0.siid, p_id)
    if dev.category in ("light", "dimmer", "cct_light", "rgb_light"):
        return (2, default_piid)
    return None
def normalize_single_light_sig_rules(dev: MeshDevice) -> bool:
    """Relocate single-light sub-element SIG rules onto the primary light service property."""
    learned_rules = getattr(dev, "learned_rules", None)
    if not isinstance(learned_rules, dict) or not learned_rules:
        return False
    changed = False
    for old_key, r in list(learned_rules.items()):
        target_key = _single_light_sig_target(dev, r.notify, r.piid)
        if target_key is None or target_key == old_key:
            continue
        dev.learned_rules.pop(old_key, None)
        existing = dev.learned_rules.get(target_key)
        if existing is None or (existing.index == 0 and r.index > 0):
            dev.learned_rules[target_key] = MeshSpecRule(
                siid=target_key[0],
                piid=target_key[1],
                fmt=r.fmt,
                index=r.index,
                notify=r.notify,
                name=r.name,
            )
        if old_key in dev.last_values:
            old_val = dev.last_values.pop(old_key)
            dev.last_values.setdefault(target_key, old_val)
        changed = True
    return changed
def _resolve_device_rule(
    dev: MeshDevice,
    siid: int,
    piid: int,
    *,
    rules_by_pdid: dict[int, dict[tuple[int, int], MeshSpecRule]] | None = None,
    derived_cache: dict[tuple, MeshSpecRule] | None = None,
) -> MeshSpecRule | None:
    if rules_by_pdid is not None:
        rule = rules_by_pdid.get(dev.pdid, {}).get((siid, piid))
        if rule is not None:
            return rule
    sp = dev.spec.get_property(siid, piid) if dev.spec is not None else None
    needs_c5 = _requires_miot_c5_rule(dev, sp, siid)
    # Use auto-learned rule unless MIoT-Spec requires C5 wire format.
    lrule = dev.learned_rules.get((siid, piid))
    if lrule is not None and not needs_c5:
        if dev.proto == "miot":
            if (sp is None or not sp.fmt) and lrule.notify == "C5":
                return lrule
        elif dev.proto == "sig":
            if lrule.notify != "C5":
                return lrule
        else:
            if lrule.notify == "C5" and sp is not None and sp.fmt and lrule.fmt != sp.fmt:
                return MeshSpecRule(
                    siid=siid,
                    piid=piid,
                    fmt=sp.fmt,
                    index=lrule.index,
                    notify="C5",
                    name=sp.name or lrule.name,
                )
            return lrule

    cache_key: tuple | None = None
    if derived_cache is not None:
        spec_key = (getattr(dev.spec, "urn", "") or id(dev.spec)) if dev.spec is not None else None
        cache_key = (spec_key, dev.pdid, dev.category, dev.proto, dev.learned_proto, dev.ele_num, siid, piid)
        cached = derived_cache.get(cache_key)
        if cached is not None:
            return cached

    resolved: MeshSpecRule | None = None
    if needs_c5:
        resolved = MeshSpecRule(siid=siid, piid=piid, fmt=sp.fmt, index=0, notify="C5", name=sp.name)
    elif dev.proto == "miot" or (dev.proto != "sig" and dev.learned_proto == "miot"):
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

    if resolved is not None and derived_cache is not None and cache_key is not None:
        if len(derived_cache) >= 1024:
            derived_cache.pop(next(iter(derived_cache)), None)
        derived_cache[cache_key] = resolved
    return resolved
def effective_brightness_range_for_device(
    dev: MeshDevice,
    siid: int = 2,
    piid: int | None = 2,
    spec_range: tuple[int, int] = (1, 100),
    *,
    rule: MeshSpecRule | None = None,
) -> tuple[int, int]:
    """Return the active `(min, max)` brightness scale for `dev` based on its transport rule."""
    if piid is None:
        return spec_range
    resolved = rule if rule is not None else _resolve_device_rule(dev, siid, piid)
    if resolved is not None and resolved.notify == "824E" and resolved.fmt in ("uint8", ""):
        return (1, 100)
    return spec_range
RESERVED_UNICAST_START = 0x7F00
RESERVED_UNICAST_END = 0x7FFF
def validate_device_unicast_span(
    pri_address: int,
    ele_num: int = 1,
    *,
    controller_addr: int = 0,
) -> str | None:
    """Return an error message if a device span `[pri, pri + ele_num - 1]` is invalid or reserved.

    Devices must reside strictly in `0x0002..0x7EFF` and must not overlap `controller_addr`
    or the reserved provisioner range `0x7F00..0x7FFF`. Group addresses (`0xC000..0xFEFF`)
    and unaddressed records (`pri_address == 0`) are permitted.
    """
    pri = int(pri_address or 0)
    if pri == 0 or is_group_address(pri):
        return None
    eff_ele = max(1, min(16, int(ele_num or 1)))
    lo = pri
    hi = pri + eff_ele - 1
    if lo < 0x0002 or hi > 0x7FFF:
        return f"device unicast span 0x{lo:04X}..0x{hi:04X} out of allowed range 0x0002..0x7EFF"
    if hi >= RESERVED_UNICAST_START:
        return (
            f"device unicast span 0x{lo:04X}..0x{hi:04X} overlaps reserved provisioner range "
            f"0x{RESERVED_UNICAST_START:04X}..0x{RESERVED_UNICAST_END:04X}"
        )
    ctrl = int(controller_addr or 0)
    if ctrl > 0 and lo <= ctrl <= hi:
        return f"device unicast span 0x{lo:04X}..0x{hi:04X} overlaps controller address 0x{ctrl:04X}"
    return None
def find_device_routing_conflicts(
    devices: Iterable[Any],
    *,
    controller_addr: int = 0,
) -> list[str]:
    """Validate global DID, MAC, reserved-span, and unicast uniqueness across Mesh devices.

    Accepts either `MeshDevice` objects or config dicts. Group addresses (`0xC000..0xFEFF`)
    and unaddressed MAC-only records (`pri_address == 0`) do not participate in unicast span checks.
    """
    conflicts: list[str] = []
    seen_dids: dict[str, int] = {}
    seen_macs: dict[str, str] = {}
    unicast_owners: dict[int, str] = {}

    for idx, item in enumerate(devices):
        if isinstance(item, dict):
            pri = int(item.get("pri_address") or 0)
            ele_raw = int(item.get("ele_num") or 1)
            mac_raw = str(item.get("mac") or "")
            did = str(item.get("did") or "").strip()
        else:
            pri = int(getattr(item, "pri_address", 0) or 0)
            ele_raw = int(getattr(item, "ele_num", 1) or 1)
            mac_raw = str(getattr(item, "mac", "") or "")
            did = str(getattr(item, "did", "") or "").strip()

        label = did or (f"0x{pri:04X}" if pri > 0 else f"#{idx}")
        if did:
            if did in seen_dids:
                conflicts.append(f"duplicate DID {did!r} (indices {seen_dids[did]} and {idx})")
            else:
                seen_dids[did] = idx

        norm_mac = normalize_mac(mac_raw)
        if norm_mac:
            if norm_mac in seen_macs:
                conflicts.append(f"duplicate MAC {norm_mac} ({seen_macs[norm_mac]!r} and {label!r})")
            else:
                seen_macs[norm_mac] = label

        if pri != 0 and not is_group_address(pri):
            span_err = validate_device_unicast_span(pri, ele_raw, controller_addr=controller_addr)
            if span_err:
                conflicts.append(f"{label!r}: {span_err}")

        if 1 <= pri <= 0x7FFF:
            ele_num = max(1, min(16, ele_raw))
            for off in range(ele_num):
                addr = pri + off
                if addr > 0x7FFF:
                    break
                owner = unicast_owners.get(addr)
                if owner is not None and owner != label:
                    conflicts.append(
                        f"overlapping unicast address 0x{addr:04X} ({owner!r} and {label!r})"
                    )
                else:
                    unicast_owners[addr] = label

    return conflicts
