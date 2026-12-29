"""Whether the device needs attention."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import MeshBusEntry
from .entity import BoxEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: MeshBusEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the problem sensor."""
    async_add_entities([ProblemSensor(entry.runtime_data, "problem")])


class ProblemSensor(BoxEntity, BinarySensorEntity):
    """On when a self-check fails or the device cannot be reached."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        """Stay available: being unreachable is itself the problem to report."""
        return True

    @property
    def is_on(self) -> bool:
        """Return True when something is wrong."""
        return not self.coordinator.last_update_success or self.coordinator.data["problem"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Name the checks that did not pass."""
        if not self.coordinator.last_update_success:
            return {"checks": ["unreachable"]}
        return {"checks": [
            " ".join(filter(None, (c["id"], str(c["detail"]))))
            for c in self.coordinator.data["checks"] if c["level"] != "ok"
        ]}
