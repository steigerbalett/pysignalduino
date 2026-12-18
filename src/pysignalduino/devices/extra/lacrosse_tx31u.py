"""LaCrosse TX31U-IT and TX22U (protocol 1003, rfmode LaCrosse_TX31U_868).

After rtl_433 (GPL-2.0-or-later) src/devices/lacrosse_tx31u.c at 81c4bbb:
2-FSK, 116 us per bit (8.62 kBaud), sync 2DD4, then 1 to 5 measurements of 2
bytes and a CRC-8. Readings as FHEM's LaCrosse module names them.
"""

from __future__ import annotations

from ...parser import DecodedMessage
from .. import DeviceMessage, register
from .._context import DeviceContext
from ._bits import crc8, payload
from ._common import battery, emit, fmt

MODULE = "LaCrosse_TX31U"


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    b = payload(msg.dmsg)
    if b is None or len(b) < 5 or b[0] >> 4 != 0xA:
        return []
    sensor_id = ((b[0] & 0x0F) << 2) | (b[1] >> 6)
    no_ext_sensor = (b[1] >> 4) & 1
    measurements = b[1] & 0x07
    expected = 2 + measurements * 2 + 1
    if measurements == 0 or len(b) < expected or crc8(b[: expected - 1], 0x31, 0x00) != b[expected - 1]:
        return []
    values: dict[str, object] = {"batteryState": battery(not (b[1] >> 3) & 1)}
    for m in range(measurements):
        kind = b[2 + m * 2] >> 4
        nib1, nib2, nib3 = b[2 + m * 2] & 0x0F, b[3 + m * 2] >> 4, b[3 + m * 2] & 0x0F
        if kind == 0:
            values["temperature"] = fmt(10 * nib1 + nib2 + 0.1 * nib3 - 40.0)
        elif kind == 1:
            values["humidity"] = 100 * nib1 + 10 * nib2 + nib3
        elif kind == 2 and not no_ext_sensor and (raw := (nib1 << 8) + (nib2 << 4) + nib3):
            values["rain"] = raw
        elif kind == 3 and not no_ext_sensor:
            values["windDirectionDegree"] = fmt(nib1 * 22.5)
            values["windSpeed"] = fmt(((nib2 << 4) + nib3) * 0.1)
        elif kind == 4 and not no_ext_sensor and not nib1 & 1:
            values["windGust"] = fmt(((nib2 << 4) + nib3) * 0.1)
    return emit(msg, ctx, MODULE, f"LaCrosse_TX31U_{sensor_id}", "TX31U-IT", values)


register(MODULE, parse, match=r"^X1003#[A-Fa-f0-9]+", autocreate={r".*": "2:180"})
