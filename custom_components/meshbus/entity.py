"""Shared entity code."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import Coordinator


def box_info(coordinator: Coordinator) -> DeviceInfo:
    """Describe the device itself."""
    return DeviceInfo(
        identifiers={(DOMAIN, str(coordinator.config_entry.unique_id))}, name=coordinator.device_name,
        manufacturer="MeshBus", model="SenseCAP M1", sw_version=coordinator.data["version"],
        configuration_url=f"http://{coordinator.client.host}/",
    )


def via_box(coordinator: Coordinator) -> DeviceInfo:
    """Link a meter to the device; the parameter was renamed in Home Assistant 2026.8."""
    if "via_device_id" in DeviceInfo.__annotations__:
        return DeviceInfo(via_device_id=coordinator.box_device_id)  # type: ignore[typeddict-unknown-key]
    return DeviceInfo(via_device=(DOMAIN, str(coordinator.config_entry.unique_id)))


class BoxEntity(CoordinatorEntity[Coordinator]):
    """Belongs to the device itself."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: Coordinator, key: str) -> None:
        """Set identity."""
        super().__init__(coordinator)
        serial = coordinator.config_entry.unique_id
        self._attr_unique_id = f"{serial}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = box_info(coordinator)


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
            serial_number=self.meter_id, **via_box(coordinator),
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
