"""Shared entity, DeviceInfo, state-restore, and ConfigEntry helpers for HACS platforms."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any, TypeVar

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo

from ._mesh_crypto import MeshDevice
from ._miot_spec import MiotSpecProperty
from .const import CONF_DEVICES, CONF_MIBEACON_DEVICES, DOMAIN

try:
    from homeassistant.const import EntityCategory
except ImportError:  # pragma: no cover - lightweight test stubs
    EntityCategory = None  # type: ignore[assignment,misc]

if TYPE_CHECKING:
    from .coordinator import XiaomiMeshCoordinator

_K = TypeVar("_K")


def mesh_device_info(dev: MeshDevice, *, default_model: str | None = None) -> DeviceInfo:
    """Build Home Assistant `DeviceInfo` for a Xiaomi BLE Mesh device."""
    return DeviceInfo(
        identifiers={(DOMAIN, dev.did)},
        name=dev.name or dev.did,
        manufacturer="Xiaomi",
        model=dev.model or default_model or f"BLE Mesh ({dev.category})",
    )


def mibeacon_device_info(mac: str, dev_name: str) -> DeviceInfo:
    """Build Home Assistant `DeviceInfo` for a passive MiBeacon (`0xFE95`) device."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"ble_{mac.replace(':', '').lower()}")},
        name=dev_name,
        manufacturer="Xiaomi",
        model="MiBeacon BLE",
    )


def parse_restored_number(raw_state: str) -> int | float | str:
    """Parse a restored numeric sensor state string back to `int`, `float`, or raw `str`."""
    try:
        fval = float(raw_state)
        return int(fval) if fval.is_integer() and "." not in raw_state else fval
    except ValueError:
        return raw_state


def prune_unexposed_keys(
    coordinator: XiaomiMeshCoordinator,
    created: set[_K],
    get_did: Callable[[_K], str],
) -> None:
    """Discard tracked entity keys whose backing Mesh device was removed or unexposed."""
    for key in list(created):
        dev_cur = coordinator.mesh.devices_by_did.get(get_did(key))
        if dev_cur is None or not coordinator.is_device_exposed(dev_cur):
            created.discard(key)


def strip_device_identifiers_from_config(
    cfg: dict[str, Any],
    mesh_dids: set[str],
    mibeacon_ids: set[str],
) -> dict[str, Any]:
    """Return a shallow copy of a ConfigEntry data/options dict with deleted devices removed."""
    out = dict(cfg)
    if mesh_dids and isinstance(out.get(CONF_DEVICES), list):
        out[CONF_DEVICES] = [
            d
            for d in out[CONF_DEVICES]
            if not (isinstance(d, dict) and str(d.get("did") or "") in mesh_dids)
        ]
    if mibeacon_ids and isinstance(out.get(CONF_MIBEACON_DEVICES), list):
        out[CONF_MIBEACON_DEVICES] = [
            d
            for d in out[CONF_MIBEACON_DEVICES]
            if not (
                isinstance(d, dict)
                and (
                    str(d.get("did") or "").lower() in mibeacon_ids
                    or f"ble_{str(d.get('mac') or '').replace(':', '').lower()}" in mibeacon_ids
                )
            )
        ]
    return out


def update_config_entry_data(
    hass: HomeAssistant,
    entry: ConfigEntry,
    data: dict[str, Any],
    options: dict[str, Any],
) -> None:
    """Update ConfigEntry `data` and `options`, supporting both HA Core and lightweight stubs."""
    update_fn = getattr(hass.config_entries, "async_update_entry", None)
    if update_fn is not None:
        update_fn(entry, data=data, options=options)
    else:
        entry.data.clear()
        entry.data.update(data)
        entry.options.clear()
        entry.options.update(options)


def config_entity_category(is_config: bool) -> Any:
    """Return `EntityCategory.CONFIG` for configuration settings when available."""
    if is_config and EntityCategory is not None:
        return EntityCategory.CONFIG
    return None


def iter_spec_properties(
    coordinator: XiaomiMeshCoordinator,
    entity_kind: str,
) -> Iterator[tuple[MeshDevice, MiotSpecProperty]]:
    """Yield `(device, spec_property)` pairs for all exposed devices matching `entity_kind`."""
    for dev in list(coordinator.mesh.devices_by_did.values()):
        if not coordinator.is_device_exposed(dev) or dev.spec is None:
            continue
        for prop in dev.spec.extended_properties:
            if prop.entity_kind == entity_kind:
                yield dev, prop
