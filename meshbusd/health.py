"""Self-check: what is wrong and what to do about it."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from . import VERSION
from .config import Config
from .mesh import Mesh
from .meters import Meters
from .wifi import Wifi, run

UNITS = ("meshtasticd", "wmbus-sx1261", "net-guard.timer")
LOG_UNITS = ("meshbusd", "wmbus-sx1261", "meshtasticd", "net-guard", "NetworkManager", "meshbus-watch", "meshbus-button")
BOOT_GRACE_S = 10 * 60


def check(name: str, level: str, detail: Any = "") -> dict[str, Any]:
    return {"id": name, "level": level, "detail": detail}


class Health:
    def __init__(self, config: Config, meters: Meters, wifi: Wifi, mesh: Mesh) -> None:
        self.config, self.meters, self.wifi, self.mesh = config, meters, wifi, mesh
        self.started = time.monotonic()

    async def checks(self) -> list[dict[str, Any]]:
        young = time.monotonic() - self.started < BOOT_GRACE_S
        result = []

        _, out = await run("systemctl", "is-active", *UNITS, timeout=10)
        states = dict(zip(UNITS, out.splitlines(), strict=False))
        for unit in UNITS:
            state = states.get(unit, "unknown")
            name = "unit_" + unit.split(".")[0].replace("-", "_")
            result.append(check(name, "ok" if state == "active" else "error", state))

        last = max(self.meters.radio_last.values(), default=0)
        quiet = round((time.time() - last) / 60) if last else None
        level = "ok" if quiet is not None and quiet < 30 else "ok" if young else "warn"
        result.append(check("radio", level, "" if quiet is None else quiet))

        for meter in self.meters.state():
            if meter["age"] is None:
                # Heard but not decoded almost always means a wrong or missing key.
                level = "ok" if young and not meter["heard"] else "error" if meter["heard"] else "warn"
                name = "meter_key" if meter["heard"] else "meter_never"
                result.append(check(name, level, meter["name"]))
            else:
                result.append(check("meter_stale" if meter["stale"] else "meter_ok",
                                    "error" if meter["stale"] else "ok", meter["name"]))

        if region := self.config.data["mesh_region"]:
            result.append(check("mesh_region", "warn" if region == "UNSET" else "ok", region))

        wifi = await self.wifi.status()
        signal = wifi["signal"]
        if signal is not None:
            result.append(check("wifi", "warn" if signal < 35 else "ok", signal))
        elif not wifi["online"] and not wifi["ap"]:
            result.append(check("wifi", "error"))
        outages = recent_outages(Path("/var/lib/net-guard/history"))
        result.append(check("outages", "warn" if outages else "ok", outages))

        stops = recent_stops(Path("/var/lib/meshbus-watch/stops"))
        result.append(check("stops", "warn" if stops >= 3 else "ok", stops))  # unplugging it once is normal

        if (temperature := read_temperature()) is not None:
            result.append(check("temperature", "warn" if temperature > 75 else "ok", temperature))
        disk = os.statvfs("/")
        free = round(100 * disk.f_bavail / disk.f_blocks)
        result.append(check("disk", "error" if free < 5 else "warn" if free < 15 else "ok", free))
        return result

    async def report(self) -> str:
        """The device log for a bug report: no passwords, keys, meter numbers or readings."""
        lines = [f"MeshBus {VERSION} device log", time.strftime("%Y-%m-%d %H:%M:%S %z"), ""]
        _, uname = await run("uname", "-a", timeout=5)
        _, uptime = await run("uptime", timeout=5)
        # Not a check: this board reports short voltage dips with a proper supply too, and keeps working.
        _, power = await run("vcgencmd", "get_throttled", timeout=5)
        lines += [uname, uptime, power, "", "== checks"]
        for item in await self.checks():
            detail = "" if item["id"].startswith("meter") else item["detail"]
            lines.append(f"{item['level']:5} {item['id']} {detail}")
        lines += ["", "== radios (telegrams since start)", str(self.meters.radio_count)]
        for unit in LOG_UNITS:
            _, out = await run("journalctl", "-u", unit, "-n", "150", "--no-pager", "-o", "short-iso", timeout=20)
            lines += ["", f"== {unit}", out]
        return self.redact("\n".join(lines)) + "\n"

    def redact(self, text: str) -> str:
        data = self.config.data
        secret = [data["password"], data["mqtt"]["password"], data["mqtt"]["username"], data["mqtt"]["host"]]
        for meter in data["meters"]:
            secret += [meter["key"], meter["id"], meter["name"]]
        secret += [n["ssid"] for n in self.wifi.networks]
        for value in sorted({s for s in secret if len(s) > 2}, key=len, reverse=True):
            text = re.sub(re.escape(value), "<removed>", text, flags=re.I)
        text = re.sub(r"\b([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b", "<mac>", text)
        text = re.sub(r"\b\d{1,3}(\.\d{1,3}){3}\b", "<ip>", text)
        text = re.sub(r"\b[0-9A-Fa-f]{16,}\b", "<hex>", text)
        text = re.sub(r"(?i)(ssid[ =:'\"]+)[^'\"\n]+", r"\1<removed>", text)
        text = re.sub(r"(?i)(connection '|profile \")[^'\"\n]+", r"\1<removed>", text)
        return re.sub(r"(?i)\b(lat\w*|lon\w*|alt\w*)([ =:]+)-?\d[\d.]*", r"\1\2<removed>", text)


def read_temperature() -> int | None:
    try:
        return round(int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000)
    except (OSError, ValueError):
        return None


def recent_outages(path: Path, days: int = 7) -> int:
    """Outages net-guard had to deal with lately."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return 0
    oldest = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
    return sum(1 for line in lines if "recovered" in line and line[:10] >= oldest)


def recent_stops(path: Path, hours: int = 24) -> int:
    """How often the device lost power or froze lately, from meshbus-watch."""
    try:
        times = [json.loads(line)["time"] for line in path.read_text().splitlines()]
    except (OSError, ValueError, KeyError):
        return 0
    return sum(1 for t in times if t > time.time() - hours * 3600)
