"""Client for the MeshBus HTTP API."""

from __future__ import annotations

from typing import Any

import aiohttp

TIMEOUT = aiohttp.ClientTimeout(total=20)


class MeshBusError(Exception):
    """The device could not be reached or refused the request."""


class AuthError(MeshBusError):
    """The password or token is wrong."""


class RejectedError(MeshBusError):
    """The device did not accept the values; str() is its error key."""


class Client:
    """Talks to one device."""

    def __init__(self, session: aiohttp.ClientSession, host: str, token: str = "") -> None:
        """Set the address and token."""
        self._session = session
        self.host = host
        self._token = token

    async def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        host = f"[{self.host}]" if self.host.count(":") > 1 and "[" not in self.host else self.host
        headers = {"X-Requested-With": "meshbus"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            async with self._session.request(
                method, f"http://{host}/api/{path}", json=body, headers=headers, timeout=TIMEOUT
            ) as response:
                data = await response.json(content_type=None)
                status = response.status
        except (aiohttp.ClientError, TimeoutError, ValueError) as error:
            raise MeshBusError(str(error)) from error
        if status == 401:
            raise AuthError
        if status >= 400:
            raise RejectedError(data.get("error", "") if isinstance(data, dict) else "")
        return data

    async def info(self) -> dict[str, Any]:
        """Return the public description of the device."""
        data = await self._request("GET", "info")
        if not isinstance(data, dict) or data.get("product") != "meshbus":
            raise MeshBusError("not a MeshBus device")
        return data

    async def pair(self, password: str) -> str:
        """Exchange the label password for a token."""
        try:
            return (await self._request("POST", "pair", {"password": password}))["token"]
        except RejectedError as error:
            if str(error) == "err_password":
                raise AuthError from error
            raise

    async def state(self) -> dict[str, Any]:
        """Return meters and self-check results."""
        return await self._request("GET", "state")

    async def heard(self) -> list[dict[str, Any]]:
        """Return meters in radio range."""
        return await self._request("GET", "heard")

    async def add_meter(self, meter: dict[str, Any]) -> None:
        """Add or replace a meter."""
        await self._request("POST", "meters", meter)

    async def remove_meter(self, meter_id: str) -> None:
        """Remove a meter."""
        await self._request("DELETE", f"meters/{meter_id}")

    async def install_update(self) -> None:
        """Install the newest release on the device."""
        await self._request("POST", "update/install")

    async def restart(self) -> None:
        """Restart the device."""
        await self._request("POST", "restart")
