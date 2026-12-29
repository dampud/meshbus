"""Wi-Fi through NetworkManager, with an access point for first-time setup."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Any

from .config import Config, Invalid

log = logging.getLogger(__name__)

AP_PROFILE = "meshbus-setup"
AP_ADDRESS = "10.42.0.1"
OFFLINE_BEFORE_AP_S = 12 * 60
AP_WINDOW_S = 5 * 60
AP_BUTTON_S = 15 * 60


async def run(*args: str, timeout: float = 60) -> tuple[int, str]:
    try:
        process = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
    except OSError as error:
        return 127, str(error)
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        return 124, "timeout"
    return process.returncode or 0, out.decode(errors="replace").strip()


def split_terse(line: str) -> list[str]:
    """Split one line of `nmcli -t`, where ':' inside a value is written '\\:'."""
    return [re.sub(r"\\(.)", r"\1", field) for field in re.split(r"(?<!\\):", line)]


class Wifi:
    def __init__(self, config: Config, run_dir: Path, serial: str, iface: str = "wlan0") -> None:
        self.config = config
        self.flag = run_dir / "ap-active"
        self.request = run_dir / "open-setup"  # made by meshbus-button
        self.iface = iface
        self.ssid = f"MeshBus-{serial}"
        self.ap_active = False
        self.networks: list[dict[str, Any]] = []
        self.last_error = ""
        self.busy = False
        self._lock = asyncio.Lock()

    async def nmcli(self, *args: str, timeout: float = 60) -> tuple[int, str]:
        return await run("nmcli", *args, timeout=timeout)

    # --- facts

    async def online(self) -> bool:
        code, out = await run("ip", "-4", "route", "show", "default", timeout=5)
        return code == 0 and " via " in out

    async def address(self) -> str:
        """The address other devices on the network can use."""
        code, out = await run("ip", "-4", "-o", "route", "get", "1.1.1.1", timeout=5)
        match = re.search(r"\bsrc (\S+)", out)
        return match[1] if code == 0 and match else ""

    async def saved_networks(self) -> list[str]:
        code, out = await self.nmcli("-t", "-f", "NAME,TYPE", "connection", "show")
        rows = [split_terse(line) for line in out.splitlines()] if code == 0 else []
        return [r[0] for r in rows if len(r) == 2 and r[1] == "802-11-wireless" and r[0] != AP_PROFILE]

    async def status(self) -> dict[str, Any]:
        _, out = await self.nmcli("-t", "-f", "ACTIVE,SSID,SIGNAL", "device", "wifi", "list", "--rescan", "no")
        active = next((r for r in map(split_terse, out.splitlines()) if len(r) == 3 and r[0] == "yes"), None)
        return {
            "ap": self.ap_active, "ap_ssid": self.ssid, "busy": self.busy, "error": self.last_error,
            "ssid": active[1] if active and not self.ap_active else "",
            "signal": int(active[2]) if active and active[2].isdigit() and not self.ap_active else None,
            "online": await self.online(),
        }

    async def scan(self) -> list[dict[str, Any]]:
        # The radio cannot scan while it is an access point; show the last list.
        if self.ap_active:
            return self.networks
        code, out = await self.nmcli("-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list", "--rescan", "yes")
        if code == 0:
            best: dict[str, dict[str, Any]] = {}
            for row in map(split_terse, out.splitlines()):
                if len(row) != 3 or not row[0] or row[0] == self.ssid:
                    continue
                signal = int(row[1]) if row[1].isdigit() else 0
                if row[0] not in best or signal > best[row[0]]["signal"]:
                    best[row[0]] = {"ssid": row[0], "signal": signal, "secure": row[2] not in ("", "--")}
            self.networks = sorted(best.values(), key=lambda n: -n["signal"])
        return self.networks

    # --- access point

    async def start_ap(self) -> bool:
        async with self._lock:
            if self.ap_active:
                return True
            await self.scan()
            await self.nmcli("connection", "delete", AP_PROFILE)
            code, out = await self.nmcli(
                "connection", "add", "type", "wifi", "ifname", self.iface, "con-name", AP_PROFILE,
                "autoconnect", "no", "ssid", self.ssid, "802-11-wireless.mode", "ap",
                "802-11-wireless.band", "bg", "802-11-wireless.channel", "6",
                "ipv4.method", "shared", "ipv4.addresses", f"{AP_ADDRESS}/24", "ipv6.method", "disabled",
                "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.proto", "rsn", "wifi-sec.pairwise", "ccmp",
                "wifi-sec.group", "ccmp", "wifi-sec.psk", self.config.data["password"],
            )
            if code == 0:
                code, out = await self.nmcli("-w", "40", "connection", "up", AP_PROFILE)
            if code != 0:
                # Leave no flag behind, so net-guard keeps trying to recover.
                log.error("cannot start the access point: %s", out)
                return False
            self.ap_active = True
            self.flag.touch()
            log.info("access point %s is on", self.ssid)
            return True

    async def stop_ap(self) -> None:
        async with self._lock:
            if self.ap_active:
                await self.nmcli("connection", "down", AP_PROFILE)
            await self.nmcli("connection", "delete", AP_PROFILE)
            self.ap_active = False
            self.flag.unlink(missing_ok=True)

    async def ap_has_clients(self) -> bool:
        _, out = await run("ip", "-4", "neigh", "show", "dev", self.iface, timeout=5)
        return any(state in out for state in ("REACHABLE", "DELAY", "PROBE"))

    # --- joining a network

    @staticmethod
    def check(ssid: str, password: str) -> None:
        if not 1 <= len(ssid.encode()) <= 32:
            raise Invalid("err_ssid")
        if password and not (8 <= len(password) <= 63 or re.fullmatch(r"[0-9A-Fa-f]{64}", password)):
            raise Invalid("err_wifi_password")

    async def join(self, ssid: str, password: str, hidden: bool = False) -> bool:
        """Join a network. On failure the previous state, including the access point, returns."""
        self.check(ssid, password)
        self.busy, self.last_error = True, ""
        was_ap = self.ap_active
        previous = await self._active_profile()
        profile, trial = f"wifi-{ssid}", "meshbus-trial"
        try:
            if was_ap:
                await self.stop_ap()
            await self.nmcli("connection", "delete", trial)
            args = [
                "connection", "add", "type", "wifi", "ifname", self.iface, "con-name", trial, "ssid", ssid,
                "802-11-wireless.hidden", "yes" if hidden else "no", "802-11-wireless.powersave", "2",
                "connection.autoconnect-retries", "0", "connection.autoconnect-priority", "10",
            ]
            if password:
                args += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
            code, out = await self.nmcli(*args)
            if code == 0:
                code, out = await self.nmcli("-w", "50", "connection", "up", trial, timeout=60)
            if code == 0:
                await self.nmcli("connection", "delete", profile)
                await self.nmcli("connection", "modify", trial, "connection.id", profile)
                log.info("joined a Wi-Fi network")
                return True
            # NetworkManager's text can hold the network name; log only the code.
            log.warning("joining failed, nmcli code %s", code)
            self.last_error = "err_join_password" if re.search(r"secret|password|psk", out, re.I) else "err_join"
            await self.nmcli("connection", "delete", trial)
            if was_ap:
                await self.start_ap()
            elif previous:
                await self.nmcli("-w", "40", "connection", "up", previous)
            return False
        finally:
            self.busy = False

    async def _active_profile(self) -> str:
        _, out = await self.nmcli("-t", "-f", "NAME,TYPE", "connection", "show", "--active")
        rows = [split_terse(line) for line in out.splitlines()]
        return next((r[0] for r in rows if len(r) == 2 and r[1] == "802-11-wireless" and r[0] != AP_PROFILE), "")

    # --- supervision

    async def supervise(self) -> None:
        """Open the access point when there is no network to join, or none for a long time."""
        self.flag.unlink(missing_ok=True)
        await self.nmcli("connection", "delete", AP_PROFILE)
        started = offline_since = time.monotonic()
        while True:
            try:
                now = time.monotonic()
                if self.request.exists() and not self.busy:
                    self.request.unlink()
                    if await self.start_ap():
                        await self._ap_window(AP_BUTTON_S)
                    offline_since = time.monotonic()
                elif self.busy or self.ap_active or await self.online():
                    offline_since = now
                elif not await self.saved_networks():
                    if now - started > 30:
                        await self.start_ap()
                elif now - offline_since > OFFLINE_BEFORE_AP_S and await self.start_ap():
                    await self._ap_window()
                    offline_since = time.monotonic()
            except Exception:
                log.exception("Wi-Fi supervision failed")
            await asyncio.sleep(3)

    async def _ap_window(self, length: float = AP_WINDOW_S) -> None:
        """Offer setup for a while, then try the known network again."""
        end = time.monotonic() + length
        while self.ap_active and (time.monotonic() < end or await self.ap_has_clients() or self.busy):
            await asyncio.sleep(10)
        if self.ap_active:
            await self.stop_ap()
            await self.nmcli("-w", "40", "device", "connect", self.iface)
