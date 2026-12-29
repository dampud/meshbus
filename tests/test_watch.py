"""meshbus-watch: a stop without a shutdown is recorded, a clean one is not."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from meshbusd.health import recent_stops

WATCH = Path(__file__).parent.parent / "guard" / "meshbus-watch"


def start(state: Path, synced: Path) -> subprocess.Popen:
    env = {**os.environ, "STATE_DIRECTORY": str(state), "MESHBUS_SYNCED": str(synced)}
    process = subprocess.Popen([sys.executable, WATCH], env=env, stdout=subprocess.DEVNULL)
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    for _ in range(100):
        time.sleep(0.05)
        if (state / "last").exists() and boot in (state / "last").read_text():
            time.sleep(0.1)
            return process
    raise AssertionError("no note written")


def test_sudden_stop_is_recorded_once(tmp_path):
    synced = tmp_path / "synced"
    synced.touch()
    uptime = float(Path("/proc/uptime").read_text().split()[0])
    old = {"boot": "earlier", "time": round(time.time() - uptime - 600), "uptime": 120, "synced": True}
    (tmp_path / "last").write_text(json.dumps(old))

    process = start(tmp_path, synced)
    stops = [json.loads(line) for line in (tmp_path / "stops").read_text().splitlines()]
    assert len(stops) == 1
    assert stops[0]["uptime"] == 120
    assert abs(stops[0]["off"] - 600) < 5

    process.kill()  # same start of the system: a crash of the service is not a power cut
    process.wait()
    process = start(tmp_path, synced)
    process.send_signal(signal.SIGTERM)
    assert process.wait(5) == 0
    assert not (tmp_path / "last").exists()
    assert len((tmp_path / "stops").read_text().splitlines()) == 1


def test_only_recent_stops_count(tmp_path):
    path = tmp_path / "stops"
    assert recent_stops(path) == 0
    path.write_text("".join(json.dumps({"time": time.time() - age}) + "\n" for age in (60, 3600, 90000)))
    assert recent_stops(path) == 2
