"""433/868 MHz OOK devices of the SlowRF mode (protocols 1008 to 1013).

After rtl_433 (GPL-2.0-or-later) at 81c4bbb:

- 1008 Auriol 4-LD5661/4-LD5972/4-LD6313, Sempre 4-AH0423-4 (auriol_4ld5661.c),
  temperature and rain, 52 bits
- 1009 EMOS E6016 rain gauge (emos_e6016_rain.c), 72 bits
- 1010 Visonic PowerCode MCT-302 and others (visonic_powercode.c), 868.95 MHz, 37 bits
- 1011 Honeywell ActivLink doorbells, PIR and contacts (honeywell_wdb.c), 868.3 MHz, 48 bits
- 1012 Siterwell GS558 / VisorTech RWM-460 smoke alarms (smoke_gs558.c), 24 bits
- 1013 Kidde RF-SM-DC smoke alarms (kidde_smoke.c), only the heartbeat with the
  house code is known; alarms are not

The bits come from the protocol definitions in protocols_extra.json (MS/MU
like FHEM's), the hex of the dmsg holds them from the first bit. Smoke
alarms are receive only: nothing is ever sent to them.
"""

from __future__ import annotations

from typing import Any

from ...parser import DecodedMessage
from .. import DeviceMessage, register
from .._context import DeviceContext, DeviceRecord, ReadingsUpdate
from ._bits import Bits, add_bytes, hex_bits, parity_bytes, reverse8, xor_bytes
from ._common import battery, emit, fmt

MODULE = "SD_OOK_Extra"


def _auriol(msg: DecodedMessage, ctx: DeviceContext, bits: Bits) -> list[DeviceMessage]:
    if len(bits) < 52:
        return []
    b = bits.extract_bytes(0, 52)
    if b[3] != 0xF0 or b[1] & 0x40:
        return []
    raw = ((b[1] & 0x0F) << 12) | (b[2] << 4)
    raw = (raw - 0x10000 if raw & 0x8000 else raw) >> 4
    rain_tips = (b[4] << 12) | (b[5] << 4) | b[6] >> 4
    values: dict[str, object] = {
        "temperature": fmt(raw * 0.1),
        "rain_total": fmt(rain_tips * 1.0),  # rtl_433: about 1 mm per tip, not the 0.3 mm of the display
        "batteryState": battery(bool(b[1] >> 7)),
    }
    return emit(msg, ctx, MODULE, f"Auriol_4LD5661_{b[0]:02X}", "Auriol_4-LD5661", values)


def _emos(msg: DecodedMessage, ctx: DeviceContext, bits: Bits) -> list[DeviceMessage]:
    if len(bits) < 72:
        return []
    b = bits.extract_bytes(0, 72)  # already inverted by the protocol (long pulse = 1)
    if b[:3] != bytearray(b"\xaa\xa5\x8a") or add_bytes(b[:8]) & 0xFF != b[8]:
        return []
    rain = ((b[6] & 0x0F) << 8 | b[7]) * 0.7
    values: dict[str, object] = {"rain_total": fmt(rain), "batteryState": battery(bool(b[4] >> 6))}
    return emit(msg, ctx, MODULE, f"EMOS_E6016_{b[3]}", "EMOS_E6016", values, state=f"R: {values['rain_total']}")


def _visonic(msg: DecodedMessage, ctx: DeviceContext, bits: Bits) -> list[DeviceMessage]:
    if len(bits) < 37 or bits[0] != 1:
        return []
    b = bits.extract_bytes(1, 36)
    if not any(b[:5]):
        return []
    lrc = xor_bytes(b[:5])
    if (lrc >> 4) ^ (lrc & 0x0F):
        return []
    flags = b[3]
    values: dict[str, object] = {
        "contact": "open" if flags & 0x40 else "closed",  # rtl_433 "alarm": magnet away / sensor triggered
        "tamper": "on" if flags & 0x80 else "off",
        "batteryState": battery(not flags & 0x20),
        "supervised": int(bool(flags & 0x04)),
    }
    sensor_id = f"{b[0]:02X}{b[1]:02X}{b[2]:02X}"
    return emit(msg, ctx, MODULE, f"Visonic_{sensor_id}", "Visonic_PowerCode", values, state=str(values["contact"]))


def _honeywell(msg: DecodedMessage, ctx: DeviceContext, bits: Bits) -> list[DeviceMessage]:
    if len(bits) < 48:
        return []
    b = bits.invert().extract_bytes(0, 48)
    if (not b[0] and not b[2] and not b[4] and not b[5]) or (
        b[0] == 0xFF and b[2] == 0xFF and b[4] == 0xFF and b[5] == 0xFF
    ):
        return []
    if parity_bytes(b[:6]):
        return []
    device = b[0] << 12 | b[1] << 4 | (b[2] >> 4)
    kind = (b[3] & 0x70) >> 4
    model = {1: "PIR", 2: "Doorbell", 5: "Contact"}.get(kind, "Unknown")
    alert = {0: "normal", 1: "high", 2: "high", 3: "full"}[b[4] & 0x3]
    values: dict[str, object] = {"batteryState": battery(not (b[5] & 0x2) >> 1), "alert": alert}
    opened, closed = (b[5] & 0x20) >> 5, (b[5] & 0x40) >> 6
    if kind == 5:
        values["tamper"] = "on" if b[5] & 0x10 else "off"
        if opened != closed:
            values["contact"] = "open" if opened else "closed"
        state = str(values.get("contact", "tamper"))
    elif kind == 1:
        values["motion"] = "on"
        state = "motion"
    else:
        values["secretKnock"] = (b[5] & 0x10) >> 4
        state = "ring"
    return emit(msg, ctx, MODULE, f"Honeywell_{device:05X}", f"ActivLink_{model}", values, state=state)


def _gs558(msg: DecodedMessage, ctx: DeviceContext, bits: Bits) -> list[DeviceMessage]:
    if len(bits) < 24:
        return []
    b = bits.extract_bytes(0, 24)
    if b == bytearray(b"\x55\x55\x55"):
        return []  # learn pattern
    b = bytearray(reverse8(x) for x in b)
    unit = b[0] & 0x1F
    group = ((b[2] & 0x0F) << 11) | (b[1] << 3) | (b[0] >> 5)
    if group in (0, 0x7FFF):
        return []
    values: dict[str, object] = {"smoke": "alarm", "unit": unit}
    found = emit(msg, ctx, MODULE, f"GS558_{group:04X}", "GS558", values, state="alarm")
    record = ctx.get(f"GS558_{group:04X}")
    if found and record is not None:
        # the alarm sends only while it sounds (like FLAMINGO): back to off after a quiet minute
        ctx.add_timer(record, "alarm_off", ctx.clock() + ALARM_HOLD, _alarm_off)
    return found


ALARM_HOLD = 60.0


def _alarm_off(record: DeviceRecord, now: float) -> list[tuple[str, Any]]:
    update = ReadingsUpdate(record, now)
    update.bulk("smoke", "off")
    update.bulk("state", "off")
    return update.values


def _kidde(msg: DecodedMessage, ctx: DeviceContext, bits: Bits) -> list[DeviceMessage]:
    start = 0
    while start < len(bits):
        decoded, after = bits.differential_manchester(start)
        start = after if after > start else start + 1
        if len(decoded) < 25:
            continue
        search = 9
        while search + 16 <= len(decoded):
            pos = decoded.search(b"\x7f", 8, search)
            if pos + 16 > len(decoded):
                break
            search = pos + 1
            if pos < 9 or decoded[pos - 9] != 0:
                continue
            id_refl = int("".join(str(decoded[pos - 8 + i]) for i in range(8)), 2)
            id2_refl = int("".join(str(decoded[pos + 8 + i]) for i in range(8)), 2)
            if id2_refl != id_refl ^ 0x80:
                continue
            house = reverse8(id_refl)
            return emit(
                msg, ctx, MODULE, f"Kidde_{house:02X}", "Kidde_RF-SM-DC", {"presence": "present"}, state="alive"
            )
    return []


_DECODERS = {
    "X1008": _auriol,
    "X1009": _emos,
    "X1010": _visonic,
    "X1011": _honeywell,
    "X1012": _gs558,
    "X1013": _kidde,
}


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    decoder = _DECODERS.get(msg.dmsg.partition("#")[0])
    bits = hex_bits(msg.dmsg)
    if decoder is None or bits is None:
        return []
    return decoder(msg, ctx, bits)


register(MODULE, parse, match=r"^X10(?:0[89]|1[0-3])#[A-Fa-f0-9]+", autocreate={r"^(?!GS558|Kidde).*": "2:180"})
