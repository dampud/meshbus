"""meshbusd: panel, wM-Bus decoding and network setup in one service."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
from pathlib import Path

from aiohttp import web

from .config import Config
from .health import Health
from .mesh import Mesh
from .meters import Meters, RadioProtocol
from .mqtt import Mqtt
from .updates import Updater
from .web import Panel
from .wifi import Wifi


def read_serial() -> str:
    """Last four digits of the Wi-Fi address, as on the label."""
    try:
        address = Path("/sys/class/net/wlan0/address").read_text().strip()
        return address.replace(":", "")[-4:].upper()
    except OSError:
        return "0000"


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    config = Config(os.environ.get("MESHBUS_CONFIG", "/etc/meshbus/config.json"))
    run_dir = Path(os.environ.get("RUNTIME_DIRECTORY", "/run/meshbus"))
    serial = os.environ.get("MESHBUS_SERIAL") or read_serial()
    assert re.fullmatch(r"[0-9A-F]{4}", serial)

    meters = Meters(config, run_dir, os.environ.get("MESHBUS_WMBUSMETERS", "wmbusmeters"))
    wifi = Wifi(config, run_dir, serial)
    mesh = Mesh()
    mqtt = Mqtt(config, meters, serial)
    meters.listeners.append(mqtt.publish)
    health = Health(config, meters, wifi, mesh)
    updater = Updater(config)

    loop = asyncio.get_running_loop()
    copy_to_port = int(os.environ.get("MESHBUS_COPY_TO_PORT", "0"))
    await loop.create_datagram_endpoint(
        lambda: RadioProtocol(meters, copy_to_port),
        local_addr=("127.0.0.1", int(os.environ.get("MESHBUS_UDP_PORT", "9520"))))
    runner = web.AppRunner(Panel(config, meters, wifi, mesh, health, mqtt, updater, serial).app())
    await runner.setup()
    await web.TCPSite(runner, port=int(os.environ.get("MESHBUS_HTTP_PORT", "80"))).start()
    mqtt.restart()

    stop = asyncio.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(name, stop.set)
    jobs = [asyncio.create_task(meters.run()), asyncio.create_task(meters.area.run()),
            asyncio.create_task(updater.supervise())]
    if os.environ.get("MESHBUS_MANAGE_WIFI", "1") == "1":
        jobs.append(asyncio.create_task(wifi.supervise()))
    stopping = asyncio.create_task(stop.wait())
    done, _ = await asyncio.wait([*jobs, stopping], return_when=asyncio.FIRST_COMPLETED)
    failed = next((task for task in done if task is not stopping), None)
    for job in jobs:
        job.cancel()
    await asyncio.gather(*jobs, return_exceptions=True)
    await meters._stop_process()
    mqtt.stop()
    await runner.cleanup()
    if failed:
        failed.result()


if __name__ == "__main__":
    asyncio.run(main())
