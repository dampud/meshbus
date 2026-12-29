"""The HTTP API and the Home Assistant integration against the real server code."""

import time
from datetime import timedelta
from ipaddress import ip_address

import pytest
from aiohttp import ClientSession, CookieJar, web
from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from meshbusd.config import Config
from meshbusd.health import Health
from meshbusd.mesh import Mesh
from meshbusd.meters import Meters
from meshbusd.mqtt import Mqtt
from meshbusd.updates import Updater
from meshbusd.web import Panel
from meshbusd.wifi import Wifi
from tests.radio import AMIPLUS, line, t1

READING = {"id": "00254358", "media": "electricity", "driver": "amiplus", "total_energy_consumption_kwh": 9652.22,
           "current_power_consumption_kw": 1.055, "device_datetime": "2021-10-12 08:07"}
HEADERS = {"X-Requested-With": "meshbus"}


class Box:
    def __init__(self, tmp_path):
        self.config = Config(tmp_path / "c.json")
        self.config.data["password"] = "label-password"
        self.meters = Meters(self.config, tmp_path)
        self.wifi = Wifi(self.config, tmp_path, "AB12")
        mesh = Mesh()
        self.health = Health(self.config, self.meters, self.wifi, mesh)
        self.updater = Updater(self.config, tmp_path / "update.json")
        self.problem = False

        async def checks():
            return [{"id": "radio", "level": "error" if self.problem else "ok", "detail": 40}]

        self.health.checks = checks
        self.panel = Panel(self.config, self.meters, self.wifi, mesh, self.health,
                           Mqtt(self.config, self.meters, "AB12"), self.updater, "AB12")


@pytest.fixture
async def box(tmp_path, socket_enabled):
    box = Box(tmp_path)
    runner = web.AppRunner(box.panel.app())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    box.host = f"127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    box.runner = runner
    yield box
    await runner.cleanup()


async def test_access(box):
    url = f"http://{box.host}/api/"
    async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as session:
        for method, path in [("GET", "state"), ("GET", "heard"), ("POST", "meters"), ("DELETE", "meters/00254358"),
                             ("GET", "wifi"), ("POST", "wifi"), ("GET", "wifi/networks"), ("GET", "mesh"),
                             ("POST", "mesh"), ("GET", "mqtt"), ("POST", "mqtt"), ("GET", "log"), ("GET", "update"),
                             ("POST", "update"), ("POST", "update/check"), ("POST", "update/install"),
                             ("POST", "restart"), ("POST", "name"), ("POST", "password"), ("POST", "label"),
                             ("POST", "area")]:
            async with session.request(method, url + path, json={}, headers=HEADERS) as r:
                assert r.status == 401, path
        async with session.post(url + "login", json={"password": "label-password"}) as r:
            assert r.status == 403  # a form on another site cannot set the header
        async with session.post(url + "login", json={"password": "label-password"}, headers=HEADERS) as r:
            assert r.status == 200
            assert "HttpOnly" in r.headers["Set-Cookie"] and "SameSite=Strict" in r.headers["Set-Cookie"]
        async with session.get(url + "state") as r:
            assert r.status == 200
        async with session.post(url + "mqtt", headers=HEADERS,
                                json={"enabled": False, "host": "x", "username": "u", "password": "hidden-one"}) as r:
            assert r.status == 200
        async with session.get(url + "mqtt") as r:
            assert "hidden-one" not in await r.text()
        async with session.post(url + "logout", headers=HEADERS) as r:
            assert r.status == 200
        async with session.get(url + "state") as r:
            assert r.status == 401


async def test_name_and_password(box, monkeypatch):
    async def run(*args, **kwargs):
        return 0, "<svg>" + args[-1]

    monkeypatch.setattr("meshbusd.web.run", run)
    url = f"http://{box.host}/api/"
    async with (ClientSession(cookie_jar=CookieJar(unsafe=True), headers=HEADERS) as one,
                ClientSession(cookie_jar=CookieJar(unsafe=True), headers=HEADERS) as two):
        async def post(session, path, **body):
            async with session.post(url + path, json=body) as r:
                return r.status, await r.json()

        for session in (one, two):
            assert (await post(session, "login", password="label-password"))[0] == 200
        assert await post(one, "name", name="  Dom   u  Jana ") == (200, {"name": "Dom u Jana"})
        assert (await post(one, "name", name=" "))[1] == {"error": "err_name"}
        assert (await post(one, "password", password="wrong", new="new-password"))[1] == {"error": "err_password"}
        for bad in ("short", "with space 1", "zażółć-gęślą", "x" * 64):
            assert (await post(one, "password", password="label-password", new=bad))[1] == {"error": "err_new_password"}
        token = box.config.new_token()
        status, label = await post(one, "password", password="label-password", new='new;pass"1')
        assert (status, label["qr"]) == (200, '<svg>WIFI:T:WPA;S:MeshBus-AB12;P:new\\;pass\\"1;;')
        for session, expected in ((one, 200), (two, 401)):
            async with session.get(url + "state") as r:
                assert r.status == expected
        assert box.config.check_token(token) and Config(box.config.path).check_password('new;pass"1')
        assert (await post(two, "login", password="label-password"))[1] == {"error": "err_password"}


async def test_password_guessing_is_slowed(box):
    async with ClientSession() as session:
        errors = []
        for _ in range(7):
            async with session.post(f"http://{box.host}/api/pair", json={"password": "x"}, headers=HEADERS) as r:
                errors.append((await r.json())["error"])
    assert errors == ["err_password"] * 5 + ["err_wait"] * 2


async def test_setup_network_opens_only_wifi(box, monkeypatch):
    import ipaddress
    monkeypatch.setattr("meshbusd.web.AP_NETWORK", ipaddress.ip_network("127.0.0.0/8"))
    box.wifi.ap_active = True
    box.wifi.networks = [{"ssid": "Home", "signal": 70, "secure": True}]
    async with ClientSession() as session:
        async with session.get(f"http://{box.host}/api/wifi/networks") as r:
            assert (await r.json())[0]["ssid"] == "Home"
        async with session.get(f"http://{box.host}/generate_204", allow_redirects=False) as r:
            assert (r.status, r.headers["Location"]) == (302, "http://10.42.0.1/")
        async with session.get(f"http://{box.host}/api/state") as r:
            assert r.status == 401
        async with session.post(f"http://{box.host}/api/wifi", json={"ssid": "Home", "password": "short"},
                                headers=HEADERS) as r:
            assert (await r.json())["error"] == "err_wifi_password"


async def test_report_hides_private_data(box):
    box.config.data["meters"] = [{"name": "Secret flat", "id": "00254358", "driver": "auto", "key": "AB" * 16}]
    box.wifi.networks = [{"ssid": "MyHomeNet", "signal": 1, "secure": True}]
    text = box.health.redact("Secret flat 00254358 " + "ab" * 16 + " MyHomeNet label-password 10.1.2.3 "
                             "02:00:5e:10:ab:12 lat=1.2345 longitude: 6.78")
    for private in ("Secret", "00254358", "abab", "MyHome", "label-password", "10.1.2", "02:00", "1.23", "6.78"):
        assert private not in text


async def test_home_assistant(hass, box, monkeypatch):
    found = ZeroconfServiceInfo(ip_address=ip_address("127.0.0.1"), ip_addresses=[ip_address("127.0.0.1")], port=80,
                                hostname="meshbus-ab12.local.", type="_meshbus._tcp.local.",
                                name="MeshBus._meshbus._tcp.local.", properties={})
    # Discovery uses port 80; point the client at the test port instead.
    from custom_components.meshbus import config_flow
    original = config_flow.MeshBusConfigFlow._client

    def client(self):
        self._host = box.host
        return original(self)

    config_flow.MeshBusConfigFlow._client = client
    try:
        flow = await hass.config_entries.flow.async_init("meshbus", context={"source": SOURCE_ZEROCONF}, data=found)
        assert flow.get("step_id") == "pair", flow
        flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"password": "wrong"})
        assert flow["errors"] == {"base": "invalid_auth"}
        flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"password": "label-password"})
        assert flow["type"] == "create_entry"
        await hass.async_block_till_done()
        again = await hass.config_entries.flow.async_init("meshbus", context={"source": SOURCE_USER})
        again = await hass.config_entries.flow.async_configure(again["flow_id"], {"host": box.host})
        assert again["reason"] == "already_configured"
    finally:
        config_flow.MeshBusConfigFlow._client = original
    [entry] = hass.config_entries.async_entries("meshbus")

    # Add a meter that the radio hears.
    box.meters.on_line(line(t1(AMIPLUS)))
    options = await hass.config_entries.options.async_init(entry.entry_id)
    options = await hass.config_entries.options.async_configure(options["flow_id"], {"next_step_id": "add_meter"})
    options = await hass.config_entries.options.async_configure(
        options["flow_id"], {"id": "00254358", "name": "Prad", "key": "12"})
    assert options["errors"] == {"base": "err_key"}
    options = await hass.config_entries.options.async_configure(options["flow_id"], {"id": "00254358", "name": "Prad"})
    assert options["type"] == "create_entry"
    assert box.config.data["meters"][0]["id"] == "00254358"

    async def poll():
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=40))
        await hass.async_block_till_done(wait_background_tasks=True)

    box.meters.on_reading(READING)
    await poll()
    registry = er.async_get(hass)
    energy = registry.async_get_entity_id("sensor", "meshbus", "00254358_total_energy_consumption_kwh")
    state = hass.states.get(energy)
    assert (state.state, state.attributes["device_class"], state.attributes["state_class"]) == (
        "9652.22", "energy", "total_increasing")
    problem = registry.async_get_entity_id("binary_sensor", "meshbus", "AB12_problem")
    assert hass.states.get(problem).state == "off"

    # A new name in the panel reaches the device page.
    box.config.set_name("Strych")
    await poll()
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    device = next(d for d in devices if ("meshbus", "AB12") in d.identifiers)
    assert device.name == "Strych"
    assert next(d for d in devices if d.name == "Prad").via_device_id == device.id

    # Area statistics appear once the owner turns them on, and have values after the first window.
    assert not registry.async_get_entity_id("sensor", "meshbus", "AB12_area_count")
    box.meters.area.set_enabled(True)
    await poll()
    count = registry.async_get_entity_id("sensor", "meshbus", "AB12_area_count")
    assert hass.states.get(count).state == "unavailable"
    for value in (10, 10.5):
        box.meters.area.accept("izar", "1", value)
    box.meters.area.close_window()
    await poll()
    assert hass.states.get(count).state == "1"
    used = registry.async_get_entity_id("sensor", "meshbus", "AB12_area_consumption_m3")
    assert hass.states.get(used).state == "unknown"

    # The device offers an update and Home Assistant starts it.
    update = registry.async_get_entity_id("update", "meshbus", "AB12_software")
    assert hass.states.get(update).state == "off"
    box.updater.latest = {"version": "9.0.0", "url": "https://example.org"}
    commands = []

    async def run(*args, **kwargs):
        commands.append(args)
        return 0, ""

    monkeypatch.setattr("meshbusd.updates.run", run)
    monkeypatch.setattr("meshbusd.web.run", run)
    await poll()
    assert (hass.states.get(update).state, hass.states.get(update).attributes["latest_version"]) == ("on", "9.0.0")
    await hass.services.async_call("update", "install", {"entity_id": update}, blocking=True)
    assert commands == [("systemctl", "start", "--no-block", "--no-ask-password", "meshbus-update.service")]
    await poll()
    assert hass.states.get(update).attributes["in_progress"] is True
    restart = registry.async_get_entity_id("button", "meshbus", "AB12_restart")
    with pytest.raises(HomeAssistantError):  # not while an update runs
        await hass.services.async_call("button", "press", {"entity_id": restart}, blocking=True)

    # An old reading must not look current.
    box.meters.readings["00254358"]["time"] = time.time() - 7 * 3600
    box.problem = True
    await poll()
    assert hass.states.get(energy).state == "unavailable"
    assert hass.states.get(problem).state == "on"
    assert hass.states.get(problem).attributes["checks"] == ["radio 40"]

    # The device disappears: the alert sensor reports it instead of going quiet.
    box.problem = False
    await box.runner.cleanup()
    await poll()
    assert hass.states.get(problem).state == "on"
    assert hass.states.get(problem).attributes["checks"] == ["unreachable"]
    assert await hass.config_entries.async_unload(entry.entry_id)
