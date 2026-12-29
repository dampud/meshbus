"""HTTP API and panel."""

from __future__ import annotations

import asyncio
import ipaddress
import secrets
import socket
import time
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any

from aiohttp import web

from . import VERSION
from .config import Config, Invalid, wifi_code
from .health import Health
from .mesh import MAX_TX_POWER, PRESETS, REGIONS, Mesh
from .meters import Meters
from .mqtt import Mqtt
from .updates import Updater
from .wifi import AP_ADDRESS, Wifi, run

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]
STATIC = Path(__file__).parent / "static"
SESSION_S = 12 * 3600
AP_NETWORK = ipaddress.ip_network(f"{AP_ADDRESS}/24", strict=False)
PUBLIC = {"/", "/api/info", "/api/login", "/api/pair"}
SETUP = {"/api/wifi", "/api/wifi/networks"}


class Panel:
    def __init__(self, config: Config, meters: Meters, wifi: Wifi, mesh: Mesh, health: Health, mqtt: Mqtt,
                 updater: Updater, serial: str) -> None:
        self.config, self.meters, self.wifi, self.mesh = config, meters, wifi, mesh
        self.health, self.mqtt, self.updater, self.serial = health, mqtt, updater, serial
        self.reader_seen: float | None = None  # when Home Assistant last read the state
        self.sessions: dict[str, float] = {}
        self.failures: list[float] = []
        self.tasks: set[Any] = set()

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self.guard], client_max_size=64 * 1024)
        app.add_routes([
            web.get("/", self.index), web.get("/api/info", self.info),
            web.post("/api/login", self.login), web.post("/api/logout", self.logout), web.post("/api/pair", self.pair),
            web.get("/api/state", self.state), web.get("/api/heard", self.heard),
            web.post("/api/area", self.area_set),
            web.post("/api/meters", self.meter_set), web.delete("/api/meters/{id}", self.meter_delete),
            web.get("/api/wifi", self.wifi_status), web.post("/api/wifi", self.wifi_join),
            web.get("/api/wifi/networks", self.wifi_networks),
            web.get("/api/mesh", self.mesh_get), web.post("/api/mesh", self.mesh_set),
            web.get("/api/mqtt", self.mqtt_get), web.post("/api/mqtt", self.mqtt_set),
            web.get("/api/update", self.update_get), web.post("/api/update", self.update_set),
            web.post("/api/update/check", self.update_check), web.post("/api/update/install", self.update_install),
            web.post("/api/name", self.name_set), web.post("/api/password", self.password_set),
            web.post("/api/label", self.label), web.post("/api/restart", self.restart), web.get("/api/log", self.device_log),
            web.get("/{path:.*}", self.captive),
        ])
        return app

    # --- access

    def _in_setup(self, request: web.Request) -> bool:
        """On the setup network the client already proved it knows the password."""
        try:
            return self.wifi.ap_active and ipaddress.ip_address(request.remote or "") in AP_NETWORK
        except ValueError:
            return False

    def _allowed(self, request: web.Request) -> bool:
        header = request.headers.get("Authorization", "")
        if header.startswith("Bearer ") and self.config.check_token(header[7:]):
            return True
        return self.sessions.get(request.cookies.get("session", ""), 0) > time.monotonic()

    @web.middleware
    async def guard(self, request: web.Request, handler: Handler) -> web.StreamResponse:
        path = request.path
        if path.startswith("/api/"):
            if request.method in ("POST", "DELETE") and request.headers.get("X-Requested-With") != "meshbus":
                return web.json_response({"error": "err_request"}, status=403)  # blocks cross-site forms
            open_now = path in PUBLIC or (path in SETUP and self._in_setup(request))
            if not open_now and not self._allowed(request):
                return web.json_response({"error": "err_login"}, status=401)
        try:
            response = await handler(request)
        except Invalid as error:
            response = web.json_response({"error": str(error)}, status=400)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        return response

    async def _body(self, request: web.Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except ValueError:
            raise Invalid("err_request") from None
        if not isinstance(body, dict):
            raise Invalid("err_request")
        return body

    async def _check_password(self, request: web.Request) -> None:
        now = time.monotonic()
        self.failures = [t for t in self.failures if now - t < 60]
        if len(self.failures) >= 5:
            raise Invalid("err_wait")
        if not self.config.check_password(str((await self._body(request)).get("password", ""))):
            self.failures.append(now)
            raise Invalid("err_password")

    # --- pages

    async def index(self, request: web.Request) -> web.StreamResponse:
        response = web.FileResponse(STATIC / "index.html")
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:; form-action 'none'; frame-ancestors 'none'"
        )
        return response

    async def captive(self, request: web.Request) -> web.StreamResponse:
        """Phones probe a known address; on the setup network send them to the panel."""
        if self._in_setup(request):
            raise web.HTTPFound(f"http://{AP_ADDRESS}/")
        raise web.HTTPNotFound

    async def info(self, request: web.Request) -> web.Response:
        return web.json_response({
            "product": "meshbus", "version": VERSION, "serial": self.serial, "name": self.config.data["name"],
            "setup": self._in_setup(request), "logged_in": self._allowed(request),
        })

    async def login(self, request: web.Request) -> web.Response:
        await self._check_password(request)
        now = time.monotonic()
        self.sessions = {k: v for k, v in self.sessions.items() if v > now}
        session = secrets.token_urlsafe(32)
        self.sessions[session] = now + SESSION_S
        response = web.json_response({})
        response.set_cookie("session", session, httponly=True, samesite="Strict", max_age=SESSION_S)
        return response

    async def logout(self, request: web.Request) -> web.Response:
        self.sessions.pop(request.cookies.get("session", ""), None)
        response = web.json_response({})
        response.del_cookie("session")
        return response

    async def pair(self, request: web.Request) -> web.Response:
        await self._check_password(request)
        return web.json_response({"token": self.config.new_token(), "serial": self.serial})

    def _later(self, action: Coroutine[Any, Any, Any]) -> None:
        """Let this answer reach the browser before the connection goes away."""
        async def wait_and_act() -> None:
            await asyncio.sleep(1)
            await action

        task = asyncio.create_task(wait_and_act())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # --- state and settings

    async def state(self, request: web.Request) -> web.Response:
        if request.headers.get("Authorization"):
            self.reader_seen = time.time()
        checks = await self.health.checks()
        return web.json_response({
            "serial": self.serial, "version": VERSION, "name": self.config.data["name"],
            "meters": self.meters.state(), "area": self.meters.area.state(), "checks": checks,
            "problem": any(c["level"] == "error" for c in checks),
            "update": self.updater.state(), "region": self.config.data["mesh_region"],
            "home_assistant": {
                "paired": bool(self.config.data["tokens"]),
                "age": None if self.reader_seen is None else round(time.time() - self.reader_seen),
            },
            "address": await self.wifi.address(), "mqtt": self.config.data["mqtt"]["enabled"],
        })

    async def heard(self, request: web.Request) -> web.Response:
        return web.json_response(self.meters.heard_list())

    async def area_set(self, request: web.Request) -> web.Response:
        self.meters.area.set_enabled((await self._body(request)).get("enabled") is True)
        return web.json_response(self.meters.area.state())

    async def meter_set(self, request: web.Request) -> web.Response:
        meter = self.config.set_meter(await self._body(request))
        self.meters.reload()
        return web.json_response({"id": meter["id"]})

    async def meter_delete(self, request: web.Request) -> web.Response:
        if not self.config.remove_meter(request.match_info["id"].lower()):
            raise web.HTTPNotFound
        self.meters.reload()
        return web.json_response({})

    async def wifi_status(self, request: web.Request) -> web.Response:
        return web.json_response(await self.wifi.status())

    async def wifi_networks(self, request: web.Request) -> web.Response:
        return web.json_response(await self.wifi.scan())

    async def wifi_join(self, request: web.Request) -> web.Response:
        body = await self._body(request)
        ssid, password = str(body.get("ssid", "")), str(body.get("password", ""))
        self.wifi.check(ssid, password)
        if self.wifi.busy:
            raise Invalid("err_busy")

        self._later(self.wifi.join(ssid, password, bool(body.get("hidden"))))
        return web.json_response({"address": f"http://{socket.gethostname()}.local"}, status=202)

    async def mesh_get(self, request: web.Request) -> web.Response:
        return web.json_response({**self._remember(await self.mesh.get()), "regions": REGIONS, "presets": PRESETS,
                                  "max_tx_power": MAX_TX_POWER})

    async def mesh_set(self, request: web.Request) -> web.Response:
        return web.json_response(self._remember(await self.mesh.set(await self._body(request))))

    def _remember(self, mesh: dict[str, Any]) -> dict[str, Any]:
        if mesh["region"] != self.config.data["mesh_region"]:
            self.config.data["mesh_region"] = mesh["region"]
            self.config.save()
        return mesh

    async def mqtt_get(self, request: web.Request) -> web.Response:
        settings = {k: v for k, v in self.config.data["mqtt"].items() if k != "password"}
        return web.json_response({**settings, "has_password": bool(self.config.data["mqtt"]["password"]),
                                  "connected": self.mqtt.connected})

    async def mqtt_set(self, request: web.Request) -> web.Response:
        self.config.set_mqtt(await self._body(request))
        await asyncio.to_thread(self.mqtt.restart)
        return web.json_response({})

    # --- the device itself

    async def update_get(self, request: web.Request) -> web.Response:
        return web.json_response(self.updater.state())

    async def update_set(self, request: web.Request) -> web.Response:
        self.updater.set_auto((await self._body(request)).get("auto") is True)
        return web.json_response(self.updater.state())

    async def update_check(self, request: web.Request) -> web.Response:
        await self.updater.check()
        return web.json_response(self.updater.state())

    async def update_install(self, request: web.Request) -> web.Response:
        await self.updater.install()
        return web.json_response(self.updater.state(), status=202)

    async def name_set(self, request: web.Request) -> web.Response:
        self.config.set_name(str((await self._body(request)).get("name", "")))
        return web.json_response({"name": self.config.data["name"]})

    async def password_set(self, request: web.Request) -> web.Response:
        await self._check_password(request)
        self.config.set_password(str((await self._body(request)).get("new", "")))
        # Sign out every other browser. Home Assistant keeps its own token.
        mine = request.cookies.get("session", "")
        self.sessions = {k: v for k, v in self.sessions.items() if k == mine}
        return await self._label()

    async def label(self, request: web.Request) -> web.Response:
        await self._check_password(request)
        return await self._label()

    async def _label(self) -> web.Response:
        code, svg = await run("qrencode", "-t", "SVG", "-m", "0", "-o", "-",
                              wifi_code(self.wifi.ssid, self.config.data["password"]), timeout=10)
        return web.json_response({"ssid": self.wifi.ssid, "password": self.config.data["password"],
                                  "panel": f"{socket.gethostname()}.local", "qr": svg if code == 0 else ""})

    async def restart(self, request: web.Request) -> web.Response:
        if self.updater.state()["running"]:
            raise Invalid("err_update_busy")
        self._later(run("systemctl", "reboot", "--no-ask-password"))
        return web.json_response({}, status=202)

    async def device_log(self, request: web.Request) -> web.Response:
        return web.Response(text=await self.health.report(), headers={
            "Content-Disposition": 'attachment; filename="meshbus-log.txt"'})
