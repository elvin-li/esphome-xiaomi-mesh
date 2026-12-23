from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.miot_spec', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

@dataclass(frozen=True, slots=True)
class MiotSpecProperty:
    """Normalized MIoT-Spec property metadata with HA entity classification."""

    siid: int
    piid: int
    service_type: str
    service_desc: str
    prop_type: str
    fmt: str
    readable: bool
    writable: bool
    unit: str = ""
    device_class: str | None = None
    value_list: tuple[tuple[int, str], ...] = ()
    value_range: tuple[float, float, float] | None = None
    entity_kind: str = ""  # primary | switch | select | number | binary_sensor | sensor | ""
    name: str = ""
    is_config: bool = False
    state_class: str = ""  # measurement | total_increasing | ""
    entity_category: str = ""  # config | diagnostic | ""
    icon: str = ""
    suggested_display_precision: int | None = None
    number_mode: str = ""  # box | slider | ""
    binary_device_class: str = ""
    scale: float = 1.0

    def __post_init__(self) -> None:
        if self.value_list:
            dis = _disambiguate_value_list(self.value_list)
            if dis != self.value_list:
                object.__setattr__(self, "value_list", dis)

    def apply_scale(self, val: Any) -> Any:
        if self.scale == 1.0 or isinstance(val, bool) or not isinstance(val, (int, float)):
            return val
        fv = float(val)
        if not math.isfinite(fv):
            return val
        scaled = fv * self.scale
        if self.suggested_display_precision == 0:
            return int(round(scaled))
        if isinstance(self.suggested_display_precision, int):
            return round(scaled, self.suggested_display_precision)
        dec = max(2, int(math.ceil(-math.log10(abs(self.scale))))) if self.scale > 0 else 4
        return round(scaled, dec)

    def display_value_range(self) -> tuple[float, float, float] | None:
        """Return `(min, max, step)` scaled for UI/HA display."""
        if self.value_range is None:
            return None
        if self.scale == 1.0:
            return self.value_range
        lo, hi, step = self.value_range
        s_lo = lo * self.scale
        s_hi = hi * self.scale
        s_step = step * self.scale
        if self.suggested_display_precision == 0:
            return (
                float(round(s_lo)),
                float(round(s_hi)),
                max(1.0, float(round(s_step))) if step > 0 else 1.0,
            )
        dec = self.suggested_display_precision if isinstance(self.suggested_display_precision, int) else 4
        return (round(s_lo, dec), round(s_hi, dec), round(s_step, dec) if s_step > 0 else 1.0)

    def to_wire_value(self, display_val: float) -> Any:
        """Convert a display-space value back into a clamped wire value."""
        fv = float(display_val)
        if not math.isfinite(fv):
            raise ValueError(f"non-finite value {display_val!r} for {self.name or self.prop_type}")
        raw = fv if self.scale in (0.0, 1.0) else (fv / self.scale)
        if self.fmt in _INT_FORMATS:
            raw = round(raw)
        return self.clamp_value(raw)

    def option_labels(self) -> list[str]:
        return [lbl for _, lbl in self.value_list]

    def label_for_value(self, val: Any) -> str | None:
        if val is None or not self.value_list:
            return None
        pairs = self.value_list
        if isinstance(val, bool):
            iv = int(val)
            for v, lbl in pairs:
                if v == iv:
                    return lbl
            return None
        try:
            fv = float(val)
            if math.isfinite(fv) and fv.is_integer():
                iv = int(fv)
                for v, lbl in pairs:
                    if v == iv:
                        return lbl
        except (ValueError, TypeError):
            pass
        s = str(val)
        for _v, lbl in pairs:
            if lbl == s:
                return lbl
        return None

    def value_for_label(self, label: str) -> Any | None:
        if not self.value_list:
            return None
        pairs = self.value_list
        for v, lbl in pairs:
            if lbl == label:
                return v
        try:
            iv = int(label)
            for v, _lbl in pairs:
                if v == iv:
                    return v
        except (ValueError, TypeError):
            pass
        return None

    def clamp_value(self, val: Any) -> Any:
        """Validate finiteness, swap inverted bounds, clamp, snap to step, and cast integer types."""
        fv = float(val)
        if not math.isfinite(fv):
            raise ValueError(f"non-finite value {val!r} for {self.name or self.prop_type}")
        step = 1.0
        lo_int_step = True
        if self.value_range is not None:
            lo, hi, raw_step = self.value_range
            if math.isfinite(lo) and math.isfinite(hi):
                if lo > hi:
                    lo, hi = hi, lo
                fv = max(lo, min(hi, fv))
                if math.isfinite(raw_step) and raw_step > 0:
                    step = raw_step
                    snapped = lo + round((fv - lo) / step) * step
                    fv = max(lo, min(hi, snapped))
                    lo_int_step = float(lo).is_integer() and float(step).is_integer()
        if self.fmt in _INT_FORMATS:
            iv = round(fv)
            b_lo, b_hi = _INT_BOUNDS[self.fmt]
            return max(b_lo, min(b_hi, iv))
        if self.fmt == "float":
            prec = _step_precision(step, self.prop_type) if self.value_range is not None else None
            return float(round(fv, prec)) if (prec is not None and prec > 0) else float(fv)
        if lo_int_step:
            return round(fv)
        return float(fv)

    def _static_ui_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "siid": self.siid,
            "piid": self.piid,
            "name": self.name,
            "kind": self.entity_kind,
            "fmt": self.fmt,
            "writable": self.writable,
            "readable": self.readable,
            "unit": self.unit,
        }
        if self.entity_category:
            out["category"] = self.entity_category
        if self.number_mode:
            out["mode"] = self.number_mode
        if self.value_list:
            out["options"] = [{"value": v, "label": lbl} for v, lbl in self.value_list]
        dvr = self.display_value_range()
        if dvr is not None:
            out["min"] = dvr[0]
            out["max"] = dvr[1]
            out["step"] = dvr[2]
        return out

    def to_ui_dict(self, current_value: object = None) -> dict[str, Any]:
        val = self.apply_scale(current_value) if current_value is not None else None
        out = self._static_ui_dict()
        out["value"] = val
        if self.value_list and val is not None:
            out["value_label"] = self.label_for_value(val)
        return out
@dataclass(frozen=True, slots=True)
class MiotSpecEvent:
    """Normalized MIoT-Spec event (`0xC8`/`0xCB`)."""

    siid: int
    eiid: int
    service_type: str
    slug: str
    name: str
    arguments: tuple[int, ...] = ()
    event_device_class: str = ""
@dataclass(frozen=True, slots=True)
class MiotEventGroup:
    """Per-service (`siid`) group of MIoT events (maps to one HA `EventEntity`)."""

    siid: int
    service_type: str
    name: str
    events: tuple[MiotSpecEvent, ...]
    event_types: tuple[str, ...]
    device_class: str = ""
def _resolve_motor_control_values(
    value_list: tuple[tuple[int, str], ...],
) -> tuple[int, int, int]:
    """Resolve `(open_val, close_val, stop_val)` from a curtain `motor-control` value list."""
    open_val: int | None = None
    close_val: int | None = None
    stop_val: int | None = None
    for val, raw_lbl in value_list:
        lbl = raw_lbl.strip().lower()
        if not lbl or "/" in lbl or "开关" in lbl or "toggle" in lbl:
            continue
        is_stop = any(k in lbl for k in ("pause", "stop", "暂停", "停止")) or lbl == "停"
        is_open = any(k in lbl for k in ("open", "打开", "开窗", "开启", "展开")) or lbl == "开"
        is_close = any(k in lbl for k in ("close", "关闭", "关窗", "合上", "合拢")) or lbl == "关"
        if int(is_stop) + int(is_open) + int(is_close) != 1:
            continue
        if is_stop and stop_val is None:
            stop_val = val
        elif is_open and open_val is None:
            open_val = val
        elif is_close and close_val is None:
            close_val = val
    return (
        1 if open_val is None else open_val,
        2 if close_val is None else close_val,
        0 if stop_val is None else stop_val,
    )
def _resolve_curtain_status_values(
    value_list: tuple[tuple[int, str], ...],
) -> tuple[int, int, int]:
    """Resolve `(opening_val, closing_val, stopped_val)` from a curtain `status` value list."""
    opening_val: int | None = None
    closing_val: int | None = None
    stopped_val: int | None = None
    for val, raw_lbl in value_list:
        lbl = raw_lbl.strip().lower()
        if not lbl:
            continue
        is_opening = any(k in lbl for k in ("opening", "打开中", "开启中", "开窗中", "正在打开", "rising"))
        is_closing = any(k in lbl for k in ("closing", "关闭中", "关窗中", "正在关闭", "falling"))
        is_stopped = any(k in lbl for k in ("stop", "pause", "idle", "暂停", "停止", "静止", "空闲"))
        if int(is_opening) + int(is_closing) + int(is_stopped) != 1:
            continue
        if is_opening and opening_val is None:
            opening_val = val
        elif is_closing and closing_val is None:
            closing_val = val
        elif is_stopped and stopped_val is None:
            stopped_val = val
    return (
        1 if opening_val is None else opening_val,
        2 if closing_val is None else closing_val,
        0 if stopped_val is None else stopped_val,
    )
@dataclass(frozen=True, slots=True)
class MiotCurtainSpec:
    """Normalized MIoT-Spec curtain / window-opener / motor-controller mapping."""

    siid: int = 2
    motor_control_piid: int | None = 1
    target_position_piid: int | None = 2
    current_position_piid: int | None = 3
    status_piid: int | None = None
    open_val: int = 1
    close_val: int = 2
    stop_val: int = 0
    opening_val: int = 1
    closing_val: int = 2
    stopped_val: int = 0
    device_class: str = "curtain"

    def to_ui_dict(self) -> dict[str, Any]:
        return {
            "siid": self.siid,
            "motor_control_piid": self.motor_control_piid,
            "target_position_piid": self.target_position_piid,
            "current_position_piid": self.current_position_piid,
            "status_piid": self.status_piid,
            "open_val": self.open_val,
            "close_val": self.close_val,
            "stop_val": self.stop_val,
            "opening_val": self.opening_val,
            "closing_val": self.closing_val,
            "stopped_val": self.stopped_val,
            "device_class": self.device_class,
        }
@dataclass(frozen=True, slots=True)
class MiotLightSpec:
    """Normalized MIoT-Spec light / dimmer / CCT / RGB / scene-effect mapping."""

    siid: int = 2
    on_piid: int | None = 1
    brightness_piid: int | None = 2
    color_temp_piid: int | None = None
    color_piid: int | None = None
    mode_piid: int | None = None
    brightness_range: tuple[int, int] = (1, 100)
    color_temp_range: tuple[int, int] = (2700, 6500)
    effects: tuple[tuple[int, str], ...] = ()
    description: str = ""

    def to_ui_dict(self) -> dict[str, Any]:
        return {
            "siid": self.siid,
            "on_piid": self.on_piid,
            "brightness_piid": self.brightness_piid,
            "color_temp_piid": self.color_temp_piid,
            "color_piid": self.color_piid,
            "mode_piid": self.mode_piid,
            "brightness_range": list(self.brightness_range),
            "color_temp_range": list(self.color_temp_range),
            "effects": [{"value": v, "label": lbl} for v, lbl in self.effects],
            "description": self.description,
        }
def _map_climate_hvac_mode(raw_label: str) -> str | None:
    """Map MIoT-Spec climate mode label to Home Assistant `HVACMode` string."""
    lbl = raw_label.strip().lower()
    if not lbl:
        return None
    if any(k in lbl for k in ("cool", "制冷", "冷风", "cold")):
        return "cool"
    if any(k in lbl for k in ("heat", "制热", "暖风", "取暖", "warm")):
        return "heat"
    if any(k in lbl for k in ("dry", "dehumid", "除湿", "干燥")):
        return "dry"
    if any(k in lbl for k in ("fan", "wind", "送风", "吹风", "换气", "vent")):
        return "fan_only"
    if any(k in lbl for k in ("auto", "smart", "自动", "智能")):
        return "auto"
    return None
def _map_climate_fan_mode(raw_label: str) -> str:
    """Map MIoT-Spec fan level label to a clean Home Assistant fan mode string."""
    lbl = raw_label.strip().lower()
    if any(k in lbl for k in ("auto", "自动")):
        return "auto"
    if any(k in lbl for k in ("low", "低", "弱", "quiet", "静音", "sleep", "1档", "一档")):
        return "low"
    if any(k in lbl for k in ("med", "mid", "中", "2档", "二档")):
        return "medium"
    if any(k in lbl for k in ("high", "高", "强", "turbo", "3档", "三档")):
        return "high"
    return raw_label.strip() or "auto"
@dataclass(frozen=True, slots=True)
class MiotClimateSpec:
    """Normalized MIoT-Spec air-conditioner / thermostat / heater / bath-heater mapping."""

    siid: int = 2
    on_piid: int | None = 1
    mode_piid: int | None = 2
    target_temp_piid: int | None = 4
    current_temp_siid: int | None = None
    current_temp_piid: int | None = None
    fan_piid: int | None = None
    temp_range: tuple[float, float, float] = (16.0, 32.0, 1.0)
    hvac_modes: tuple[tuple[int, str], ...] = ()
    fan_modes: tuple[tuple[int, str], ...] = ()
    description: str = ""
    fan_siid: int | None = None

    def to_ui_dict(self) -> dict[str, Any]:
        eff_fan_siid = (
            self.fan_siid
            if self.fan_siid is not None
            else (self.siid if self.fan_piid is not None else None)
        )
        return {
            "siid": self.siid,
            "on_piid": self.on_piid,
            "mode_piid": self.mode_piid,
            "target_temp_piid": self.target_temp_piid,
            "current_temp_siid": self.current_temp_siid,
            "current_temp_piid": self.current_temp_piid,
            "fan_siid": eff_fan_siid,
            "fan_piid": self.fan_piid,
            "temp_range": list(self.temp_range),
            "hvac_modes": [{"value": v, "mode": m} for v, m in self.hvac_modes],
            "fan_modes": [{"value": v, "mode": m} for v, m in self.fan_modes],
            "description": self.description,
        }
def _parse_int_range(
    prop: MiotSpecProperty | None,
    default: tuple[int, int],
    *,
    min_hi: int | None = None,
) -> tuple[int, int]:
    if prop is None or prop.value_range is None:
        return default
    lo, hi, _ = prop.value_range
    if math.isfinite(lo) and math.isfinite(hi):
        if lo > hi:
            lo, hi = hi, lo
        ilo, ihi = round(lo), round(hi)
        if ihi > ilo and (min_hi is None or ihi >= min_hi):
            return (ilo, ihi)
    return default
