#!/bin/bash
# Builds everything native into dist/ (Debian 13, arm64). About 30 minutes on a Pi 4.
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck disable=SC1091
source versions.env
root=$PWD work=${BUILD_DIR:-$PWD/build} dist=$PWD/dist
mkdir -p "$work" "$dist"

fetch() { # url commit directory
    [ -d "$3/.git" ] || git init -q "$3"
    git -C "$3" fetch -q --depth 1 "$1" "$2"
    git -C "$3" checkout -qf FETCH_HEAD
    git -C "$3" clean -qfd
}

echo "== wM-Bus receiver"
make -C radio
install -m 0755 radio/wmbus-sx1261 "$dist/"

echo "== wmbusmeters"
fetch "$WMBUSMETERS_REPO" "$WMBUSMETERS_COMMIT" "$work/wmbusmeters"
(cd "$work/wmbusmeters" && ./configure >/dev/null && make -j"$(nproc)" >/dev/null)
install -m 0755 "$(readlink -f "$work/wmbusmeters/build/wmbusmeters")" "$dist/wmbusmeters"

echo "== SX1302 HAL"
fetch "$HAL_REPO" "$HAL_COMMIT" "$work/hal"
git -C "$work/hal" apply "$root/patches/sx1302-hal-meshbus.patch"
make -s -C "$work/hal/libloragw" inc/config.h
(cd "$work/hal" && gcc -shared -fPIC -O2 -std=gnu99 -Wl,-soname,libloragw.so \
    -Ilibloragw/inc -Ilibloragw -Ilibtools/inc -Ilibtools libtools/src/*.c libloragw/src/*.c \
    -o "$dist/libloragw.so" -lrt -lm -lpthread)

echo "== meshtasticd"
fetch "$MESHTASTIC_REPO" "$MESHTASTIC_COMMIT" "$work/firmware"
git -C "$work/firmware" submodule update -q --init --recursive --depth 1
git -C "$work/firmware" apply "$root/patches/meshtasticd-wmbus.patch"
[ -x "$work/pio/bin/pio" ] || python3 -m venv "$work/pio"
"$work/pio/bin/pip" -q install "platformio==$PLATFORMIO_VERSION"
(cd "$work/firmware" && PATH="$work/pio/bin:$PATH" pio run -s -e native)
install -m 0755 "$work/firmware/.pio/build/native/meshtasticd" "$dist/meshtasticd"
strip "$dist/meshtasticd" "$dist/wmbusmeters"

echo "== Meshtastic web client"
curl -fsSL "https://github.com/meshtastic/web/releases/download/v$MESHTASTIC_WEB_VERSION/build.tar" -o "$work/web.tar"
rm -rf "$dist/web" && mkdir "$dist/web"
tar -xf "$work/web.tar" -C "$dist/web"
gzip -dr "$dist/web"
# The exact runtime packages, so install.sh does not have to guess their names.
ldd "$dist/meshtasticd" "$dist/wmbusmeters" "$dist/wmbus-sx1261" "$dist/libloragw.so" |
    awk '$2 == "=>" && $3 ~ /^\// { print $3 }' | sort -u | while read -r library; do
        dpkg -S "$library" 2>/dev/null || dpkg -S "/usr$library" 2>/dev/null || dpkg -S "$(readlink -f "$library")"
    done | cut -d: -f1 | sort -u >"$dist/packages.txt"
[ -s "$dist/packages.txt" ]
echo "done: $dist"
