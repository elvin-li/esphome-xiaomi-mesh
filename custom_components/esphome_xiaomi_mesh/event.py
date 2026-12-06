"""Event entities for MIoT-Spec wireless button & switch events (click, double_click, long_press, etc.)."""
from __future__ import annotations

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .core import (
    XiaomiMeshConfigEntry,
    XiaomiMeshCoordinator,
    mesh_device_info,
    prune_unexposed_keys,
)
from .mesh import MeshDevice, MiotEventGroup


async def async_setup_entry(
    hass: HomeAssistant,
    entry: XiaomiMeshConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    created: set[tuple[str, int]] = set()

    @callback
    def _discover_events() -> None:
        prune_unexposed_keys(coordinator, created, lambda k: k[0])
        new_entities: list[XiaomiMeshEventEntity] = []
        for dev in list(coordinator.mesh.devices_by_did.values()):
            if not coordinator.is_device_exposed(dev) or dev.spec is None:
                continue
            for grp in dev.spec.event_groups:
                key = (dev.did, grp.siid)
                if key in created:
                    continue
                created.add(key)
                new_entities.append(XiaomiMeshEventEntity(coordinator, dev, grp))
        if new_entities:
            async_add_entities(new_entities)

    _discover_events()
    entry.async_on_unload(coordinator.async_add_listener(_discover_events))


class XiaomiMeshEventEntity(EventEntity):
    """Home Assistant `event` entity triggered on incoming MIoT `0xC8`/`0xCB` events."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: XiaomiMeshCoordinator,
        dev: MeshDevice,
        group: MiotEventGroup,
    ) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._group = group
        self._eiid_to_slug = {ev.eiid: ev.slug for ev in group.events}
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_ev_{group.siid}"
        self._attr_name = group.name
        self._attr_event_types = list(group.event_types)
        if group.service_type in ("switch-sensor", "switch", "gateway"):
            self._attr_device_class = EventDeviceClass.BUTTON
        self._attr_device_info = mesh_device_info(dev)

    @property
    def available(self) -> bool:
        return self._coordinator.mesh.devices_by_did.get(self._did) is not None

    @callback
    def _on_mesh_event(self, did: str, siid: int, eiid: int, ev_out: dict) -> None:
        if did != self._did or siid != self._group.siid:
            return
        slug = self._eiid_to_slug.get(eiid)
        if not slug:
            return
        self._trigger_event(
            slug,
            {
                "siid": siid,
                "eiid": eiid,
                "data_hex": str(ev_out.get("data_hex") or ""),
            },
        )
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._coordinator.async_add_event_listener(self._on_mesh_event))
