from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.miot_spec', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

def _spec_curtain_query_props(spec: MiotDeviceSpec) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for cs in spec.curtain_specs():
        added = False
        for piid in (cs.current_position_piid, cs.target_position_piid, cs.status_piid):
            if piid is not None:
                out.append((cs.siid, piid))
                added = True
        if not added:
            out.extend([(cs.siid, 3), (cs.siid, 2)])
    return out
def _spec_climate_query_props(spec: MiotDeviceSpec) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for cl in spec.climate_specs():
        out.extend(
            (cl.siid, piid)
            for piid in (cl.on_piid, cl.mode_piid, cl.target_temp_piid)
            if piid is not None
        )
        if cl.fan_piid is not None:
            out.append((cl.fan_siid if cl.fan_siid is not None else cl.siid, cl.fan_piid))
        if cl.current_temp_piid is not None:
            out.append((cl.current_temp_siid if cl.current_temp_siid is not None else cl.siid, cl.current_temp_piid))
    return out
def default_query_props(
    category: str,
    channels: int = 1,
    spec: MiotDeviceSpec | None = None,
) -> list[tuple[int, int]]:
    """Return ordered `(siid, piid)` properties to query for a device category and optional spec."""
    cat = str(category or "").strip().lower()
    ch = max(1, min(16, int(channels or 1)))
    key = (cat, ch)
    if spec is not None and spec._qprops_key == key and spec._qprops_val is not None:
        return list(spec._qprops_val)
    props: list[tuple[int, int]] = []
    if cat in ("light", "dimmer", "cct_light", "rgb_light"):
        if spec is not None and spec.light_specs():
            props.extend(_spec_light_query_props(spec))
        if not props:
            if cat in ("light", "dimmer"):
                props = [(2, 1), (2, 2)]
            elif cat == "rgb_light":
                props = [(2, 1), (2, 2), (2, 3), (2, 4)]
            else:
                props = [(2, 1), (2, 2), (2, 3)]
    elif cat == "sensor":
        props = [(2, 1)]
    elif cat == "curtain":
        if spec is not None and spec.curtain_specs():
            props.extend(_spec_curtain_query_props(spec))
        if not props:
            props = [(2, 3), (2, 2)]
    elif cat == "climate":
        if spec is not None and spec.climate_specs():
            props.extend(_spec_climate_query_props(spec))
        if not props:
            props = [(2, 1), (2, 2), (2, 4)]
    else:
        if spec is not None and spec.switch_siids:
            props = [(siid, 1) for siid in spec.switch_siids]
        else:
            props = [(2 + i, 1) for i in range(ch)]

    if spec is not None:
        seen = set(props)
        extra_groups = [
            _spec_light_query_props(spec) if cat not in ("light", "dimmer", "cct_light", "rgb_light") else (),
            _spec_curtain_query_props(spec) if cat != "curtain" else (),
            _spec_climate_query_props(spec) if cat != "climate" else (),
            spec.queryable_extended_props,
        ]
        for group in extra_groups:
            for item in group:
                if item not in seen:
                    seen.add(item)
                    props.append(item)
        object.__setattr__(spec, "_qprops_key", key)
        object.__setattr__(spec, "_qprops_val", tuple(props))
    return props
def query_props_for_device(dev: Any) -> list[tuple[int, int]]:
    """Return ordered `(siid, piid)` query properties for a `MeshDevice`."""
    props = default_query_props(
        getattr(dev, "category", "switch"),
        getattr(dev, "ele_num", 1),
        spec=getattr(dev, "spec", None),
    )
    seen = set(props)
    if getattr(dev, "category", "") == "climate":
        for pair in ((2, 1), (2, 2), (2, 4)):
            if pair not in seen:
                seen.add(pair)
                props.append(pair)
    switch_siids_fn = getattr(dev, "switch_siids", None)
    if callable(switch_siids_fn) and getattr(dev, "category", "switch") in ("switch", "plug"):
        for siid in switch_siids_fn():
            pair = (siid, 1)
            if pair not in seen:
                seen.add(pair)
                props.append(pair)
    return props
def _classify_property(
    *,
    stype: str,
    ptype: str,
    piid: int,
    fmt: str,
    readable: bool,
    writable: bool,
    notifiable: bool,
    value_list: tuple[tuple[int, str], ...],
    value_range: tuple[float, float, float] | None,
    raw_unit: str = "",
    scale: float = 1.0,
) -> str:
    # Primary entities handled directly by core switch/light/cover/climate/binary_sensor platforms
    if stype in ("switch", "outlet") and ptype == "on" and piid == 1:
        return "primary"
    if stype == "light" and (
        ptype in _LIGHT_PRIMARY_PROPS
        or (ptype == "color" and raw_unit.strip().lower() == "rgb")
    ):
        return "primary"
    if stype in ("occupancy-sensor", "motion-sensor") and piid == 1 and "status" in ptype:
        return "primary"
    if stype in _CURTAIN_SERVICE_TYPES and ptype in _CURTAIN_PRIMARY_PROPS:
        return "primary"
    if stype in _CLIMATE_SERVICE_TYPES and ptype in _CLIMATE_PRIMARY_PROPS:
        return "primary"

    if stype in _SKIP_SERVICE_TYPES or ptype in _SKIP_PROP_TYPES or ptype.startswith("remoteadr"):
        return ""
    if not (readable or writable or notifiable):
        return ""
    if fmt == "string":
        return ""

    if writable:
        # Filter write-only command/action properties (no read/notify state feedback)
        if not (readable or notifiable):
            return ""
        if fmt == "bool":
            return "switch"
        if len(value_list) >= 2:
            return "select"
        if value_range is not None and fmt in _NUMERIC_FORMATS:
            lo, hi, _step = value_range
            eff_scale = scale if (math.isfinite(scale) and scale > 0.0) else 1.0
            if hi > lo and (hi - lo) * eff_scale <= _MAX_NUMERIC_SPAN:
                return "number"
        return ""

    # Read-only or notify-only telemetry
    if readable or notifiable:
        if fmt == "bool":
            return "binary_sensor"
        if len(value_list) >= 2:
            return "sensor"
        if fmt in _NUMERIC_FORMATS:
            if value_range is not None and (value_range[1] - value_range[0]) > 1_000_000:
                return ""
            return "sensor"
    return ""
_CompiledSpecCore = tuple[
    tuple[int, ...],
    Mapping[tuple[int, int], MiotSpecProperty],
    tuple[MiotSpecProperty, ...],
    Mapping[tuple[int, int], MiotSpecEvent],
    tuple[MiotEventGroup, ...],
    tuple[tuple[int, int], ...],
]
def _compile_spec_core(
    compact: dict[str, Any],
    *,
    vl_pool: dict[tuple[tuple[int, str], ...], tuple[tuple[int, str], ...]] | None = None,
    vr_pool: dict[tuple[float, float, float], tuple[float, float, float]] | None = None,
) -> _CompiledSpecCore:
    if "services" in compact and "s" not in compact:
        compact = compact_raw_spec(compact)

    raw_svcs = compact.get("s") or []
    type_counts: dict[str, int] = {}
    for s in raw_svcs:
        st = str(s.get("t") or "").strip().lower()
        type_counts[st] = type_counts.get(st, 0) + 1

    switch_siids: list[int] = []
    props_map: dict[tuple[int, int], MiotSpecProperty] = {}
    ext_props: list[MiotSpecProperty] = []
    events_map: dict[tuple[int, int], MiotSpecEvent] = {}
    event_groups: list[MiotEventGroup] = []
    queryable_ext: list[tuple[int, int]] = []

    for s in raw_svcs:
        siid = int(s.get("i") or 0)
        stype = str(s.get("t") or "").strip().lower()
        sdesc = _norm_desc(s.get("d"), clean=True)
        if siid <= 0 or not stype:
            continue
        multi = type_counts.get(stype, 0) > 1
        svc_label = _friendly_service_label(stype, sdesc, siid, multi)
        intern_sdesc = sys.intern(sdesc) if sdesc else ""

        for p in s.get("p") or []:
            piid = int(p.get("i") or 0)
            ptype = str(p.get("t") or "").strip().lower()
            pdesc = _norm_desc(p.get("d"), clean=True)
            fmt = str(p.get("f") or "").strip().lower()
            acc = str(p.get("a") or "").lower()
            if piid <= 0 or not ptype:
                continue
            readable = "r" in acc
            writable = "w" in acc
            notifiable = "n" in acc
            vl = _clean_value_list(p.get("vl"))
            if vl and vl_pool is not None:
                vl = vl_pool.setdefault(vl, vl)
            vr_raw = p.get("vr")
            vr: tuple[float, float, float] | None = None
            if isinstance(vr_raw, (list, tuple)) and len(vr_raw) >= 2:
                try:
                    lo = float(vr_raw[0])
                    hi = float(vr_raw[1])
                    raw_step = float(vr_raw[2]) if len(vr_raw) >= 3 else 1.0
                    if math.isfinite(lo) and math.isfinite(hi):
                        if lo > hi:
                            lo, hi = hi, lo
                        step = raw_step if (math.isfinite(raw_step) and raw_step > 0) else 1.0
                        vr = (lo, hi, step)
                        if vr_pool is not None:
                            vr = vr_pool.setdefault(vr, vr)
                except (ValueError, TypeError):
                    vr = None

            if stype in ("switch", "outlet") and ptype == "on" and piid == 1 and writable:
                switch_siids.append(siid)

            raw_unit_str = str(p.get("u") or "")
            q16_power = _is_q16_power_protect(stype, ptype, fmt, raw_unit_str, vr)
            scale = 1.0
            raw_k = p.get("k")
            if isinstance(raw_k, (int, float)) and not isinstance(raw_k, bool):
                fk = float(raw_k)
                if math.isfinite(fk) and fk > 0.0:
                    scale = fk
            if scale == 1.0:
                scale = _infer_prop_scale(ptype, fmt, raw_unit_str, p.get("comment"), vr, stype=stype)
            if q16_power and vr is not None and vr[2] < 65536.0:
                vr = (vr[0], vr[1], 65536.0)
                if vr_pool is not None:
                    vr = vr_pool.setdefault(vr, vr)

            kind = _classify_property(
                stype=stype,
                ptype=ptype,
                piid=piid,
                fmt=fmt,
                readable=readable,
                writable=writable,
                notifiable=notifiable,
                value_list=vl,
                value_range=vr,
                raw_unit=raw_unit_str,
                scale=scale,
            )

            mapped_unit, dc = _map_unit_and_class("watt" if q16_power else p.get("u"), ptype, kind, bool(vl))
            if q16_power:
                mapped_unit = "W"
                dc = "power"
            binary_dc = _infer_binary_device_class(stype, ptype) if kind == "binary_sensor" else ""

            state_class = ""
            if kind == "sensor" and not vl and fmt in _NUMERIC_FORMATS and dc not in ("enum", "date", "timestamp"):
                if dc == "energy" or ptype in _TOTAL_INCREASING_PROPS:
                    state_class = "total_increasing"
                else:
                    state_class = "measurement"

            precision: int | None = None
            if q16_power:
                precision = 0
            else:
                if kind in ("sensor", "number") and not vl and vr is not None:
                    precision = _step_precision(vr[2], ptype)
                if scale != 1.0 and kind == "sensor":
                    scale_dec = 2 if scale >= 0.01 else 3
                    precision = max(precision or 0, scale_dec)

            disp_vr = (
                (vr[0] * scale, vr[1] * scale, vr[2] * scale)
                if (vr is not None and scale != 1.0)
                else vr
            )
            number_mode = _infer_number_mode(disp_vr) if kind == "number" else ""
            entity_cat = _infer_entity_category(
                stype=stype,
                ptype=ptype,
                kind=kind,
                writable=writable,
                dc=dc,
                binary_dc=binary_dc,
            )
            icon = _infer_icon(stype, ptype, dc, binary_dc)
            name = _friendly_prop_name(stype, sdesc, ptype, pdesc, siid, multi)

            prop = MiotSpecProperty(
                siid=siid,
                piid=piid,
                service_type=sys.intern(stype),
                service_desc=intern_sdesc,
                prop_type=sys.intern(ptype),
                fmt=sys.intern(fmt),
                readable=readable,
                writable=writable,
                unit=sys.intern(mapped_unit),
                device_class=sys.intern(dc) if dc is not None else None,
                value_list=vl,
                value_range=vr,
                entity_kind=sys.intern(kind),
                name=name,
                is_config=(entity_cat == "config"),
                state_class=sys.intern(state_class),
                entity_category=sys.intern(entity_cat),
                icon=sys.intern(icon),
                suggested_display_precision=precision,
                number_mode=sys.intern(number_mode),
                binary_device_class=sys.intern(binary_dc),
                scale=scale,
            )
            props_map[(siid, piid)] = prop
            if kind and kind != "primary" and len(ext_props) < _MAX_EXTENDED_PROPS:
                ext_props.append(prop)
                if readable and len(queryable_ext) < 10 and (
                    stype == "indicator-light"
                    or ptype in ("mode", "default-power-on-state", "night-mode", "relay-lock", "sensitivity", "no-one-determine-time")
                ):
                    queryable_ext.append((siid, piid))

        # Parse events on this service (skip internal-only services)
        if stype not in _SKIP_SERVICE_TYPES:
            svc_evts: list[MiotSpecEvent] = []
            seen_slugs: set[str] = set()
            slugs_ordered: list[str] = []
            group_dc = ""
            for e in s.get("e") or []:
                eiid = int(e.get("i") or 0)
                etype = str(e.get("t") or "").strip().lower()
                edesc = _norm_desc(e.get("d"), clean=True)
                if eiid <= 0 or not etype or _PLACEHOLDER_DESC_RE.fullmatch(etype):
                    continue
                if etype in ("key-enter-learn-mode", "exit-learn-mode", "bound-keys-changed", "learn-success", "study-status"):
                    continue
                slug = _normalize_event_slug(etype)
                if slug in seen_slugs:
                    slug = f"{slug}_{eiid}"
                seen_slugs.add(slug)
                slugs_ordered.append(slug)

                raw_args = e.get("arg") or e.get("arguments") or ()
                arg_piids: list[int] = []
                if isinstance(raw_args, (list, tuple)):
                    for arg in raw_args:
                        try:
                            aid = int(arg["piid"] if isinstance(arg, dict) else arg)
                            if aid > 0:
                                arg_piids.append(aid)
                        except (ValueError, TypeError, KeyError):
                            continue
                ev_dc = _infer_event_device_class(stype, etype)
                if ev_dc and not group_dc:
                    group_dc = ev_dc

                ev_obj = MiotSpecEvent(
                    siid=siid,
                    eiid=eiid,
                    service_type=sys.intern(stype),
                    slug=sys.intern(slug),
                    name=f"{svc_label}: {edesc or etype}",
                    arguments=tuple(arg_piids),
                    event_device_class=sys.intern(ev_dc),
                )
                events_map[(siid, eiid)] = ev_obj
                svc_evts.append(ev_obj)
            if svc_evts:
                grp_name = svc_label if "button" in svc_label.lower() or "sensor" in svc_label.lower() else f"{svc_label} Event"
                event_groups.append(
                    MiotEventGroup(
                        siid=siid,
                        service_type=sys.intern(stype),
                        name=grp_name,
                        events=tuple(svc_evts),
                        event_types=tuple(slugs_ordered),
                        device_class=sys.intern(group_dc),
                    )
                )

    return (
        tuple(sorted(set(switch_siids))),
        MappingProxyType(props_map),
        tuple(ext_props),
        MappingProxyType(events_map),
        tuple(event_groups),
        tuple(queryable_ext),
    )
def build_device_spec(compact: dict[str, Any], *, urn: str = "", model: str = "") -> MiotDeviceSpec:
    """Compile a compact (or raw `miot-spec.org`) spec dict into a `MiotDeviceSpec`."""
    switch_siids, props_map, ext_props, events_map, event_groups, queryable_ext = _compile_spec_core(compact)
    return MiotDeviceSpec(
        urn=urn,
        model=model,
        switch_siids=switch_siids,
        properties=props_map,
        extended_properties=ext_props,
        events=events_map,
        event_groups=event_groups,
        queryable_extended_props=queryable_ext,
    )
_MAX_COMPILED_SPECS = 128
_MAX_DECODED_TEMPLATES = 32
_MAX_MISSING_MODELS = 1024
_EMPTY_STR_MAP: Mapping[str, str] = MappingProxyType({})
_EMPTY_INT_MAP: Mapping[str, int] = MappingProxyType({})
_MAX_POOLED_TEMPLATES = 128
_MAX_VL_POOL = 256
_MAX_VR_POOL = 256
_CATALOG_LOCK = threading.Lock()
_POOLED_TEMPLATES: dict[str, _CompiledSpecCore] = {}
_VL_POOL: dict[tuple[tuple[int, str], ...], tuple[tuple[int, str], ...]] = {}
_VR_POOL: dict[tuple[float, float, float], tuple[float, float, float]] = {}
class _NativeBundledUrnMapping(Mapping[str, int]):
    """Zero-allocation mapping over bundled MIoT template URNs stored in Rust `.rodata`."""

    __slots__ = ("_bound", "_urn_cache")

    def __init__(self, *, bind: bool = False) -> None:
        self._bound = bind
        self._urn_cache: dict[str, int] | None = None

    def _map(self) -> dict[str, int]:
        if not self._bound:
            return {}
        if self._urn_cache is None:
            self._urn_cache = dict(_CATALOG_BUNDLED_URNS())
        return self._urn_cache

    def __getitem__(self, key: str) -> int:
        if self._bound and _CATALOG_HAS_TEMPLATE(key):
            return self._map().get(key, 0)
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        if self._bound and _CATALOG_HAS_TEMPLATE(key):
            return self._map().get(key, 0)
        return default

    def __contains__(self, key: object) -> bool:
        return bool(
            self._bound
            and isinstance(key, str)
            and _CATALOG_HAS_TEMPLATE(key)
        )

    def __iter__(self) -> Iterator[str]:
        return iter(self._map())

    def __len__(self) -> int:
        if not self._bound:
            return 0
        return int(_CATALOG_COUNTS()["bundled_specs"])
class _CatalogModelMapping(Mapping[str, str]):
    """Zero-Python-heap lookup over Rust `.rodata` catalog models plus dynamic overrides."""

    __slots__ = ("_bound", "_extra")

    def __init__(self, extra: dict[str, str] | None = None) -> None:
        self._bound = False
        self._extra: dict[str, str] = extra if extra is not None else {}

    def _bind_catalog(self) -> None:
        self._bound = True

    def __getitem__(self, key: str) -> str:
        if key in self._extra:
            return self._extra[key]
        if self._bound:
            val = _CATALOG_LOOKUP_MODEL_URN(key)
            if val is not None:
                return val
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        if key in self._extra:
            return self._extra[key]
        if self._bound:
            val = _CATALOG_LOOKUP_MODEL_URN(key)
            if val is not None:
                return val
        return default

    def __contains__(self, key: object) -> bool:
        if key in self._extra:
            return True
        return bool(
            self._bound
            and isinstance(key, str)
            and _CATALOG_LOOKUP_MODEL_URN(key) is not None
        )

    def __iter__(self) -> Iterator[str]:
        if self._bound:
            models = _CATALOG_ALL_MODELS()
            yield from models
        if self._extra:
            for k in self._extra:
                if not (self._bound and _CATALOG_LOOKUP_MODEL_URN(k) is not None):
                    yield k

    def __len__(self) -> int:
        base = int(_CATALOG_COUNTS()["total_models"]) if self._bound else 0
        if not self._extra:
            return base
        extra_only = sum(
            1
            for k in self._extra
            if not (self._bound and _CATALOG_LOOKUP_MODEL_URN(k) is not None)
        )
        return base + extra_only

    def __setitem__(self, key: str, value: str) -> None:
        self._extra[key] = value

    def setdefault(self, key: str, default: str = "") -> str:
        if key in self._extra:
            return self._extra[key]
        if self._bound:
            val = _CATALOG_LOOKUP_MODEL_URN(key)
            if val is not None:
                return val
        self._extra[key] = default
        return default
_REMOTE_INDEX_RETRY_BACKOFF_S = 300.0
