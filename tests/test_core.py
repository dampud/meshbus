import asyncio
import json
import os
import shutil
import stat

import pytest

from meshbusd.config import Config, Invalid
from meshbusd.meters import Meters, RadioProtocol
from meshbusd.mqtt import describe
from meshbusd.wifi import split_terse
from meshbusd.wmbus import crc16, decode, parse_line
from tests.radio import AMIPLUS, line, t1, with_crcs

METER = {"name": "Prąd", "id": "00254358", "key": ""}


def test_t1_round_trip():
    telegram = parse_line(line(t1(AMIPLUS)))
    assert (telegram.mode, telegram.data) == ("T1", AMIPLUS)
    assert (telegram.id, telegram.manufacturer, telegram.media) == ("00254358", "DEV", "electricity")


def test_long_frame_like_an_energy_meter():
    data = bytes([190]) + AMIPLUS[1:10] + bytes(range(181))
    assert decode(t1(data)) == ("T1", data)


def test_c1_frames():
    assert decode(b"\x54\xCD" + with_crcs(AMIPLUS)) == ("C1", AMIPLUS)
    body = bytes([len(AMIPLUS) + 1]) + AMIPLUS[1:]
    assert decode(b"\x54\x3D" + body + crc16(body).to_bytes(2, "big")) == ("C1", AMIPLUS)


@pytest.mark.parametrize("position", [0, 3, 20, 90])
def test_damaged_frame_is_dropped(position):
    raw = bytearray(t1(AMIPLUS))
    raw[position] ^= 0x10
    assert decode(bytes(raw)) is None


@pytest.mark.parametrize("text", ["", "x", "1;2;3", "a;0;sx1261;-1;0;1;00", "1;0;sx1261;-1;0;1;ZZ", "1;0;s;-1;0;0;"])
def test_garbage_lines(text):
    assert parse_line(text) is None


def test_config_file_is_private_and_reloads(tmp_path):
    config = Config(tmp_path / "c.json")
    config.set_meter({**METER, "key": "00112233 445566778899aabbccddeeff"})
    assert stat.S_IMODE(os.stat(tmp_path / "c.json").st_mode) == 0o600
    again = Config(tmp_path / "c.json")
    assert again.data["meters"][0]["key"] == "00112233445566778899AABBCCDDEEFF"
    # Editing without a new key keeps the old one; clearing it needs an explicit choice.
    again.set_meter({**METER, "name": "Dom", "keep_key": True})
    assert again.data["meters"][0] == {"name": "Dom", "id": "00254358", "driver": "auto",
                                       "key": "00112233445566778899AABBCCDDEEFF"}


@pytest.mark.parametrize("change,error", [
    ({"id": "123"}, "err_id"), ({"key": "12"}, "err_key"), ({"name": ""}, "err_name"),
    ({"driver": "x\nshell=reboot"}, "err_driver"), ({"id": "0025435\n"}, "err_id"),
])
def test_bad_meters(tmp_path, change, error):
    with pytest.raises(Invalid, match=error):
        Config(tmp_path / "c.json").set_meter({**METER, **change})


def test_tokens(tmp_path):
    config = Config(tmp_path / "c.json")
    token = config.new_token()
    assert config.check_token(token) and not config.check_token(token + "x")
    assert token not in (tmp_path / "c.json").read_text()


def test_empty_password_never_matches(tmp_path):
    assert not Config(tmp_path / "c.json").check_password("")


def test_stale_follows_the_meters_rhythm(tmp_path):
    config = Config(tmp_path / "c.json")
    config.set_meter(METER)
    meters = Meters(config, tmp_path)
    assert meters.state()[0]["stale"]
    meters.on_reading({"id": "00254358", "media": "electricity", "driver": "amiplus", "total_energy_consumption_kwh": 1.5})
    assert not meters.state()[0]["stale"]
    assert config.data["meters"][0]["driver"] == "amiplus"
    from collections import deque
    meters.times["00254358"] = deque([0, 60, 120, 180, 240])
    assert meters.stale_after("00254358") == 900
    meters.times["00254358"] = deque([0, 3600, 7200, 10800])
    assert meters.stale_after("00254358") == 36000
    meters.readings["00254358"]["time"] -= 40000
    assert meters.state()[0]["stale"]


def test_telegram_without_values_is_not_a_reading(tmp_path):
    config = Config(tmp_path / "c.json")
    config.set_meter(METER)
    meters = Meters(config, tmp_path)
    meters.on_reading({"id": "00254358", "media": "water", "driver": "auto", "status": "OK", "note": "x"})
    assert meters.state()[0]["age"] is None


def test_neighbours_are_listed_without_readings(tmp_path):
    meters = Meters(Config(tmp_path / "c.json"), tmp_path)
    meters.on_line(line(t1(AMIPLUS)))
    [entry] = meters.heard_list()
    assert entry["id"] == "00254358" and not entry["added"]
    assert set(entry) == {"id", "count", "rssi", "manufacturer", "version", "media", "age", "added"}


def test_field_description():
    assert describe("total_energy_consumption_kwh", 1.0, "electricity") == ("kWh", "energy", "total_increasing")
    assert describe("current_power_consumption_kw", 1.0, "electricity") == ("kW", "power", "measurement")
    assert describe("total_m3", 1.0, "cold water") == ("m³", "water", "total_increasing")
    assert describe("target_m3", 1.0, "gas") == ("m³", "gas", "")
    assert describe("device_datetime", "2026", "gas") is None


def test_nmcli_escaping():
    assert split_terse(r"yes:My\:Net\\work:70") == ["yes", r"My:Net\work", "70"]



BINARY = os.environ.get("WMBUSMETERS") or shutil.which("wmbusmeters")


@pytest.mark.skipif(not BINARY, reason="wmbusmeters not installed")
async def test_reading_through_real_wmbusmeters(tmp_path):
    config = Config(tmp_path / "c.json")
    config.set_meter(METER)
    meters = Meters(config, tmp_path / "run", BINARY)
    got = asyncio.Event()
    meters.listeners.append(lambda _: got.set())
    job = asyncio.create_task(meters.run())
    try:
        async with asyncio.timeout(20):
            while not got.is_set():
                meters._recent.clear()
                for radio in ("sx1261", "8"):
                    meters.on_line(line(t1(AMIPLUS), radio))
                await asyncio.sleep(0.5)
        values = meters.readings["00254358"]["values"]
        assert values["total_energy_consumption_kwh"] == 9652.22
        assert values["voltage_at_phase_3_v"] == 239
        assert meters.radio_count.keys() == {"sx1261", "sx1302"}
        # A changed list restarts wmbusmeters.
        config.remove_meter("00254358")
        meters.reload()
        await asyncio.sleep(1)
        assert meters._process is None and json.dumps(meters.state()) == "[]"
    finally:
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
        await meters._stop_process()


async def test_radio_lines_are_copied(tmp_path, socket_enabled):
    received = asyncio.get_running_loop().create_future()

    class Listener(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            received.set_result(data)

    loop = asyncio.get_running_loop()
    listener, _ = await loop.create_datagram_endpoint(Listener, local_addr=("127.0.0.1", 0))
    meters = Meters(Config(tmp_path / "c.json"), tmp_path)
    radio, _ = await loop.create_datagram_endpoint(
        lambda: RadioProtocol(meters, listener.get_extra_info("sockname")[1]), local_addr=("127.0.0.1", 0))
    text = line(t1(AMIPLUS)).encode()
    listener.sendto(text, radio.get_extra_info("sockname"))
    assert await asyncio.wait_for(received, 5) == text
    assert "00254358" in meters.heard
    radio.close()
    listener.close()
