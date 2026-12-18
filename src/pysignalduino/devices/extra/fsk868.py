"""Danfoss CFR thermostats (1017), Cavius smoke/heat/water alarms (1018), Elero remotes (1019).

After rtl_433 (GPL-2.0-or-later) src/devices/danfoss.c, cavius.c, elero.c at 81c4bbb.

- Danfoss CFR: 868.42 MHz 2-FSK, 10 kBaud, 4b/6b coded. rfmode Danfoss_868
  syncs on the coded prefix 365C; the 10 bits of the prefix after the first
  nibble are put back in front of the FIFO data.
- Cavius: 869.67 MHz 2-FSK, 4.8 kBaud, sync "Cavi" (rfmode Cavius_869 syncs on
  its last two bytes 7669), then Manchester, inverted, 11 bytes with CRC-8.
  Receive only: nothing is ever sent to the alarms.
- Elero: 868.35 MHz GFSK, 76.8 kBaud, sync A723A723 of which 31 bits belong to
  the sync (rfmode Elero_868 syncs on A723, 15 bits remain), IBM whitening,
  CRC-16. Receive only (the remote's button presses as events).
"""

from __future__ import annotations

from ...parser import DecodedMessage
from .. import DeviceMessage, register
from .._context import DeviceContext
from ._bits import Bits, crc8le, crc16, hex_bits, ibm_whitening
from ._common import battery, emit, fmt

MODULE = "SD_FSK_Extra"

_DANFOSS_6B4B = {
    0x0B: 0xD, 0x0D: 0xE, 0x0E: 0x3, 0x13: 0x4, 0x15: 0xA, 0x16: 0xF, 0x19: 0x9, 0x1A: 0x6,
    0x25: 0x0, 0x26: 0x7, 0x29: 0x1, 0x2A: 0x5, 0x2C: 0xC, 0x31: 0xB, 0x32: 0x2, 0x34: 0x8,
}  # fmt: skip
# bits 6..15 of the coded prefix 0x365C (the first nibble 0xE is not part of the data)
_DANFOSS_PREFIX = [1, 0, 0, 1, 0, 1, 1, 1, 0, 0]


def _danfoss(msg: DecodedMessage, ctx: DeviceContext, raw: Bits) -> list[DeviceMessage]:
    bits = Bits(_DANFOSS_PREFIX + raw.bits)
    if len(bits) < 120:
        return []
    data = bytearray()
    for n in range(10):
        nibbles = []
        for offset in (0, 6):
            code = int("".join(str(bits[n * 12 + offset + i]) for i in range(6)), 2)
            if code not in _DANFOSS_6B4B:
                return []
            nibbles.append(_DANFOSS_6B4B[code])
        data.append(nibbles[0] << 4 | nibbles[1])
    if data[0] != 0x02 or crc16(data[:8], 0x1021, 0x0000) != (data[8] << 8 | data[9]):
        return []
    switch = {2: "day", 4: "timer", 8: "night"}.get(data[3] & 0x0F, "error")
    values: dict[str, object] = {
        "temperature": fmt(data[5] + data[4] / 256, 2),
        "desired-temp": fmt(data[7] + data[6] / 256, 2),
        "switch": switch,
    }
    sensor_id = data[1] << 8 | data[2]
    return emit(msg, ctx, MODULE, f"Danfoss_CFR_{sensor_id:04X}", "Danfoss_CFR", values)


CAVIUS_MESSAGES = {0x80: "pairing", 0x40: "test", 0x20: "alarm", 0x10: "warning", 0x04: "muted"}


def _cavius(msg: DecodedMessage, ctx: DeviceContext, raw: Bits) -> list[DeviceMessage]:
    decoded = raw.manchester(0, 88).invert()
    if len(decoded) < 88:
        return []
    b = decoded.extract_bytes(0, 88)
    if crc8le(b[:7], 0x31, 0x0):
        return []
    net_id = b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3]
    sender = b[7] << 24 | b[8] << 16 | b[9] << 8 | b[10]
    batt_low = bool(b[4] & 0x08)
    message = b[4] & ~0x08 & 0xFF
    text = CAVIUS_MESSAGES.get(message, "battery_low" if batt_low else "unknown")
    values: dict[str, object] = {
        "message": text,
        "smoke": "alarm" if message == 0x20 else "off",
        "water": "on" if message == 0x10 else "off",
        "batteryState": battery(not batt_low),
        "netId": f"{net_id:08X}",
    }
    return emit(msg, ctx, MODULE, f"Cavius_{sender:08X}", "Cavius", values, state=text)


_ELERO_NIBBLES = (0x0A, 0x03, 0x01, 0x0C, 0x0D, 0x07, 0x0F, 0x06, 0x00, 0x08, 0x0B, 0x0E, 0x09, 0x02, 0x05, 0x04)


def elero_decode_command(enc: bytearray) -> bytearray:
    m = bytearray((_ELERO_NIBBLES[b >> 4] << 4) | _ELERO_NIBBLES[b & 0x0F] for b in enc)
    key = 0xFE
    for i in range(2):
        m[i] = ((m[i] & 0xF0) - (key & 0xF0)) & 0xF0 | ((m[i] - key) & 0x0F)
        key = (key - 0x22) & 0xFF
    x0, x1 = m[0], m[1]
    for i in range(0, 8, 2):
        m[i] ^= x0
        m[i + 1] ^= x1
    key = 0xBA
    for i in range(2, 8):
        m[i] = ((m[i] & 0xF0) - (key & 0xF0)) & 0xF0 | ((m[i] - key) & 0x0F)
        key = (key - 0x22) & 0xFF
    return m


def _elero(msg: DecodedMessage, ctx: DeviceContext, raw: Bits) -> list[DeviceMessage]:
    avail = (len(raw) - 15) // 8
    if avail < 8:
        return []
    frame = ibm_whitening(raw.extract_bytes(15, min(avail, 40) * 8))
    total = frame[0] + 3
    if total > len(frame) or crc16(frame[: total - 2], 0x8005, 0xFFFF) != (frame[total - 2] << 8 | frame[total - 1]):
        return []
    ndst = frame[16]
    if 17 + ndst + 2 + 8 + 2 > total:
        return []
    source = frame[7] << 16 | frame[8] << 8 | frame[9]
    channel = "".join(f"{frame[17 + i]:02X}" for i in range(ndst))
    command = {0x20: "up", 0x10: "stop", 0x40: "down"}.get(elero_decode_command(frame[19 + ndst : 27 + ndst])[2], "?")
    values: dict[str, object] = {"channel": channel, "button": command, "counter": frame[1]}
    return emit(msg, ctx, MODULE, f"Elero_{source:06X}_{channel}", "Elero", values, state=command)


_DECODERS = {"X1017": _danfoss, "X1018": _cavius, "X1019": _elero}


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    decoder = _DECODERS.get(msg.dmsg.partition("#")[0])
    bits = hex_bits(msg.dmsg)
    if decoder is None or bits is None:
        return []
    return decoder(msg, ctx, bits)


register(MODULE, parse, match=r"^X101[789]#[A-Fa-f0-9]+", autocreate={r"^Danfoss.*": "2:180"})
