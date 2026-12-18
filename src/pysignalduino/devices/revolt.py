"""Port of FHEM/19_Revolt.pm (fhem-mirror): Revolt NC-5462 energy meter plugs."""

from __future__ import annotations

from .._perl import num, substr
from ..parser import DecodedMessage
from . import DeviceMessage, device_message, register
from ._context import DeviceContext, Reading, ReadingsUpdate

MODULE = "Revolt"


# Perl: Revolt_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    text = msg.dmsg.lower()
    device_id = substr(text, 1, 4)
    voltage = int(substr(text, 5, 2), 16)
    current = int(substr(text, 7, 4), 16) * 0.01
    freq = int(substr(text, 11, 2), 16)
    power = int(substr(text, 13, 4), 16) * 0.1
    pf = int(substr(text, 17, 2), 16) * 0.01
    energy = int(substr(text, 19, 4), 16) * 0.01
    lastval: float = 0.0

    record = ctx.record(device_id, MODULE)
    if record.ignored:
        return []
    now = ctx.clock()

    # check if data is invalid
    if ".lastenergy" in record.readings:
        lastval = num(record.readings[".lastenergy"].value)
    else:
        record.readings[".lastenergy"] = Reading(energy, now)  # readingsSingleUpdate

    # adjust energy value
    energy -= num(record.attr("EnergyAdjustValue", 0))

    if pf == 0:
        pf = 0.0001
    # plausibility check partly taken from http://www.sknorrell.de/blog/energiemesssung-mit-revolt-nc-5462/
    if voltage < 80 or freq > 65 or power > 3650 or current > 16 or (power / voltage / pf > 0.00999 and current == 0):
        return [device_message(msg, record, MODULE, [])]  # FHEM returns the name, no readings

    update = ReadingsUpdate(record, now)
    timediff = now - record.readings[".lastenergy"].time
    if lastval != energy and energy - lastval < 3.65 * (timediff / 3600.0):
        update.bulk(".lastenergy", energy)
    update.bulk("state", "active")
    update.bulk("voltage", voltage)
    update.bulk("current", current)
    update.bulk("frequency", freq)
    update.bulk("power", power)
    update.bulk("pf", pf)
    update.bulk("energy", energy)
    return [device_message(msg, record, MODULE, update.values)]


register(MODULE, parse, match=r"^r......................$")
