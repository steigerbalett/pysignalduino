"""Homematic HM-SEC-SD-2 smoke alarms, classic BidCos (protocol 1022).

Radio: 868.3 MHz 2-FSK, 10 kBaud, sync E9CA, length byte, PN9 whitening and
CRC-16 in the CC1101 (rfmode BidCos_868, the registers of AskSin++), then the
BidCos scrambling (culfw rf_asksin.c). Message handling after FHEM's
10_CUL_HM.pm (fhem-mirror 07b4f60): info level (type 0x10, subtype 06) and
team events (type 0x41): level > 179 = smoke alarm, < 51 = off, 150 = team call.
HmIP-SWSD (AES) cannot be received. Receive only: nothing is ever sent.
"""

from __future__ import annotations

from ...parser import DecodedMessage
from .. import DeviceMessage, register
from .._context import DeviceContext
from ._bits import payload
from ._common import battery, emit

MODULE = "HM_SD"


def descramble(enc: bytearray) -> bytearray:
    """culfw rf_asksin.c: the BidCos byte scrambling (length byte not scrambled)."""
    dec = bytearray(len(enc))
    dec[0] = enc[0]
    dec[1] = (~enc[1] & 0xFF) ^ 0x89
    for i in range(2, len(enc)):
        dec[i] = ((enc[i - 1] + 0xDC) & 0xFF) ^ enc[i]
    dec[-1] ^= dec[2]
    return dec


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    data = payload(msg.dmsg)
    if data is None or len(data) < 11:
        return []
    length = data[0]
    if length < 10 or len(data) < length + 1:
        return []
    m = descramble(data[: length + 1])
    mtype = m[3]
    src = f"{m[4]:02X}{m[5]:02X}{m[6]:02X}"
    p = m[10 : length + 1]
    values: dict[str, object] = {}
    if mtype == 0x10 and len(p) >= 4 and p[0] == 0x06:
        level, err = p[2], p[3]
        values = {
            "level": level,
            "smoke": "off" if level < 2 else "alarm",
            "batteryState": battery(not err & 0x80),
            "alarmTest": "failed" if err & 0x02 else "ok",
            "smokeChamber": "degraded" if err & 0x04 else "ok",
        }
    elif mtype in (0x40, 0x41) and len(p) >= 3:
        chn, number, level = p[0], p[1], p[2]
        values = {"batteryState": battery(not chn & 0x80), "eventNo": number}
        if level > 179:
            values["smoke"] = "alarm"
        elif level < 51:
            values["smoke"] = "off"
        elif level == 150:
            values["teamCall"] = number
        values["level"] = level
    else:
        return []
    record = ctx.get(f"HM_SD_{src}")
    state = str(values.get("smoke", record.reading("smoke", "off") if record else "off"))
    return emit(msg, ctx, MODULE, f"HM_SD_{src}", "HM-SEC-SD-2", values, state=state)


register(MODULE, parse, match=r"^X1022#[A-Fa-f0-9]+", autocreate={r".*": "1:60"})
