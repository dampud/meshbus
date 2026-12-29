"""Updates of the device software."""

from __future__ import annotations

from typing import Any

from homeassistant.components.update import UpdateDeviceClass, UpdateEntity, UpdateEntityFeature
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
    """Add the update, if the device is new enough to offer one."""
    if "update" in entry.runtime_data.data:
        async_add_entities([SoftwareUpdate(entry.runtime_data, "software")])


class SoftwareUpdate(BoxEntity, UpdateEntity):
    """The newest release for the device."""

    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS
    _attr_title = "MeshBus"

    @property
    def _update(self) -> dict[str, Any]:
        return self.coordinator.data["update"]

    @property
    def installed_version(self) -> str:
        """Version on the device."""
        return self._update["installed"]

    @property
    def latest_version(self) -> str:
        """Newest release."""
        return self._update["latest"]

    @property
    def release_url(self) -> str | None:
        """What changed."""
        return self._update["url"] or None

    @property
    def in_progress(self) -> bool:
        """Whether the device is installing."""
        return self._update["running"]

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        """Start the update; the device restarts its services when done."""
        try:
            await self.coordinator.client.install_update()
        except MeshBusError as error:
            raise HomeAssistantError(f"The device did not start the update: {error}") from error
        await self.coordinator.async_request_refresh()
