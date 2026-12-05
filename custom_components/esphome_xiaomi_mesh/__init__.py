"""Native Home Assistant integration for Xiaomi BLE Mesh 1.0/2.0 & MiBeacon via ESPHome proxies."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store

from .const import CONF_DEVICES, CONF_MIBEACON_DEVICES, DOMAIN, PLATFORMS
from .coordinator import RUNTIME_STORE_VERSION, XiaomiMeshCoordinator, runtime_store_key

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up ESPHome Xiaomi BLE Mesh from a config entry."""
    coordinator = XiaomiMeshCoordinator(hass, entry)
    await coordinator.async_start()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    async def _on_ha_stop(_event: Event) -> None:
        await coordinator.async_stop()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_ha_stop))
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        await coordinator.async_stop()
        raise
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    coordinator: XiaomiMeshCoordinator | None = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is not None and coordinator._suppress_reload:
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: XiaomiMeshCoordinator | None = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        if coordinator is not None:
            await coordinator.async_stop()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clean up runtime storage when the integration entry is deleted."""
    store: Store[dict] = Store(hass, RUNTIME_STORE_VERSION, runtime_store_key(entry.entry_id))
    await store.async_remove()


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    device_entry: dr.DeviceEntry,
) -> bool:
    """Remove a Mesh or MiBeacon device cleanly when deleted from the HA Device Registry."""
    idents = {ident for domain, ident in device_entry.identifiers if domain == DOMAIN and ident}
    coordinator: XiaomiMeshCoordinator | None = hass.data.get(DOMAIN, {}).get(config_entry.entry_id)
    if coordinator is not None:
        if idents:
            await coordinator.async_remove_device_identifiers(idents)
        return True

    if idents:
        mesh_dids = {x for x in idents if not x.startswith("ble_")}
        mibeacon_ids = {x.lower() for x in idents if x.startswith("ble_")}

        def _strip(cfg: dict) -> dict:
            out = dict(cfg)
            if mesh_dids and isinstance(out.get(CONF_DEVICES), list):
                out[CONF_DEVICES] = [
                    d for d in out[CONF_DEVICES] if not (isinstance(d, dict) and str(d.get("did") or "") in mesh_dids)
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

        new_data = _strip(dict(config_entry.data))
        new_opts = _strip(dict(config_entry.options))
        update_fn = getattr(hass.config_entries, "async_update_entry", None)
        if update_fn is not None:
            update_fn(config_entry, data=new_data, options=new_opts)
        else:
            config_entry.data.clear()
            config_entry.data.update(new_data)
            config_entry.options.clear()
            config_entry.options.update(new_opts)
    return True
