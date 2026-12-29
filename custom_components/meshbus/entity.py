"""Shared entity code."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import Coordinator


class BoxEntity(CoordinatorEntity[Coordinator]):
    """Belongs to the device itself."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: Coordinator, key: str) -> None:
        """Set identity."""
        super().__init__(coordinator)
        serial = coordinator.config_entry.unique_id
        self._attr_unique_id = f"{serial}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(serial))}, name=coordinator.device_name, manufacturer="MeshBus",
            model="SenseCAP M1", sw_version=coordinator.data["version"],
            configuration_url=f"http://{coordinator.client.host}/",
        )


class MeterEntity(CoordinatorEntity[Coordinator]):
    """Belongs to one meter."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: Coordinator, meter: dict[str, Any], key: str) -> None:
        """Set identity."""
        super().__init__(coordinator)
        self.meter_id: str = meter["id"]
        self._attr_unique_id = f"{self.meter_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self.meter_id)}, name=meter["name"], model=meter["driver"],
            serial_number=self.meter_id, via_device=(DOMAIN, str(coordinator.config_entry.unique_id)),
        )

    @property
    def meter(self) -> dict[str, Any] | None:
        """Current data of this meter."""
        return self.coordinator.meter(self.meter_id)

    @property
    def available(self) -> bool:
        """An outdated reading is not shown as a current one."""
        meter = self.meter
        return super().available and meter is not None and not meter["stale"]
