"""MeshBus: wM-Bus meters and Meshtastic on a former LoRaWAN hotspot."""

from __future__ import annotations

from homeassistant.const import CONF_HOST, CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import Client
from .const import DOMAIN
from .coordinator import Coordinator, MeshBusEntry
from .entity import box_info

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR, Platform.UPDATE]


async def async_setup_entry(hass: HomeAssistant, entry: MeshBusEntry) -> bool:
    """Connect to a device."""
    client = Client(async_get_clientsession(hass), entry.data[CONF_HOST], entry.data[CONF_TOKEN])
    coordinator = Coordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    # Meters point at this device, so it has to exist before them.
    coordinator.box_device_id = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **box_info(coordinator)
    ).id
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MeshBusEntry) -> bool:
    """Disconnect from a device."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: MeshBusEntry, device: dr.DeviceEntry
) -> bool:
    """Allow removing meters the device no longer has."""
    present = {m["id"] for m in entry.runtime_data.data["meters"]} | {entry.unique_id}
    return not any(domain == DOMAIN and name in present for domain, name in device.identifiers)
