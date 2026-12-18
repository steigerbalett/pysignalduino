"""Port of FHEM/14_CUL_WS.pm (fhem-mirror): ELV S300TH, KS300, ASH2200 and WS7000 sensors.

FHEM can also bind a code to one receiver (``attr IODev``, defptr ``<io>.<code>``);
that is not ported: a code is one device for all radios.
"""

from __future__ import annotations

import re
from typing import Any

from .._perl import num, true
from ..parser import DecodedMessage
from . import DeviceMessage, device_message, register
from ._context import DeviceContext, DeviceRecord, Reading, ReadingsUpdate, pstr

MODULE = "CUL_WS"
_TLIST = {
    "0": "temp",
    "1": "temp/hum",
    "2": "rain",
    "3": "wind",
    "4": "temp/hum/press",
    "5": "brightness",
    "6": "pyro",
    "7": "temp/hum",
}
_NOTIFY_MAPPINGS = {
    "T": "temperature",
    "H": "humidity",
    "R": "rain",
    "IR": "is_raining",
    "W": "wind",
    "WD": "wind_direction",
    "WS": "wind_swing",
    "B": "brightness",
    "P": "pressure",
}


def _std(record: DeviceRecord, t: Any, now: float) -> Any:
    """Perl: the ``$std`` closure (attribute strangeTempDiff)."""
    std = record.attr("strangeTempDiff", 0)
    if true(std):
        ot = record.reading("temperature", 0)
        if true(ot) and abs(num(ot) - num(t)) > num(std):
            record.readings["strangeTemp"] = Reading(t, now)
            t = ot
    return t


# Perl: CUL_WS_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    text = msg.dmsg
    a = list(text)
    firstbyte = int(a[1], 16)
    cde = (firstbyte & 7) + 1

    record = ctx.record(str(cde), MODULE)
    if record.ignored:
        return []
    now = ctx.clock()
    corr1 = record.attr("corr1", 0)
    corr2 = record.attr("corr2", 0)
    corr3 = record.attr("corr3", 0)
    corr4 = record.attr("corr4", 0)

    typbyte = int(a[2], 16) & 7
    sfirstbyte = firstbyte & 7
    val = ""
    devtype = "unknown"
    family = "unknown"
    hum: Any = None
    notify: dict[str, Any] = {}

    def temp() -> Any:
        sgn = -1 if firstbyte & 8 else 1
        return _std(record, sgn * num(a[6] + a[3] + "." + a[4]) + num(corr1), now)

    def humidity() -> Any:
        return num(a[7] + a[8] + "." + a[5]) + num(corr2)

    if sfirstbyte == 7:
        if typbyte == 0 and len(a) > 6:  # temp
            tmp = temp()
            val, devtype = f"T: {pstr(tmp)}", "Temp"
            notify = {"T": tmp}
        if typbyte == 1 and len(a) > 8:  # temp/hum
            tmp, hum = temp(), humidity()
            val, devtype, family = f"T: {pstr(tmp)}  H: {pstr(hum)}", "PS50", "WS300"
            notify = {"T": tmp, "H": hum}
        if typbyte == 2 and len(a) > 5:  # rain
            c = corr1 if true(corr1) else 1
            rain = int(a[5] + a[3] + a[4], 16) * num(c)
            val, devtype, family = f"R: {pstr(rain)}", "Rain", "WS7000"
            notify = {"R": rain}
        if typbyte == 3 and len(a) > 8:  # wind
            hun = 100 if firstbyte & 8 else 0
            wnd = num(a[6] + a[3] + "." + a[4]) + hun
            direction = num(str(int(a[7], 16) & 3) + a[8] + a[5])
            swing = (int(a[7], 16) & 6) >> 2
            val, devtype, family = f"W: {pstr(wnd)} D: {pstr(direction)} A: {swing}", "Wind", "WS7000"
            notify = {"W": wnd, "WD": direction, "WS": swing}
        if typbyte == 4 and len(a) > 10:  # temp/hum/press
            tmp, hum = temp(), humidity()
            prs = num(a[9] + a[10]) + 900 + num(corr3)
            if prs < 930:
                prs += 100
            val = f"T: {pstr(tmp)}  H: {pstr(hum)}  P: {pstr(prs)}"
            devtype, family = "Indoor", "WS7000"
            notify = {"T": tmp, "H": hum, "P": prs}
        if typbyte == 5 and len(a) > 5:  # brightness
            fakt = {1: 10, 2: 100, 3: 1000}.get(int(num(a[6])) if len(a) > 6 else 0, 1)
            br = int(a[5] + a[4] + a[3], 16) * fakt + num(corr1)
            val, devtype, family = f"B: {pstr(br)}", "Brightness", "WS7000"
            notify = {"B": br}
        if typbyte == 6:  # Pyro: was never built
            devtype, family = "Pyro", "WS7000"
        if typbyte == 7 and len(a) > 8:  # Temp/hum
            tmp, hum = temp(), humidity()
            val, devtype, family = f"T: {pstr(tmp)}  H: {pstr(hum)}", "Temp/Hum", "WS7000"
            notify = {"T": tmp, "H": hum}

    elif len(a) == 9:  # S300TH
        if not re.fullmatch(r"K[0-9A-F]\d\d\d\d\d\d\d\n?", text):
            return []  # sanity check: malformed
        sgn = -1 if firstbyte & 8 else 1
        tmp = _std(record, f"{sgn * num(a[6] + a[3] + '.' + a[4]) + num(corr1):0.1f}", now)
        hum = humidity()
        val, devtype, family = f"T: {pstr(tmp)}  H: {pstr(hum)}", "S300TH", "WS300"
        notify = {"T": tmp, "H": hum}

    elif len(a) == 15:  # KS300/2
        c = corr4 if true(corr4) else 255
        rain_text = f"{int(a[14] + a[11] + a[12], 16) * num(c) / 1000:0.1f}"
        wnd_text = f"{num(a[9] + a[10] + '.' + a[7]) + num(corr3):0.1f}"
        hum = f"{int(num(a[8] + a[5]) + num(corr2)):02d}"
        # FHEM passes the sign as an extra sprintf argument, so it is ignored
        tmp = f"{num(a[6] + a[3] + '.' + a[4]) + num(corr1):0.1f}"
        ir = "yes" if int(a[1], 16) & 2 else "no"
        val = f"T: {tmp}  H: {hum}  W: {wnd_text}  R: {rain_text}  IR: {ir}"
        devtype, family = "KS300/2", "WS300"
        notify = {"T": tmp, "H": hum, "W": wnd_text, "R": rain_text, "IR": ir}

    elif len(a) > 8 and re.fullmatch(r"\d*", "".join(a[3:9])):  # WS7000 Temp/Hum sensors, Forum 49125
        tmp, hum = temp(), humidity()
        val, devtype, family = f"T: {pstr(tmp)}  H: {pstr(hum)}", f"TH{sfirstbyte}", "WS7000"
        notify = {"T": tmp, "H": hum}

    if not val:
        return []  # cannot decode

    # Sanity checks
    notify_temp = notify.get("T")
    if true(notify_temp) and true(record.reading("temperature")):
        tval = record.reading("strangetemp", record.reading("temperature"))
        diff = num(notify_temp) - num(tval)
        if diff < -15.0 or diff > 15.0:
            record.readings["strangetemp"] = Reading(notify_temp, now)
            return []  # temperature difference too large
    record.readings.pop("strangetemp", None)

    notify_press = notify.get("P")
    if true(notify_press) and true(record.reading("pressure")):
        tval = record.reading("strangepress", record.reading("pressure"))
        diff = num(notify_press) - num(tval)
        if diff < -10.0 or diff > 10.0:
            record.readings["strangepress"] = Reading(notify_press, now)
            return []  # pressure difference too large
    record.readings.pop("strangepress", None)

    if hum is not None and (num(hum) < 0 or num(hum) > 100):
        return []  # bogus

    update = ReadingsUpdate(record, now)
    update.bulk("state", val)
    for key, value in notify.items():
        update.bulk(_NOTIFY_MAPPINGS[key], value)
    update.bulk("DEVTYPE", devtype)
    update.bulk("DEVFAMILY", family)
    return [device_message(msg, record, devtype, update.values)]


def sensor_type(dmsg: str) -> str:
    """FHEM's log text for a new sensor (``%tlist``): temp, temp/hum, rain, ..."""
    return _TLIST.get(dmsg[2:3], "unknown")


register(MODULE, parse, match=r"^K[A-Fa-f0-9]{5,}", params=("corr1", "corr2", "corr3", "corr4"))
