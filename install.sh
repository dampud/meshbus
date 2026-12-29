#!/bin/bash
# Installs MeshBus on a SenseCAP M1 running Raspberry Pi OS Lite 64-bit (Debian 13).
#   sudo ./install.sh            use dist/ if present, else download the release, else build
#   sudo ./install.sh --build    always build from source
set -euo pipefail
cd "$(dirname "$0")"
RELEASE_URL=https://github.com/dampud/meshbus/releases/download
COUNTRY=${COUNTRY:-PL}

die() { echo "error: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run with sudo"
grep -q "Raspberry Pi 4" /proc/device-tree/model || die "this is not a Raspberry Pi 4"
[ "$(dpkg --print-architecture)" = arm64 ] || die "a 64-bit system is required"
# shellcheck disable=SC1091
[ "$(. /etc/os-release && echo "$VERSION_ID")" = 13 ] || die "Raspberry Pi OS based on Debian 13 is required"
VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' meshbusd/__init__.py)

echo "== packages"
apt-get update -q
apt-get install -y -q --no-install-recommends \
    network-manager polkitd dnsmasq-base avahi-daemon iw gpiod qrencode curl ca-certificates \
    python3-venv python3-aiohttp python3-paho-mqtt
command -v pinctrl >/dev/null || die "pinctrl is missing: use Raspberry Pi OS, not plain Debian"

echo "== programs"
if [ "${1-}" != --build ] && [ ! -x dist/meshtasticd ]; then
    archive=meshbus-$VERSION-arm64.tar.gz
    if curl -fsSL "$RELEASE_URL/v$VERSION/$archive" -o "/tmp/$archive" &&
       curl -fsSL "$RELEASE_URL/v$VERSION/$archive.sha256" -o "/tmp/$archive.sha256"; then
        (cd /tmp && sha256sum -c "$archive.sha256") || die "the download is damaged"
        mkdir -p dist && tar -xzf "/tmp/$archive" -C dist
    else
        echo "no release to download, building from source"
    fi
fi
if [ "${1-}" = --build ] || [ ! -x dist/meshtasticd ]; then
    apt-get install -y -q --no-install-recommends git build-essential pkg-config \
        libgpiod-dev libi2c-dev libulfius-dev liborcania-dev libyaml-cpp-dev libjsoncpp-dev libuv1-dev libusb-1.0-0-dev \
        libbluetooth-dev librtlsdr-dev libxml2-dev libssl-dev
    ./build.sh
fi
xargs -a dist/packages.txt apt-get install -y -q --no-install-recommends
for program in meshtasticd wmbusmeters wmbus-sx1261; do
    if ldd "dist/$program" | grep "not found"; then die "$program is missing libraries"; fi
done

echo "== users"
for user in meshbus-panel meshbus-radio meshtasticd; do
    id "$user" >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$user"
done

echo "== files"
systemctl stop meshbusd wmbus-sx1261 meshtasticd 2>/dev/null || true
install -m 0755 dist/meshtasticd dist/wmbusmeters dist/wmbus-sx1261 /usr/local/bin/
install -m 0644 dist/libloragw.so /usr/local/lib/
install -m 0755 radio/m1-reset guard/net-guard guard/meshbus-watch guard/meshbus-button \
    tools/meshbus-handover tools/meshbus-label \
    tools/meshbus-update /usr/local/sbin/
install -m 0755 tools/meshbus-diagnose /usr/local/bin/
rm -rf /usr/share/meshtasticd/web && mkdir -p /usr/share/meshtasticd && cp -r dist/web /usr/share/meshtasticd/web
install -d /opt/meshbus /var/lib/meshbus /etc/meshtasticd /etc/avahi/services /etc/polkit-1/rules.d \
    /etc/NetworkManager/conf.d /etc/NetworkManager/dnsmasq-shared.d /etc/systemd/journald.conf.d
rm -rf /opt/meshbus/meshbusd && cp -r meshbusd /opt/meshbus/
find /opt/meshbus/meshbusd -name __pycache__ -prune -exec rm -rf {} +
[ -x /opt/meshbus/venv/bin/python ] || python3 -m venv --system-site-packages /opt/meshbus/venv
/opt/meshbus/venv/bin/pip -q install -r requirements.txt
chmod -R go+rX /opt/meshbus /usr/share/meshtasticd
install -m 0644 etc/meshtasticd.yaml /etc/meshtasticd/config.yaml
install -d -o meshtasticd -g meshtasticd -m 0700 /etc/meshtasticd/ssl /var/lib/meshtasticd
install -m 0644 etc/50-meshbus-nm.conf /etc/NetworkManager/conf.d/
install -m 0644 etc/meshbus-captive.conf /etc/NetworkManager/dnsmasq-shared.d/
install -m 0644 etc/50-meshbus-journal.conf /etc/systemd/journald.conf.d/
install -m 0644 etc/50-meshbus.rules /etc/polkit-1/rules.d/
install -m 0644 etc/meshbus.avahi.xml /etc/avahi/services/meshbus.service
install -m 0644 systemd/*.service guard/net-guard.service guard/net-guard.timer /etc/systemd/system/

echo "== settings"
install -d -o meshbus-panel -g meshbus-panel -m 0700 /etc/meshbus
if [ ! -s /etc/meshbus/config.json ]; then
    # No look-alike characters: the password is typed from a label.
    password=$(python3 -c 'import secrets; print("".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(12)))')
    (umask 077; printf '{"password": "%s"}\n' "$password" >/etc/meshbus/config.json)
    chown meshbus-panel:meshbus-panel /etc/meshbus/config.json
fi
# The factory reset returns to this password, also when the owner has changed it in the panel.
if [ ! -s /etc/meshbus/label-password ]; then
    (umask 077; python3 -c 'import json; print(json.load(open("/etc/meshbus/config.json"))["password"])' \
        >/etc/meshbus/label-password)
fi
serial=$(tr -d : </sys/class/net/wlan0/address | tail -c 5 | tr '[:lower:]' '[:upper:]')
if [[ $(hostname) =~ ^(raspberrypi|meshbus)$ ]]; then  # keep a name somebody chose
    hostnamectl set-hostname "meshbus-${serial,,}"
    sed -i "s/^127\.0\.1\.1.*/127.0.1.1\tmeshbus-${serial,,}/" /etc/hosts
fi
# Not worth stopping for. On a system with a desktop it also reports an error without a graphical session.
raspi-config nonint do_wifi_country "$COUNTRY" || echo "note: the Wi-Fi country may not be set"
# Etc/UTC and Europe/London are what the system image comes with: take the first zone of the country instead.
if [[ $(timedatectl show -p Timezone --value) =~ ^(Etc/UTC|Europe/London)$ ]]; then
    zone=$(awk -v country="$COUNTRY" '$1 == country { print $3; exit }' /usr/share/zoneinfo/zone.tab)
    timedatectl set-timezone "${zone:-Etc/UTC}"
fi
raspi-config nonint do_spi 0
raspi-config nonint do_i2c 0

# The settings from Raspberry Pi Imager are applied by now. Their files hold the passwords, and
# cloud-init would write the old host name back.
if [ -d /etc/cloud ]; then
    timeout 300 cloud-init status --wait >/dev/null 2>&1 || true
    touch /etc/cloud/cloud-init.disabled
    rm -rf /var/lib/cloud /boot/firmware/user-data /boot/firmware/network-config
fi

systemctl daemon-reload
systemctl enable meshtasticd wmbus-sx1261 meshbusd net-guard.timer avahi-daemon meshbus-watch meshbus-button
systemctl restart meshbus-watch meshbus-button  # an update does not restart the device
if [ -t 1 ]; then  # not when the updater runs this: the password must stay out of the log
    echo
    meshbus-label
    echo "Reboot to finish: sudo reboot"
    echo "Before giving the device to someone else: sudo meshbus-handover"
fi
