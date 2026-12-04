"""Import and runtime smoke tests for the native HACS Home Assistant integration.

Uses lightweight stdlib stubs for `homeassistant` and `voluptuous` so CI catches
broken imports (e.g. `Invalid handler specified`), ConfigFlow/OptionsFlow errors,
`Store` serialization/restoration bugs, and entity platform regressions even
without installing full Home Assistant Core.
"""
from __future__ import annotations

import asyncio
import importlib
import sys
import types
import unittest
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
        def __init__(self, entry_id: str, data: dict[str, Any], options: dict[str, Any] | None = None) -> None:
            self.entry_id = entry_id
            self.data = dict(data)
            self.options = dict(options or {})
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
        config_entry: Any = None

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

        def async_delay_save(self, data_func: Any, delay: float = 0.0) -> None:  # noqa: ARG002
            store_backend[self.key] = data_func()

        async def async_remove(self) -> None:
            store_backend.pop(self.key, None)

    ha_storage.Store = Store  # type: ignore[attr-defined]

    # homeassistant.components.*
    ha_comp = _reg("homeassistant.components", types.ModuleType("homeassistant.components"))
    ha_bt = _reg("homeassistant.components.bluetooth", types.ModuleType("homeassistant.components.bluetooth"))
    ha_bt.BluetoothServiceInfoBleak = object  # type: ignore[attr-defined]
    ha_bt.BluetoothChange = object  # type: ignore[attr-defined]
    ha_bt.BluetoothCallbackMatcher = lambda **kw: kw  # type: ignore[attr-defined]
    ha_bt.BluetoothScanningMode = SimpleNamespace(PASSIVE="passive")  # type: ignore[attr-defined]
    ha_bt.async_register_callback = lambda _hass, _cb, _m, _mode: (lambda: None)  # type: ignore[attr-defined]
    ha_bt.async_ble_device_from_address = lambda _hass, _mac, connectable=True: None  # type: ignore[attr-defined]
    ha_comp.bluetooth = ha_bt  # type: ignore[attr-defined]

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
    )  # type: ignore[attr-defined]
    ha_sn.SensorStateClass = SimpleNamespace(MEASUREMENT="measurement")  # type: ignore[attr-defined]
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
    ha_bs.BinarySensorEntity = _BaseEntity  # type: ignore[attr-defined]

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


class _FakeHass:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.data: dict[str, Any] = {}
        self.bus = SimpleNamespace(async_listen_once=lambda _ev, _cb: (lambda: None))
        self.config_entries = SimpleNamespace(
            async_forward_entry_setups=self._forward_setups,
            async_unload_platforms=self._unload_platforms,
            async_reload=self._reload,
        )
        self.forwarded: list[str] = []

    async def _forward_setups(self, _entry: Any, platforms: list[str]) -> None:
        self.forwarded = list(platforms)

    async def _unload_platforms(self, _entry: Any, _platforms: list[str]) -> bool:
        return True

    async def _reload(self, _entry_id: str) -> None:
        return None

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
            "custom_components.esphome_xiaomi_mesh.coordinator",
            "custom_components.esphome_xiaomi_mesh.config_flow",
            "custom_components.esphome_xiaomi_mesh.switch",
            "custom_components.esphome_xiaomi_mesh.light",
            "custom_components.esphome_xiaomi_mesh.sensor",
            "custom_components.esphome_xiaomi_mesh.binary_sensor",
        ):
            importlib.import_module(mod_name)

        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        cf_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.config_flow")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        crypto = importlib.import_module("custom_components.esphome_xiaomi_mesh._mesh_crypto")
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
        coord = hass.data[const.DOMAIN][entry.entry_id]

        # Simulate learned MeshSpecRule + SEQ advance -> stop -> reload and verify restoration!
        sw_dev = coord.mesh.devices_by_did["sw_tri"]
        sw_dev.learned_proto = "miot"
        sw_dev.learned_rules[(4, 1)] = crypto.MeshSpecRule(siid=4, piid=1, fmt="bool", index=0, notify="C5")
        coord.mesh.seq = 250
        await cc.async_unload_entry(hass, entry)

        entry2 = ha_ce.ConfigEntry("entry_1", entry_data)
        self.assertTrue(await cc.async_setup_entry(hass, entry2))
        coord2 = hass.data[const.DOMAIN][entry2.entry_id]
        # Restored SEQ jumps forward by startup stride (250 + 64 = 314)
        self.assertEqual(coord2.mesh.seq, 250 + 64)
        restored_sw = coord2.mesh.devices_by_did["sw_tri"]
        self.assertEqual(restored_sw.learned_proto, "miot")
        self.assertIn((4, 1), restored_sw.learned_rules)
        self.assertEqual(restored_sw.learned_rules[(4, 1)].notify, "C5")

        # 3. OptionsFlow menu, rotate_controller_address & CONF_SEQ exclusion
        entry2.options[const.CONF_SEQ] = 999999  # legacy poisoned option
        opt_flow = cf_mod.EspHomeXiaomiMeshConfigFlow.async_get_options_flow(entry2)
        opt_flow.hass = hass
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
        with self.assertRaises(ha_exc.HomeAssistantError):
            await sw_entities[0].async_turn_on()

        lt_entities: list[Any] = []
        await lt_mod.async_setup_entry(hass, entry2, lt_entities.extend)
        self.assertEqual(len(lt_entities), 1)
        self.assertIsNone(lt_entities[0].color_temp_kelvin)

        sn_entities: list[Any] = []
        await sn_mod.async_setup_entry(hass, entry2, sn_entities.extend)
        evt_sensors = [e for e in sn_entities if isinstance(e, sn_mod.XiaomiMeshEventSensor)]
        self.assertEqual(len(evt_sensors), 1)
        self.assertTrue(evt_sensors[0]._attr_force_update)

        bs_entities: list[Any] = []
        await bs_mod.async_setup_entry(hass, entry2, bs_entities.extend)
        self.assertTrue(any(isinstance(e, bs_mod.XiaomiMeshOccupancyBinarySensor) for e in bs_entities))

        await cc.async_unload_entry(hass, entry2)
        await cc.async_remove_entry(hass, entry2)


if __name__ == "__main__":
    unittest.main()
