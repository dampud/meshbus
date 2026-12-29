"""Finding and requesting updates. The root service meshbus-update installs them."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import time
from pathlib import Path
from typing import Any

import aiohttp

from . import VERSION
from .config import Config, Invalid
from .wifi import run

log = logging.getLogger(__name__)

LATEST_URL = "https://api.github.com/repos/dampud/meshbus/releases/latest"
STATUS_FILE = Path("/var/lib/meshbus/update.json")
CHECK_EVERY_S = 24 * 3600
RETRY_S = 3600
START_S = 60           # from asking systemd until the service writes its first status
MAX_RUN_S = 65 * 60    # a little over the time limit of the service
AUTO_HOURS = (3, 4)


def parse(version: str) -> tuple[int, ...]:
    """'v1.2.3' as numbers; empty for anything else, such as a pre-release."""
    match = re.fullmatch(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})", version)
    return tuple(map(int, match.groups())) if match else ()


async def fetch_latest() -> dict[str, str]:
    """Return the newest full release that has programs for this device."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": f"meshbus/{VERSION}"}
    async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session,
                session.get(LATEST_URL, headers=headers) as response):
        if response.status == 404:
            return {"version": "", "url": ""}  # only pre-releases so far
        response.raise_for_status()
        release = await response.json()
    version = str(release["tag_name"]).removeprefix("v")
    names = {asset["name"] for asset in release["assets"]}
    if not parse(version) or not {f"meshbus-{version}-arm64.tar.gz", f"meshbus-{version}-arm64.tar.gz.sha256"} <= names:
        return {"version": "", "url": ""}
    return {"version": version, "url": f"https://github.com/dampud/meshbus/releases/tag/v{version}"}


async def fetch_patiently(tries: int = 5, pause_s: float = 8) -> dict[str, str]:
    """Like fetch_latest, but a short outage of GitHub does not end the update."""
    for left in range(tries - 1, -1, -1):
        try:
            return await fetch_latest()
        except (aiohttp.ClientError, TimeoutError, OSError) as error:
            print(f"cannot ask GitHub for the newest release: {error!r}", file=sys.stderr)
            if not left:
                sys.exit(1)
        await asyncio.sleep(pause_s)
    raise AssertionError


class Updater:
    def __init__(self, config: Config, status_file: Path = STATUS_FILE) -> None:
        self.config, self.status_file = config, status_file
        self.latest = {"version": "", "url": ""}
        self.checked: float | None = None
        self.error = False
        self.requested = 0.0

    def _status(self) -> dict[str, Any]:
        try:
            status = json.loads(self.status_file.read_text())
            return status if isinstance(status, dict) else {}
        except (OSError, ValueError):
            return {}

    def state(self) -> dict[str, Any]:
        now, status = time.time(), self._status()
        age = now - float(status.get("time", 0))
        running = status.get("state") == "running" and age < MAX_RUN_S
        starting = now - self.requested < START_S and float(status.get("time", 0)) < self.requested
        failed = status.get("version", "") if status.get("state") in ("failed", "running") and not running else ""
        available = parse(self.latest["version"]) > parse(VERSION)
        return {
            "installed": VERSION, "latest": self.latest["version"] if available else VERSION, "available": available,
            "url": self.latest["url"], "running": running or starting, "failed": failed if failed != VERSION else "",
            "auto": bool(self.config.data["auto_update"]), "error": self.error,
            "checked": None if self.checked is None else round(now - self.checked),
        }

    async def check(self) -> None:
        try:
            self.latest = await fetch_latest()
            self.checked, self.error = time.time(), False
        except (aiohttp.ClientError, TimeoutError, OSError, KeyError, TypeError, ValueError) as error:
            log.warning("update check failed: %r", error)
            self.error = True

    async def install(self) -> None:
        state = self.state()
        if state["running"]:
            raise Invalid("err_update_busy")
        if not state["available"]:
            raise Invalid("err_no_update")
        self.requested = time.time()
        code, out = await run("systemctl", "start", "--no-block", "--no-ask-password", "meshbus-update.service", timeout=20)
        if code != 0:
            self.requested = 0.0
            log.error("cannot start the update: %s", out)
            raise Invalid("err_update")

    def set_auto(self, enabled: bool) -> None:
        self.config.data["auto_update"] = enabled
        self.config.save()

    async def supervise(self) -> None:
        """Look for updates once a day; install them at night if the owner asked for that."""
        await asyncio.sleep(120)
        next_check = 0.0
        while True:
            if time.monotonic() >= next_check:
                await self.check()
                next_check = time.monotonic() + (RETRY_S if self.error else CHECK_EVERY_S)
            state = self.state()
            if (state["auto"] and state["available"] and not state["running"]
                    and state["failed"] != state["latest"] and time.localtime().tm_hour in AUTO_HOURS):
                try:
                    await self.install()
                except Invalid:
                    log.warning("automatic update did not start")
            await asyncio.sleep(600)


if __name__ == "__main__":  # used by meshbus-update: prints the version to install, if there is one
    newest = asyncio.run(fetch_patiently())["version"]
    if parse(newest) <= parse(VERSION):
        sys.exit("no newer release")
    print(newest)
