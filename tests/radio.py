"""Builds the raw bytes a radio delivers, to feed the decoder."""

from meshbusd.wmbus import _ENC, crc16

# Test telegrams published with the wmbusmeters amiplus driver.
AMIPLUS = bytes.fromhex(
    "5E44B6105843250000027A2A0050052F2F0C7835221400066D404708AC2A400E032022650900000E833C0000000000001B2B9647000B2B"
    "5510000BAB3C0000000AFDC9FC0135020AFDC9FC0245020AFDC9FC0339020BABC8FC100000002F2F")


def with_crcs(data: bytes) -> bytes:
    out, pos = b"", 0
    while pos < len(data):
        block = data[pos:pos + (10 if pos == 0 else 16)]
        out += block + crc16(block).to_bytes(2, "big")
        pos += len(block)
    return out


def t1(data: bytes) -> bytes:
    bits = "".join(f"{_ENC[b >> 4]:06b}{_ENC[b & 15]:06b}" for b in with_crcs(data))
    bits += "01" * 8
    bits = bits[: len(bits) // 8 * 8]
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def line(payload: bytes, radio: str = "sx1261", ms: int = 1798542000000) -> str:
    return f"{ms};0;{radio};-70.5;0;{len(payload)};{payload.hex().upper()}\n"
