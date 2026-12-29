"""Collects telegrams from the radios and runs wmbusmeters on the ones that matter."""

from __future__ import annotations

import asyncio
import json
import logging
import statistics
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .area import Area
from .config import Config
from .wmbus import Telegram, parse_line

log = logging.getLogger(__name__)

HEARD_LIMIT = 500
HEARD_TTL_S = 24 * 3600
MIN_STALE_S = 15 * 60

# Fields in wmbusmeters output that describe the telegram, not the meter.
_SKIP = {"_", "id", "name", "driver", "meter", "media", "timestamp", "device", "rssi_dbm", "status"}


class Meters:
    def __init__(self, config: Config, run_dir: Path, binary: str = "wmbusmeters") -> None:
        self.config = config
        self.run_dir = run_dir
        self.binary = binary
        self.area = Area(config, binary)
        self.heard: dict[str, dict[str, Any]] = {}
        self.readings: dict[str, dict[str, Any]] = {}
        self.times: dict[str, deque[float]] = {}
        self.radio_last: dict[str, float] = {}
        self.radio_count: dict[str, int] = {}
        self.listeners: list[Callable[[str], None]] = []
        self._recent: deque[tuple[float, bytes]] = deque(maxlen=200)
        self._process: asyncio.subprocess.Process | None = None
        self._restart = asyncio.Event()

    # --- radio input

    def on_line(self, line: str) -> None:
        telegram = parse_line(line)
        if telegram is None:
            return
        now = time.time()
        self.radio_last[telegram.radio] = now
        self.radio_count[telegram.radio] = self.radio_count.get(telegram.radio, 0) + 1
        self._note_heard(telegram, now)
        self.area.feed(telegram.data, telegram.rtlwmbus())
        if telegram.id not in {m["id"] for m in self.config.data["meters"]}:
            return
        # Both radios usually catch the same telegram.
        if any(data == telegram.data and now - seen < 5 for seen, data in self._recent):
            return
        self._recent.append((now, telegram.data))
        self.times.setdefault(telegram.id, deque(maxlen=20)).append(now)
        process = self._process
        if process and process.stdin and process.returncode is None and not process.stdin.is_closing():
            process.stdin.write(telegram.rtlwmbus().encode())

    def _note_heard(self, telegram: Telegram, now: float) -> None:
        entry = self.heard.get(telegram.id)
        if entry is None:
            if len(self.heard) >= HEARD_LIMIT:
                self.heard = {k: v for k, v in self.heard.items() if now - v["last"] < HEARD_TTL_S}
                if len(self.heard) >= HEARD_LIMIT:
                    del self.heard[min(self.heard, key=lambda k: self.heard[k]["last"])]
            entry = self.heard[telegram.id] = {"id": telegram.id, "count": 0, "rssi": telegram.rssi}
        entry.update(
            manufacturer=telegram.manufacturer, version=telegram.version, media=telegram.media, last=now,
            rssi=round(max(telegram.rssi, entry["rssi"] - 1), 1),
            count=entry["count"] + 1,
        )

    # --- wmbusmeters

    def _write_config(self) -> None:
        (self.run_dir / "etc").mkdir(parents=True, exist_ok=True)
        meters_dir = self.run_dir / "etc" / "wmbusmeters.d"
        meters_dir.mkdir(exist_ok=True)
        for old in meters_dir.iterdir():
            old.unlink()
        (self.run_dir / "etc" / "wmbusmeters.conf").write_text(
            "loglevel=normal\ndevice=stdin:rtlwmbus\ndonotprobe=all\n"
            "logtelegrams=false\nformat=json\nignoreduplicates=true\n"
        )
        for meter in self.config.data["meters"]:
            path = meters_dir / meter["id"]
            path.touch(mode=0o600)
            path.write_text(
                f"name={meter['id']}\nid={meter['id']}\ndriver={meter['driver']}\nkey={meter['key'] or 'NOKEY'}\n"
            )

    def reload(self) -> None:
        """Apply a changed list of meters."""
        known = {m["id"] for m in self.config.data["meters"]}
        self.readings = {k: v for k, v in self.readings.items() if k in known}
        self._restart.set()

    async def run(self) -> None:
        while True:
            self._restart.clear()
            if not self.config.data["meters"]:
                await self._restart.wait()
                continue
            self._write_config()
            try:
                self._process = await asyncio.create_subprocess_exec(
                    self.binary, f"--useconfig={self.run_dir}",
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=1 << 20,
                )
            except OSError as error:
                log.error("cannot start wmbusmeters: %s", error)
                await asyncio.sleep(30)
                continue
            reader = asyncio.create_task(self._read(self._process))
            restart = asyncio.create_task(self._restart.wait())
            await asyncio.wait({reader, restart}, return_when=asyncio.FIRST_COMPLETED)
            crashed = not self._restart.is_set()
            for task in (reader, restart):
                task.cancel()
            await self._stop_process()
            if crashed:
                log.warning("wmbusmeters stopped, starting it again")
                await asyncio.sleep(5)

    async def _stop_process(self) -> None:
        process, self._process = self._process, None
        if process and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                process.kill()
                await process.wait()

    async def _read(self, process: asyncio.subprocess.Process) -> None:
        assert process.stdout
        async for raw in process.stdout:
            line = raw.decode(errors="replace").strip()
            if not line.startswith("{"):
                continue
            try:
                self.on_reading(json.loads(line))
            except ValueError:
                log.warning("unreadable wmbusmeters output")

    def on_reading(self, message: dict[str, Any]) -> None:
        meter_id = str(message.get("id", "")).lower()
        meter = next((m for m in self.config.data["meters"] if m["id"] == meter_id), None)
        if meter is None:
            return
        values = {
            k: v for k, v in message.items()
            if k not in _SKIP and not k.endswith("_deprecated_by") and isinstance(v, (int, float, str)) and v != ""
        }
        if not any(isinstance(v, (int, float)) for v in values.values()):
            # Decoded to nothing: a wrong key, driver or an unknown telegram.
            return
        self.readings[meter_id] = {
            "values": values, "media": message.get("media", "other"),
            "rssi": message.get("rssi_dbm"), "time": time.time(),
        }
        driver = str(message.get("driver") or message.get("meter") or "")
        if meter["driver"] == "auto" and driver and driver != "auto":
            # Pin the driver: "auto" may choose another one after an update.
            meter["driver"] = driver
            self.config.save()
        for listener in self.listeners:
            listener(meter_id)

    # --- state for the panel and Home Assistant

    def stale_after(self, meter_id: str) -> float:
        """How long a meter may stay silent, from its own rhythm."""
        times = list(self.times.get(meter_id, ()))
        if len(times) < 4:
            return 6 * 3600
        gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
        return max(MIN_STALE_S, 10 * statistics.median(gaps))

    def state(self) -> list[dict[str, Any]]:
        now = time.time()
        result = []
        for meter in self.config.data["meters"]:
            reading = self.readings.get(meter["id"])
            heard = self.heard.get(meter["id"])
            age = now - reading["time"] if reading else None
            result.append({
                "id": meter["id"], "name": meter["name"], "driver": meter["driver"], "has_key": bool(meter["key"]),
                "media": reading["media"] if reading else (heard or {}).get("media", "other"),
                "values": reading["values"] if reading else {},
                "rssi": reading["rssi"] if reading else (heard or {}).get("rssi"),
                "age": None if age is None else round(age),
                "stale": age is None or age > self.stale_after(meter["id"]),
                "heard": bool(heard and now - heard["last"] < HEARD_TTL_S),
            })
        return result

    def heard_list(self) -> list[dict[str, Any]]:
        now = time.time()
        mine = {m["id"] for m in self.config.data["meters"]}
        entries = [
            {**{k: v for k, v in e.items() if k != "last"}, "age": round(now - e["last"]), "added": e["id"] in mine}
            for e in self.heard.values() if now - e["last"] < HEARD_TTL_S
        ]
        return sorted(entries, key=lambda e: -e["rssi"])


class RadioProtocol(asyncio.DatagramProtocol):
    """Receives the lines of both radios. Can pass a copy to another program on this device."""

    def __init__(self, meters: Meters, copy_to_port: int = 0) -> None:
        self.meters, self.copy_to_port = meters, copy_to_port
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: Any) -> None:
        if self.copy_to_port and self.transport:
            self.transport.sendto(data, ("127.0.0.1", self.copy_to_port))
        self.meters.on_line(data.decode("ascii", errors="replace"))
