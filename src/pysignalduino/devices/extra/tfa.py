"""TFA KlimaLogg Pro 30.3180/30.3181 (protocol 1004) and TFA Marbella 30.3238 (protocol 1005).

After rtl_433 (GPL-2.0-or-later) src/devices/klimalogg.c and tfa_marbella.c at
81c4bbb.

KlimaLogg: 38.4 kBaud, NRZ-S coded (a 0 is a change of the level), whole
message bit reflected, sync 2DD4 reflected = B42B after NRZ-S decoding. The
raw preamble 0xAA (reflected 0x55) is 0x33/0xCC on air whatever the start
level is, so rfmode KlimaLogg_868 syncs on 3333 and the decoder searches the
sync word itself.

Marbella: 2-FSK, 105 us per bit (9.52 kBaud), sync 2DD4, 8 bytes.
"""

from __future__ import annotations

from ...parser import DecodedMessage
from .. import DeviceMessage, register
from .._context import DeviceContext
from ._bits import Bits, crc8, hex_bits, lfsr_digest8_reflect, payload, reflect_bytes
from ._common import battery, emit, fmt

MODULE = "TFA_868"


def nrzs_decode(raw: Bits) -> Bits:
    """NRZ-S: 1 = level kept, 0 = level changed (rtl_433 OOK_PULSE_NRZS)."""
    return Bits([1 if raw[i] == raw[i - 1] else 0 for i in range(1, len(raw))])


def _klimalogg(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    raw = hex_bits(msg.dmsg)
    if raw is None:
        return []
    bits = nrzs_decode(Bits([0, 0, 1, 1, *raw.bits]))  # the bits of the sync word 3333 before the FIFO
    start = bits.search(bytes([0xB4, 0x2B]), 16)
    if start + 16 + 72 > len(bits):
        return []
    b = bits.extract_bytes(start + 16, 72)
    if b[7] != 0x6A:
        return []
    b = reflect_bytes(b)
    if crc8(b, 0x31, 0):
        return []
    sensor_id = (b[0] & 0x7F) << 8 | b[1]
    temp_raw = (b[2] & 0x0F) * 100 + (b[3] >> 4) * 10 + (b[3] & 0x0F)
    humidity = b[4] & 0x7F
    values: dict[str, object] = {
        "temperature": fmt((temp_raw - 400) * 0.1),
        "humidity": 100 if humidity == 0x6A else humidity,
        "batteryState": battery(not (b[5] & 0x80)),
    }
    return emit(msg, ctx, MODULE, f"KlimaLogg_{sensor_id:04X}", "KlimaLogg_Pro", values)


def _marbella(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    b = payload(msg.dmsg)  # rtl_433 msg[3..10]
    if b is None or len(b) < 8 or b[6] != 0xAA:
        return []
    if lfsr_digest8_reflect(b[:7], 0x31, 0x31) != b[7]:
        return []
    temp_raw = (b[4] << 4) | (b[5] >> 4)
    values: dict[str, object] = {
        "temperature": fmt((temp_raw - 400) * 0.1),
        "batteryState": battery(not (b[3] >> 7) & 1),
    }
    serial = f"{b[0]:02X}{b[1]:02X}{b[2]:02X}"
    return emit(msg, ctx, MODULE, f"TFA_Marbella_{serial}", "30.3238", values)


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    if msg.dmsg.startswith("X1004#"):
        return _klimalogg(msg, ctx)
    return _marbella(msg, ctx)


register(MODULE, parse, match=r"^X100[45]#[A-Fa-f0-9]+", autocreate={r".*": "2:180"})
