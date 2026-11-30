"""Sensor entities for Xiaomi MiBeacon (0xFE95) & Mesh diagnostic status."""
from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import XiaomiMeshCoordinator

_SENSOR_META = {
    "temperature": (SensorDeviceClass.TEMPERATURE, "°C", SensorStateClass.MEASUREMENT),
    "humidity": (SensorDeviceClass.HUMIDITY, "%", SensorStateClass.MEASUREMENT),
    "battery": (SensorDeviceClass.BATTERY, "%", SensorStateClass.MEASUREMENT),
    "illuminance": (SensorDeviceClass.ILLUMINANCE, "lx", SensorStateClass.MEASUREMENT),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: XiaomiMeshCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = [XiaomiMeshProxyStatusSensor(coordinator, entry.entry_id)]
    for mac, meta in coordinator._mibeacon_keys.items():  # noqa: SLF001
        name = str(meta.get("name") or f"MiBeacon {mac[-5:]}")
        for key in ("temperature", "humidity", "battery", "illuminance"):
            entities.append(XiaomiMiBeaconSensor(coordinator, mac, name, key))
    async_add_entities(entities)


class XiaomiMeshProxyStatusSensor(SensorEntity):
    """Shows currently connected Xiaomi Mesh GATT Proxy node MAC."""

    _attr_should_poll = False
    _attr_icon = "mdi:bluetooth-connect"

    def __init__(self, coordinator: XiaomiMeshCoordinator, entry_id: str) -> None:
        self._coordinator = coordinator
        self._attr_unique_id = f"{DOMAIN}_{entry_id}_active_proxy"
        self._attr_name = "Xiaomi Mesh Active GATT Proxy"

    @property
    def native_value(self) -> str:
        return self._coordinator.active_proxy_mac or "disconnected"

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))


class XiaomiMiBeaconSensor(SensorEntity):
    """Passive MiBeacon 0xFE95 sensor entity fed via ESPHome proxies."""

    _attr_should_poll = False

    def __init__(self, coordinator: XiaomiMeshCoordinator, mac: str, dev_name: str, key: str) -> None:
        self._coordinator = coordinator
        self._mac = mac
        self._key = key
        dc, unit, sc = _SENSOR_META[key]
        self._attr_device_class = dc
        self._attr_native_unit_of_measurement = unit
        self._attr_state_class = sc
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
        return self._coordinator.mibeacon_states.get(self._mac, {}).get(self._key)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))
