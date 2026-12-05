"""Binary sensor entities for Xiaomi MiBeacon & BLE Mesh occupancy/presence/door/moisture/smoke/gas sensors."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from ._mesh_crypto import MeshDevice
from .const import DOMAIN
from .coordinator import XiaomiMeshCoordinator

_BINARY_META = {
    "occupancy": BinarySensorDeviceClass.OCCUPANCY,
    "opening": BinarySensorDeviceClass.DOOR,
    "light": BinarySensorDeviceClass.LIGHT,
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
    created_mesh: set[str] = set()
    initial: list[BinarySensorEntity] = []
    for dev in list(coordinator.mesh.devices_by_did.values()):
        if coordinator.is_device_exposed(dev) and dev.category == "sensor":
            created_mesh.add(dev.did)
            initial.append(XiaomiMeshOccupancyBinarySensor(coordinator, dev))
    for mac, meta in coordinator.mibeacon_keys.items():
        name = str(meta.get("name") or f"MiBeacon {mac[-5:]}")
        for key, dc in _BINARY_META.items():
            initial.append(XiaomiMiBeaconBinarySensor(coordinator, mac, name, key, dc))
    async_add_entities(initial)

    @callback
    def _discover_binary_sensors() -> None:
        for did in list(created_mesh):
            dev_cur = coordinator.mesh.devices_by_did.get(did)
            if dev_cur is None or not coordinator.is_device_exposed(dev_cur):
                created_mesh.discard(did)
        new_entities: list[BinarySensorEntity] = []
        for dev in list(coordinator.mesh.devices_by_did.values()):
            if not coordinator.is_device_exposed(dev) or dev.category != "sensor" or dev.did in created_mesh:
                continue
            created_mesh.add(dev.did)
            new_entities.append(XiaomiMeshOccupancyBinarySensor(coordinator, dev))
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_discover_binary_sensors))


class XiaomiMeshOccupancyBinarySensor(RestoreEntity, BinarySensorEntity):
    """BLE Mesh presence/occupancy sensor (`category='sensor'`, primary property `2:1`)."""

    _attr_should_poll = False
    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    def __init__(self, coordinator: XiaomiMeshCoordinator, dev: MeshDevice) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_occupancy"
        self._attr_name = f"{dev.name or dev.did} Occupancy"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.did)},
            name=dev.name or dev.did,
            manufacturer="Xiaomi",
            model=dev.model or "BLE Mesh Sensor",
        )

    @property
    def is_on(self) -> bool | None:
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        if dev is None or (2, 1) not in dev.last_values:
            return None
        return bool(dev.last_values[(2, 1)])

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        if dev is None:
            return {}
        return {
            "values": {f"{s}:{p}": v for (s, p), v in dev.last_values.items()},
            "last_event": dev.last_event,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        if dev is not None and (2, 1) not in dev.last_values:
            last = await self.async_get_last_state()
            if last is not None and last.state in (STATE_ON, STATE_OFF):
                dev.last_values[(2, 1)] = last.state == STATE_ON
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))


class XiaomiMiBeaconBinarySensor(RestoreEntity, BinarySensorEntity):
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
        self._restored: bool | None = None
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
        if val is not None:
            return str(val).upper() == "ON"
        return self._restored

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in (STATE_ON, STATE_OFF):
            self._restored = last.state == STATE_ON
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))
