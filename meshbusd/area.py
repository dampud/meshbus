"""Anonymous totals of all readable water meters in range.

Off by default. Readings of single meters stay in memory and are never returned, logged or stored.
"""

from __future__ import annotations

import asyncio
import json
import logging
import statistics
import time
from collections import deque
from typing import Any

from .config import Config

log = logging.getLogger(__name__)

# Diehl IZAR sends in the clear, Apator 16-2 uses the published default key of zeros.
DECODERS = {"izar": "NOKEY", "apator162": "0" * 32}
WINDOW_S = 2 * 3600
WARMUP_S = 10 * 60
MAX_M3 = 20000         # more than that is a telegram decoded wrongly
MAX_STEP_M3 = 5
METER_LIMIT = 2000


class Area:
    def __init__(self, config: Config, binary: str = "wmbusmeters") -> None:
        self.config, self.binary = config, binary
        self.result: dict[str, float | None] | None = None
        self.result_time = 0.0
        self._readings: dict[tuple[str, str], tuple[float, float]] = {}
        self._candidates: dict[tuple[str, str], float] = {}
        self._previous: dict[str, float] = {}
        self._recent: deque[tuple[float, bytes]] = deque(maxlen=200)
        self._processes: dict[str, asyncio.subprocess.Process] = {}
        self._changed = asyncio.Event()

    @property
    def enabled(self) -> bool:
        return bool(self.config.data["area_stats"])

    def set_enabled(self, enabled: bool) -> None:
        if enabled != self.enabled:
            self.config.data["area_stats"] = enabled
            self.config.save()
            self._changed.set()

    def state(self) -> dict[str, Any]:
        fresh = self.enabled and self.result is not None and time.time() - self.result_time < 2 * WINDOW_S
        return {"enabled": self.enabled, "window_s": WINDOW_S, "values": self.result if fresh else None,
                "age": round(time.time() - self.result_time) if fresh else None}

    def feed(self, data: bytes, line: str) -> None:
        """Pass one telegram to the decoders, once even if both radios caught it."""
        now = time.time()
        if not self._processes or any(old == data and now - seen < 5 for seen, old in self._recent):
            return
        self._recent.append((now, data))
        for process in self._processes.values():
            if process.stdin and process.returncode is None and not process.stdin.is_closing():
                process.stdin.write(line.encode())

    def accept(self, driver: str, meter_id: str, value: Any) -> None:
        """Trust a meter only after two telegrams that agree, and drop it again after a jump."""
        key, now = (driver, meter_id), time.time()
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= MAX_M3:
            return
        known = self._readings.get(key)
        before = known[0] if known else self._candidates.get(key)
        if before is not None and -0.01 <= value - before <= MAX_STEP_M3:
            self._candidates.pop(key, None)
            self._readings[key] = (value, now)
            return
        self._readings.pop(key, None)
        if len(self._candidates) >= METER_LIMIT:
            self._candidates.clear()
        self._candidates[key] = value

    def close_window(self) -> None:
        now = time.time()
        self._readings = {k: v for k, v in self._readings.items() if now - v[1] < 2 * WINDOW_S}
        by_meter: dict[str, list[float]] = {}
        for (_, meter_id), (value, _) in self._readings.items():
            by_meter.setdefault(meter_id, []).append(value)
        # Two decoders that disagree about a meter: neither can be trusted.
        current = {k: statistics.mean(v) for k, v in by_meter.items() if max(v) - min(v) <= MAX_STEP_M3}
        if current:
            both = current.keys() & self._previous.keys()
            values = list(current.values())
            self.result = {
                "count": len(values), "total_m3": round(sum(values), 1), "mean_m3": round(statistics.mean(values), 1),
                "median_m3": round(statistics.median(values), 1),
                "consumption_m3": round(sum(max(0.0, current[k] - self._previous[k]) for k in both), 3) if both else None,
            }
            self.result_time = now
        self._previous = current

    # --- running

    async def run(self) -> None:
        while True:
            self._changed.clear()
            if self.enabled:
                jobs = [asyncio.create_task(self._decode(*item)) for item in DECODERS.items()]
                jobs.append(asyncio.create_task(self._windows()))
                try:
                    await self._changed.wait()
                finally:
                    for job in jobs:
                        job.cancel()
                    await asyncio.gather(*jobs, return_exceptions=True)
                    self._forget()
            else:
                await self._changed.wait()

    def _forget(self) -> None:
        self.result = None
        self._readings, self._candidates, self._previous = {}, {}, {}
        self._recent.clear()

    async def _windows(self) -> None:
        await asyncio.sleep(WARMUP_S)
        while True:
            self.close_window()
            await asyncio.sleep(WINDOW_S)

    async def _decode(self, driver: str, key: str) -> None:
        while True:
            try:
                process = await asyncio.create_subprocess_exec(
                    self.binary, "--format=json", "--ignoreduplicates=false", "stdin:rtlwmbus", "area", driver, "*", key,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, limit=1 << 20,  # its warnings name single meters
                )
            except OSError as error:
                log.error("cannot start wmbusmeters: %s", error)
                await asyncio.sleep(30)
                continue
            self._processes[driver] = process
            try:
                assert process.stdout
                async for raw in process.stdout:
                    self._on_output(driver, raw)
            finally:
                self._processes.pop(driver, None)
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            log.warning("wmbusmeters for area statistics stopped, starting it again")
            await asyncio.sleep(5)

    def _on_output(self, driver: str, raw: bytes) -> None:
        if not raw.lstrip().startswith(b"{"):
            return
        try:
            message = json.loads(raw)
        except ValueError:
            return
        if "water" in str(message.get("media", "")) and message.get("id"):
            self.accept(driver, str(message["id"]), message.get("total_m3"))
