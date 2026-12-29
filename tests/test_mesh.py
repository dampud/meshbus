from types import SimpleNamespace

import pytest
from meshtastic.protobuf import localonly_pb2

from meshbusd.config import Invalid
from meshbusd.mesh import Mesh

NEW = {"long_name": "Dach", "short_name": "DACH", "region": "EU_868",
       "preset": "MEDIUM_FAST", "hop_limit": "3", "tx_power": "14"}


class Interface:
    def __init__(self):
        self.calls = []
        self.nodes = {"a": {}, "b": {}}
        self.localNode = SimpleNamespace(
            localConfig=localonly_pb2.LocalConfig(), writeConfig=lambda name: self.calls.append(("write", name)),
            setOwner=lambda **names: self.calls.append(("owner", names)))

    def getMyUser(self):
        return {"id": "!1", "longName": "Meshtastic", "shortName": "6"}

    def close(self):
        self.calls.append("close")


async def test_read_and_write(monkeypatch):
    mesh, interface = Mesh(), Interface()
    monkeypatch.setattr(mesh, "_open", lambda: interface)
    assert (await mesh.get())["region"] == "UNSET"
    result = await mesh.set(NEW)
    assert (result["region"], result["tx_power"], result["nodes"]) == ("EU_868", 14, 2)
    assert ("write", "lora") in interface.calls and interface.calls[-1] == "close"
    assert interface.localNode.localConfig.lora.modem_preset == 4 and interface.localNode.localConfig.lora.use_preset
    interface.calls.clear()
    interface.getMyUser = lambda: {"id": "!1", "longName": "Dach", "shortName": "DACH"}
    await mesh.set(NEW)
    assert interface.calls == ["close"]  # nothing changed, so nothing is written


@pytest.mark.parametrize("change", [{"tx_power": 27}, {"tx_power": 0}, {"region": "US"}, {"short_name": "ŁÓDŹ"},
                                    {"hop_limit": "x"}, {"long_name": ""}])
async def test_limits(change):
    with pytest.raises(Invalid):
        await Mesh().set({**NEW, **change})


async def test_silent_daemon(monkeypatch):
    def fail():
        raise SystemExit(1)
    mesh = Mesh()
    monkeypatch.setattr(mesh, "_open", fail)
    with pytest.raises(Invalid, match="err_mesh"):
        await mesh.get()
