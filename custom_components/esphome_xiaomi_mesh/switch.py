"""Switch & plug entities for Xiaomi BLE Mesh 1..N gang switches."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .core import (
    XiaomiMeshConfigEntry,
    XiaomiMeshCoordinator,
    mesh_device_info,
    prune_unexposed_keys,
)
from .core._entity_base import (
    XiaomiMeshEntityMixin,
    async_setup_mesh_platform,
    collect_new_spec_entities,
    entity_category_from_spec,
)
from .mesh import MeshDevice, MiotSpecProperty


def _is_group_device(dev: MeshDevice) -> bool:
    return bool(getattr(dev, "is_group", False) or (0xC000 <= int(dev.pri_address or 0) <= 0xFEFF))


def _is_outlet_device(dev: MeshDevice) -> bool:
    if dev.category in ("plug", "outlet"):
        return True
    if dev.spec is not None and getattr(dev.spec, "is_outlet", False):
        return True
    model_low = (dev.model or "").strip().lower()
    return ".plug." in model_low or ".outlet." in model_low


async def async_setup_entry(
    hass: HomeAssistant,
    entry: XiaomiMeshConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    created: set[tuple[str, int]] = set()
    created_spec: set[tuple[str, int, int]] = set()

    def _collect_switches() -> list[SwitchEntity]:
        prune_unexposed_keys(coordinator, created, lambda k: k[0])
        new_entities: list[SwitchEntity] = []
        for dev in list(coordinator.mesh.devices_by_did.values()):
            if not coordinator.is_device_exposed(dev) or dev.category not in ("switch", "plug", "outlet"):
                continue
            channels = (
                list(dev.spec.switch_siids)
                if dev.category == "outlet" and dev.spec is not None and dev.spec.switch_siids
                else dev.switch_siids()
            )
            for idx, siid in enumerate(channels):
                key = (dev.did, siid)
                if key in created:
                    continue
                created.add(key)
                new_entities.append(XiaomiMeshSwitch(coordinator, dev, idx, siid, len(channels)))
        new_entities.extend(
            collect_new_spec_entities(coordinator, "switch", created_spec, XiaomiMeshSpecSwitch)
        )
        return new_entities

    async_setup_mesh_platform(entry, async_add_entities, _collect_switches)


class XiaomiMeshSwitch(XiaomiMeshEntityMixin, RestoreEntity, SwitchEntity):
    """Single channel of a Xiaomi BLE Mesh switch or smart plug."""

    def __init__(
        self,
        coordinator: XiaomiMeshCoordinator,
        dev: MeshDevice,
        elem_idx: int,
        siid: int | None = None,
        total_channels: int | None = None,
    ) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._siid = siid if siid is not None else (2 + elem_idx)
        total = total_channels if total_channels is not None else max(1, dev.ele_num)
        self._label = f"{dev.name or dev.did} Ch{elem_idx + 1}" if total > 1 else (dev.name or dev.did)
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_ch{self._siid}"
        if total > 1:
            self._attr_translation_key = "channel"
            self._attr_translation_placeholders = {"channel": str(elem_idx + 1)}
        else:
            self._attr_name = None
        self._attr_device_class = SwitchDeviceClass.OUTLET if _is_outlet_device(dev) else SwitchDeviceClass.SWITCH
        if _is_group_device(dev):
            self._attr_assumed_state = True
        self._attr_device_info = mesh_device_info(dev)

    @property
    def is_on(self) -> bool | None:
        dev = self._dev
        if dev is None or (self._siid, 1) not in dev.last_values:
            return None
        return bool(dev.last_values[(self._siid, 1)])

    def _state_snapshot(self) -> tuple[bool, bool | None]:
        return (self.available, self.is_on)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        dev = self._dev
        if dev is not None and (self._siid, 1) not in dev.last_values:
            last = await self.async_get_last_state()
            if last is not None and last.state in (STATE_ON, STATE_OFF):
                dev.last_values[(self._siid, 1)] = last.state == STATE_ON
        self._subscribe_mesh_updates()

    async def async_turn_on(self, **kwargs: Any) -> None:
        ok, reason = await self._coordinator.async_set_property_detailed(self._did, self._siid, 1, True)
        if not ok:
            raise HomeAssistantError(f"Failed to turn on {self._label}: {reason}")

    async def async_turn_off(self, **kwargs: Any) -> None:
        ok, reason = await self._coordinator.async_set_property_detailed(self._did, self._siid, 1, False)
        if not ok:
            raise HomeAssistantError(f"Failed to turn off {self._label}: {reason}")


class XiaomiMeshSpecSwitch(XiaomiMeshEntityMixin, RestoreEntity, SwitchEntity):
    """Writable MIoT-Spec boolean setting (indicator light, night mode, relay lock, etc.)."""

    def __init__(
        self,
        coordinator: XiaomiMeshCoordinator,
        dev: MeshDevice,
        prop: MiotSpecProperty,
    ) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._prop = prop
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_spec_sw_{prop.siid}_{prop.piid}"
        self._attr_name = prop.name
        self._attr_device_class = SwitchDeviceClass.SWITCH
        self._attr_entity_category = entity_category_from_spec(prop)
        if prop.icon:
            self._attr_icon = prop.icon
        if _is_group_device(dev):
            self._attr_assumed_state = True
        self._attr_device_info = mesh_device_info(dev)

    @property
    def is_on(self) -> bool | None:
        dev = self._dev
        key = (self._prop.siid, self._prop.piid)
        if dev is None or key not in dev.last_values:
            return None
        return bool(dev.last_values[key])

    def _state_snapshot(self) -> tuple[bool, bool | None]:
        return (self.available, self.is_on)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        dev = self._dev
        key = (self._prop.siid, self._prop.piid)
        if dev is not None and key not in dev.last_values:
            last = await self.async_get_last_state()
            if last is not None and last.state in (STATE_ON, STATE_OFF):
                dev.last_values[key] = last.state == STATE_ON
        self._subscribe_mesh_updates()

    async def async_turn_on(self, **kwargs: Any) -> None:
        ok, reason = await self._coordinator.async_set_property_detailed(
            self._did, self._prop.siid, self._prop.piid, True
        )
        if not ok:
            raise HomeAssistantError(f"Failed to turn on {self._attr_name}: {reason}")

    async def async_turn_off(self, **kwargs: Any) -> None:
        ok, reason = await self._coordinator.async_set_property_detailed(
            self._did, self._prop.siid, self._prop.piid, False
        )
        if not ok:
            raise HomeAssistantError(f"Failed to turn off {self._attr_name}: {reason}")
