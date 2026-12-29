"""Polls the device."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AuthError, Client, MeshBusError
from .const import DOMAIN, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

type MeshBusEntry = ConfigEntry[Coordinator]


class Coordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Holds the last state of one device."""

    config_entry: MeshBusEntry

    def __init__(self, hass: HomeAssistant, entry: MeshBusEntry, client: Client) -> None:
        """Set up polling."""
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=UPDATE_INTERVAL)
        self.client = client
        self.box_device_id = ""

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            data = await self.client.state()
        except AuthError as error:
            raise ConfigEntryAuthFailed from error
        except MeshBusError as error:
            raise UpdateFailed(str(error)) from error
        self._note_changes(data)
        return data

    @property
    def device_name(self) -> str:
        """The name from the panel, or the one on the label."""
        return self._name(self.data)

    def _name(self, data: dict[str, Any]) -> str:
        return data["name"] if data["name"] != "MeshBus" else f"MeshBus {self.config_entry.unique_id}"

    def _note_changes(self, data: dict[str, Any]) -> None:
        """Show a new version or name on the device page."""
        registry = dr.async_get(self.hass)
        mine = (DOMAIN, str(self.config_entry.unique_id))
        entries = dr.async_entries_for_config_entry(registry, self.config_entry.entry_id)
        device = next((d for d in entries if mine in d.identifiers), None)
        if device and (device.sw_version, device.name) != (data["version"], self._name(data)):
            registry.async_update_device(device.id, sw_version=data["version"], name=self._name(data))

    def meter(self, meter_id: str) -> dict[str, Any] | None:
        """Return one meter, if the device still has it."""
        return next((m for m in self.data["meters"] if m["id"] == meter_id), None)
