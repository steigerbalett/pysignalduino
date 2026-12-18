"""Port of FHEM/14_CUL_TX.pm (fhem-mirror): La Crosse TX2/TX3 sensors (TX3-TH and others)."""

from __future__ import annotations

import re

from .._perl import num
from ..parser import DecodedMessage
from . import DeviceMessage, device_message, register
from ._context import DeviceContext, ReadingsUpdate

MODULE = "CUL_TX"


# Perl: CUL_TX_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    # Msg format: TXTHHXYZXY, see http://www.f6fbb.org/domo/sensors/tx3_th.php
    a = list(msg.dmsg[1:])
    # Perl: $id2 = hex($a[4]) & 1 (meaning unknown, only logged)
    id3 = (int(a[3], 16) << 3) + (int(a[4], 16) >> 1)

    if a[5] != a[8] or a[6] != a[9]:
        return []  # data error

    record = ctx.record(str(id3), MODULE)
    if record.ignored:
        return []
    now = ctx.clock()
    corr = num(record.attr("corr", 0))
    minsecs = num(record.attr("minsecs", 0))

    valraw = f"{int(a[5], 16)}{a[6]}.{a[7]}"
    msg_type = a[2]
    if msg_type == "0":
        if now - record.internals.get("lastT", 0) < minsecs:
            return []
        record.internals["lastT"] = now
        msgtype = "temperature"
        val = f"{num(valraw) - 50 + corr:2.1f}"
    elif msg_type == "E":
        if now - record.internals.get("lastH", 0) < minsecs:
            return []
        record.internals["lastH"] = now
        msgtype = "humidity"
        val = valraw
    else:
        return []  # unknown type

    # I suspect that humidity 0F.F is battery warning. Can someone verify?
    if not re.fullmatch(r"[0-9.-]*", val):
        return []

    t = val if msgtype == "temperature" else record.reading("temperature")
    h = val if msgtype == "humidity" else record.reading("humidity")
    if t is not None and h is not None:
        state = f"T: {t} H: {h}"
    elif t is not None:
        state = f"T: {t}"
    else:
        state = f"H: {h}"

    update = ReadingsUpdate(record, now)
    update.bulk("state", state)
    update.bulk(msgtype, val)
    return [device_message(msg, record, MODULE, update.values)]


# FHEM's autocreate key "CUL_TX.*" is on the device name; every CUL_TX device matches it.
register(MODULE, parse, match=r"^TX..........", autocreate={r".*": "2:180"}, params=("corr", "minsecs"))
