"""Polls the device."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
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

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await self.client.state()
        except AuthError as error:
            raise ConfigEntryAuthFailed from error
        except MeshBusError as error:
            raise UpdateFailed(str(error)) from error

    def meter(self, meter_id: str) -> dict[str, Any] | None:
        """Return one meter, if the device still has it."""
        return next((m for m in self.data["meters"] if m["id"] == meter_id), None)
