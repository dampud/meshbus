"""wM-Bus link layer: raw T1/C1 radio packets to checked telegrams (EN 13757-4)."""

from __future__ import annotations

import time
from dataclasses import dataclass

_ENC = [0x16, 0x0D, 0x0E, 0x0B, 0x1C, 0x19, 0x1A, 0x13, 0x2C, 0x25, 0x26, 0x23, 0x34, 0x31, 0x32, 0x29]
_DEC = {code: nibble for nibble, code in enumerate(_ENC)}

# Device type byte -> medium, for the list of meters in range.
MEDIA = {
    0x02: "electricity", 0x03: "gas", 0x04: "heat", 0x06: "warm water", 0x07: "water",
    0x08: "heat cost allocator", 0x0A: "cooling", 0x0C: "heat", 0x0D: "heat/cooling",
    0x15: "warm water", 0x16: "cold water", 0x1A: "smoke detector", 0x1B: "room sensor",
}


def crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x3D65) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc ^ 0xFFFF


def decode_3of6(raw: bytes) -> bytes:
    """Decode up to the first invalid code."""
    value = int.from_bytes(raw, "big")
    bits = len(raw) * 8
    out = bytearray()
    for shift in range(bits - 12, -1, -12):
        word = (value >> shift) & 0xFFF
        high, low = _DEC.get(word >> 6), _DEC.get(word & 0x3F)
        if high is None or low is None:
            break
        out.append(high << 4 | low)
    return bytes(out)


def frame_a(buf: bytes) -> bytes | None:
    """Format A: a 10-byte block, then 16-byte blocks, each followed by a CRC."""
    if not buf or buf[0] < 9:
        return None
    sizes, rest = [10], buf[0] - 9
    while rest > 0:
        sizes.append(min(16, rest))
        rest -= 16
    if len(buf) < sum(sizes) + 2 * len(sizes):
        return None
    data, pos = bytearray(), 0
    for size in sizes:
        block = buf[pos:pos + size]
        if crc16(block) != int.from_bytes(buf[pos + size:pos + size + 2], "big"):
            return None
        data += block
        pos += size + 2
    return bytes(data)


def frame_b(buf: bytes) -> bytes | None:
    """Format B: the length counts the CRCs; one CRC after byte 126, one at the end."""
    if not buf or buf[0] < 12 or len(buf) < buf[0] + 1:
        return None
    frame = buf[:buf[0] + 1]
    parts = [frame] if len(frame) <= 128 else [frame[:128], frame[128:]]
    data = bytearray()
    for part in parts:
        if len(part) < 3 or crc16(part[:-2]) != int.from_bytes(part[-2:], "big"):
            return None
        data += part[:-2]
    # wmbusmeters expects the length byte to match the data without CRCs.
    data[0] = len(data) - 1
    return bytes(data)


@dataclass(frozen=True)
class Telegram:
    mode: str
    data: bytes
    rssi: float
    radio: str
    time: float

    @property
    def id(self) -> str:
        return self.data[4:8][::-1].hex()

    @property
    def manufacturer(self) -> str:
        word = self.data[2] | self.data[3] << 8
        return "".join(chr((word >> shift & 0x1F) + 64) for shift in (10, 5, 0))

    @property
    def version(self) -> int:
        return self.data[8]

    @property
    def device_type(self) -> int:
        return self.data[9]

    @property
    def media(self) -> str:
        return MEDIA.get(self.device_type, "other")

    def rtlwmbus(self) -> str:
        """The line format wmbusmeters reads from rtl_wmbus."""
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(self.time))
        return f"{self.mode};1;1;{stamp}.000;{round(self.rssi)};;{self.id};0x{self.data.hex()}\n"


def decode(payload: bytes) -> tuple[str, bytes] | None:
    """Decode the bytes that followed the sync word; None unless every CRC is right."""
    if payload[:2] == b"\x54\xCD" and (data := frame_a(payload[2:])):
        return "C1", data
    if payload[:2] == b"\x54\x3D" and (data := frame_b(payload[2:])):
        return "C1", data
    if data := frame_a(decode_3of6(payload)):
        return "T1", data
    return None


def parse_line(line: str) -> Telegram | None:
    """Parse one UDP line from a radio: ms;count;radio;rssi;offset;size;HEX."""
    try:
        ms, _count, radio, rssi, _offset, _size, payload = line.strip().split(";", 6)
        found = decode(bytes.fromhex(payload))
        stamp, level = int(ms) / 1000, float(rssi)
    except ValueError:
        return None
    if not found:
        return None
    return Telegram(found[0], found[1], level, "sx1302" if radio.isdigit() else radio, stamp)
