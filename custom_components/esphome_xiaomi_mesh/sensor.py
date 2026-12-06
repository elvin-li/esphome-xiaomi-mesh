"""Sensor entities for Xiaomi MiBeacon (0xFE95), BLE Mesh sensors & proxy diagnostics."""
from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .core import (
    XiaomiMeshConfigEntry,
    XiaomiMeshCoordinator,
    hub_device_info,
    iter_spec_properties,
    mesh_device_info,
    mibeacon_device_info,
    parse_restored_number,
    prune_unexposed_keys,
)
from .mesh import MeshDevice, MiotSpecProperty

_MIBEACON_SENSOR_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="temperature",
        translation_key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement="°C",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="humidity",
        translation_key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="battery",
        translation_key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="illuminance",
        translation_key="illuminance",
        device_class=SensorDeviceClass.ILLUMINANCE,
        native_unit_of_measurement="lx",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="no_motion_seconds",
        translation_key="no_motion_seconds",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement="s",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="action",
        translation_key="action",
    ),
)

_DEFAULT_MESH_SENSOR_PROPS: tuple[tuple[int, int, str], ...] = (
    (2, 2, "Prop 2:2"),
    (2, 3, "Prop 2:3"),
    (2, 4, "Prop 2:4"),
    (3, 1, "Prop 3:1"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: XiaomiMeshConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    created_mesh_events: set[str] = set()
    created_mesh_props: set[tuple[str, int, int]] = set()
    created_spec_sensors: set[tuple[str, int, int]] = set()
    entities: list[SensorEntity] = [XiaomiMeshProxyStatusSensor(coordinator, entry.entry_id)]

    def _collect_mesh_sensors(target: list[SensorEntity]) -> None:
        for dev in list(coordinator.mesh.devices_by_did.values()):
            if not coordinator.is_device_exposed(dev):
                continue
            has_spec_events = bool(dev.spec is not None and dev.spec.event_groups)
            if (dev.category == "sensor" or has_spec_events or dev.last_event) and dev.did not in created_mesh_events:
                created_mesh_events.add(dev.did)
                target.append(XiaomiMeshEventSensor(coordinator, dev))
            if dev.category != "sensor":
                continue
            spec_prop_keys = (
                {(p.siid, p.piid) for p in dev.spec.extended_properties}
                if dev.spec is not None
                else set()
            )
            if dev.spec is None:
                for siid, piid, label in _DEFAULT_MESH_SENSOR_PROPS:
                    if (dev.did, siid, piid) not in created_mesh_props:
                        created_mesh_props.add((dev.did, siid, piid))
                        target.append(XiaomiMeshPropertySensor(coordinator, dev, siid, piid, label))
            for siid, piid in list(dev.last_values.keys()):
                if (
                    (siid, piid) == (2, 1)
                    or (siid, piid) in spec_prop_keys
                    or (dev.did, siid, piid) in created_mesh_props
                ):
                    continue
                created_mesh_props.add((dev.did, siid, piid))
                target.append(XiaomiMeshPropertySensor(coordinator, dev, siid, piid, f"Prop {siid}:{piid}"))

        for dev, prop in iter_spec_properties(coordinator, "sensor"):
            skey = (dev.did, prop.siid, prop.piid)
            if skey in created_spec_sensors:
                continue
            created_spec_sensors.add(skey)
            target.append(XiaomiMeshSpecSensor(coordinator, dev, prop))

    _collect_mesh_sensors(entities)

    for mac, meta in coordinator.mibeacon_keys.items():
        name = str(meta.get("name") or f"MiBeacon {mac[-5:]}")
        entities.extend(XiaomiMiBeaconSensor(coordinator, mac, name, desc) for desc in _MIBEACON_SENSOR_DESCRIPTIONS)

    async_add_entities(entities)

    @callback
    def _discover_dynamic_mesh_props() -> None:
        prune_unexposed_keys(coordinator, created_mesh_events, lambda did: did)
        prune_unexposed_keys(coordinator, created_mesh_props, lambda k: k[0])
        prune_unexposed_keys(coordinator, created_spec_sensors, lambda k: k[0])
        new_entities: list[SensorEntity] = []
        _collect_mesh_sensors(new_entities)
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_discover_dynamic_mesh_props))


class XiaomiMeshEventSensor(SensorEntity):
    """Exposes BLE Mesh MIoT events (`0xC8`/`0xCB`) and all raw `siid:piid` readings for Mesh sensors."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_force_update = True
    _attr_translation_key = "event"
    _attr_icon = "mdi:radar"

    def __init__(self, coordinator: XiaomiMeshCoordinator, dev: MeshDevice) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_event"
        self._attr_device_info = mesh_device_info(dev, default_model="BLE Mesh Sensor")

    @property
    def native_value(self) -> str | None:
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        if dev is None or not dev.last_event:
            return None
        return dev.last_event

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        if dev is None:
            return {}
        return {
            "values": {f"{s}:{p}": v for (s, p), v in dev.last_values.items()},
            "address": f"0x{dev.pri_address:04X}",
            "mac": dev.mac,
        }

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))


class XiaomiMeshPropertySensor(RestoreEntity, SensorEntity):
    """Numeric/raw MIoT `siid:piid` property sensor for BLE Mesh sensors (illuminance, distance, battery, etc.)."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator: XiaomiMeshCoordinator, dev: MeshDevice, siid: int, piid: int, label: str) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._siid = siid
        self._piid = piid
        self._restored: object = None
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_p_{siid}_{piid}"
        self._attr_name = label
        self._attr_device_info = mesh_device_info(dev, default_model="BLE Mesh Sensor")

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
            self._restored = parse_restored_number(last.state)
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))


class XiaomiMeshSpecSensor(RestoreEntity, SensorEntity):
    """Read-only MIoT-Spec telemetry/enum sensor with automatic unit and device class."""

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
        self._restored: object = None
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_spec_s_{prop.siid}_{prop.piid}"
        self._attr_name = prop.name
        if prop.unit and not prop.value_list:
            self._attr_native_unit_of_measurement = prop.unit
        if prop.device_class and not prop.value_list:
            dc = getattr(SensorDeviceClass, prop.device_class.upper(), None)
            if dc is not None:
                self._attr_device_class = dc
        if not prop.value_list and prop.fmt in ("uint8", "int8", "uint16", "int16", "uint32", "int32", "float"):
            self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_device_info = mesh_device_info(
            dev, default_model="BLE Mesh Sensor" if dev.category == "sensor" else None
        )

    @property
    def native_value(self):
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        key = (self._prop.siid, self._prop.piid)
        if dev is not None and key in dev.last_values:
            raw = dev.last_values[key]
            if self._prop.value_list:
                return self._prop.label_for_value(raw) or str(raw)
            return raw
        return self._restored

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            self._restored = last.state if self._prop.value_list else parse_restored_number(last.state)
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))


class XiaomiMeshProxyStatusSensor(SensorEntity):
    """Shows currently connected Xiaomi Mesh GATT Proxy node MAC & full network diagnostics."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "active_proxy"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:bluetooth-connect"

    def __init__(self, coordinator: XiaomiMeshCoordinator, entry_id: str) -> None:
        self._coordinator = coordinator
        self._attr_unique_id = f"{DOMAIN}_{entry_id}_active_proxy"
        self._attr_device_info = hub_device_info(entry_id)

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

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: XiaomiMeshCoordinator,
        mac: str,
        dev_name: str,
        description: SensorEntityDescription,
    ) -> None:
        self._coordinator = coordinator
        self._mac = mac
        self.entity_description = description
        self._restored: object = None
        if description.key == "action":
            self._attr_force_update = True
        self._attr_unique_id = f"{DOMAIN}_{mac.replace(':', '').lower()}_{description.key}"
        self._attr_device_info = mibeacon_device_info(mac, dev_name)

    @property
    def native_value(self):
        val = self._coordinator.mibeacon_states.get(self._mac, {}).get(self.entity_description.key)
        if val is not None:
            return val
        return self._restored

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.entity_description.key != "action":
            last = await self.async_get_last_state()
            if last is not None and last.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
                self._restored = parse_restored_number(last.state)
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))
