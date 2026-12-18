"""Tyre pressure sensors on 433.92 MHz (protocol 1020): Renault, Citroën/Peugeot/Fiat (VDO), Ford.

After rtl_433 (GPL-2.0-or-later) src/devices/tpms_renault.c, tpms_citroen.c,
tpms_ford.c at 81c4bbb. All three send 2-FSK at 19.2 kBaud, inverted, the
preamble AAA9 (inverted 5556, the sync word of rfmode TPMS_433) and then
Manchester. Use: presence of the own car (the readings of a parked car come
every few hours, the sensors send more often while driving).
"""

from __future__ import annotations

from ...parser import DecodedMessage
from .. import DeviceMessage, register
from .._context import DeviceContext
from ._bits import crc8, hex_bits, xor_bytes
from ._common import emit, fmt

MODULE = "TPMS"


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    raw = hex_bits(msg.dmsg)
    if raw is None:
        return []
    packet = raw.invert().manchester(0, 88)
    b = packet.extract_bytes(0, len(packet))
    found: list[DeviceMessage] = []
    if len(packet) >= 72 and crc8(b[:8], 0x07, 0x00) == b[8]:  # Renault
        sensor_id = b[5] << 16 | b[4] << 8 | b[3]
        values: dict[str, object] = {
            "tirePressure": fmt(((b[0] & 0x03) << 8 | b[1]) * 0.75),
            "temperature": b[2] - 30,
        }
        return emit(msg, ctx, MODULE, f"TPMS_Renault_{sensor_id:06X}", "Renault", values, state="present")
    if len(packet) >= 80 and b[6] and b[7] and xor_bytes(b[1:10]) == 0:  # Citroën / Peugeot / VDO
        sensor_id = b[1] << 24 | b[2] << 16 | b[3] << 8 | b[4]
        values = {"tirePressure": fmt(b[6] * 1.364, 0), "temperature": b[7] - 50}
        return emit(msg, ctx, MODULE, f"TPMS_Citroen_{sensor_id:08X}", "Citroen", values, state="present")
    if len(packet) >= 64 and sum(b[:7]) & 0xFF == b[7]:  # Ford
        flags = b[6] & 0x4C
        if flags not in (0x08, 0x04, 0x44) or b[6] & 0x90:
            return found
        sensor_id = b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3]
        values = {"tirePressure": fmt(((((b[6] & 0x20) << 3) | b[4]) * 0.25) * 6.894757, 1)}
        if not b[5] & 0x80:
            values["temperature"] = (b[5] & 0x7F) - 56
        values["moving"] = int(flags == 0x44)
        return emit(msg, ctx, MODULE, f"TPMS_Ford_{sensor_id:08X}", "Ford", values, state="present")
    return found


register(MODULE, parse, match=r"^X1020#[A-Fa-f0-9]+", autocreate={r".*": "3:600"})
