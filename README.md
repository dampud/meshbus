# MeshBus

Turns a retired SenseCAP M1 (Helium) hotspot into two things at once:

- a **Meshtastic** node on the built-in SX1302/SX1303 concentrator,
- a **wM-Bus receiver** that reads electricity, water, gas and heat meters.

It needs no extra hardware and no RTL-SDR stick. [Instrukcja po polsku](docs/INSTALACJA.md)

> **Status: 0.2.6, early.** The installer, panel and both receivers have run on one cleanly installed SenseCAP M1
> (WM1303, EU868). The setup network, the handover script and updates pass automated tests but are new on real hardware.

## What you get

- **Setup without a keyboard.** With no known Wi-Fi, the device opens its own network, `MeshBus-XXXX`. Join it with
  a phone and pick your home network.
- **A web panel** in Polish and English: meters in range, readings, Wi-Fi, basic Meshtastic settings, self-check.
- **A Home Assistant integration** that finds the device by itself. No MQTT broker is needed.
- **Recovery from network loss.** The device keeps trying to reconnect, restarts Wi-Fi, and reboots as a last resort.
- **No stale readings.** A meter that goes silent becomes *unavailable* instead of showing its last value for ever.

## Hardware

SenseCAP M1 with a Raspberry Pi 4 and a WM1303 (SX1303) or WM1302 (SX1302), EU868 version, and a microSD card of 16 GB or
more. Only the WM1303 has been tested.

**Connect the antenna before you power the device.** Transmitting without one can destroy the radio.

## Install

1. Write **Raspberry Pi OS Lite (64-bit)**, based on Debian 13, to a card with Raspberry Pi Imager. In the settings,
   enable SSH and enter your Wi-Fi.
   If Imager does not work, write the image with another tool, then run `tools/meshbus-card` on a Mac.
2. Log in over SSH and run:

   ```sh
   sudo apt-get install -y git
   git clone https://github.com/dampud/meshbus
   cd meshbus
   sudo ./install.sh
   sudo reboot
   ```

   The installer downloads the ready-made programs of this release. If there are none, it builds them, which takes
   about 40 minutes on a Pi 4.
3. Write down the network name and password it prints. `sudo meshbus-label` shows them again, with a QR code.
4. Open `http://meshbus-XXXX.local`, sign in, and set the Meshtastic region. The radio does not transmit before that.

### Giving the device to someone else

`sudo meshbus-handover` removes your Wi-Fi, meters, keys, Meshtastic identity, logs and SSH keys, then powers off.

The button on the case works without a password: hold it for 5 seconds to open the setup network for 15 minutes, or for 15
seconds for a factory reset. The reset returns to the password of the original label.
It can also set new passwords. At the next start the device opens its setup network.

## Home Assistant

[![Add to Home Assistant](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=dampud&repository=meshbus&category=integration)

1. Use the button, or open **Settings → Marketplace → Add from link** and enter `https://github.com/dampud/meshbus`.
   The Marketplace is part of Home Assistant 2026.11 and later.
2. Download **MeshBus** there and restart Home Assistant.
3. The device shows up under **Settings → Devices & services → Discovered**. Enter the password from the label. Add
   meters under **Configure**.

- `binary_sensor.…_problem` turns on when a check fails or the device cannot be reached.
- `update.…_software` offers new versions of the device software and installs them. The Marketplace updates the integration itself.
- `button.…_restart` restarts the device.
- **Area statistics** (off by default, turn them on in the panel under **Meters**): the number of readable water meters in
  range, the sum, mean and median of their readings, and the water used in 2 hours. Only these totals leave the device;
  readings of single meters are not shown, stored or sent.
- [An alert blueprint](blueprints/automation/meshbus/alert.yaml) sends a message about it.
- For the mesh itself, use the official [Meshtastic integration](https://github.com/meshtastic/home-assistant). It
  discovers this device too.

Discovery uses mDNS, so it works only when Home Assistant and the device share a network segment. Otherwise add the
device by its IP address.

## Meters

The panel lists every meter in range. Pick the number printed on yours. Many meters encrypt their data. The
supplier provides the AES key, usually on request.

The neighbours' meters appear in the list by number only. Their readings are neither decoded nor stored nor sent on.

## Using an AI agent

[AGENTS.md](AGENTS.md) tells an agent such as Claude how to reach the device, what it may do and how to find faults. Clone
this repository, start the agent in it and describe what you want. `tools/meshbus-pair` gives it access to the panel
without showing it the password.

## Updates

The device asks GitHub once a day for a new release. Install it in the panel under **Settings**, in Home Assistant, or let
the device do it at night (off by default). The update runs as root and installs what the release page of this repository
offers, checked against its SHA-256 file. If the new version does not start, the previous one is installed again.

## Using the raw radio data in another program

`meshbusd` can pass every received line to a local UDP port. Run `sudo systemctl edit meshbusd` and add:

```ini
[Service]
Environment=MESHBUS_COPY_TO_PORT=9521
```

Each line is `ms;count;radio;rssi;offset;size;HEX`. Updates keep this setting.

## Troubleshooting

The **Status** page names the fault and the fix. **Settings → Download log** creates a text file without passwords,
keys or meter numbers. Check it yourself before you post it.

| Symptom | Cause |
|---|---|
| The `MeshBus-XXXX` network does not appear | It takes 1–2 minutes after start. If a known Wi-Fi is out of reach, it opens after 12 minutes, for 5 minutes at a time. |
| It disappears or restarts by itself | Mostly the power supply. Run `meshbus-diagnose` over SSH, then follow [the steps](AGENTS.md#it-disappears-or-restarts-by-itself). |
| *Meter heard, but cannot be read* | Wrong or missing AES key. |
| No meters at all | Antenna. Some meters also transmit only during working hours or every few hours. |
| Nodes nearby, but none heard | A different network mode. `LONG_FAST` and `MEDIUM_FAST` do not hear each other. |
| Meshtastic settings do not load | Another client is connected. Try again in a minute. |

On the device: `journalctl -u meshbusd -u wmbus-sx1261 -u meshtasticd -u net-guard`. Logs survive a restart.

## Security

- The panel uses plain HTTP and one password. Keep the device on your home network and do not expose it to the internet.
- The Meshtastic API (4403) and web client (9443) have **no password**; that is how `meshtasticd` works. Anyone on the
  same network can change the radio settings.
- AES keys are stored in `/etc/meshbus/config.json`, readable only by the service. The panel never shows them.

## Radio rules

Transmit power is limited to 20 dBm at the module. Antenna gain adds to the radiated power. You are responsible for staying
within local limits. The wM-Bus receiver never transmits: the program refuses every transmit command.

## How it works

```
antenna ─ WM1303 ┬ SX1303 ─ meshtasticd ─┬─ Meshtastic mesh, API :4403, web :9443
                 │                       └─ wM-Bus frames up to 255 bytes ┐
                 └ SX1261 ─ wmbus-sx1261 ── wM-Bus frames of any length ──┴─ UDP ─ meshbusd ─ wmbusmeters
                                                                                      └─ panel, HA, MQTT
```

The SX1303 is the more sensitive receiver but cuts frames at 255 bytes, and energy meters send longer ones. The SX1261
receives those completely by reading its buffer as a ring. `meshbusd` merges both.

## Development

```sh
pip install ruff paho-mqtt meshtastic==2.7.11 pytest-homeassistant-custom-component
ruff check . && pytest && tests/test_net_guard.sh
```

Set `WMBUSMETERS=/path/to/wmbusmeters` to include the end-to-end decoding test. `versions.env` pins all upstream sources.

## Licence

GPL-3.0. See [NOTICE.md](NOTICE.md) for third-party parts.
