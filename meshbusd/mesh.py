"""Basic Meshtastic settings, over the local meshtasticd API.

meshtasticd serves one API client at a time. Connecting here briefly interrupts
another client such as Home Assistant, so it only happens when the user asks.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

from .config import Invalid

log = logging.getLogger(__name__)

MAX_TX_POWER = 20
REGIONS = ("EU_868", "EU_433")
PRESETS = ("LONG_FAST", "LONG_MODERATE", "MEDIUM_FAST", "MEDIUM_SLOW", "SHORT_FAST", "SHORT_SLOW")


class Mesh:
    def __init__(self, host: str = "127.0.0.1") -> None:
        self.host = host
        self.cached: dict[str, Any] | None = None
        self._lock = threading.Lock()

    def _open(self) -> Any:
        from meshtastic.tcp_interface import TCPInterface

        return TCPInterface(self.host, timeout=30)

    def _read(self, interface: Any) -> dict[str, Any]:
        from meshtastic.protobuf import config_pb2

        lora_type = config_pb2.Config.LoRaConfig
        lora = interface.localNode.localConfig.lora
        user = interface.getMyUser() or {}
        self.cached = {
            "id": user.get("id", ""), "long_name": user.get("longName", ""), "short_name": user.get("shortName", ""),
            "region": lora_type.RegionCode.Name(lora.region), "preset": lora_type.ModemPreset.Name(lora.modem_preset),
            "hop_limit": lora.hop_limit, "tx_power": lora.tx_power, "nodes": len(interface.nodes or {}),
        }
        return self.cached

    def _get(self) -> dict[str, Any]:
        with self._lock:
            interface = self._open()
            try:
                return self._read(interface)
            finally:
                interface.close()

    def _set(self, new: dict[str, Any]) -> dict[str, Any]:
        from meshtastic.protobuf import config_pb2

        lora_type = config_pb2.Config.LoRaConfig
        with self._lock:
            interface = self._open()
            try:
                node = interface.localNode
                before = self._read(interface).copy()
                if (new["long_name"], new["short_name"]) != (before["long_name"], before["short_name"]):
                    node.setOwner(long_name=new["long_name"], short_name=new["short_name"])
                lora = node.localConfig.lora
                wanted = {
                    "region": lora_type.RegionCode.Value(new["region"]), "use_preset": True,
                    "modem_preset": lora_type.ModemPreset.Value(new["preset"]),
                    "hop_limit": new["hop_limit"], "tx_power": new["tx_power"], "tx_enabled": True,
                }
                if any(getattr(lora, field) != value for field, value in wanted.items()):
                    for field, value in wanted.items():
                        setattr(lora, field, value)
                    node.writeConfig("lora")
                self.cached = {**before, **new}
                return self.cached
            finally:
                interface.close()

    async def get(self) -> dict[str, Any]:
        return await self._guarded(self._get)

    async def set(self, data: dict[str, Any]) -> dict[str, Any]:
        return await self._guarded(self._set, validate(data))

    async def _guarded(self, function: Any, *args: Any) -> dict[str, Any]:
        try:
            return await asyncio.wait_for(asyncio.to_thread(function, *args), 60)
        except Invalid:
            raise
        # The library reports some failures through sys.exit().
        except (Exception, SystemExit) as error:
            log.warning("meshtasticd did not answer: %r", error)
            raise Invalid("err_mesh") from None


def validate(data: dict[str, Any]) -> dict[str, Any]:
    long_name = str(data.get("long_name", "")).strip()
    short_name = str(data.get("short_name", "")).strip()
    if not 1 <= len(long_name.encode()) <= 36:
        raise Invalid("err_long_name")
    if not 1 <= len(short_name.encode()) <= 4:
        raise Invalid("err_short_name")
    if data.get("region") not in REGIONS or data.get("preset") not in PRESETS:
        raise Invalid("err_region")
    try:
        hops, power = int(data["hop_limit"]), int(data["tx_power"])
    except (KeyError, TypeError, ValueError):
        raise Invalid("err_number") from None
    # The amplifier table of this module starts at 12 dBm.
    if not 1 <= hops <= 7 or not 12 <= power <= MAX_TX_POWER:
        raise Invalid("err_number")
    return {"long_name": long_name, "short_name": short_name, "region": data["region"],
            "preset": data["preset"], "hop_limit": hops, "tx_power": power}
