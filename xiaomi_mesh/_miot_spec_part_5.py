from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.miot_spec', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

@dataclass(frozen=True, slots=True)
class MiotDeviceSpec:
    """Compiled MIoT-Spec definition for a BLE Mesh device."""

    urn: str
    model: str
    switch_siids: tuple[int, ...]
    properties: Mapping[tuple[int, int], MiotSpecProperty]
    extended_properties: tuple[MiotSpecProperty, ...]
    events: Mapping[tuple[int, int], MiotSpecEvent]
    event_groups: tuple[MiotEventGroup, ...]
    queryable_extended_props: tuple[tuple[int, int], ...]
    _device_type: str | None = field(default=None, init=False, repr=False, compare=False)
    _is_outlet: bool | None = field(default=None, init=False, repr=False, compare=False)
    _curtain_specs: tuple[MiotCurtainSpec, ...] | None = field(default=None, init=False, repr=False, compare=False)
    _light_specs: tuple[MiotLightSpec, ...] | None = field(default=None, init=False, repr=False, compare=False)
    _climate_specs: tuple[MiotClimateSpec, ...] | None = field(default=None, init=False, repr=False, compare=False)
    _category: str | None = field(default=None, init=False, repr=False, compare=False)
    _brightness_range: tuple[int, int] | None = field(default=None, init=False, repr=False, compare=False)
    _color_temp_range: tuple[int, int] | None = field(default=None, init=False, repr=False, compare=False)
    _qprops_key: tuple[str, int] | None = field(default=None, init=False, repr=False, compare=False)
    _qprops_val: tuple[tuple[int, int], ...] | None = field(default=None, init=False, repr=False, compare=False)
    _ui_summary_static: dict[str, Any] | None = field(default=None, init=False, repr=False, compare=False)
    _prop_ui_templates: tuple[tuple[MiotSpecProperty, dict[str, Any]], ...] | None = field(
        default=None, init=False, repr=False, compare=False
    )

    @property
    def device_type(self) -> str:
        """Short MIoT-Spec device type parsed from `urn` (e.g. `switch`, `outlet`, `curtain`)."""
        if self._device_type is not None:
            return self._device_type
        val = _short_urn_type(self.urn) if self.urn else ""
        object.__setattr__(self, "_device_type", val)
        return val

    @property
    def is_outlet(self) -> bool:
        """Return True when the device URN, model, or lowest primary service is an outlet/power strip."""
        if self._is_outlet is not None:
            return self._is_outlet
        ml = (self.model or "").strip().lower()
        if self.device_type in ("outlet", "powerstrip", "power-strip") or any(
            tok in ml for tok in (".plug.", ".outlet.", "powerstrip", "power-strip", "power_strip", "powerbar")
        ):
            object.__setattr__(self, "_is_outlet", True)
            return True
        svc_siids = [
            siid
            for (siid, _piid), prop in self.properties.items()
            if prop.service_type and prop.service_type not in _SKIP_SERVICE_TYPES
        ]
        if not svc_siids:
            object.__setattr__(self, "_is_outlet", False)
            return False
        min_siid = min(svc_siids)
        res = any(
            prop.service_type == "outlet"
            for (siid, _piid), prop in self.properties.items()
            if siid == min_siid
        )
        object.__setattr__(self, "_is_outlet", res)
        return res

    def _build_curtain_spec(
        self,
        target_siid: int,
        svc_props: list[MiotSpecProperty],
    ) -> MiotCurtainSpec:
        svc_type = svc_props[0].service_type
        motor_prop: MiotSpecProperty | None = None
        target_prop: MiotSpecProperty | None = None
        current_prop: MiotSpecProperty | None = None
        status_prop: MiotSpecProperty | None = None
        for p in svc_props:
            if p.prop_type == "motor-control" and motor_prop is None:
                motor_prop = p
            elif p.prop_type == "target-position" and target_prop is None:
                target_prop = p
            elif p.prop_type == "current-position" and current_prop is None:
                current_prop = p
            elif p.prop_type == "status" and status_prop is None:
                status_prop = p

        open_val, close_val, stop_val = (
            _resolve_motor_control_values(motor_prop.value_list)
            if motor_prop is not None
            else (1, 2, 0)
        )
        opening_val, closing_val, stopped_val = (
            _resolve_curtain_status_values(status_prop.value_list)
            if status_prop is not None
            else (1, 2, 0)
        )
        dev_class = (
            "window"
            if (svc_type == "window-opener" or self.device_type == "window-opener")
            else "curtain"
        )
        return MiotCurtainSpec(
            siid=target_siid,
            motor_control_piid=motor_prop.piid if motor_prop is not None else None,
            target_position_piid=target_prop.piid if target_prop is not None else None,
            current_position_piid=current_prop.piid if current_prop is not None else None,
            status_piid=status_prop.piid if status_prop is not None else None,
            open_val=open_val,
            close_val=close_val,
            stop_val=stop_val,
            opening_val=opening_val,
            closing_val=closing_val,
            stopped_val=stopped_val,
            device_class=dev_class,
        )

    def curtain_specs(self) -> tuple[MiotCurtainSpec, ...]:
        """Return normalized `MiotCurtainSpec` entries sorted by ascending `siid`."""
        if self._curtain_specs is not None:
            return self._curtain_specs
        by_siid: dict[int, list[MiotSpecProperty]] = {}
        for prop in self.properties.values():
            if prop.service_type in _CURTAIN_SERVICE_TYPES:
                by_siid.setdefault(prop.siid, []).append(prop)
        if not by_siid:
            object.__setattr__(self, "_curtain_specs", ())
            return ()
        with_primary = [
            siid
            for siid, plist in by_siid.items()
            if any(p.prop_type in _CURTAIN_PRIMARY_PROPS for p in plist)
        ]
        target_siids = sorted(with_primary) if with_primary else sorted(by_siid)
        res = tuple(
            self._build_curtain_spec(siid, sorted(by_siid[siid], key=lambda p: p.piid))
            for siid in target_siids
        )
        object.__setattr__(self, "_curtain_specs", res)
        return res

    def curtain_spec(self) -> MiotCurtainSpec | None:
        """Return normalized `MiotCurtainSpec` for the primary curtain/window-opener/motor service."""
        specs = self.curtain_specs()
        return specs[0] if specs else None

    def light_specs(self) -> tuple[MiotLightSpec, ...]:
        """Return normalized `MiotLightSpec` entries sorted by ascending `siid`."""
        if self._light_specs is not None:
            return self._light_specs
        by_siid: dict[int, list[MiotSpecProperty]] = {}
        for prop in self.properties.values():
            if prop.service_type == "light":
                by_siid.setdefault(prop.siid, []).append(prop)
        if not by_siid:
            object.__setattr__(self, "_light_specs", ())
            return ()
        multi = len(by_siid) > 1
        out: list[MiotLightSpec] = []
        for siid in sorted(by_siid):
            svc_props = sorted(by_siid[siid], key=lambda p: p.piid)
            on_prop: MiotSpecProperty | None = None
            bri_prop: MiotSpecProperty | None = None
            ct_prop: MiotSpecProperty | None = None
            color_prop: MiotSpecProperty | None = None
            mode_prop: MiotSpecProperty | None = None
            for p in svc_props:
                if p.prop_type == "on" and on_prop is None:
                    on_prop = p
                elif p.prop_type == "brightness" and bri_prop is None:
                    bri_prop = p
                elif p.prop_type == "color-temperature" and ct_prop is None:
                    ct_prop = p
                elif p.prop_type == "color" and p.entity_kind == "primary" and color_prop is None:
                    color_prop = p
                elif p.prop_type == "mode" and mode_prop is None:
                    mode_prop = p
            if on_prop is None and bri_prop is None and ct_prop is None and color_prop is None:
                continue

            bri_range = _parse_int_range(bri_prop, (1, 100), min_hi=1)
            ct_range = _parse_int_range(ct_prop, (2700, 6500))
            effects = mode_prop.value_list if mode_prop is not None else ()
            desc = _friendly_service_label("light", svc_props[0].service_desc, siid, multi)
            out.append(
                MiotLightSpec(
                    siid=siid,
                    on_piid=on_prop.piid if on_prop is not None else None,
                    brightness_piid=bri_prop.piid if bri_prop is not None else None,
                    color_temp_piid=ct_prop.piid if ct_prop is not None else None,
                    color_piid=color_prop.piid if color_prop is not None else None,
                    mode_piid=mode_prop.piid if mode_prop is not None else None,
                    brightness_range=bri_range,
                    color_temp_range=ct_range,
                    effects=effects,
                    description=desc,
                )
            )
        res = tuple(out)
        object.__setattr__(self, "_light_specs", res)
        return res

    def light_spec(self) -> MiotLightSpec | None:
        """Return normalized `MiotLightSpec` for the primary light service."""
        specs = self.light_specs()
        return specs[0] if specs else None

    def climate_specs(self) -> tuple[MiotClimateSpec, ...]:
        """Return normalized `MiotClimateSpec` entries sorted by ascending `siid`."""
        if self._climate_specs is not None:
            return self._climate_specs
        if not any(prop.service_type in _CLIMATE_SERVICE_TYPES for prop in self.properties.values()):
            object.__setattr__(self, "_climate_specs", ())
            return ()
        by_siid: dict[int, list[MiotSpecProperty]] = {}
        env_temps: list[MiotSpecProperty] = []
        fan_ctrls: list[MiotSpecProperty] = []
        for prop in sorted(self.properties.values(), key=lambda p: (p.siid, p.piid)):
            if prop.service_type in _CLIMATE_SERVICE_TYPES:
                by_siid.setdefault(prop.siid, []).append(prop)
            elif prop.service_type == "environment" and prop.prop_type == "temperature":
                env_temps.append(prop)
            elif prop.service_type == "fan-control" and prop.prop_type in ("fan-level", "soft-wind"):
                fan_ctrls.append(prop)

        multi = len(by_siid) > 1
        env_temp = env_temps[0] if env_temps else None
        fallback_fan = fan_ctrls[0] if (fan_ctrls and not multi) else None
        out: list[MiotClimateSpec] = []
        for siid in sorted(by_siid):
            svc_props = by_siid[siid]
            on_prop: MiotSpecProperty | None = None
            mode_prop: MiotSpecProperty | None = None
            target_prop: MiotSpecProperty | None = None
            temp_prop: MiotSpecProperty | None = None
            fan_prop: MiotSpecProperty | None = None
            for p in svc_props:
                if p.prop_type == "on" and on_prop is None:
                    on_prop = p
                elif p.prop_type == "mode" and mode_prop is None:
                    mode_prop = p
                elif p.prop_type == "target-temperature" and target_prop is None:
                    target_prop = p
                elif p.prop_type == "temperature" and temp_prop is None:
                    temp_prop = p
                elif p.prop_type in ("fan-level", "soft-wind") and fan_prop is None:
                    fan_prop = p
            if on_prop is None and mode_prop is None and target_prop is None:
                continue

            cur_temp = temp_prop or env_temp
            eff_fan = fan_prop or fallback_fan
            eff_fan_siid = eff_fan.siid if eff_fan is not None else None

            t_range: tuple[float, float, float] = (16.0, 32.0, 1.0)
            if target_prop is not None and target_prop.value_range is not None:
                lo, hi, step = target_prop.value_range
                if math.isfinite(lo) and math.isfinite(hi):
                    if lo > hi:
                        lo, hi = hi, lo
                    eff_step = step if (math.isfinite(step) and step > 0) else 1.0
                    t_range = (float(lo), float(hi), float(eff_step))

            hvac_modes_list: list[tuple[int, str]] = []
            seen_hvac: set[str] = set()
            if mode_prop is not None and mode_prop.value_list:
                for val, raw_lbl in mode_prop.value_list:
                    mapped = _map_climate_hvac_mode(raw_lbl)
                    if mapped is not None and mapped not in seen_hvac:
                        seen_hvac.add(mapped)
                        hvac_modes_list.append((val, mapped))

            fan_modes_list: list[tuple[int, str]] = []
            seen_fan: set[str] = set()
            if eff_fan is not None and eff_fan.value_list:
                for val, raw_lbl in eff_fan.value_list:
                    mapped_f = _map_climate_fan_mode(raw_lbl)
                    if mapped_f not in seen_fan:
                        seen_fan.add(mapped_f)
                        fan_modes_list.append((val, mapped_f))

            desc = _friendly_service_label(svc_props[0].service_type, svc_props[0].service_desc, siid, multi)
            out.append(
                MiotClimateSpec(
                    siid=siid,
                    on_piid=on_prop.piid if on_prop is not None else None,
                    mode_piid=mode_prop.piid if mode_prop is not None else None,
                    target_temp_piid=target_prop.piid if target_prop is not None else None,
                    current_temp_siid=cur_temp.siid if cur_temp is not None else None,
                    current_temp_piid=cur_temp.piid if cur_temp is not None else None,
                    fan_piid=eff_fan.piid if eff_fan is not None else None,
                    temp_range=t_range,
                    hvac_modes=tuple(hvac_modes_list),
                    fan_modes=tuple(fan_modes_list),
                    description=desc,
                    fan_siid=eff_fan_siid,
                )
            )
        res = tuple(out)
        object.__setattr__(self, "_climate_specs", res)
        return res

    def infer_category(self) -> str:
        """Infer BLE Mesh category (`switch`/`plug`/`light`/`cct_light`/`rgb_light`/`sensor`/`curtain`/`climate`)."""
        if self._category is not None:
            return self._category
        val = infer_category(model=self.model, urn=self.urn, spec=self)
        object.__setattr__(self, "_category", val)
        return val

    @property
    def category(self) -> str:
        """High-level BLE Mesh category inferred from this spec."""
        return self.infer_category()

    def get_property(self, siid: int, piid: int) -> MiotSpecProperty | None:
        return self.properties.get((siid, piid))

    def get_event(self, siid: int, eiid: int) -> MiotSpecEvent | None:
        return self.events.get((siid, eiid))

    def light_brightness_range(self) -> tuple[int, int]:
        if self._brightness_range is not None:
            return self._brightness_range
        lspec = self.light_spec()
        res = lspec.brightness_range if lspec is not None else _parse_int_range(self.get_property(2, 2), (1, 100), min_hi=1)
        object.__setattr__(self, "_brightness_range", res)
        return res

    def light_color_temp_range(self) -> tuple[int, int]:
        if self._color_temp_range is not None:
            return self._color_temp_range
        lspec = self.light_spec()
        res = lspec.color_temp_range if lspec is not None else _parse_int_range(self.get_property(2, 3), (2700, 6500))
        object.__setattr__(self, "_color_temp_range", res)
        return res

    def _ensure_ui_static(self) -> tuple[dict[str, Any], tuple[tuple[MiotSpecProperty, dict[str, Any]], ...]]:
        if self._ui_summary_static is not None and self._prop_ui_templates is not None:
            return self._ui_summary_static, self._prop_ui_templates
        static_out: dict[str, Any] = {
            "urn": self.urn,
            "model": self.model,
            "events": [
                {"siid": g.siid, "name": g.name, "types": list(g.event_types)}
                for g in self.event_groups
            ],
        }
        lspecs = self.light_specs()
        if lspecs:
            static_out["lights"] = [ls.to_ui_dict() for ls in lspecs]
        bri_prop = self.get_property(2, 2)
        if (bri_prop is not None and bri_prop.service_type == "light") or (
            lspecs and lspecs[0].brightness_piid is not None
        ):
            static_out["brightness_range"] = list(self.light_brightness_range())
        ct_prop = self.get_property(2, 3)
        if (ct_prop is not None and ct_prop.service_type == "light") or (
            lspecs and lspecs[0].color_temp_piid is not None
        ):
            static_out["color_temp_range"] = list(self.light_color_temp_range())
        cspecs = self.curtain_specs()
        if cspecs:
            static_out["curtains"] = [cs.to_ui_dict() for cs in cspecs]
            if self.device_type in _CURTAIN_SERVICE_TYPES or not self.switch_siids:
                static_out["curtain"] = cspecs[0].to_ui_dict()
        clspecs = self.climate_specs()
        if clspecs:
            static_out["climates"] = [cl.to_ui_dict() for cl in clspecs]
        prop_tpls = tuple((p, p._static_ui_dict()) for p in self.extended_properties)
        object.__setattr__(self, "_ui_summary_static", static_out)
        object.__setattr__(self, "_prop_ui_templates", prop_tpls)
        return static_out, prop_tpls

    def to_ui_summary(self, values: dict[tuple[int, int], object]) -> dict[str, Any]:
        static_out, prop_tpls = self._ensure_ui_static()
        props_out: list[dict[str, Any]] = []
        for prop, base_d in prop_tpls:
            item = dict(base_d)
            raw_val = values.get((prop.siid, prop.piid))
            val = prop.apply_scale(raw_val) if raw_val is not None else None
            item["value"] = val
            if prop.value_list and val is not None:
                item["value_label"] = prop.label_for_value(val)
            props_out.append(item)
        out: dict[str, Any] = {
            "urn": static_out["urn"],
            "model": static_out["model"],
            "props": props_out,
            "events": list(static_out["events"]),
        }
        if "lights" in static_out:
            out["lights"] = list(static_out["lights"])
        if "brightness_range" in static_out:
            out["brightness_range"] = list(static_out["brightness_range"])
        if "color_temp_range" in static_out:
            out["color_temp_range"] = list(static_out["color_temp_range"])
        if "curtains" in static_out:
            out["curtains"] = list(static_out["curtains"])
        if "curtain" in static_out:
            out["curtain"] = dict(static_out["curtain"])
        if "climates" in static_out:
            out["climates"] = list(static_out["climates"])
        return out
_BRAND_MAP: dict[str, str] = {
    "linp": "Linptech",
    "linptech": "Linptech",
    "yeelink": "Yeelight",
    "yeelight": "Yeelight",
    "yilai": "Yeelight",
    "lumi": "Aqara",
    "aqara": "Aqara",
    "ptx": "PTX",
    "090615": "PTX",
    "lemesh": "LeMesh",
    "leshi": "LeMesh",
    "zimi": "Zimi",
    "cuco": "Gosund",
    "gosund": "Gosund",
    "cgllc": "Qingping",
    "qingping": "Qingping",
    "miaomiaoce": "Miaomiaoce",
    "dooya": "Dooya",
    "opple": "Opple",
    "philips": "Philips",
    "nvc": "NVC",
    "nvcsmt": "NVC",
    "bull": "Bull",
    "giot": "GIOT",
    "babai": "Babai",
    "bymiot": "Bymiot",
    "lipro": "Lipro",
    "novo": "Novo",
    "aupu": "Aupu",
    "iot": "Qudian",
    "qudian": "Qudian",
    "zhimi": "Smartmi",
    "dmaker": "Dmaker",
    "dreame": "Dreame",
    "leshow": "Leshow",
    "isa": "ISA",
    "chuangmi": "Chuangmi",
    "switchbot": "SwitchBot",
    "bthome": "BTHome",
    "atc": "PVVX/ATC",
    "pvvx": "PVVX/ATC",
}
def infer_brand_manufacturer(model: str = "", *, protocol: str = "", is_group: bool = False) -> str:
    """Resolve display manufacturer from a MIoT model prefix or passive BLE protocol."""
    m = str(model or "").strip().lower()
    if m:
        head = m.split(".", 1)[0]
        if head in ("xiaomi", "mijia"):
            return "Xiaomi"
        if (brand := _BRAND_MAP.get(head)) is not None:
            return brand
        for sep_head in (m.split("_", 1)[0], m.split(" ", 1)[0]):
            if (brand := _BRAND_MAP.get(sep_head)) is not None:
                return brand
        if "atc1441" in m or "pvvx" in m:
            return "PVVX/ATC"
        if "bthome" in m:
            return "BTHome"
        if "switchbot" in m or m.startswith("wo"):
            return "SwitchBot"
        return "Xiaomi"
    proto = str(protocol or "").strip().lower()
    if proto in _BRAND_MAP:
        return _BRAND_MAP[proto]
    if proto in ("bthome_v2", "bthome"):
        return "BTHome"
    if proto in ("atc1441", "pvvx"):
        return "PVVX/ATC"
    if is_group:
        return "ESPHome Xiaomi Mesh"
    return "Xiaomi"
_OCCUPANCY_DEVICE_TYPES = frozenset({"occupancy-sensor", "motion-sensor"})
_OCCUPANCY_PROP_TYPES = frozenset({"occupancy-status", "motion-state", "illumination-and-motion"})
_OCCUPANCY_MODEL_TOKENS = (
    "occupy",
    "occupancy",
    "motion",
    ".sensor_occupy.",
    ".sensor_motion.",
    ".pir.",
    "mmwave",
    "presence",
)
def is_occupancy_sensor_device(
    *,
    model: str = "",
    urn: str = "",
    spec: MiotDeviceSpec | None = None,
) -> bool:
    """Return True only when MIoT model, URN, or spec explicitly indicates occupancy/motion."""
    eff_urn = urn or (spec.urn if spec is not None else "")
    eff_model = model or (spec.model if spec is not None else "")
    dt = _short_urn_type(eff_urn) if eff_urn else ""
    if dt in _OCCUPANCY_DEVICE_TYPES or "occupancy" in dt or "motion" in dt:
        return True
    ml = eff_model.strip().lower()
    if any(tok in ml for tok in _OCCUPANCY_MODEL_TOKENS):
        return True
    if spec is not None:
        for prop in spec.extended_properties:
            if prop.device_class in ("occupancy", "motion"):
                return True
            if prop.service_type in _OCCUPANCY_DEVICE_TYPES:
                return True
            if prop.prop_type in _OCCUPANCY_PROP_TYPES:
                return True
    return False
def infer_category(
    model: str = "",
    urn: str = "",
    spec: MiotDeviceSpec | None = None,
) -> str:
    """Infer high-level BLE Mesh category from MIoT model, URN, or compiled `MiotDeviceSpec`."""
    eff_urn = urn or (spec.urn if spec is not None else "")
    eff_model = model or (spec.model if spec is not None else "")
    dt = _short_urn_type(eff_urn) if eff_urn else ""
    ml = eff_model.strip().lower()

    if dt in _CURTAIN_SERVICE_TYPES or "curtain" in ml or "wopener" in ml or ".motor." in ml:
        return "curtain"
    if dt in _CLIMATE_SERVICE_TYPES or any(
        tok in ml for tok in (".airc.", ".aircondition.", ".airrtc.", ".heater.", ".bhf_light.")
    ):
        return "climate"
    if dt in ("outlet", "powerstrip", "power-strip") or any(
        tok in ml for tok in (".plug.", ".outlet.", "socket", "powerstrip", "power-strip", "power_strip", "powerbar")
    ):
        return "plug"
    if (
        dt in _SENSOR_DEVICE_TYPES
        or "sensor" in dt
        or "sensor" in ml
        or "occupy" in ml
        or "magnet" in ml
        or "motion" in ml
    ):
        return "sensor"
    if dt == "light" or any(tok in ml for tok in (".light.", ".lamp.", ".bulb.", ".ceiling.", ".downlight.")):
        if spec is not None:
            ls = spec.light_spec()
            if ls is not None:
                if ls.color_piid is not None:
                    return "rgb_light"
                return "cct_light" if ls.color_temp_piid is not None else "light"
            ct_p = spec.get_property(2, 3)
            if ct_p is not None and ct_p.service_type == "light" and ct_p.prop_type == "color-temperature":
                return "cct_light"
            bri_p = spec.get_property(2, 2)
            if bri_p is not None and bri_p.service_type == "light" and bri_p.prop_type == "brightness":
                return "light"
        if any(tok in ml for tok in ("mono", "dimmer", "spot")):
            return "light"
        return "cct_light"
    if spec is not None:
        if spec.is_outlet:
            return "plug"
        if not spec.switch_siids:
            if spec.curtain_specs():
                return "curtain"
            lspecs = spec.light_specs()
            if lspecs:
                if any(ls.color_piid is not None for ls in lspecs):
                    return "rgb_light"
                if any(ls.color_temp_piid is not None for ls in lspecs):
                    return "cct_light"
                return "light"
            if spec.climate_specs():
                return "climate"
            if any(p.service_type in ("occupancy-sensor", "motion-sensor") for p in spec.properties.values()):
                return "sensor"
    return "switch"
def _spec_light_query_props(spec: MiotDeviceSpec) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for ls in spec.light_specs():
        out.extend(
            (ls.siid, piid)
            for piid in (ls.on_piid, ls.brightness_piid, ls.color_temp_piid, ls.color_piid)
            if piid is not None
        )
    return out
