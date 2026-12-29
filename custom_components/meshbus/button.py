"""Restarting the device."""

from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import MeshBusError
from .coordinator import MeshBusEntry
from .entity import BoxEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: MeshBusEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the restart button, if the device is new enough to support it."""
    if "update" in entry.runtime_data.data:
        async_add_entities([RestartButton(entry.runtime_data, "restart")])


class RestartButton(BoxEntity, ButtonEntity):
    """Restarts the whole device."""

    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    async def async_press(self) -> None:
        """Restart."""
        try:
            await self.coordinator.client.restart()
        except MeshBusError as error:
            raise HomeAssistantError(f"The device did not restart: {error}") from error
