"""Sensor entities for Xiaomi MiBeacon (0xFE95), BLE Mesh sensors & proxy diagnostics."""
from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from ._mesh_crypto import MeshDevice
from .const import DOMAIN
from .coordinator import XiaomiMeshCoordinator

_SENSOR_META: dict[str, tuple[SensorDeviceClass | None, str | None, SensorStateClass | None]] = {
    "temperature": (SensorDeviceClass.TEMPERATURE, "°C", SensorStateClass.MEASUREMENT),
    "humidity": (SensorDeviceClass.HUMIDITY, "%", SensorStateClass.MEASUREMENT),
    "battery": (SensorDeviceClass.BATTERY, "%", SensorStateClass.MEASUREMENT),
    "illuminance": (SensorDeviceClass.ILLUMINANCE, "lx", SensorStateClass.MEASUREMENT),
    "no_motion_seconds": (SensorDeviceClass.DURATION, "s", SensorStateClass.MEASUREMENT),
    "action": (None, None, None),
}

_DEFAULT_MESH_SENSOR_PROPS: tuple[tuple[int, int, str], ...] = (
    (2, 2, "Prop 2:2"),
    (2, 3, "Prop 2:3"),
    (2, 4, "Prop 2:4"),
    (3, 1, "Prop 3:1"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: XiaomiMeshCoordinator = hass.data[DOMAIN][entry.entry_id]
    created_mesh_events: set[str] = set()
    created_mesh_props: set[tuple[str, int, int]] = set()
    entities: list[SensorEntity] = [XiaomiMeshProxyStatusSensor(coordinator, entry.entry_id)]

    def _collect_mesh_sensors(target: list[SensorEntity]) -> None:
        for dev in list(coordinator.mesh.devices_by_did.values()):
            if not coordinator.is_device_exposed(dev) or dev.category != "sensor":
                continue
            if dev.did not in created_mesh_events:
                created_mesh_events.add(dev.did)
                target.append(XiaomiMeshEventSensor(coordinator, dev))
                for siid, piid, label in _DEFAULT_MESH_SENSOR_PROPS:
                    created_mesh_props.add((dev.did, siid, piid))
                    target.append(XiaomiMeshPropertySensor(coordinator, dev, siid, piid, label))
            for siid, piid in list(dev.last_values.keys()):
                if (siid, piid) == (2, 1) or (dev.did, siid, piid) in created_mesh_props:
                    continue
                created_mesh_props.add((dev.did, siid, piid))
                target.append(XiaomiMeshPropertySensor(coordinator, dev, siid, piid, f"Prop {siid}:{piid}"))

    _collect_mesh_sensors(entities)

    for mac, meta in coordinator.mibeacon_keys.items():
        name = str(meta.get("name") or f"MiBeacon {mac[-5:]}")
        for key in _SENSOR_META:
            entities.append(XiaomiMiBeaconSensor(coordinator, mac, name, key))

    async_add_entities(entities)

    @callback
    def _discover_dynamic_mesh_props() -> None:
        for did in list(created_mesh_events):
            dev_cur = coordinator.mesh.devices_by_did.get(did)
            if dev_cur is None or not coordinator.is_device_exposed(dev_cur):
                created_mesh_events.discard(did)
        for did, siid, piid in list(created_mesh_props):
            dev_cur = coordinator.mesh.devices_by_did.get(did)
            if dev_cur is None or not coordinator.is_device_exposed(dev_cur):
                created_mesh_props.discard((did, siid, piid))
        new_entities: list[SensorEntity] = []
        _collect_mesh_sensors(new_entities)
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_discover_dynamic_mesh_props))


class XiaomiMeshEventSensor(SensorEntity):
    """Exposes BLE Mesh MIoT events (`0xC8`/`0xCB`) and all raw `siid:piid` readings for Mesh sensors."""

    _attr_should_poll = False
    _attr_force_update = True
    _attr_icon = "mdi:radar"

    def __init__(self, coordinator: XiaomiMeshCoordinator, dev: MeshDevice) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_event"
        self._attr_name = f"{dev.name or dev.did} Event"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.did)},
            name=dev.name or dev.did,
            manufacturer="Xiaomi",
            model=dev.model or "BLE Mesh Sensor",
        )

    @property
    def native_value(self):
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        return (dev.last_event or None) if dev is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        if dev is None:
            return {}
        return {"values": {f"{s}:{p}": v for (s, p), v in dev.last_values.items()}}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))


class XiaomiMeshPropertySensor(RestoreEntity, SensorEntity):
    """Exposes a numeric/status MIoT `(siid, piid)` telemetry property for a BLE Mesh sensor."""

    _attr_should_poll = False

    def __init__(self, coordinator: XiaomiMeshCoordinator, dev: MeshDevice, siid: int, piid: int, label: str) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._siid = siid
        self._piid = piid
        self._restored: object = None
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_p_{siid}_{piid}"
        self._attr_name = f"{dev.name or dev.did} {label}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.did)},
            name=dev.name or dev.did,
            manufacturer="Xiaomi",
            model=dev.model or "BLE Mesh Sensor",
        )

    @property
    def native_value(self):
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        if dev is not None and (self._siid, self._piid) in dev.last_values:
            return dev.last_values[(self._siid, self._piid)]
        return self._restored

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            try:
                fval = float(last.state)
                self._restored = int(fval) if fval.is_integer() and "." not in last.state else fval
            except ValueError:
                self._restored = last.state
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))


class XiaomiMeshProxyStatusSensor(SensorEntity):
    """Shows currently connected Xiaomi Mesh GATT Proxy node MAC & full network diagnostics."""

    _attr_should_poll = False
    _attr_icon = "mdi:bluetooth-connect"

    def __init__(self, coordinator: XiaomiMeshCoordinator, entry_id: str) -> None:
        self._coordinator = coordinator
        self._attr_unique_id = f"{DOMAIN}_{entry_id}_active_proxy"
        self._attr_name = "Xiaomi Mesh Active GATT Proxy"

    @property
    def native_value(self) -> str:
        return self._coordinator.active_proxy_mac or "disconnected"

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        mesh = self._coordinator.mesh
        return {
            "keys_ready": mesh.keys_ready,
            "network_id": mesh.network_id.hex() if mesh.keys_ready else "",
            "unicast_address": f"0x{mesh.unicast_address:04X}",
            "iv_index": mesh.iv_index,
            "seq": mesh.seq,
            "active_proxy_source": self._coordinator.active_proxy_source or "none",
            "direct_proxies_online": self._coordinator.direct_proxies_online,
            "auto_discover": self._coordinator.auto_discover,
            "next_free_address": f"0x{self._coordinator.suggest_next_unicast_address():04X}",
            "discovered_addresses": [
                f"0x{d.pri_address:04X} ({d.category})"
                for d in self._coordinator.discovered_unsaved_devices
            ],
            "mismatched_network_ids": sorted(self._coordinator.all_mismatched_network_ids),
            "nearby_unprov_sig_macs": sorted(self._coordinator.all_nearby_unprov_sig.keys()),
            "nearby_unprov_xiaomi_macs": sorted(self._coordinator.all_nearby_unprov_xiaomi.keys()),
            "nearby_mibeacon_macs": sorted(self._coordinator.all_nearby_mibeacon.keys()),
            "last_gatt_error": self._coordinator.last_gatt_error or self._coordinator.pool.last_gatt_error,
        }

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))


class XiaomiMiBeaconSensor(RestoreEntity, SensorEntity):
    """Passive MiBeacon 0xFE95 sensor entity fed via ESPHome proxies."""

    _attr_should_poll = False

    def __init__(self, coordinator: XiaomiMeshCoordinator, mac: str, dev_name: str, key: str) -> None:
        self._coordinator = coordinator
        self._mac = mac
        self._key = key
        self._restored: object = None
        dc, unit, sc = _SENSOR_META[key]
        if dc is not None:
            self._attr_device_class = dc
        if unit is not None:
            self._attr_native_unit_of_measurement = unit
        if sc is not None:
            self._attr_state_class = sc
        if key == "action":
            self._attr_force_update = True
        self._attr_unique_id = f"{DOMAIN}_{mac.replace(':', '').lower()}_{key}"
        self._attr_name = f"{dev_name} {key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"ble_{mac.replace(':', '').lower()}")},
            name=dev_name,
            manufacturer="Xiaomi",
            model="MiBeacon BLE",
        )

    @property
    def native_value(self):
        val = self._coordinator.mibeacon_states.get(self._mac, {}).get(self._key)
        if val is not None:
            return val
        return self._restored

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._key != "action":
            last = await self.async_get_last_state()
            if last is not None and last.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
                try:
                    fval = float(last.state)
                    self._restored = int(fval) if fval.is_integer() and "." not in last.state else fval
                except ValueError:
                    self._restored = last.state
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))
