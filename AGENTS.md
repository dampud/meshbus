# MeshBus: guide for AI agents

MeshBus runs on a retired SenseCAP M1 hotspot (Raspberry Pi 4 with a WM1303 radio). It reads wireless M-Bus meters and
is a Meshtastic node. You are probably here to help its owner: connect it, add meters, use it in Home Assistant, or find
a fault. If you came to change the code, start at [Development](#development).

Answer in the owner's language. Most owners speak Polish; the manual for them is [docs/INSTALACJA.md](docs/INSTALACJA.md).

## Rules

1. **Antenna first.** Transmitting without an antenna can destroy the radio. Before you set a Meshtastic region, raise the
   power or tell the owner to plug the device in, ask whether the 868 MHz antenna is connected.
2. **Passwords and AES keys stay with the owner.** Do not ask for them in the chat. Let the owner type them into the panel,
   into Home Assistant, or into `tools/meshbus-pair`. Never print `/etc/meshbus/config.json` or put it in a file.
3. **Meters in range mostly belong to neighbours.** Work only with the owner's own. Do not publish meter numbers.
4. **Do not expose the device to the internet.** The panel is plain HTTP, and Meshtastic (4403, 9443) has no password. For
   access from outside, use a VPN.
5. Ask before you restart the device, install an update, change Wi-Fi or run `meshbus-handover`. The last one erases all
   settings. Changing Wi-Fi can cut the device off.
6. The region, transmit power and duty cycle must follow local law. In Poland that is `EU_868`.

On first contact, check whether the SSH and panel passwords are still the ones from the label. If the SSH password is a
simple one, suggest changing it with `passwd`: that user may become root with it.

## Getting access

Find the device by the name on its label, for example `meshbus-7c48.local`. No answer? See [Faults](#faults).

| Way | What for | How |
|---|---|---|
| Public address | Is it alive, which version | `curl -s http://HOST/api/info` |
| API with a token | State, readings, settings | The owner runs `tools/meshbus-pair HOST` once |
| Home Assistant | Everyday use, automations | The MeshBus integration, entities below |
| SSH | Logs and repairs | `ssh USER@HOST`, user on the label |

For SSH, suggest a key (`ssh-copy-id USER@HOST`, the owner types the password). `sudo` asks for a password; let the owner run
those commands.

### API

`tools/meshbus-pair` writes `~/.config/meshbus/curl-XXXX`, which holds the token and the header that every change needs:

```sh
curl -sK ~/.config/meshbus/curl-XXXX http://HOST/api/state
```

| Request | Result |
|---|---|
| `GET /api/state` | Meters with `values`, `age` in seconds and `stale`; `checks`; `problem`; `update`; `area` |
| `GET /api/heard` | Meters in range: number, medium, manufacturer, signal, last seen |
| `POST /api/meters` | Add or change: `{"id","name","key","driver"}`. `"keep_key": true` keeps the stored key |
| `DELETE /api/meters/ID` | Remove a meter |
| `POST /api/area` | `{"enabled": true}`: anonymous totals of the water meters in range |
| `GET`, `POST /api/mesh` | Meshtastic: `long_name`, `short_name`, `region`, `preset`, `hop_limit`, `tx_power` (12–20) |
| `GET /api/wifi` | Network, signal, last error |
| `GET /api/mqtt`, `POST /api/mqtt` | Output to an MQTT broker. Not needed with the integration |
| `POST /api/update/check`, `POST /api/update/install` | Look for a version, install it |
| `POST /api/restart` | Restart the device |
| `GET /api/log` | Diagnostic text without passwords, keys and meter numbers |

Errors are `{"error": "err_…"}`; the texts are in `meshbusd/static/index.html`. `GET /api/mesh` briefly disconnects other
Meshtastic clients, so do not poll it.

## Common tasks

**Add a meter.** The number is printed on the meter: 8 digits, sometimes at the end of a longer number. Look for it in
`/api/heard`. A meter may send only every few hours. Electricity meters in Poland usually need an AES key from the grid
operator; many water meters do not. If the meter needs a key, the owner adds it in the panel or in Home Assistant
(**MeshBus → Configure**). `driver: "auto"` is right in most cases.

**Connect Home Assistant** (2026.11 or later). **Settings → Marketplace → Add from link**, `https://github.com/dampud/meshbus`,
download, restart, then **Settings → Devices & services**. If the device is not discovered, add MeshBus by IP address:
discovery does not cross network segments. If you have a Home Assistant MCP server, you can do everything except typing
the password.

| Entity | Meaning |
|---|---|
| `sensor.<meter>_…` | One per value. Totals suit the Energy dashboard. `unavailable` means no fresh reading |
| `binary_sensor.…_problem` | On when a check fails or the device is unreachable; attribute `checks` says which |
| `update.…_software`, `button.…_restart` | Update and restart of the device |

Entity IDs follow the language of Home Assistant, so look them up instead of guessing. Power comes in kW; the unit can be
changed in the entity settings. For an alert, use the blueprint in `blueprints/automation/meshbus/alert.yaml`.

**Set up Meshtastic.** Region first, then the same preset as the nodes nearby: `LONG_FAST` and `MEDIUM_FAST` do not hear each
other. Then add the [official integration](https://github.com/meshtastic/home-assistant) with the same address, port 4403,
or open `https://HOST:9443`.

## Faults

Start with `checks` in `/api/state` or the **Status** page. Every check has a hint there.

| Symptom | Likely cause |
|---|---|
| Not in the network | It opens `MeshBus-XXXX` when it knows no Wi-Fi: 2 minutes after start, or 12 minutes after it lost a known one, for 5 minutes. The panel is then `http://10.42.0.1` |
| `meter_never` | Wrong number, or the antenna is too far away |
| `meter_key` | Wrong or missing AES key |
| `radio` | No telegram at all for a long time: antenna or cable |
| Meshtastic hears nobody | Other preset, no antenna, or no node nearby |
| `err_mesh` | Another client is connected. Try again in a minute |

Over SSH, without root: `systemctl status meshbusd meshtasticd wmbus-sx1261 net-guard.timer` and
`journalctl -b -u meshbusd -u wmbus-sx1261 -u meshtasticd -u net-guard`.

| Part | Role |
|---|---|
| `meshbusd` | Panel on port 80, API, decoding with `wmbusmeters`, Wi-Fi setup |
| `wmbus-sx1261` | Receives long meter telegrams, never transmits |
| `meshtasticd` | Mesh node; also passes short meter telegrams on |
| `net-guard.timer` | Brings the network back, reboots as a last resort |
| `/etc/meshbus/config.json` | All settings and secrets. Change them through the panel or API, not by hand |
| `/opt/meshbus` | The program. An update replaces it, so do not patch it there |

## Development

[README.md](README.md#how-it-works) explains the radio path. Layout: `meshbusd/` is the service and panel (one HTML file without
a build step), `custom_components/meshbus/` the integration, `radio/` and `patches/` the receivers, `guard/` the network
guard, `tools/` the commands on the device.

- Run `ruff check .`, `pytest`, `tests/test_net_guard.sh`, `tests/test_update_script.sh` and `shellcheck` on the scripts. CI does the same.
- Every text in the panel exists in Polish and English. The integration keeps `strings.json` and `translations/` in step.
- `UNITS` in `meshbusd/mqtt.py` and in the integration's `sensor.py` must match.
- Keep it working on a device that updates itself: new settings need a default in `meshbusd/config.py`, and `install.sh` must
  run repeatedly without questions.
- No secrets, meter numbers or real telegrams of private meters in code, tests, logs or issues.
- The version is in `meshbusd/__init__.py`, `manifest.json` and `README.md`. A tag `vX.Y.Z` builds a release, and devices install
  it. Only the maintainer sets tags.
