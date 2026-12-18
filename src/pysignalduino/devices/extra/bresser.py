"""Bresser water leakage sensor 7009975 (protocol 1001) and Bresser/RainPoint garden soil sensor (1002).

After rtl_433 (GPL-2.0-or-later) src/devices/bresser_leakage.c and
bresser_garden.c at 81c4bbb.

The leakage sensor uses the Bresser 6in1 radio (rfmode Bresser_6in1, 18
bytes after 2DD4). The garden set sends 2-FSK at 20 kBit/s on 433.69 MHz
(soil sensor to water timer) with the sync f3e9105e51; rfmode
Bresser_Garden_433 syncs on its last two bytes 5E51 and reads the 33 byte frame.
"""

from __future__ import annotations

from ...parser import DecodedMessage
from .. import DeviceMessage, register
from .._context import DeviceContext
from ._bits import crc16, payload
from ._common import battery, emit, fmt

MODULE = "Bresser"


def _leakage(msg: DecodedMessage, ctx: DeviceContext, b: bytearray) -> list[DeviceMessage]:
    if len(b) < 18 or crc16(b[2:7], 0x1021, 0x0000) != (b[0] << 8 | b[1]):
        return []
    s_type, channel = b[6] >> 4, b[6] & 0x7
    alarm, no_alarm = (b[7] & 0x80) >> 7, (b[7] & 0x40) >> 6
    if s_type != 0x05 or alarm == no_alarm or channel == 0:  # SENSOR_TYPE_LEAKAGE
        return []
    sensor_id = f"{b[2]:02X}{b[3]:02X}{b[4]:02X}{b[5]:02X}"
    values: dict[str, object] = {
        "channel": channel,
        "water": "on" if alarm else "off",
        "batteryState": battery((b[7] & 0x30) != 0),
        "startup": 0 if b[6] & 0x08 else 1,
    }
    return emit(msg, ctx, MODULE, f"Bresser_leakage_{sensor_id}", "7009975", values, state=str(values["water"]))


def _garden(msg: DecodedMessage, ctx: DeviceContext, b: bytearray) -> list[DeviceMessage]:
    if len(b) < 33 or crc16(b[:31], 0x1021, 0xD636) != (b[31] << 8 | b[32]):
        return []
    source = b[7] << 24 | b[6] << 16 | b[5] << 8 | b[4]
    mtype, length = b[9], b[10]
    sub = b[11 : 11 + length]
    if mtype in (0x09, 0x0A) and length >= 9:
        block = sub[3:9]  # BB 88 HH 85 TL TH
    elif mtype == 0x03 and length >= 7:
        block = sub[1:7]
    else:
        return []
    if block[1] != 0x88 or block[3] != 0x85:
        return []
    temp_f10 = block[4] | block[5] << 8
    if temp_f10 & 0x8000:
        temp_f10 -= 0x10000
    soil = source if mtype != 0x0A else None
    if soil is None:  # the water timer relays the soil sensor: name it after the soil address
        device_id = f"Bresser_garden_{source:08X}_{sub[1]:02X}"
    else:
        device_id = f"Bresser_garden_{source:08X}"
    values: dict[str, object] = {
        "moisture": block[2],
        "temperature": fmt((temp_f10 / 10 - 32) * 5 / 9),
        "batteryState": battery(not block[0] & 0xF0),
    }
    return emit(msg, ctx, MODULE, device_id, "Garden_soil", values, state=f"M: {block[2]} T: {values['temperature']}")


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    data = payload(msg.dmsg)
    if data is None:
        return []
    if msg.dmsg.startswith("X1001#"):
        return _leakage(msg, ctx, data)
    return _garden(msg, ctx, data)


register(MODULE, parse, match=r"^X100[12]#[A-Fa-f0-9]+", autocreate={r".*": "2:180"})
