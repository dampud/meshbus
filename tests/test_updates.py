import json
import time

import pytest

from meshbusd import VERSION, updates
from meshbusd.config import Config, Invalid
from meshbusd.updates import Updater, parse


@pytest.fixture
def updater(tmp_path):
    return Updater(Config(tmp_path / "c.json"), tmp_path / "update.json")


def write(updater, state, version, age=0):
    updater.status_file.write_text(json.dumps({"state": state, "version": version, "time": time.time() - age}))


def test_versions():
    assert parse("v0.10.0") > parse("0.9.9")
    assert parse("0.3.0-rc1") == parse("") == parse("1.2") == ()


def test_state(updater):
    assert not updater.state()["available"]
    updater.latest = {"version": "9.0.0", "url": "u"}
    assert updater.state()["available"] and updater.state()["latest"] == "9.0.0"
    write(updater, "running", "9.0.0")
    assert updater.state()["running"] and not updater.state()["failed"]
    write(updater, "running", "9.0.0", age=2 * 3600)  # the power went out in the middle
    assert not updater.state()["running"] and updater.state()["failed"] == "9.0.0"
    write(updater, "failed", "9.0.0")
    assert updater.state()["failed"] == "9.0.0"
    write(updater, "ok", VERSION)
    assert not updater.state()["failed"]
    updater.status_file.write_text("broken")
    assert not updater.state()["running"]


async def test_install(updater, monkeypatch):
    result = [1, "denied"]

    async def run(*args, **kwargs):
        return tuple(result)

    monkeypatch.setattr(updates, "run", run)
    with pytest.raises(Invalid, match="err_no_update"):
        await updater.install()
    updater.latest = {"version": "9.0.0", "url": "u"}
    with pytest.raises(Invalid, match="^err_update$"):
        await updater.install()
    assert not updater.state()["running"]
    result[0] = 0
    await updater.install()
    with pytest.raises(Invalid, match="err_update_busy"):
        await updater.install()


async def test_check_survives_no_network(updater, monkeypatch):
    async def fail():
        raise TimeoutError

    monkeypatch.setattr(updates, "fetch_latest", fail)
    await updater.check()
    assert updater.state()["error"] and updater.state()["checked"] is None


async def test_short_outage_does_not_end_the_update(monkeypatch):
    answers = [TimeoutError(), OSError(), {"version": "9.0.0", "url": "u"}]

    async def fetch():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(updates, "fetch_latest", fetch)
    assert (await updates.fetch_patiently(pause_s=0))["version"] == "9.0.0"
    answers[:] = [TimeoutError(), TimeoutError()]
    with pytest.raises(SystemExit):
        await updates.fetch_patiently(tries=2, pause_s=0)
