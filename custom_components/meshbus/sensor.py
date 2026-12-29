"""Meter readings."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import Coordinator, MeshBusEntry
from .entity import MeterEntity

PARALLEL_UPDATES = 0

# Field suffix -> (unit, device class, only goes up). Kept equal to meshbusd/mqtt.py.
UNITS: dict[str, tuple[str, str | None, bool]] = {
    "_kwh": ("kWh", "energy", True), "_kvarh": ("kvarh", "reactive_energy", True),
    "_gj": ("GJ", "energy", True), "_mj": ("MJ", "energy", True),
    "_kw": ("kW", "power", False), "_w": ("W", "power", False),
    "_m3h": ("m³/h", "volume_flow_rate", False), "_m3": ("m³", None, True),
    "_v": ("V", "voltage", False), "_a": ("A", "current", False), "_c": ("°C", "temperature", False),
    "_hz": ("Hz", "frequency", False), "_rh": ("%", "humidity", False),
}


def describe(field: str, value: Any, media: str) -> tuple[str, str, SensorStateClass | None] | None:
    """Return unit, device class and state class of a numeric field."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    for suffix in sorted(UNITS, key=len, reverse=True):
        if field.endswith(suffix):
            unit, device_class, rising = UNITS[suffix]
            if device_class is None:
                device_class = "gas" if media == "gas" else "water" if "water" in media else "volume"
            if not rising:
                return unit, device_class, SensorStateClass.MEASUREMENT
            # Only totals are counters; targets and history values may go down.
            return unit, device_class, SensorStateClass.TOTAL_INCREASING if field.startswith("total") else None
    return None


async def async_setup_entry(
    hass: HomeAssistant, entry: MeshBusEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add a sensor for every value, also for values that appear later."""
    coordinator = entry.runtime_data
    known: set[tuple[str, str]] = set()

    @callback
    def add_new() -> None:
        present = {m["id"] for m in coordinator.data["meters"]}
        known.intersection_update({k for k in known if k[0] in present})
        new = []
        for meter in coordinator.data["meters"]:
            for field, value in meter["values"].items():
                described = describe(field, value, meter["media"])
                if described and (meter["id"], field) not in known:
                    known.add((meter["id"], field))
                    new.append(ReadingSensor(coordinator, meter, field, described))
        async_add_entities(new)

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))


class ReadingSensor(MeterEntity, SensorEntity):
    """One value of one meter."""

    def __init__(self, coordinator: Coordinator, meter: dict[str, Any], field: str,
                 described: tuple[str, str, SensorStateClass | None]) -> None:
        """Set unit and class."""
        super().__init__(coordinator, meter, field)
        self._field = field
        unit, device_class, state_class = described
        self._attr_name = field.rsplit("_", 1)[0].replace("_", " ").capitalize()
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = SensorDeviceClass(device_class)
        self._attr_state_class = state_class

    @property
    def native_value(self) -> float | None:
        """Current reading."""
        meter = self.meter
        return meter["values"].get(self._field) if meter else None
