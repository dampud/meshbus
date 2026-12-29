"""Settings on disk. Holds secrets, so the file is only readable by the service."""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import re
import secrets
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "name": "MeshBus",
    "password": "",       # the password on the label: setup network and panel
    "tokens": [],         # SHA-256 of tokens given to Home Assistant
    "mqtt": {"enabled": False, "host": "", "port": 1883, "username": "", "password": ""},
    "meters": [],         # {"name", "id", "driver", "key"}
    "auto_update": False,
    "area_stats": False,  # anonymous totals of the water meters in range
    "mesh_region": "",    # as last seen, because asking meshtasticd interrupts its other clients
}


class Invalid(ValueError):
    """The user entered something unusable; the message is a translation key."""


class Config:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.data = copy.deepcopy(DEFAULTS)
        if self.path.exists():
            stored = json.loads(self.path.read_text())
            self.data.update({k: v for k, v in stored.items() if k in DEFAULTS})
            self.data["mqtt"] = {**DEFAULTS["mqtt"], **self.data["mqtt"]}

    def save(self) -> None:
        temporary = self.path.with_suffix(".new")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as file:
            json.dump(self.data, file, indent=2, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(self.path)

    # --- access

    def check_password(self, given: str) -> bool:
        stored = self.data["password"]
        return bool(stored) and hmac.compare_digest(stored.encode(), given.encode())

    def set_password(self, new: str) -> None:
        # It is also the WPA2 password of the setup network, which allows 8 to 63 ASCII characters.
        if not re.fullmatch(r"[\x21-\x7e]{8,63}", new):
            raise Invalid("err_new_password")
        self.data["password"] = new
        self.save()

    def set_name(self, name: str) -> None:
        name = " ".join(name.split())
        if not 1 <= len(name) <= 40 or not name.isprintable():
            raise Invalid("err_name")
        self.data["name"] = name
        self.save()

    def new_token(self) -> str:
        token = secrets.token_urlsafe(32)
        self.data["tokens"] = [*self.data["tokens"], _digest(token)][-10:]
        self.save()
        return token

    def check_token(self, token: str) -> bool:
        digest = _digest(token)
        return any(hmac.compare_digest(digest, known) for known in self.data["tokens"])

    # --- meters and MQTT

    def set_meter(self, meter: dict[str, Any]) -> dict[str, str]:
        clean = validate_meter(meter)
        old = next((m for m in self.data["meters"] if m["id"] == clean["id"]), None)
        if old and not clean["key"] and meter.get("keep_key"):
            clean["key"] = old["key"]
        if any(m["name"].lower() == clean["name"].lower() and m["id"] != clean["id"] for m in self.data["meters"]):
            raise Invalid("err_name_used")
        others = [m for m in self.data["meters"] if m["id"] != clean["id"]]
        self.data["meters"] = [*others, clean]
        self.save()
        return clean

    def remove_meter(self, meter_id: str) -> bool:
        kept = [m for m in self.data["meters"] if m["id"] != meter_id]
        changed = len(kept) != len(self.data["meters"])
        self.data["meters"] = kept
        self.save()
        return changed

    def set_mqtt(self, new: dict[str, Any]) -> None:
        host = str(new.get("host", "")).strip()
        try:
            port = int(new.get("port") or 1883)
        except (TypeError, ValueError):
            raise Invalid("err_port") from None
        if not 1 <= port <= 65535:
            raise Invalid("err_port")
        enabled = bool(new.get("enabled"))
        if enabled and not re.fullmatch(r"[A-Za-z0-9._:-]{1,253}", host):
            raise Invalid("err_host")
        password = new.get("password")
        self.data["mqtt"] = {
            "enabled": enabled, "host": host, "port": port,
            "username": str(new.get("username", "")),
            # An empty field means "unchanged": the panel never receives the stored one.
            "password": str(password) if password else self.data["mqtt"]["password"],
        }
        self.save()


def wifi_code(ssid: str, password: str) -> str:
    """Text of the QR code that joins a phone to the setup network."""
    escaped = re.sub(r'([\\;,:"])', r"\\\1", password)
    return f"WIFI:T:WPA;S:{ssid};P:{escaped};;"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def validate_meter(meter: dict[str, Any]) -> dict[str, str]:
    name = " ".join(str(meter.get("name", "")).split())
    meter_id = str(meter.get("id", "")).strip().lower()
    driver = str(meter.get("driver") or "auto").strip().lower()
    key = re.sub(r"[\s:-]", "", str(meter.get("key") or "")).upper()
    if not 1 <= len(name) <= 40 or not name.isprintable():
        raise Invalid("err_name")
    if not re.fullmatch(r"[0-9a-f]{8}", meter_id):
        raise Invalid("err_id")
    if not re.fullmatch(r"[a-z0-9_]{1,40}", driver):
        raise Invalid("err_driver")
    if key and not re.fullmatch(r"[0-9A-F]{32}", key):
        raise Invalid("err_key")
    return {"name": name, "id": meter_id, "driver": driver, "key": key}
