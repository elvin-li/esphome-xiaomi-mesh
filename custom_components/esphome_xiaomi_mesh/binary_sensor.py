"""Binary sensor entities for Xiaomi MiBeacon occupancy/door/moisture/smoke/gas sensors."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import XiaomiMeshCoordinator

_BINARY_META = {
    "occupancy": BinarySensorDeviceClass.OCCUPANCY,
    "opening": BinarySensorDeviceClass.DOOR,
    "moisture": BinarySensorDeviceClass.MOISTURE,
    "smoke": BinarySensorDeviceClass.SMOKE,
    "gas": BinarySensorDeviceClass.GAS,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: XiaomiMeshCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[BinarySensorEntity] = []
    for mac, meta in coordinator._mibeacon_keys.items():  # noqa: SLF001
        name = str(meta.get("name") or f"MiBeacon {mac[-5:]}")
        for key, dc in _BINARY_META.items():
            entities.append(XiaomiMiBeaconBinarySensor(coordinator, mac, name, key, dc))
    async_add_entities(entities)


class XiaomiMiBeaconBinarySensor(BinarySensorEntity):
    """Passive MiBeacon 0xFE95 binary sensor entity."""

    _attr_should_poll = False

    def __init__(
        self,
        coordinator: XiaomiMeshCoordinator,
        mac: str,
        dev_name: str,
        key: str,
        device_class: BinarySensorDeviceClass,
    ) -> None:
        self._coordinator = coordinator
        self._mac = mac
        self._key = key
        self._attr_device_class = device_class
        self._attr_unique_id = f"{DOMAIN}_{mac.replace(':', '').lower()}_{key}"
        self._attr_name = f"{dev_name} {key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"ble_{mac.replace(':', '').lower()}")},
            name=dev_name,
            manufacturer="Xiaomi",
            model="MiBeacon BLE",
        )

    @property
    def is_on(self) -> bool | None:
        val = self._coordinator.mibeacon_states.get(self._mac, {}).get(self._key)
        if val is None:
            return None
        return str(val).upper() == "ON"

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))
