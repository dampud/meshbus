"""Optional MQTT output with Home Assistant discovery."""

from __future__ import annotations

import json
import logging
from typing import Any

import paho.mqtt.client as mqtt

from .config import Config
from .meters import Meters

log = logging.getLogger(__name__)

# Field suffix -> (unit, device class, state class). Kept equal to sensor.py in the integration.
UNITS: dict[str, tuple[str, str, str]] = {
    "_kwh": ("kWh", "energy", "total_increasing"), "_kvarh": ("kvarh", "reactive_energy", "total_increasing"),
    "_gj": ("GJ", "energy", "total_increasing"), "_mj": ("MJ", "energy", "total_increasing"),
    "_kw": ("kW", "power", "measurement"), "_w": ("W", "power", "measurement"),
    "_m3h": ("m³/h", "volume_flow_rate", "measurement"), "_m3": ("m³", "", "total_increasing"),
    "_v": ("V", "voltage", "measurement"), "_a": ("A", "current", "measurement"),
    "_c": ("°C", "temperature", "measurement"), "_hz": ("Hz", "frequency", "measurement"),
    "_rh": ("%", "humidity", "measurement"),
}


def describe(field: str, value: Any, media: str) -> tuple[str, str, str] | None:
    """Unit, device class and state class of a numeric field, or None to leave it out."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    for suffix in sorted(UNITS, key=len, reverse=True):
        if field.endswith(suffix):
            unit, device_class, state_class = UNITS[suffix]
            if suffix == "_m3":
                device_class = "gas" if media == "gas" else "water" if "water" in media else "volume"
            if not field.startswith("total") and state_class == "total_increasing":
                state_class = ""  # targets and history values may go down
            return unit, device_class, state_class
    return None


class Mqtt:
    def __init__(self, config: Config, meters: Meters, serial: str) -> None:
        self.config, self.meters = config, meters
        self.base = f"meshbus/{serial}"
        self.serial = serial
        self.client: mqtt.Client | None = None
        self.connected = False
        self._announced: set[str] = set()

    def restart(self) -> None:
        self.stop()
        settings = self.config.data["mqtt"]
        if not settings["enabled"]:
            return
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"meshbus-{self.serial}")
        if settings["username"]:
            client.username_pw_set(settings["username"], settings["password"])
        client.will_set(f"{self.base}/status", "offline", qos=1, retain=True)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.reconnect_delay_set(5, 120)
        client.connect_async(settings["host"], settings["port"], keepalive=60)
        client.loop_start()
        self.client = client

    def stop(self) -> None:
        client, self.client = self.client, None
        self.connected = False
        self._announced.clear()
        if client:
            client.publish(f"{self.base}/status", "offline", qos=1, retain=True)
            client.disconnect()
            client.loop_stop()

    def _on_connect(self, client: mqtt.Client, _data: Any, _flags: Any, reason: Any, _props: Any) -> None:
        self.connected = not reason.is_failure
        if reason.is_failure:
            log.warning("MQTT broker refused the connection: %s", reason)
            return
        self._announced.clear()
        client.publish(f"{self.base}/status", "online", qos=1, retain=True)
        for meter_id in list(self.meters.readings):
            self.publish(meter_id)

    def _on_disconnect(self, *_: Any) -> None:
        self.connected = False

    def publish(self, meter_id: str) -> None:
        if not (self.client and self.connected):
            return
        reading = self.meters.readings.get(meter_id)
        meter = next((m for m in self.config.data["meters"] if m["id"] == meter_id), None)
        if not reading or not meter:
            return
        topic = f"{self.base}/{meter_id}"
        for field, value in reading["values"].items():
            key = f"{meter_id}/{field}"
            described = describe(field, value, reading["media"])
            if described is None or key in self._announced:
                continue
            unit, device_class, state_class = described
            message = {
                "name": field.rsplit("_", 1)[0].replace("_", " "), "unique_id": f"meshbus_{meter_id}_{field}",
                "state_topic": topic, "value_template": f"{{{{ value_json.{field} }}}}",
                "unit_of_measurement": unit, "availability_topic": f"{self.base}/status",
                # Without this Home Assistant would show an old reading for ever.
                "expire_after": max(3600, round(self.meters.stale_after(meter_id))),
                "device": {"identifiers": [f"meshbus_{meter_id}"], "name": meter["name"], "model": meter["driver"]},
            }
            if device_class:
                message["device_class"] = device_class
            if state_class:
                message["state_class"] = state_class
            self.client.publish(f"homeassistant/sensor/meshbus_{meter_id}/{field}/config",
                                json.dumps(message), qos=1, retain=True)
            self._announced.add(key)
        # Not retained: a restart of Home Assistant must not bring back an old reading as new.
        self.client.publish(topic, json.dumps(reading["values"]), qos=1)
