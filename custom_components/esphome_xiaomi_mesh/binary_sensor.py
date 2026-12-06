"""Binary sensor entities for Xiaomi MiBeacon & BLE Mesh occupancy/presence/door/moisture/smoke/gas sensors."""
from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .core import (
    XiaomiMeshConfigEntry,
    XiaomiMeshCoordinator,
    iter_spec_properties,
    mesh_device_info,
    mibeacon_device_info,
    prune_unexposed_keys,
)
from .mesh import MeshDevice, MiotSpecProperty

_MIBEACON_BINARY_DESCRIPTIONS: tuple[BinarySensorEntityDescription, ...] = (
    BinarySensorEntityDescription(
        key="occupancy",
        translation_key="occupancy",
        device_class=BinarySensorDeviceClass.OCCUPANCY,
    ),
    BinarySensorEntityDescription(
        key="opening",
        translation_key="opening",
        device_class=BinarySensorDeviceClass.DOOR,
    ),
    BinarySensorEntityDescription(
        key="light",
        translation_key="light",
        device_class=BinarySensorDeviceClass.LIGHT,
    ),
    BinarySensorEntityDescription(
        key="moisture",
        translation_key="moisture",
        device_class=BinarySensorDeviceClass.MOISTURE,
    ),
    BinarySensorEntityDescription(
        key="smoke",
        translation_key="smoke",
        device_class=BinarySensorDeviceClass.SMOKE,
    ),
    BinarySensorEntityDescription(
        key="gas",
        translation_key="gas",
        device_class=BinarySensorDeviceClass.GAS,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: XiaomiMeshConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    created_mesh: set[str] = set()
    created_spec: set[tuple[str, int, int]] = set()
    initial: list[BinarySensorEntity] = []
    for dev in list(coordinator.mesh.devices_by_did.values()):
        if coordinator.is_device_exposed(dev) and dev.category == "sensor":
            created_mesh.add(dev.did)
            initial.append(XiaomiMeshOccupancyBinarySensor(coordinator, dev))
    for dev, prop in iter_spec_properties(coordinator, "binary_sensor"):
        created_spec.add((dev.did, prop.siid, prop.piid))
        initial.append(XiaomiMeshSpecBinarySensor(coordinator, dev, prop))
    for mac, meta in coordinator.mibeacon_keys.items():
        name = str(meta.get("name") or f"MiBeacon {mac[-5:]}")
        initial.extend(
            XiaomiMiBeaconBinarySensor(coordinator, mac, name, desc)
            for desc in _MIBEACON_BINARY_DESCRIPTIONS
        )
    async_add_entities(initial)

    @callback
    def _discover_binary_sensors() -> None:
        prune_unexposed_keys(coordinator, created_mesh, lambda did: did)
        prune_unexposed_keys(coordinator, created_spec, lambda k: k[0])
        new_entities: list[BinarySensorEntity] = []
        for dev in list(coordinator.mesh.devices_by_did.values()):
            if not coordinator.is_device_exposed(dev) or dev.category != "sensor" or dev.did in created_mesh:
                continue
            created_mesh.add(dev.did)
            new_entities.append(XiaomiMeshOccupancyBinarySensor(coordinator, dev))
        for dev, prop in iter_spec_properties(coordinator, "binary_sensor"):
            skey = (dev.did, prop.siid, prop.piid)
            if skey in created_spec:
                continue
            created_spec.add(skey)
            new_entities.append(XiaomiMeshSpecBinarySensor(coordinator, dev, prop))
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_discover_binary_sensors))


class XiaomiMeshOccupancyBinarySensor(RestoreEntity, BinarySensorEntity):
    """BLE Mesh presence/occupancy sensor (`category='sensor'`, primary property `2:1`)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "occupancy"
    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    def __init__(self, coordinator: XiaomiMeshCoordinator, dev: MeshDevice) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_occupancy"
        self._attr_device_info = mesh_device_info(dev, default_model="BLE Mesh Sensor")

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

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: XiaomiMeshCoordinator,
        mac: str,
        dev_name: str,
        description: BinarySensorEntityDescription,
    ) -> None:
        self._coordinator = coordinator
        self._mac = mac
        self.entity_description = description
        self._restored: bool | None = None
        self._attr_unique_id = f"{DOMAIN}_{mac.replace(':', '').lower()}_{description.key}"
        self._attr_device_info = mibeacon_device_info(mac, dev_name)

    @property
    def is_on(self) -> bool | None:
        val = self._coordinator.mibeacon_states.get(self._mac, {}).get(self.entity_description.key)
        if val is not None:
            return str(val).upper() == "ON"
        return self._restored

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in (STATE_ON, STATE_OFF):
            self._restored = last.state == STATE_ON
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))


class XiaomiMeshSpecBinarySensor(RestoreEntity, BinarySensorEntity):
    """Read-only MIoT-Spec boolean sensor (e.g. proximity/occupy on screen switches)."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: XiaomiMeshCoordinator,
        dev: MeshDevice,
        prop: MiotSpecProperty,
    ) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._prop = prop
        self._restored: bool | None = None
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_spec_bs_{prop.siid}_{prop.piid}"
        self._attr_name = prop.name
        if "occupy" in prop.prop_type or "occupancy" in prop.prop_type or "motion" in prop.prop_type:
            self._attr_device_class = BinarySensorDeviceClass.OCCUPANCY
        self._attr_device_info = mesh_device_info(dev)

    @property
    def is_on(self) -> bool | None:
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        key = (self._prop.siid, self._prop.piid)
        if dev is not None and key in dev.last_values:
            return bool(dev.last_values[key])
        return self._restored

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in (STATE_ON, STATE_OFF):
            self._restored = last.state == STATE_ON
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))
