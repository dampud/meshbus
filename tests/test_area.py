"""Anonymous statistics of the water meters in range."""

import asyncio
import os
import shutil

import pytest

from meshbusd import area
from meshbusd.area import WINDOW_S, Area
from meshbusd.config import Config

BINARY = os.environ.get("WMBUSMETERS") or shutil.which("wmbusmeters")
# Published with the wmbusmeters tests.
IZAR = "2944A511780729662366A20118001378D3B3DB8CEDD77731F25832AAF3DA8CADF9774EA673172E8C61F2"


@pytest.fixture
def stats(tmp_path):
    stats = Area(Config(tmp_path / "c.json"))
    stats.config.data["area_stats"] = True
    return stats


def test_totals(stats):
    for meter, value in (("a", 100), ("b", 50), ("c", 30)):
        stats.accept("izar", meter, value)
        stats.accept("izar", meter, value + 0.5)
    stats.accept("izar", "once", 7)  # heard once: not trusted yet
    stats.close_window()
    assert stats.result == {"count": 3, "total_m3": 181.5, "mean_m3": 60.5, "median_m3": 50.5, "consumption_m3": None}
    stats.accept("izar", "a", 100.75)
    stats.close_window()
    assert stats.result["consumption_m3"] == 0.25


def test_wrong_values(stats):
    for value in (-1, 20001, "7", None, True):
        stats.accept("izar", "a", value)
        stats.accept("izar", "a", value)
    stats.accept("izar", "jump", 10)
    stats.accept("izar", "jump", 10)
    stats.accept("izar", "jump", 900)
    for driver, value in (("izar", 5), ("apator162", 500)):  # the decoders disagree
        stats.accept(driver, "both", value)
        stats.accept(driver, "both", value)
    stats.close_window()
    assert stats.result is None


def test_old_results_disappear(stats, monkeypatch):
    stats.accept("izar", "a", 1)
    stats.accept("izar", "a", 1)
    stats.close_window()
    assert stats.state()["values"]["count"] == 1
    now = area.time.time()
    monkeypatch.setattr(area.time, "time", lambda: now + 2 * WINDOW_S + 1)
    assert stats.state()["values"] is None


@pytest.mark.skipif(not BINARY, reason="wmbusmeters not installed")
async def test_through_real_wmbusmeters(stats, caplog):
    stats.binary = BINARY
    stats.set_enabled(False)
    job = asyncio.create_task(stats.run())
    await asyncio.sleep(0.2)
    assert not stats._processes  # nothing runs unless the owner asked for it
    stats.set_enabled(True)
    try:
        async with asyncio.timeout(20):
            while not stats._readings:
                stats._recent.clear()
                stats.feed(b"x", f"T1;1;1;2026-12-29 12:00:00.000;60;60;{IZAR[2:10]};0x{IZAR}\n")
                await asyncio.sleep(0.5)
        stats.close_window()
        assert (stats.result["count"], stats.result["total_m3"]) == (1, 16.8)
        assert "66236629" not in caplog.text + str(stats.state())
        stats.set_enabled(False)
        await asyncio.sleep(0.5)
        assert not stats._processes and stats.state()["values"] is None and not stats._readings
    finally:
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
