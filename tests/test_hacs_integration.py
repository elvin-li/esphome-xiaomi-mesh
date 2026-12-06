"""Import and runtime smoke tests for the native HACS Home Assistant integration.

Uses lightweight stdlib stubs for `homeassistant` and `voluptuous` so CI catches
broken imports (e.g. `Invalid handler specified`), ConfigFlow/OptionsFlow errors,
`Store` serialization/restoration bugs, and entity platform regressions even
without installing full Home Assistant Core.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import sys
import time
import types
import unittest
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import SimpleNamespace
from typing import Any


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

    class Platform(StrEnum):
        BINARY_SENSOR = "binary_sensor"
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

    ha_exc.HomeAssistantError = HomeAssistantError  # type: ignore[attr-defined]

    ha_core = _reg("homeassistant.core", types.ModuleType("homeassistant.core"))
    ha_core.HomeAssistant = object  # type: ignore[attr-defined]
    ha_core.Event = object  # type: ignore[attr-defined]
    ha_core.callback = lambda fn: fn  # type: ignore[attr-defined]

    ha_ce = _reg("homeassistant.config_entries", types.ModuleType("homeassistant.config_entries"))

    class ConfigEntry:
        def __class_getitem__(cls, _item: Any) -> type:
            return cls

        def __init__(self, entry_id: str, data: dict[str, Any], options: dict[str, Any] | None = None) -> None:
            self.entry_id = entry_id
            self.data = dict(data)
            self.options = dict(options or {})
            self.runtime_data: Any = None
            self._unloads: list[Any] = []
            self._update_listeners: list[Any] = []

        def async_on_unload(self, fn: Any) -> None:
            self._unloads.append(fn)

        def add_update_listener(self, fn: Any) -> Any:
            self._update_listeners.append(fn)
            return lambda: None

    class ConfigFlow:
        def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
            super().__init_subclass__(**kwargs)
            cls.DOMAIN = domain

        def async_create_entry(self, *, title: str, data: dict[str, Any]) -> dict[str, Any]:
            return {"type": "create_entry", "title": title, "data": data}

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

        def async_create_entry(self, *, title: str, data: dict[str, Any]) -> dict[str, Any]:
            return {"type": "create_entry", "title": title, "data": data}

        def async_abort(self, *, reason: str) -> dict[str, Any]:
            return {"type": "abort", "reason": reason}

    ha_ce.ConfigEntry = ConfigEntry  # type: ignore[attr-defined]
    ha_ce.ConfigFlow = ConfigFlow  # type: ignore[attr-defined]
    ha_ce.OptionsFlow = OptionsFlow  # type: ignore[attr-defined]
    ha.config_entries = ha_ce  # type: ignore[attr-defined]

    # homeassistant.helpers.*
    ha_helpers = _reg("homeassistant.helpers", types.ModuleType("homeassistant.helpers"))
    ha_dr = _reg("homeassistant.helpers.device_registry", types.ModuleType("homeassistant.helpers.device_registry"))

    class DeviceInfo(dict):
        pass

    class _FakeDevReg:
        def __init__(self) -> None:
            self.removed: list[str] = []

        def async_get_device(self, *, identifiers: set[tuple[str, str]]):
            ident = next(iter(identifiers))
            return SimpleNamespace(id=f"dev_{ident[1]}", identifiers=identifiers)

        def async_remove_device(self, dev_id: str) -> None:
            self.removed.append(dev_id)

    _fake_dr = _FakeDevReg()
    ha_dr.DeviceInfo = DeviceInfo  # type: ignore[attr-defined]
    ha_dr.DeviceEntry = object  # type: ignore[attr-defined]
    ha_dr.async_get = lambda _hass: _fake_dr  # type: ignore[attr-defined]
    ha_helpers.device_registry = ha_dr  # type: ignore[attr-defined]

    ha_ep = _reg("homeassistant.helpers.entity_platform", types.ModuleType("homeassistant.helpers.entity_platform"))
    ha_ep.AddEntitiesCallback = Any  # type: ignore[attr-defined]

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

    ha_rs.RestoreEntity = RestoreEntity  # type: ignore[attr-defined]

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
    ha_helpers.selector = ha_selector  # type: ignore[attr-defined]

    ha_loader = _reg("homeassistant.loader", types.ModuleType("homeassistant.loader"))

    async def _async_get_integration(_hass: Any, _domain: str) -> Any:
        return SimpleNamespace(version="0.7.0")

    ha_loader.async_get_integration = _async_get_integration  # type: ignore[attr-defined]

    # homeassistant.components.*
    ha_comp = _reg("homeassistant.components", types.ModuleType("homeassistant.components"))
    ha_bt = _reg("homeassistant.components.bluetooth", types.ModuleType("homeassistant.components.bluetooth"))
    ha_bt.BluetoothServiceInfoBleak = object  # type: ignore[attr-defined]
    ha_bt.BluetoothChange = object  # type: ignore[attr-defined]
    ha_bt.BluetoothCallbackMatcher = lambda **kw: kw  # type: ignore[attr-defined]
    ha_bt.BluetoothScanningMode = SimpleNamespace(PASSIVE="passive")  # type: ignore[attr-defined]
    ha_bt.async_register_callback = lambda _hass, _cb, _m, _mode: (lambda: None)  # type: ignore[attr-defined]
    ha_bt.async_register_advertisement_callback = lambda _hass, _cb, _addr: (lambda: None)  # type: ignore[attr-defined]
    ha_bt.async_discovered_service_info = lambda _hass, connectable=True: ()  # type: ignore[attr-defined]
    ha_bt.async_scanner_count = lambda _hass, connectable=True: 1  # type: ignore[attr-defined]
    ha_bt.async_ble_device_from_address = lambda _hass, _mac, connectable=True: None  # type: ignore[attr-defined]
    ha_comp.bluetooth = ha_bt  # type: ignore[attr-defined]

    class _FakeBleakClient:
        pass

    bleak_mod = _reg("bleak", types.ModuleType("bleak"))
    bleak_mod.BleakClient = _FakeBleakClient  # type: ignore[attr-defined]

    brc_mod = _reg("bleak_retry_connector", types.ModuleType("bleak_retry_connector"))

    async def _default_establish_connection(_cls: Any, ble_dev: Any, _name: str, disconnected_callback: Any = None):
        raise RuntimeError(f"no stub BLE connection configured for {ble_dev}")

    brc_mod.establish_connection = _default_establish_connection  # type: ignore[attr-defined]

    class _BaseEntity:
        def async_on_remove(self, _fn: Any) -> None:
            return None

        def async_write_ha_state(self) -> None:
            return None

    ha_sw = _reg("homeassistant.components.switch", types.ModuleType("homeassistant.components.switch"))
    ha_sw.SwitchDeviceClass = SimpleNamespace(OUTLET="outlet", SWITCH="switch")  # type: ignore[attr-defined]
    ha_sw.SwitchEntity = _BaseEntity  # type: ignore[attr-defined]

    ha_lt = _reg("homeassistant.components.light", types.ModuleType("homeassistant.components.light"))
    ha_lt.ATTR_BRIGHTNESS = "brightness"  # type: ignore[attr-defined]
    ha_lt.ATTR_COLOR_TEMP_KELVIN = "color_temp_kelvin"  # type: ignore[attr-defined]
    ha_lt.ColorMode = SimpleNamespace(COLOR_TEMP="color_temp", BRIGHTNESS="brightness")  # type: ignore[attr-defined]
    ha_lt.LightEntity = _BaseEntity  # type: ignore[attr-defined]

    ha_sn = _reg("homeassistant.components.sensor", types.ModuleType("homeassistant.components.sensor"))
    ha_sn.SensorDeviceClass = SimpleNamespace(
        TEMPERATURE="temperature",
        HUMIDITY="humidity",
        BATTERY="battery",
        ILLUMINANCE="illuminance",
        DURATION="duration",
        DISTANCE="distance",
        POWER="power",
        VOLTAGE="voltage",
        ENERGY="energy",
        CURRENT="current",
        ENUM="enum",
    )  # type: ignore[attr-defined]
    ha_sn.SensorStateClass = SimpleNamespace(
        MEASUREMENT="measurement",
        TOTAL_INCREASING="total_increasing",
    )  # type: ignore[attr-defined]
    @dataclass(frozen=True)
    class SensorEntityDescription:
        key: str
        translation_key: str | None = None
        device_class: Any = None
        native_unit_of_measurement: str | None = None
        state_class: Any = None

    ha_sn.SensorEntityDescription = SensorEntityDescription  # type: ignore[attr-defined]
    ha_sn.SensorEntity = _BaseEntity  # type: ignore[attr-defined]

    ha_bs = _reg("homeassistant.components.binary_sensor", types.ModuleType("homeassistant.components.binary_sensor"))
    ha_bs.BinarySensorDeviceClass = SimpleNamespace(
        OCCUPANCY="occupancy",
        DOOR="door",
        LIGHT="light",
        MOISTURE="moisture",
        SMOKE="smoke",
        GAS="gas",
    )  # type: ignore[attr-defined]

    @dataclass(frozen=True)
    class BinarySensorEntityDescription:
        key: str
        translation_key: str | None = None
        device_class: Any = None

    ha_bs.BinarySensorEntityDescription = BinarySensorEntityDescription  # type: ignore[attr-defined]
    ha_bs.BinarySensorEntity = _BaseEntity  # type: ignore[attr-defined]

    ha_sel = _reg("homeassistant.components.select", types.ModuleType("homeassistant.components.select"))
    ha_sel.SelectEntity = _BaseEntity  # type: ignore[attr-defined]

    ha_num = _reg("homeassistant.components.number", types.ModuleType("homeassistant.components.number"))
    ha_num.NumberEntity = _BaseEntity  # type: ignore[attr-defined]
    ha_num.NumberDeviceClass = SimpleNamespace(
        DURATION="duration",
        DISTANCE="distance",
        TEMPERATURE="temperature",
        ILLUMINANCE="illuminance",
        POWER="power",
        VOLTAGE="voltage",
        CURRENT="current",
        ENERGY="energy",
        BATTERY="battery",
        HUMIDITY="humidity",
    )  # type: ignore[attr-defined]
    ha_num.NumberMode = SimpleNamespace(AUTO="auto", BOX="box", SLIDER="slider")  # type: ignore[attr-defined]

    ha_diag = _reg("homeassistant.components.diagnostics", types.ModuleType("homeassistant.components.diagnostics"))
    ha_diag.REDACTED = "**REDACTED**"  # type: ignore[attr-defined]

    def _stub_redact(data: Any, to_redact: Any) -> Any:
        if isinstance(data, dict):
            return {
                k: ("**REDACTED**" if (k in to_redact and v not in (None, "", [], {})) else _stub_redact(v, to_redact))
                for k, v in data.items()
            }
        if isinstance(data, list):
            return [_stub_redact(x, to_redact) for x in data]
        return data

    ha_diag.async_redact_data = _stub_redact  # type: ignore[attr-defined]
    ha_comp.diagnostics = ha_diag  # type: ignore[attr-defined]

    ha_sh = _reg("homeassistant.components.system_health", types.ModuleType("homeassistant.components.system_health"))
    ha_sh.SystemHealthRegistration = object  # type: ignore[attr-defined]
    ha_comp.system_health = ha_sh  # type: ignore[attr-defined]

    ha_ev = _reg("homeassistant.components.event", types.ModuleType("homeassistant.components.event"))

    class _FakeEventEntity(_BaseEntity):
        async def async_added_to_hass(self) -> None:
            return None

        def _trigger_event(self, event_type: str, event_attributes: dict[str, Any] | None = None) -> None:
            triggered = getattr(self, "triggered_events", None)
            if triggered is None:
                triggered = []
                self.triggered_events = triggered
            triggered.append((event_type, dict(event_attributes or {})))

    ha_ev.EventDeviceClass = SimpleNamespace(
        BUTTON="button",
        DOORBELL="doorbell",
        MOTION="motion",
    )  # type: ignore[attr-defined]
    ha_ev.EventEntity = _FakeEventEntity  # type: ignore[attr-defined]

    return saved, store_backend


def _restore_modules(saved: dict[str, Any]) -> None:
    for mod_name in list(sys.modules.keys()):
        if mod_name.startswith("custom_components.esphome_xiaomi_mesh"):
            sys.modules.pop(mod_name, None)
    for name, orig in saved.items():
        if orig is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = orig


class _FakeServices:
    def __init__(self) -> None:
        self.registered: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str, dict[str, Any], bool]] = []

    def async_services(self) -> dict[str, dict[str, Any]]:
        return self.registered

    def async_services_for_domain(self, domain: str) -> dict[str, Any]:
        return dict(self.registered.get(domain, {}))

    async def async_call(
        self,
        domain: str,
        service: str,
        service_data: dict[str, Any] | None = None,
        blocking: bool = False,
        **_kwargs: Any,
    ) -> None:
        self.calls.append((domain, service, dict(service_data or {}), bool(blocking)))


class _FakeHass:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.data: dict[str, Any] = {}
        self.config = SimpleNamespace(components={"bluetooth"})
        self.fired_events: list[tuple[str, dict[str, Any]]] = []
        self.bus = SimpleNamespace(
            async_listen_once=lambda _ev, _cb: (lambda: None),
            async_fire=lambda ev_type, ev_data=None: self.fired_events.append((str(ev_type), dict(ev_data or {}))),
        )
        self.services = _FakeServices()
        self._entries: dict[str, Any] = {}
        self.config_entries = SimpleNamespace(
            async_forward_entry_setups=self._forward_setups,
            async_unload_platforms=self._unload_platforms,
            async_reload=self._reload,
            async_update_entry=self._update_entry,
            async_get_known_entry=self._get_known_entry,
            async_entries=lambda _domain=None: list(self._entries.values()),
        )
        self.forwarded: list[str] = []
        self.reloaded: list[str] = []
        self.executor_jobs: list[Any] = []

    def register_entry(self, entry: Any) -> None:
        self._entries[entry.entry_id] = entry

    def _get_known_entry(self, entry_id: str) -> Any:
        return self._entries[entry_id]

    async def _forward_setups(self, entry: Any, platforms: list[str]) -> None:
        self._entries[entry.entry_id] = entry
        self.forwarded = [str(p) for p in platforms]

    async def _unload_platforms(self, _entry: Any, _platforms: list[str]) -> bool:
        return True

    async def _reload(self, entry_id: str) -> None:
        self.reloaded.append(entry_id)

    def _update_entry(
        self,
        entry: Any,
        *,
        data: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> None:
        if data is not None:
            entry.data = dict(data)
        if options is not None:
            entry.options = dict(options)
        for fn in list(getattr(entry, "_update_listeners", ())):
            self.loop.create_task(fn(self, entry))

    async def async_add_executor_job(self, func: Any, *args: Any) -> Any:
        self.executor_jobs.append(func)
        return func(*args)

    def async_create_background_task(self, coro: Any, name: str = "") -> asyncio.Task:
        return self.loop.create_task(coro, name=name)

    def async_create_task(self, coro: Any) -> asyncio.Task:
        return self.loop.create_task(coro)


class TestHacsIntegrationImportAndFlow(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._saved_mods, self._store_backend = _install_ha_stubs()

    def tearDown(self) -> None:
        _restore_modules(self._saved_mods)

    async def test_all_hacs_modules_import_and_config_flow_works(self) -> None:
        # Importing every module ensures HA will never fail with "Invalid handler specified"
        for mod_name in (
            "custom_components.esphome_xiaomi_mesh",
            "custom_components.esphome_xiaomi_mesh.const",
            "custom_components.esphome_xiaomi_mesh.core",
            "custom_components.esphome_xiaomi_mesh.core.coordinator",
            "custom_components.esphome_xiaomi_mesh.mesh",
            "custom_components.esphome_xiaomi_mesh.esphome",
            "custom_components.esphome_xiaomi_mesh.cloud",
            "custom_components.esphome_xiaomi_mesh.config_flow",
            "custom_components.esphome_xiaomi_mesh.diagnostics",
            "custom_components.esphome_xiaomi_mesh.system_health",
            "custom_components.esphome_xiaomi_mesh.switch",
            "custom_components.esphome_xiaomi_mesh.light",
            "custom_components.esphome_xiaomi_mesh.sensor",
            "custom_components.esphome_xiaomi_mesh.binary_sensor",
            "custom_components.esphome_xiaomi_mesh.select",
            "custom_components.esphome_xiaomi_mesh.number",
            "custom_components.esphome_xiaomi_mesh.event",
        ):
            importlib.import_module(mod_name)

        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        crypto = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
        sw_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.switch")
        lt_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.light")
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        bs_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.binary_sensor")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_exc = sys.modules["homeassistant.exceptions"]

        # 1. ConfigFlow: empty NetKey/AppKey generates local offline keys & parses hex unicast address
        flow = cf_mod.EspHomeXiaomiMeshConfigFlow()
        form = await flow.async_step_user(None)
        self.assertEqual(form["type"], "form")
        created = await flow.async_step_user(
            {
                const.CONF_NET_KEY: "",
                const.CONF_APP_KEY: "",
                const.CONF_IV_INDEX: 0,
                const.CONF_UNICAST_ADDRESS: "0x7E88",
                const.CONF_IMPORT_JSON: "",
            }
        )
        self.assertEqual(created["type"], "create_entry")
        self.assertEqual(created["data"][const.CONF_UNICAST_ADDRESS], 0x7E88)
        self.assertEqual(len(created["data"][const.CONF_NET_KEY]), 32)

        # 2. Setup entry + Store serialization/restoration of MeshSpecRule & SEQ
        hass = _FakeHass(asyncio.get_running_loop())
        entry_data = {
            **created["data"],
            const.CONF_DEVICES: [
                {
                    "did": "sw_tri",
                    "name": "Hall 3-Gang",
                    "mac": "AA:BB:CC:11:22:33",
                    "pri_address": 0x0010,
                    "ele_num": 3,
                    "category": "switch",
                    "proto": "auto",
                },
                {
                    "did": "lamp_1",
                    "name": "Desk Lamp",
                    "pri_address": 0x0020,
                    "ele_num": 1,
                    "category": "light",
                },
                {
                    "did": "es1_1",
                    "name": "Living Presence",
                    "pri_address": 0x0030,
                    "ele_num": 1,
                    "category": "sensor",
                },
            ],
            const.CONF_MIBEACON_DEVICES: [
                {"mac": "11:22:33:44:55:66", "did": "ble_112233445566", "name": "ES3", "beaconkey": ""}
            ],
        }
        entry = ha_ce.ConfigEntry("entry_1", entry_data)
        self.assertTrue(await cc.async_setup_entry(hass, entry))
        coord = entry.runtime_data
        self.assertNotIn(const.DOMAIN, hass.data)

        # Simulate learned MeshSpecRule + SEQ advance -> stop -> reload and verify restoration!
        sw_dev = coord.mesh.devices_by_did["sw_tri"]
        sw_dev.learned_proto = "miot"
        sw_dev.learned_rules[(4, 1)] = crypto.MeshSpecRule(siid=4, piid=1, fmt="bool", index=0, notify="C5")
        coord.mesh.seq = 250
        await cc.async_unload_entry(hass, entry)

        entry2 = ha_ce.ConfigEntry("entry_1", entry_data)
        self.assertTrue(await cc.async_setup_entry(hass, entry2))
        coord2 = entry2.runtime_data
        # Restored SEQ jumps forward by startup stride (250 + 64 = 314)
        self.assertEqual(coord2.mesh.seq, 250 + 64)
        restored_sw = coord2.mesh.devices_by_did["sw_tri"]
        self.assertEqual(restored_sw.learned_proto, "miot")
        self.assertIn((4, 1), restored_sw.learned_rules)
        self.assertEqual(restored_sw.learned_rules[(4, 1)].notify, "C5")

        # 3. OptionsFlow menu, rotate_controller_address & CONF_SEQ exclusion
        entry2.options[const.CONF_SEQ] = 999999  # stale option value must be ignored
        opt_flow = cf_mod.EspHomeXiaomiMeshConfigFlow.async_get_options_flow(entry2)
        opt_flow.hass = hass
        opt_flow.handler = entry2.entry_id
        menu = await opt_flow.async_step_init()
        self.assertEqual(menu["type"], "menu")
        self.assertIn("rotate_controller_address", menu["menu_options"])
        self.assertIn("remove_mibeacon", menu["menu_options"])

        rot_res = await opt_flow.async_step_rotate_controller_address({const.CONF_UNICAST_ADDRESS: "0x7E99"})
        self.assertEqual(rot_res["type"], "create_entry")
        self.assertEqual(rot_res["data"][const.CONF_UNICAST_ADDRESS], 0x7E99)
        self.assertNotIn(const.CONF_SEQ, rot_res["data"])

        # 4. Entity platforms: switch / light / sensor / binary_sensor setup + HomeAssistantError on failed TX
        sw_entities: list[Any] = []
        await sw_mod.async_setup_entry(hass, entry2, sw_entities.extend)
        self.assertEqual(len(sw_entities), 3)
        self.assertTrue(all(e._attr_has_entity_name for e in sw_entities))
        with self.assertRaises(ha_exc.HomeAssistantError):
            await sw_entities[0].async_turn_on()

        lt_entities: list[Any] = []
        await lt_mod.async_setup_entry(hass, entry2, lt_entities.extend)
        self.assertEqual(len(lt_entities), 1)
        self.assertTrue(lt_entities[0]._attr_has_entity_name)
        self.assertIsNone(lt_entities[0].color_temp_kelvin)

        sn_entities: list[Any] = []
        await sn_mod.async_setup_entry(hass, entry2, sn_entities.extend)
        self.assertTrue(all(e._attr_has_entity_name for e in sn_entities))
        evt_sensors = [e for e in sn_entities if isinstance(e, sn_mod.XiaomiMeshEventSensor)]
        self.assertEqual(len(evt_sensors), 1)
        self.assertTrue(evt_sensors[0]._attr_force_update)

        bs_entities: list[Any] = []
        await bs_mod.async_setup_entry(hass, entry2, bs_entities.extend)
        self.assertTrue(all(e._attr_has_entity_name for e in bs_entities))
        self.assertTrue(any(isinstance(e, bs_mod.XiaomiMeshOccupancyBinarySensor) for e in bs_entities))

        # 5. Removing MiBeacon and saved Mesh device via Device Registry returns True cleanly
        self.assertTrue(
            await cc.async_remove_config_entry_device(
                hass, entry2, SimpleNamespace(identifiers={(const.DOMAIN, "ble_112233445566")})
            )
        )
        self.assertNotIn("11:22:33:44:55:66", coord2.mibeacon_keys)
        self.assertEqual(entry2.data[const.CONF_MIBEACON_DEVICES], [])

        await cc.async_unload_entry(hass, entry2)
        await cc.async_remove_entry(hass, entry2)

    async def test_shared_modules_and_versions_in_sync(self) -> None:
        root = Path(__file__).resolve().parent.parent
        cc_dir = root / "custom_components" / "esphome_xiaomi_mesh"
        xm_dir = root / "xiaomi_mesh"
        for src_name, dst_rel in (
            ("mesh_crypto.py", "mesh/_mesh_crypto.py"),
            ("mesh_provisioner.py", "mesh/_mesh_provisioner.py"),
            ("mibeacon.py", "mesh/_mibeacon.py"),
            ("miot_spec.py", "mesh/_miot_spec.py"),
            ("miot_mesh_catalog.json.gz", "mesh/_miot_mesh_catalog.json.gz"),
            ("esphome_api.py", "esphome/_esphome_api.py"),
            ("esphome_pool.py", "esphome/_esphome_pool.py"),
            ("mi_cloud.py", "cloud/_mi_cloud.py"),
        ):
            self.assertEqual(
                (xm_dir / src_name).read_bytes(),
                (cc_dir / dst_rel).read_bytes(),
                f"{src_name} and {dst_rel} drifted out of sync",
            )
        flat_private = [p.name for p in cc_dir.glob("_*.py") if p.name != "__init__.py"]
        self.assertEqual(flat_private, [], f"Unexpected flat internal modules at component root: {flat_private}")
        for py_file in cc_dir.rglob("*.py"):
            self.assertNotIn("hass.data", py_file.read_text(encoding="utf-8"), f"Legacy hass.data in {py_file}")

        hacs_meta = json.loads((root / "hacs.json").read_text(encoding="utf-8"))
        self.assertEqual(hacs_meta["homeassistant"], "2026.9.0")
        self.assertIn("2026.9.0", (root / "README.md").read_text(encoding="utf-8"))

        manifest = json.loads((cc_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertNotIn("homeassistant", manifest)
        m_keys = list(manifest.keys())
        self.assertEqual(m_keys[:2], ["domain", "name"])
        self.assertEqual(m_keys[2:], sorted(m_keys[2:]), "manifest.json keys after domain/name must be sorted")
        self.assertEqual(manifest["version"], "0.7.0")
        self.assertEqual(manifest["dependencies"], [])
        self.assertIn("bluetooth", manifest["after_dependencies"])
        self.assertIn('version = "0.7.0"', (root / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn('__version__ = "0.7.0"', (xm_dir / "__init__.py").read_text(encoding="utf-8"))
        self.assertIn('version: "0.7.0"', (root / "addon" / "config.yaml").read_text(encoding="utf-8"))
        web_ui_mod = importlib.import_module("xiaomi_mesh.web_ui")
        self.assertIn(f"v{manifest['version']}", web_ui_mod._INDEX_HTML)
        self.assertIn(f"const APP_VER = '{manifest['version']}';", web_ui_mod._INDEX_HTML)

        def _key_tree(obj: Any) -> Any:
            if isinstance(obj, dict):
                return {k: _key_tree(v) for k, v in sorted(obj.items())}
            return None

        strings_tree = _key_tree(json.loads((cc_dir / "strings.json").read_text(encoding="utf-8")))
        en_tree = _key_tree(json.loads((cc_dir / "translations" / "en.json").read_text(encoding="utf-8")))
        zh_tree = _key_tree(json.loads((cc_dir / "translations" / "zh-Hans.json").read_text(encoding="utf-8")))
        self.assertEqual(strings_tree, en_tree)
        self.assertEqual(strings_tree, zh_tree)

    async def test_auto_discovery_gatt_retention_control_and_device_removal(self) -> None:
        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        crypto = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
        sw_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.switch")
        lt_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.light")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_bt = sys.modules["homeassistant.components.bluetooth"]
        ha_exc = sys.modules["homeassistant.exceptions"]
        brc = sys.modules["bleak_retry_connector"]

        net_key_hex = "00112233445566778899aabbccddeeff"
        app_key_hex = "ffeeddccbbaa99887766554433221100"

        # 1. ConfigFlow parses Docker bundle with proxies + manages proxies in OptionsFlow
        bundle = json.dumps(
            {
                "mesh": {
                    "net_key": net_key_hex,
                    "app_key": app_key_hex,
                    "unicast_address": "0x7E88",
                },
                "proxies": [{"host": "198.51.100.55", "port": 6053, "noise_psk": "abc=", "name": "living_proxy"}],
            }
        )
        flow = cf_mod.EspHomeXiaomiMeshConfigFlow()
        res_cfg = await flow.async_step_user({const.CONF_IMPORT_JSON: bundle, const.CONF_AUTO_DISCOVER: True})
        self.assertEqual(res_cfg["type"], "create_entry")
        self.assertEqual(len(res_cfg["data"][const.CONF_PROXIES]), 1)
        self.assertEqual(res_cfg["data"][const.CONF_PROXIES][0]["host"], "198.51.100.55")
        self.assertTrue(res_cfg["data"][const.CONF_AUTO_DISCOVER])

        # Prepare runtime test without real sockets by disabling direct proxies in entry
        entry_data = {
            **res_cfg["data"],
            const.CONF_PROXIES: [],
            const.CONF_DEVICES: [
                {
                    "did": "manual_mac_only",
                    "name": "Manual Switch",
                    "mac": "12:34:56:78:9A:BC",
                    "pri_address": 0,
                    "ele_num": 1,
                    "category": "switch",
                }
            ],
        }

        adv_callbacks: dict[str, Any] = {}
        global_callbacks: list[Any] = []
        proxy_mac = "AA:BB:CC:DD:EE:01"

        # Build valid NetworkID 0x1828 advertisement for net_key_hex
        probe_eng = crypto.MeshEngine()
        probe_eng.configure(net_key_hex=net_key_hex, app_key_hex=app_key_hex, iv_index=0, unicast_address=0x0022, seq=5)
        proxy_svc_bytes = b"\x00" + probe_eng.network_id

        cached_proxy_info = SimpleNamespace(
            address=proxy_mac,
            rssi=-52,
            connectable=True,
            device=SimpleNamespace(address=proxy_mac),
            service_data={"00001828-0000-1000-8000-00805f9b34fb": proxy_svc_bytes},
            service_uuids=["00001828-0000-1000-8000-00805f9b34fb"],
            name="MeshNode",
            time=time.monotonic(),
            raw=b"",
        )

        ha_bt.async_register_callback = lambda _h, cb, _m, _mode: (global_callbacks.append(cb) or (lambda: None))
        ha_bt.async_register_advertisement_callback = lambda _h, cb, addr: (
            adv_callbacks.__setitem__(addr, cb) or (lambda: adv_callbacks.pop(addr, None))
        )
        ha_bt.async_discovered_service_info = lambda _h, connectable=True: (
            [cached_proxy_info] if connectable else []
        )
        ha_bt.async_ble_device_from_address = lambda _h, addr, connectable=True: (
            cached_proxy_info.device if connectable and addr == proxy_mac else None
        )

        hass = _FakeHass(asyncio.get_running_loop())
        entry = ha_ce.ConfigEntry("entry_auto", entry_data)
        self.assertTrue(await cc.async_setup_entry(hass, entry))
        coord = entry.runtime_data

        # 2. Verify static 0x1828 candidate stays retained across >60s refresh cycles
        self.assertIn(proxy_mac, coord._proxy_candidates)
        old_dev, old_rssi, _ = coord._proxy_candidates[proxy_mac]
        coord._proxy_candidates[proxy_mac] = (old_dev, old_rssi, time.monotonic() - 90.0)
        cached_proxy_info.time = time.monotonic()
        coord._refresh_bt_discovered(include_raw=False)
        fresh_cands = coord._select_ha_candidates()
        self.assertTrue(any(m == proxy_mac for m, _, _ in fresh_cands))
        self.assertIn(proxy_mac, adv_callbacks)

        # 3. Verify manual MAC-only switch reports unbound unicast address rather than "no active Mesh GATT Proxy"
        sw_entities: list[Any] = []
        lt_entities: list[Any] = []
        await sw_mod.async_setup_entry(hass, entry, sw_entities.extend)
        await lt_mod.async_setup_entry(hass, entry, lt_entities.extend)
        self.assertEqual(len(sw_entities), 1)
        self.assertEqual(len(lt_entities), 0)

        with self.assertRaises(ha_exc.HomeAssistantError) as ctx_unbound:
            await sw_entities[0].async_turn_on()
        self.assertIn("unicast address", str(ctx_unbound.exception))

        # 4. Feed passive 0x2A packets:
        #    (a) Manual MAC-only switch at 0x0015 auto-binds its unicast address via _src_best_ttl
        manual_eng = crypto.MeshEngine()
        manual_eng.configure(net_key_hex=net_key_hex, app_key_hex=app_key_hex, iv_index=0, unicast_address=0x0015, seq=10)
        pdu_manual = manual_eng.build_network_pdus_for_access(0xFFFF, crypto.OP_GEN_ONOFF_STATUS + b"\x01")[0]
        raw_manual = bytes([len(pdu_manual) + 1, 0x2A]) + pdu_manual
        adv_callbacks["12:34:56:78:9A:BC"](
            SimpleNamespace(
                address="12:34:56:78:9A:BC",
                rssi=-60,
                connectable=False,
                device=None,
                service_data={},
                service_uuids=[],
                raw=raw_manual,
            )
        )
        self.assertEqual(coord.mesh.devices_by_did["manual_mac_only"].pri_address, 0x0015)

        #    (b) Unknown switch at 0x0033 + unknown CCT light at 0x0044 auto-discover and create HA entities!
        unk_sw_eng = crypto.MeshEngine()
        unk_sw_eng.configure(net_key_hex=net_key_hex, app_key_hex=app_key_hex, iv_index=0, unicast_address=0x0033, seq=1)
        pdu_unk_sw = unk_sw_eng.build_network_pdus_for_access(0xFFFF, crypto.OP_GEN_ONOFF_STATUS + b"\x01")[0]
        raw_unk_sw = bytes([len(pdu_unk_sw) + 1, 0x2A]) + pdu_unk_sw

        unk_lt_eng = crypto.MeshEngine()
        unk_lt_eng.configure(net_key_hex=net_key_hex, app_key_hex=app_key_hex, iv_index=0, unicast_address=0x0044, seq=1)
        pdu_unk_lt = unk_lt_eng.build_network_pdus_for_access(
            0xFFFF, crypto.OP_CTL_STATUS + bytes.fromhex("ffff0fa0")
        )[0]
        raw_unk_lt = bytes([len(pdu_unk_lt) + 1, 0x2A]) + pdu_unk_lt

        global_callbacks[0](
            SimpleNamespace(
                address="DE:AD:BE:EF:00:33",
                rssi=-65,
                connectable=False,
                device=None,
                service_data={},
                service_uuids=[],
                raw=raw_unk_sw,
            ),
            None,
        )
        global_callbacks[0](
            SimpleNamespace(
                address="DE:AD:BE:EF:00:44",
                rssi=-66,
                connectable=False,
                device=None,
                service_data={},
                service_uuids=[],
                raw=raw_unk_lt,
            ),
            None,
        )
        self.assertIn("mesh_0033", coord.mesh.devices_by_did)
        self.assertFalse(coord.mesh.devices_by_did["mesh_0033"].saved)
        self.assertEqual(len(sw_entities), 2)
        self.assertEqual(len(lt_entities), 1)

        # Verify auto-discovered devices survive Store persistence across reload
        await cc.async_unload_entry(hass, entry)
        entry_reloaded = ha_ce.ConfigEntry("entry_auto", entry.data, options=entry.options)
        self.assertTrue(await cc.async_setup_entry(hass, entry_reloaded))
        coord_reloaded = entry_reloaded.runtime_data
        self.assertIn("mesh_0033", coord_reloaded.mesh.devices_by_did)
        self.assertIn("mesh_0044", coord_reloaded.mesh.devices_by_did)

        # 5. Control succeeds via on-demand HA Bleak GATT connection (with 0x2902 CCCD write) AND HA esphome ADV fallback
        written_chars: list[tuple[str, bytes]] = []
        written_descs: list[tuple[int, bytes]] = []

        class _FakeGattClient:
            is_connected = True
            mtu_size = 69
            services = [
                SimpleNamespace(
                    characteristics=[
                        SimpleNamespace(
                            uuid=crypto.GATT_PROXY_DATA_OUT_UUID,
                            descriptors=[SimpleNamespace(uuid="00002902-0000-1000-8000-00805f9b34fb", handle=42)],
                        )
                    ]
                )
            ]

            async def start_notify(self, _uuid: str, _cb: Any) -> None:
                return None

            async def write_gatt_descriptor(self, handle: int, data: bytes) -> None:
                written_descs.append((handle, bytes(data)))

            async def write_gatt_char(self, uuid: str, data: bytes, response: bool = False) -> None:
                written_chars.append((uuid, bytes(data)))

            async def disconnect(self) -> None:
                self.is_connected = False

        async def _fake_establish(_cls: Any, _dev: Any, _name: str, disconnected_callback: Any = None):
            return _FakeGattClient()

        brc.establish_connection = _fake_establish
        sw_entities2: list[Any] = []
        await sw_mod.async_setup_entry(hass, entry_reloaded, sw_entities2.extend)
        auto_sw = next(e for e in sw_entities2 if e._did == "mesh_0033")
        await auto_sw.async_turn_on()
        self.assertIn((42, b"\x01\x00"), written_descs)
        self.assertGreaterEqual(len(written_chars), 2)

        # Also verify HA esphome.*_send_mesh_pdu fallback when GATT is dropped and no HA proxy is reachable
        if coord_reloaded._client is not None:
            await coord_reloaded._client.disconnect()
            coord_reloaded._client = None
        coord_reloaded._proxy_candidates.clear()
        coord_reloaded._nearby_proxies.clear()
        orig_disc = ha_bt.async_discovered_service_info
        ha_bt.async_discovered_service_info = lambda _h, connectable=True: ()
        hass.services.registered["esphome"] = {"proxy1_send_mesh_pdu": object()}
        await auto_sw.async_turn_off()
        ha_bt.async_discovered_service_info = orig_disc
        self.assertTrue(
            any(dom == "esphome" and svc == "proxy1_send_mesh_pdu" and "pdu_hex" in data for dom, svc, data, _b in hass.services.calls)
        )

        # 6. Deleting both manually added and auto-discovered devices returns True (never "rejected by integration")
        #    and does NOT trigger an entry reload, and suppresses auto-rediscovery
        hass.reloaded.clear()
        self.assertTrue(
            await cc.async_remove_config_entry_device(
                hass, entry_reloaded, SimpleNamespace(identifiers={(const.DOMAIN, "manual_mac_only")})
            )
        )
        self.assertTrue(
            await cc.async_remove_config_entry_device(
                hass, entry_reloaded, SimpleNamespace(identifiers={(const.DOMAIN, "mesh_0033")})
            )
        )
        self.assertEqual(hass.reloaded, [])
        self.assertNotIn("manual_mac_only", coord_reloaded.mesh.devices_by_did)
        self.assertNotIn("mesh_0033", coord_reloaded.mesh.devices_by_did)
        self.assertEqual(entry_reloaded.data[const.CONF_DEVICES], [])

        # Repeated 0x2A packet from deleted mesh_0033 must stay suppressed until re-added manually
        self.assertFalse(
            coord_reloaded._apply_resolved_event(
                {"kind": "gen_onoff_status", "src": 0x0033, "ttl": 5, "params": {"onoff": False}},
                time.monotonic(),
            )
        )
        self.assertFalse(coord_reloaded.is_device_exposed(coord_reloaded.mesh.devices_by_did["mesh_0033"]))

        # 7. OptionsFlow manage_proxies + pick_discovered on remaining discovered light mesh_0044
        opt_flow = cf_mod.EspHomeXiaomiMeshConfigFlow.async_get_options_flow(entry_reloaded)
        opt_flow.hass = hass
        opt_flow.handler = entry_reloaded.entry_id
        px_res = await opt_flow.async_step_manage_proxies(
            {const.CONF_AUTO_DISCOVER: False, "esphome_proxy": "192.0.2.99:6053", "noise_psk": "testpsk="}
        )
        self.assertEqual(px_res["type"], "create_entry")
        self.assertFalse(px_res["data"][const.CONF_AUTO_DISCOVER])
        self.assertEqual(px_res["data"][const.CONF_PROXIES][0]["host"], "192.0.2.99")

        pick_res = await opt_flow.async_step_add_mesh_device(
            {"pick_discovered": "mesh_0044", "device_name": "Dining Light"}
        )
        self.assertEqual(pick_res["type"], "create_entry")
        self.assertEqual(pick_res["data"][const.CONF_DEVICES][0]["pri_address"], 0x0044)
        self.assertEqual(pick_res["data"][const.CONF_DEVICES][0]["name"], "Dining Light")

        # 8. Direct :6053 EspHomeProxyPool TX path in coordinator
        pool_writes: list[bytes] = []
        pool_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.esphome._esphome_pool")

        class _FakePoolClient:
            connected = True
            supports_adv_tx = False

            async def ble_write_gatt(self, _addr: int, _h: int, data: bytes, response: bool = False) -> None:
                pool_writes.append(bytes(data))

        coord_reloaded.pool._running = True
        coord_reloaded.pool._clients = {"198.51.100.55:6053": _FakePoolClient()}
        coord_reloaded.pool._session = pool_mod.ActiveGattSession(
            proxy_key="198.51.100.55:6053",
            ble_mac=proxy_mac,
            ble_addr_int=0xAABBCCDDEE01,
            mtu=69,
            handle_data_in=11,
            handle_data_out=12,
            connected_at=time.monotonic(),
        )
        ok_pool, via_pool = await coord_reloaded.async_set_property_detailed("mesh_0044", 2, 1, True)
        self.assertTrue(ok_pool)
        self.assertIn("gatt_proxy", via_pool)
        self.assertGreaterEqual(len(pool_writes), 1)
        coord_reloaded.pool._running = False
        coord_reloaded.pool._clients.clear()
        coord_reloaded.pool._session = None

        # 9. Brand-new factory Xiaomi/Linptech 0xFE95 unprovisioned switch triggers clear hint + keeps form inputs
        linptech_mac = "CC:DD:EE:11:22:33"
        mac_le = bytes(int(x, 16) for x in linptech_mac.split(":"))[::-1]
        fe95_unprov = (0x5090).to_bytes(2, "little") + (0x3456).to_bytes(2, "little") + b"\x01" + mac_le + (0x0021).to_bytes(2, "little")
        coord_reloaded._ingest_ha_service_info(
            SimpleNamespace(
                address=linptech_mac,
                rssi=-58,
                connectable=True,
                device=None,
                service_data={"0000fe95-0000-1000-8000-00805f9b34fb": fe95_unprov},
                service_uuids=[],
                name="Linptech Switch",
                raw=b"",
            ),
            include_raw=False,
        )
        self.assertIn(linptech_mac, coord_reloaded.all_nearby_unprov_xiaomi)

        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        diag_sensor = sn_mod.XiaomiMeshProxyStatusSensor(coord_reloaded, entry_reloaded.entry_id)
        attrs = diag_sensor.extra_state_attributes
        self.assertIn(linptech_mac, attrs["nearby_unprov_xiaomi_macs"])
        self.assertIn("last_gatt_error", attrs)

        prov_res = await opt_flow.async_step_provision_sig_device(
            {
                "mac": linptech_mac,
                "device_name": "客厅领普开关",
                "pri_address": "0x0050",
                "category": "switch",
            }
        )
        self.assertEqual(prov_res["type"], "form")
        self.assertEqual(prov_res["errors"].get("base"), "xiaomi_unprov_not_sig")
        self.assertIn(linptech_mac, prov_res["description_placeholders"]["nearby_xiaomi"])
        defaults = {k.schema: k.default for k in prov_res["data_schema"].schema}
        self.assertEqual(defaults["mac"], linptech_mac)
        self.assertEqual(defaults["device_name"], "客厅领普开关")
        self.assertEqual(defaults["pri_address"], "0x0050")

        await cc.async_unload_entry(hass, entry_reloaded)
        await cc.async_remove_entry(hass, entry_reloaded)

    async def test_diagnostics_redaction_and_system_health(self) -> None:
        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        diag_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.diagnostics")
        sh_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.system_health")
        ha_ce = sys.modules["homeassistant.config_entries"]

        net_key = "00112233445566778899aabbccddeeff"
        app_key = "ffeeddccbbaa99887766554433221100"
        dev_key = "aabbccddeeff00112233445566778899"
        beacon_key = "11223344556677889900aabbccddeeff"
        noise_psk = "dGVzdF9ub2lzZV9wc2tfMzJfYnl0ZXNfZmFrZV9rZXk="
        inline_secret = "abcdef0123456789abcdef0123456789"
        mesh_mac = "AA:BB:CC:11:22:33"
        mb_mac = "11:22:33:44:55:66"

        hass = _FakeHass(asyncio.get_running_loop())
        entry = ha_ce.ConfigEntry(
            "entry_diag",
            {
                const.CONF_NET_KEY: net_key,
                const.CONF_APP_KEY: app_key,
                const.CONF_IV_INDEX: 0,
                const.CONF_UNICAST_ADDRESS: 0x7E88,
                const.CONF_PROXIES: [
                    {"host": "198.51.100.55", "port": 6053, "noise_psk": noise_psk, "name": "esp-proxy", "enabled": True}
                ],
                const.CONF_DEVICES: [
                    {
                        "did": "sw_diag",
                        "name": "Diag Switch",
                        "mac": mesh_mac,
                        "pri_address": 0x0010,
                        "ele_num": 1,
                        "category": "switch",
                        "dev_key": dev_key,
                    }
                ],
                const.CONF_MIBEACON_DEVICES: [
                    {"mac": mb_mac, "did": "ble_112233445566", "name": "Temp", "beaconkey": beacon_key}
                ],
            },
        )
        entry.version = 1
        entry.title = "ESPHome Xiaomi BLE Mesh"
        # Prevent real TCP socket connect during test setup
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        coord = coord_mod.XiaomiMeshCoordinator(hass, entry)
        coord.spec_registry.preload_catalog()
        def _mock_client(name: str, free: int) -> Any:
            return SimpleNamespace(
                connected=True,
                name=name,
                connections_free=free,
                connections_limit=3,
                supports_adv_tx=False,
                adv_count=42,
                device_info=SimpleNamespace(esphome_version="2026.2.0"),
                rtt_ms=11.5,
                last_error="",
            )

        coord.pool._clients = {
            "198.51.100.55:6053": _mock_client("esp-proxy", 2),
            "192.0.2.44:6053": _mock_client("esp-proxy-2", 1),
        }
        coord.active_proxy_mac = mesh_mac
        coord.active_proxy_source = "esphome_pool"
        coord.last_gatt_error = f"err on 198.51.100.55 ({mesh_mac}) token={inline_secret}"
        entry.runtime_data = coord
        hass.register_entry(entry)

        # Verify spec_cache_size counts actual cached specs (0 before fetch, 1 after) without clearing dirty
        snap0 = coord.get_diagnostics_snapshot()
        self.assertEqual(snap0["mesh_stats"]["spec_cache_size"], 0)
        self.assertTrue(snap0["mesh_stats"]["catalog_loaded"])

        # 1. ConfigEntry diagnostics layered redaction
        d_entry = await diag_mod.async_get_config_entry_diagnostics(hass, entry)
        dumped = json.dumps(d_entry)
        for secret in (net_key, app_key, dev_key, beacon_key, noise_psk, inline_secret, mesh_mac, mb_mac, "198.51.100.55", "192.0.2.44"):
            self.assertNotIn(secret, dumped, f"secret/PII leaked in diagnostics: {secret}")
        self.assertIn("198.51.100.x", dumped)
        self.assertIn("192.0.2.x", dumped)

        # 2. Device diagnostics for Mesh, MiBeacon, and Hub devices
        dev_mesh = SimpleNamespace(id="dm", name="Diag Switch", manufacturer="Xiaomi", model="switch", identifiers={(const.DOMAIN, "sw_diag")})
        dm_out = await diag_mod.async_get_device_diagnostics(hass, entry, dev_mesh)
        self.assertNotIn(mesh_mac, json.dumps(dm_out))
        self.assertEqual(dm_out["mesh_device"]["did"], "sw_diag")

        dev_mb = SimpleNamespace(id="dmb", name="Temp", manufacturer="Xiaomi", model="MiBeacon", identifiers={(const.DOMAIN, "ble_112233445566")})
        dmb_out = await diag_mod.async_get_device_diagnostics(hass, entry, dev_mb)
        self.assertNotIn(mb_mac, json.dumps(dmb_out))
        self.assertTrue(dmb_out["mibeacon_device"]["has_beaconkey"])

        # 3. System Health registration & summary (verifies proxies_online counts list[str] cleanly)
        registered: list[Any] = []
        sh_mod.async_register(hass, SimpleNamespace(async_register_info=registered.append))
        self.assertEqual(registered, [sh_mod.system_health_info])
        sh = await sh_mod.system_health_info(hass)
        self.assertEqual(sh["version"], "0.7.0")
        self.assertEqual(sh["proxies_online"], 2)
        self.assertEqual(sh["gatt_link"], "esphome_pool")
        self.assertEqual(sh["mesh_devices"], 1)
        self.assertEqual(sh["mibeacon_devices"], 1)
        self.assertIn("4498 models / 337 specs", sh["catalog_loaded"])
        del cc

    async def test_coordinator_targeted_listeners_and_write_coalescing(self) -> None:
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        entity_base = importlib.import_module("custom_components.esphome_xiaomi_mesh.core._entity_base")
        ha_ce = sys.modules["homeassistant.config_entries"]

        hass = _FakeHass(asyncio.get_running_loop())
        entry = ha_ce.ConfigEntry(
            "entry_fanout",
            {
                const.CONF_NET_KEY: "00112233445566778899aabbccddeeff",
                const.CONF_APP_KEY: "ffeeddccbbaa99887766554433221100",
                const.CONF_UNICAST_ADDRESS: 0x7E88,
                const.CONF_DEVICES: [
                    {"did": "dev_a", "name": "Lamp A", "pri_address": 0x0010, "category": "light"},
                    {"did": "dev_b", "name": "Lamp B", "pri_address": 0x0020, "category": "light"},
                ],
            },
        )
        coord = coord_mod.XiaomiMeshCoordinator(hass, entry)

        # 1. Targeted did / mac listener fan-out via register_coordinator_listener
        hits = {"global": 0, "dev_a": 0, "dev_b": 0, "mac_1": 0}
        u_g = coord.add_listener(lambda: hits.__setitem__("global", hits["global"] + 1))
        u_a = entity_base.register_coordinator_listener(coord, lambda: hits.__setitem__("dev_a", hits["dev_a"] + 1), did="dev_a")
        u_b = entity_base.register_coordinator_listener(coord, lambda: hits.__setitem__("dev_b", hits["dev_b"] + 1), did="dev_b")
        u_m = entity_base.register_coordinator_listener(coord, lambda: hits.__setitem__("mac_1", hits["mac_1"] + 1), mac="aa:bb:cc:dd:ee:01")

        coord._notify_listeners(did="dev_a")
        self.assertEqual(hits, {"global": 1, "dev_a": 1, "dev_b": 0, "mac_1": 0})
        coord._notify_listeners(mac="AA:BB:CC:DD:EE:01")
        self.assertEqual(hits, {"global": 2, "dev_a": 1, "dev_b": 0, "mac_1": 1})
        coord._notify_listeners()
        self.assertEqual(hits, {"global": 3, "dev_a": 2, "dev_b": 1, "mac_1": 2})

        u_g()
        u_a()
        u_b()
        u_m()
        self.assertEqual(coord._did_listeners, {})
        self.assertEqual(coord._mac_listeners, {})

        # 2. Per-device write coalescing collapses rapid queued writes to latest value
        sent_vals: list[object] = []
        first_gate = asyncio.Event()
        first_started = asyncio.Event()

        async def _fake_exec(did: str, siid: int, piid: int, value: object) -> tuple[bool, str]:
            sent_vals.append(value)
            if len(sent_vals) == 1:
                first_started.set()
                await first_gate.wait()
            coord.mesh.devices_by_did[did].last_values[(siid, piid)] = value
            return True, "mock_tx"

        coord._exec_set_property_detailed = _fake_exec  # type: ignore[method-assign]
        t1 = asyncio.create_task(coord.async_set_property_detailed("dev_a", 2, 2, 10))
        await first_started.wait()
        # Fire 3 rapid updates while t1 holds the per-device write lock -> coalesced into a single TX (90)
        t2 = asyncio.create_task(coord.async_set_property_detailed("dev_a", 2, 2, 30))
        t3 = asyncio.create_task(coord.async_set_property_detailed("dev_a", 2, 2, 60))
        t4 = asyncio.create_task(coord.async_set_property_detailed("dev_a", 2, 2, 90))
        await asyncio.sleep(0)
        first_gate.set()
        results = await asyncio.gather(t1, t2, t3, t4)
        self.assertTrue(all(ok for ok, _ in results))
        self.assertEqual(sent_vals, [10, 90])


if __name__ == "__main__":
    unittest.main()
