"""Port of FHEM/14_SD_AS.pm: ArduinoSensor (protocol 2)."""

from __future__ import annotations

from typing import Any

from .._perl import hex_, round_str
from ..parser import DecodedMessage
from ..sd_protocols import _pack_hex, crc
from . import DeviceMessage, device_message, register
from ._context import DeviceContext, ReadingsUpdate, pstr

MODULE = "SD_AS"
TYPE_STR = {
    0: "unknown", 1: "moisture", 2: "door", 3: "lightHiRange", 4: "lightHiRes", 5: "water",
    6: "temp", 7: "reedGas", 8: "voltage", 9: "humidity", 10: "raw",
}  # fmt: skip
SIG_STR = {
    0: "unknown", 1: "moisture", 2: "door", 3: "light", 4: "light", 5: "water",
    6: "temperature", 7: "gas", 8: "voltage", 9: "humidity", 10: "raw",
}  # fmt: skip
BAT_STR = {0: "bad", 1: "change", 2: "ok", 3: "optimal"}
TRIG_STR = {0: "auto", 1: "manual"}


# Perl: SD_AS_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage] | None:
    raw_data = msg.dmsg.split("#")[1]
    if len(raw_data) < 8:
        return []
    if len(raw_data) > 8 and crc(_pack_hex(raw_data[0:8]), 8, 0x31) != hex_(raw_data[8:10]):
        return []
    type_byte = hex_(raw_data[0:2])
    if type_byte & 0x7F > 10:
        return []

    model = TYPE_STR[type_byte & 0x7F]
    sig_type = SIG_STR[type_byte & 0x7F]
    sensor_id = hex_(raw_data[2:4]) & 0x3F
    val_low = hex_(raw_data[4:6])
    val_high = hex_(raw_data[6:8])
    sigval: Any = (val_high << 8) + val_low
    bat: Any = BAT_STR[(hex_(raw_data[2:4]) >> 6) & 3]
    battery_state = "ok" if (hex_(raw_data[2:4]) >> 6) & 3 > 0 else "low"
    trigger = TRIG_STR[(type_byte >> 7) & 1]
    battery_voltage = None
    val = ""

    if model == "lightHiRange":
        sigval = f"{sigval / 1.2:.1f}"
    elif model == "lightHiRes":
        sigval = f"{sigval / 1.2 / 2:.1f}"
    elif model == "temp":
        sigval = (sigval - 0x8000) / 10
        if sigval > 100 or sigval < -60:
            return []
        sigval = f"{sigval:.1f}"
        val = f"T: {sigval}"
    elif model == "door":
        sigval = 1 if sigval == 255 else 0
    elif model == "moisture":
        sigval = f"{(1024 - sigval) * 100 / 1024:.1f}%"
    elif model == "humidity":
        sigval = (sigval - 0x8000) / 10
        if sigval > 100 or sigval < 0:
            return []
        val = f"H: {pstr(sigval)}"
    elif model == "reedGas":
        sigval = f"{int(sigval)} m3"
    elif model == "voltage":
        battery_voltage = sigval
        bat = hex_(raw_data[2:4]) >> 6
        sigval = round_str(sigval / 1000, 2)
        val = f"V: {sigval}"
    elif model == "raw":
        bat = hex_(raw_data[2:4]) >> 6
        sigval = val_high * 256 + val_low
        val = f"S: {sigval}"
    else:
        return None
    if not val:
        val = f"S: {pstr(sigval)} B: {pstr(bat)}"

    record = ctx.record(f"{model}_{sensor_id}", MODULE)
    if record.ignored:
        return []
    now = ctx.clock()
    record.internals["lastReceive"] = now
    record.internals["lastMSG"] = msg.dmsg

    update = ReadingsUpdate(record, now)
    update.bulk("state", val)
    update.bulk("batteryState", battery_state)
    update.bulk("batteryVoltage", battery_voltage)
    update.bulk(sig_type, sigval)
    update.bulk("battery", bat)
    update.bulk("trigger", trigger)
    return [device_message(msg, record, f"ArduinoSensor_{model}", update.values)]


register(
    MODULE,
    parse,
    match=r"^P2#[A-Fa-f0-9]{7,8}",
    autocreate={f"{kind}.*": "3:600" for kind in ("temp", "humidity", "reedGas", "moisture", "voltage", "raw")},
)
