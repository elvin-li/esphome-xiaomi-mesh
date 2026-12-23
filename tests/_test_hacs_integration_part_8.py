from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_hacs_integration', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_load_split_part('_test_hacs_stubs_platforms', globals())

def _install_ha_stubs() -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Install minimal `homeassistant` and `voluptuous` modules into `sys.modules`."""
    saved: dict[str, Any] = {}
    store_backend: dict[str, dict[str, Any]] = {}

    def _reg(name: str, mod: types.ModuleType) -> types.ModuleType:
        if name not in saved:
            saved[name] = sys.modules.get(name)
        sys.modules[name] = mod
        return mod

    # voluptuous stub
    if "voluptuous" not in sys.modules:
        vol = types.ModuleType("voluptuous")

        class _Marker:
            def __init__(self, key: Any, default: Any = None) -> None:
                self.schema = key
                self.default = default

        class Schema:
            def __init__(self, schema: Any) -> None:
                self.schema = schema

            def __call__(self, data: Any) -> Any:
                return data

        vol.Schema = Schema  # type: ignore[attr-defined]
        vol.Required = _Marker  # type: ignore[attr-defined]
        vol.Optional = _Marker  # type: ignore[attr-defined]
        vol.In = lambda items: items  # type: ignore[attr-defined]
        vol.Invalid = ValueError  # type: ignore[attr-defined]
        _reg("voluptuous", vol)

    # homeassistant package hierarchy
    ha = _reg("homeassistant", types.ModuleType("homeassistant"))
    ha_const = _reg("homeassistant.const", types.ModuleType("homeassistant.const"))
    ha_const.EVENT_HOMEASSISTANT_STOP = "homeassistant_stop"  # type: ignore[attr-defined]
    ha_const.STATE_ON = "on"  # type: ignore[attr-defined]
    ha_const.STATE_OFF = "off"  # type: ignore[attr-defined]
    ha_const.STATE_UNKNOWN = "unknown"  # type: ignore[attr-defined]
    ha_const.STATE_UNAVAILABLE = "unavailable"  # type: ignore[attr-defined]
    ha_const.EntityCategory = SimpleNamespace(CONFIG="config", DIAGNOSTIC="diagnostic")  # type: ignore[attr-defined]
    ha_const.UnitOfLength = SimpleNamespace(METERS="m", CENTIMETERS="cm", MILLIMETERS="mm")  # type: ignore[attr-defined]
    ha_const.UnitOfRatio = SimpleNamespace(PARTS_PER_MILLION="ppm")  # type: ignore[attr-defined]
    ha_const.UnitOfTemperature = SimpleNamespace(CELSIUS="°C", FAHRENHEIT="°F", KELVIN="K")  # type: ignore[attr-defined]
    ha_const.UnitOfPressure = SimpleNamespace(HPA="hPa", PA="Pa", KPA="kPa", BAR="bar")  # type: ignore[attr-defined]
    ha_const.UnitOfElectricPotential = SimpleNamespace(VOLT="V", MILLIVOLT="mV")  # type: ignore[attr-defined]
    ha_const.UnitOfElectricCurrent = SimpleNamespace(AMPERE="A", MILLIAMPERE="mA")  # type: ignore[attr-defined]
    ha_const.UnitOfPower = SimpleNamespace(WATT="W", KILOWATT="kW")  # type: ignore[attr-defined]
    ha_const.UnitOfEnergy = SimpleNamespace(WATT_HOUR="Wh", KILO_WATT_HOUR="kWh")  # type: ignore[attr-defined]
    ha_const.UnitOfMass = SimpleNamespace(KILOGRAMS="kg", GRAMS="g")  # type: ignore[attr-defined]
    ha_const.UnitOfConductivity = SimpleNamespace(MICROSIEMENS_PER_CM="μS/cm")  # type: ignore[attr-defined]
    ha_const.UnitOfTime = SimpleNamespace(SECONDS="s", MINUTES="min", HOURS="h")  # type: ignore[attr-defined]
    ha_const.PERCENTAGE = "%"  # type: ignore[attr-defined]
    ha_const.LIGHT_LUX = "lx"  # type: ignore[attr-defined]
    ha_const.CONCENTRATION_MICROGRAMS_PER_CUBIC_METER = "μg/m³"  # type: ignore[attr-defined]
    ha_const.CONCENTRATION_MILLIGRAMS_PER_CUBIC_METER = "mg/m³"  # type: ignore[attr-defined]
    ha_const.CONCENTRATION_PARTS_PER_MILLION = "ppm"  # type: ignore[attr-defined]
    ha_const.ATTR_TEMPERATURE = "temperature"  # type: ignore[attr-defined]
    ha_const.CONF_DEVICE_ID = "device_id"  # type: ignore[attr-defined]
    ha_const.CONF_DOMAIN = "domain"  # type: ignore[attr-defined]
    ha_const.CONF_ENTITY_ID = "entity_id"  # type: ignore[attr-defined]
    ha_const.CONF_PLATFORM = "platform"  # type: ignore[attr-defined]
    ha_const.CONF_TYPE = "type"  # type: ignore[attr-defined]

    class Platform(StrEnum):
        BINARY_SENSOR = "binary_sensor"
        CLIMATE = "climate"
        COVER = "cover"
        EVENT = "event"
        LIGHT = "light"
        NUMBER = "number"
        SELECT = "select"
        SENSOR = "sensor"
        SWITCH = "switch"

    ha_const.Platform = Platform  # type: ignore[attr-defined]

    ha_exc = _reg("homeassistant.exceptions", types.ModuleType("homeassistant.exceptions"))

    class HomeAssistantError(Exception):
        pass

    class ConfigEntryError(HomeAssistantError):
        pass

    ha_exc.HomeAssistantError = HomeAssistantError  # type: ignore[attr-defined]
    ha_exc.ConfigEntryError = ConfigEntryError  # type: ignore[attr-defined]

    ha_core = _reg("homeassistant.core", types.ModuleType("homeassistant.core"))
    ha_core.HomeAssistant = object  # type: ignore[attr-defined]
    ha_core.Event = object  # type: ignore[attr-defined]
    ha_core.CALLBACK_TYPE = Any  # type: ignore[attr-defined]
    ha_core.EventStateChangedData = dict  # type: ignore[attr-defined]

    class HassJob:
        def __init__(self, target: Any, name: str = "") -> None:
            self.target = target
            self.name = name

    ha_core.HassJob = HassJob  # type: ignore[attr-defined]

    class ServiceCall:
        def __init__(self, domain: str, service: str, data: dict[str, Any] | None = None) -> None:
            self.domain = domain
            self.service = service
            self.data = dict(data or {})

    ha_core.ServiceCall = ServiceCall  # type: ignore[attr-defined]
    ha_core.callback = lambda fn: fn  # type: ignore[attr-defined]

    ha_ce = _reg("homeassistant.config_entries", types.ModuleType("homeassistant.config_entries"))

    class ConfigEntry:
        def __class_getitem__(cls, _item: Any) -> type:
            return cls

        def __init__(
            self,
            entry_id: str,
            data: dict[str, Any],
            options: dict[str, Any] | None = None,
            *,
            unique_id: str | None = None,
        ) -> None:
            self.entry_id = entry_id
            self.data = dict(data)
            self.options = dict(options or {})
            self.unique_id = unique_id
            self.runtime_data: Any = None
            self._unloads: list[Any] = []
            self._update_listeners: list[Any] = []

        def async_on_unload(self, fn: Any) -> None:
            self._unloads.append(fn)

        def add_update_listener(self, fn: Any) -> Any:
            self._update_listeners.append(fn)
            return lambda: None

    class ConfigFlow:
        hass: Any = None
        unique_id: str | None = None

        def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
            super().__init_subclass__(**kwargs)
            cls.DOMAIN = domain

        async def async_set_unique_id(self, unique_id: str | None = None, *, raise_on_progress: bool = True) -> Any:
            self.unique_id = unique_id
            return None

        def _abort_if_unique_id_configured(self, updates: dict[str, Any] | None = None) -> None:
            return None

        def async_abort(self, *, reason: str, description_placeholders: dict[str, str] | None = None) -> dict[str, Any]:
            res: dict[str, Any] = {"type": "abort", "reason": reason}
            if description_placeholders is not None:
                res["description_placeholders"] = description_placeholders
            return res

        def async_create_entry(
            self,
            *,
            title: str,
            data: dict[str, Any],
            description: str | None = None,
            description_placeholders: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            res: dict[str, Any] = {"type": "create_entry", "title": title, "data": data}
            if description is not None:
                res["description"] = description
            if description_placeholders is not None:
                res["description_placeholders"] = description_placeholders
            return res

        def async_update_reload_and_abort(
            self,
            entry: Any,
            *,
            data_updates: dict[str, Any] | None = None,
            options: dict[str, Any] | None = None,
            reason: str = "reconfigure_successful",
        ) -> dict[str, Any]:
            if data_updates:
                entry.data = {**entry.data, **data_updates}
            if options is not None:
                entry.options = dict(options)
            return {"type": "abort", "reason": reason, "entry": entry}

        def _get_reconfigure_entry(self) -> Any:
            return self.hass.config_entries.async_get_known_entry(getattr(self, "_reconfigure_entry_id", ""))

        def async_show_form(
            self,
            *,
            step_id: str,
            data_schema: Any = None,
            errors: dict[str, str] | None = None,
            description_placeholders: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
                "description_placeholders": description_placeholders or {},
            }

    class OptionsFlow:
        hass: Any = None
        handler: str = ""

        @property
        def config_entry(self) -> Any:
            return self.hass.config_entries.async_get_known_entry(self.handler)

        def async_show_menu(self, *, step_id: str, menu_options: list[str]) -> dict[str, Any]:
            return {"type": "menu", "step_id": step_id, "menu_options": list(menu_options)}

        def async_show_form(
            self,
            *,
            step_id: str,
            data_schema: Any = None,
            errors: dict[str, str] | None = None,
            description_placeholders: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
                "description_placeholders": description_placeholders or {},
            }

        def async_create_entry(
            self,
            *,
            title: str,
            data: dict[str, Any],
            description: str | None = None,
            description_placeholders: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            res: dict[str, Any] = {"type": "create_entry", "title": title, "data": data}
            if description is not None:
                res["description"] = description
            if description_placeholders is not None:
                res["description_placeholders"] = description_placeholders
            return res

        def async_update_reload_and_abort(
            self,
            entry: Any,
            *,
            data_updates: dict[str, Any] | None = None,
            options: dict[str, Any] | None = None,
            reason: str = "reconfigure_successful",
        ) -> dict[str, Any]:
            if data_updates:
                entry.data = {**entry.data, **data_updates}
            if options is not None:
                entry.options = dict(options)
            return {"type": "abort", "reason": reason, "entry": entry}

        def _get_reconfigure_entry(self) -> Any:
            return self.hass.config_entries.async_get_known_entry(getattr(self, "_reconfigure_entry_id", ""))

        def async_abort(self, *, reason: str, description_placeholders: dict[str, str] | None = None) -> dict[str, Any]:
            res: dict[str, Any] = {"type": "abort", "reason": reason}
            if description_placeholders is not None:
                res["description_placeholders"] = description_placeholders
            return res

    ha_ce.ConfigEntry = ConfigEntry  # type: ignore[attr-defined]
    ha_ce.ConfigFlow = ConfigFlow  # type: ignore[attr-defined]
    ha_ce.OptionsFlow = OptionsFlow  # type: ignore[attr-defined]
    ha_ce.ConfigFlowResult = dict  # type: ignore[attr-defined]
    ha.config_entries = ha_ce  # type: ignore[attr-defined]

    # homeassistant.helpers.*
    ha_helpers = _reg("homeassistant.helpers", types.ModuleType("homeassistant.helpers"))
    ha_dr = _reg("homeassistant.helpers.device_registry", types.ModuleType("homeassistant.helpers.device_registry"))

    class DeviceInfo(dict):
        pass

    class _FakeDevReg:
        def __init__(self) -> None:
            self.removed: list[str] = []
            self.devices: dict[str, Any] = {}
            self.updated: list[tuple[str, str | None]] = []

        def register(
            self,
            dev_id: str,
            *,
            identifiers: set[tuple[str, str]] | None = None,
            connections: set[tuple[str, str]] | None = None,
            name: str = "",
            area_id: str | None = None,
        ) -> Any:
            entry = SimpleNamespace(
                id=dev_id,
                identifiers=set(identifiers or ()),
                connections=set(connections or ()),
                name=name,
                name_by_user=None,
                area_id=area_id,
            )
            self.devices[dev_id] = entry
            return entry

        def async_get_device(
            self,
            *,
            identifiers: set[tuple[str, str]] | None = None,
            connections: set[tuple[str, str]] | None = None,
        ):
            if identifiers:
                for entry in self.devices.values():
                    if getattr(entry, "identifiers", set()) & identifiers:
                        return entry
                ident = next(iter(identifiers))
                return SimpleNamespace(
                    id=f"dev_{ident[1]}",
                    identifiers=identifiers,
                    connections=set(),
                    area_id=None,
                )
            if connections:
                low_conns = {(str(k), str(v).lower()) for k, v in connections}
                for entry in self.devices.values():
                    e_conns = {(str(k), str(v).lower()) for k, v in getattr(entry, "connections", ())}
                    if e_conns & low_conns:
                        return entry
            return None

        def async_update_device(self, dev_id: str, *, area_id: str | None = None) -> Any:
            entry = self.devices.get(dev_id)
            if entry is not None:
                entry.area_id = area_id
            self.updated.append((dev_id, area_id))
            return entry

        def async_remove_device(self, dev_id: str) -> None:
            self.removed.append(dev_id)
            self.devices.pop(dev_id, None)

    _fake_dr = _FakeDevReg()
    ha_dr.DeviceInfo = DeviceInfo  # type: ignore[attr-defined]
    ha_dr.DeviceEntry = object  # type: ignore[attr-defined]
    ha_dr.async_get = lambda _hass: _fake_dr  # type: ignore[attr-defined]
    ha_helpers.device_registry = ha_dr  # type: ignore[attr-defined]

    ha_ar = _reg("homeassistant.helpers.area_registry", types.ModuleType("homeassistant.helpers.area_registry"))

    class _FakeAreaReg:
        def __init__(self) -> None:
            self.areas: dict[str, Any] = {}

        def async_list_areas(self) -> list[Any]:
            return list(self.areas.values())

        def async_get_area(self, area_id: str) -> Any:
            return self.areas.get(area_id)

        def async_get_area_by_name(self, name: str) -> Any:
            low = name.strip().lower()
            for area in self.areas.values():
                if str(area.name).strip().lower() == low:
                    return area
            return None

        def async_get_or_create(self, name: str) -> Any:
            existing = self.async_get_area_by_name(name)
            if existing is not None:
                return existing
            aid = f"area_{len(self.areas) + 1}_{name.strip().lower().replace(' ', '_')}"
            entry = SimpleNamespace(id=aid, name=name.strip())
            self.areas[aid] = entry
            return entry

    _fake_ar = _FakeAreaReg()
    ha_ar.async_get = lambda _hass: _fake_ar  # type: ignore[attr-defined]
    ha_helpers.area_registry = ha_ar  # type: ignore[attr-defined]

    ha_ep = _reg("homeassistant.helpers.entity_platform", types.ModuleType("homeassistant.helpers.entity_platform"))
    ha_ep.AddEntitiesCallback = Any  # type: ignore[attr-defined]
    ha_ep.AddConfigEntryEntitiesCallback = Any  # type: ignore[attr-defined]
    ha_helpers.entity_platform = ha_ep  # type: ignore[attr-defined]

    ha_rs = _reg("homeassistant.helpers.restore_state", types.ModuleType("homeassistant.helpers.restore_state"))

    class RestoreEntity:
        _mock_last_state: Any = None

        async def async_added_to_hass(self) -> None:
            return None

        async def async_get_last_state(self) -> Any:
            return self._mock_last_state

        def async_on_remove(self, _fn: Any) -> None:
            return None

        def async_write_ha_state(self) -> None:
            return None

    _stored_states: dict[str, Any] = {}
    ha_rs.RestoreEntity = RestoreEntity  # type: ignore[attr-defined]
    ha_rs._stored_states = _stored_states  # type: ignore[attr-defined]
    ha_rs.async_get = lambda _hass: SimpleNamespace(  # type: ignore[attr-defined]
        async_get_stored_state=lambda eid: _stored_states.get(eid)
    )
    ha_helpers.restore_state = ha_rs  # type: ignore[attr-defined]

    ha_storage = _reg("homeassistant.helpers.storage", types.ModuleType("homeassistant.helpers.storage"))

    class Store:
        def __class_getitem__(cls, _item: Any) -> type:
            return cls

        def __init__(self, _hass: Any, _version: int, key: str) -> None:
            self.key = key

        async def async_load(self) -> Any:
            return store_backend.get(self.key)

        async def async_save(self, data: Any) -> None:
            store_backend[self.key] = data

        def async_delay_save(self, data_func: Any, delay: float = 0.0) -> None:
            del delay
            store_backend[self.key] = data_func()

        async def async_remove(self) -> None:
            store_backend.pop(self.key, None)

    ha_storage.Store = Store  # type: ignore[attr-defined]
    ha_helpers.storage = ha_storage  # type: ignore[attr-defined]

    ha_selector = _reg("homeassistant.helpers.selector", types.ModuleType("homeassistant.helpers.selector"))

    class _StubSelector:
        def __init__(self, config: Any = None) -> None:
            self.config = config

        def __call__(self, val: Any) -> Any:
            return val

    ha_selector.TextSelector = _StubSelector  # type: ignore[attr-defined]
    ha_selector.TextSelectorConfig = lambda **kw: SimpleNamespace(**kw)  # type: ignore[attr-defined]
    ha_selector.TextSelectorType = SimpleNamespace(PASSWORD="password", TEXT="text")  # type: ignore[attr-defined]
    ha_selector.SelectSelector = _StubSelector  # type: ignore[attr-defined]
    ha_selector.SelectSelectorConfig = lambda **kw: SimpleNamespace(**kw)  # type: ignore[attr-defined]
    ha_selector.SelectSelectorMode = SimpleNamespace(DROPDOWN="dropdown", LIST="list")  # type: ignore[attr-defined]
    ha_selector.SelectOptionDict = lambda **kw: dict(kw)  # type: ignore[attr-defined]
    ha_selector.ColorRGBSelector = _StubSelector  # type: ignore[attr-defined]
    ha_helpers.selector = ha_selector  # type: ignore[attr-defined]

    ha_ir = _reg("homeassistant.helpers.issue_registry", types.ModuleType("homeassistant.helpers.issue_registry"))
    ir_issues: dict[tuple[str, str], dict[str, Any]] = {}
    ha_ir.IssueSeverity = SimpleNamespace(WARNING="warning", ERROR="error", CRITICAL="critical")  # type: ignore[attr-defined]

    def _ir_create(_hass: Any, domain: str, issue_id: str, **kwargs: Any) -> None:
        ir_issues[(domain, issue_id)] = dict(kwargs)

    def _ir_delete(_hass: Any, domain: str, issue_id: str) -> None:
        ir_issues.pop((domain, issue_id), None)

    ha_ir.async_create_issue = _ir_create  # type: ignore[attr-defined]
    ha_ir.async_delete_issue = _ir_delete  # type: ignore[attr-defined]
    ha_ir._issues = ir_issues  # type: ignore[attr-defined]
    ha_helpers.issue_registry = ha_ir  # type: ignore[attr-defined]

    ha_cv_helper = _reg("homeassistant.helpers.config_validation", types.ModuleType("homeassistant.helpers.config_validation"))
    ha_cv_helper.entity_id_or_uuid = lambda v: str(v)  # type: ignore[attr-defined]
    ha_cv_helper.entity_ids_or_uuids = lambda v: [str(x) for x in (v if isinstance(v, (list, tuple)) else [v])]  # type: ignore[attr-defined]
    ha_cv_helper.config_entry_only_config_schema = lambda domain: (lambda cfg: cfg)  # type: ignore[attr-defined]
    ha_helpers.config_validation = ha_cv_helper  # type: ignore[attr-defined]

    _install_ha_entity_platform_stubs(locals())
    return saved, store_backend
