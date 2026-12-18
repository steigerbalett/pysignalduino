"""Port of FHEM/11_FHT.pm (fhem-mirror): ELV FHT80b room thermostats (868 MHz).

The device id is FHEM's autocreate name ``FHT_<code>`` (4 hex digits, lower
case). A SIGNALduino hears the FHT80b talking to its valves and to a central
(FHZ/CUL); the readings come from those messages. ``set`` sends through the
SIGNALduino like FHEM does (IOWrite "04" ``020183<code>...``, the firmware
turns it into an FHT message).

Differences: the softbuffer of a CUL/FHZ (attribute ``fhtsoftbuffer`` of the
IO device, ``retrycount``, ``minfhtbuffer``) does not exist with a SIGNALduino
and is not ported, commands are sent at once as FHEM does without it. FHT8V
devices are not ported, so a message from an own FHT8V address is not
recognised. ``time``/``date`` use the local time of the host.
"""

from __future__ import annotations

import re
import time
from typing import Any

from .._perl import num
from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "FHT"

# Perl: %codes
CODES: dict[str, str] = {
    "00": "actuator",
    "01": "actuator1",
    "02": "actuator2",
    "03": "actuator3",
    "04": "actuator4",
    "05": "actuator5",
    "06": "actuator6",
    "07": "actuator7",
    "08": "actuator8",
    "14": "mon-from1",
    "15": "mon-to1",
    "16": "mon-from2",
    "17": "mon-to2",
    "18": "tue-from1",
    "19": "tue-to1",
    "1a": "tue-from2",
    "1b": "tue-to2",
    "1c": "wed-from1",
    "1d": "wed-to1",
    "1e": "wed-from2",
    "1f": "wed-to2",
    "20": "thu-from1",
    "21": "thu-to1",
    "22": "thu-from2",
    "23": "thu-to2",
    "24": "fri-from1",
    "25": "fri-to1",
    "26": "fri-from2",
    "27": "fri-to2",
    "28": "sat-from1",
    "29": "sat-to1",
    "2a": "sat-from2",
    "2b": "sat-to2",
    "2c": "sun-from1",
    "2d": "sun-to1",
    "2e": "sun-from2",
    "2f": "sun-to2",
    "3e": "mode",
    "3f": "holiday1",
    "40": "holiday2",
    "41": "desired-temp",
    "XX": "measured-temp",
    "42": "measured-low",
    "43": "measured-high",
    "44": "warnings",
    "45": "manu-temp",
    "4b": "ack",
    "53": "can-xmit",
    "54": "can-rcv",
    "60": "year",
    "61": "month",
    "62": "day",
    "63": "hour",
    "64": "minute",
    "65": "report1",
    "66": "report2",
    "69": "ack2",
    "7d": "start-xmit",
    "7e": "end-xmit",
    "82": "day-temp",
    "84": "night-temp",
    "85": "lowtemp-offset",
    "8a": "windowopen-temp",
}

# Perl: %cantset
CANTSET = frozenset(
    {
        *(f"actuator{n}" for n in ("", *range(1, 9))),
        "ack", "ack2", "battery", "can-xmit", "can-rcv", "start-xmit", "end-xmit",
        "lowtemp", "measured-temp", "measured-high", "measured-low", "warnings", "window", "windowsensor",
    }
)  # fmt: skip

C2M = {0: "auto", 1: "manual", 2: "holiday", 3: "holiday_short"}
M2C = {v: k for k, v in C2M.items()}
C2B = {v: k for k, v in CODES.items()}
C2BSET = {v: k for k, v in CODES.items() if v not in CANTSET}
EXTRA_COMMANDS = ("date", "time", "adjusthour", "adjustminute", "refreshvalues")


def _device(ctx: DeviceContext, code: str) -> DeviceRecord | None:
    """Perl: ``$modules{FHT}{defptr}{$code}``."""
    return next((r for r in ctx.devices.values() if r.module == MODULE and r.internals.get("CODE") == code), None)


# Perl: FHT_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if len(words) != 1:
        raise DeviceError("wrong syntax: define <name> FHT CODE")
    code = words[0].lower()
    if not re.fullmatch(r"[a-f0-9]{4}", code):
        raise DeviceError("wrong CODE format: specify a 4 digit hex value")
    other = _device(ctx, code)
    if other is not None and other.device_id != f"FHT_{code}":
        raise DeviceError(f"FHT id {code} is already used by {other.device_id}")
    record = ctx.define(f"FHT_{code}", MODULE)
    record.internals.update(CODE=code, DEF=code)
    return record


def _actuator(msg: str, val: int) -> str:
    sval = msg[24:26].lower()
    fv = f"{int(100 * val / 255 + 0.5)}%"
    if re.search(r"[ab]0", sval):
        return fv  # sync in the summer
    if re.search(r".0", sval):
        return "syncnow"
    if re.search(r".1", sval):
        return "99%"  # FHT set to 30.5, FHT80B=="ON"
    if re.search(r".2", sval):
        return "0%"  # FHT set to 5.5
    if re.search(r".6", sval):
        return fv
    if re.search(r".8", sval):
        return f"offset: {128 - val if val > 128 else val}"
    if re.search(r"[23]a", sval):
        return "lime-protection"
    if re.search(r"[ab]a", sval):
        return fv  # lime protection bug
    if re.search(r".c", sval):
        return f"synctime: {int(val / 2) - 1}"
    if re.search(r".e", sval):
        return "test"
    if re.search(r".f", sval):
        return "pair"
    return f"unknown_{sval}: {fv}"


# Perl: FHT_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    dmsg = msg.dmsg.lower()
    dev, cde = dmsg[16:20], dmsg[20:22]
    raw_val = dmsg[26:28] if len(dmsg) > 26 else None
    record = _device(ctx, dev)
    if record is None:
        record = define(ctx, [dev])  # Perl: return "UNDEFINED FHT_$dev FHT $dev" (autocreate)
    if record.ignored:
        return []
    if len(dmsg) < 26:
        return []  # Short message
    if not raw_val or cde in ("65", "66"):
        # a confirmation message (a SIGNALduino is no CUL): reformat it like a real one
        raw_val = dmsg[22:24]
    val: Any = int(raw_val, 16)
    now = ctx.clock()
    update = ReadingsUpdate(record, now)
    model = str(record.attr("model", "fht80b"))

    cmd = CODES.get(cde)
    if cmd is None:
        update.bulk(f"unknown_{cde}", val)
        return [device_message(msg, record, model, update.values)]

    if cmd == "measured-low":
        record.internals[".measuredLow"] = val
        return []
    if cmd == "measured-high":
        record.internals[".measuredHigh"] = val
        low = record.internals.get(".measuredLow")
        if low is None:
            return []
        val = f"{(val * 256.0 + low) / 10.0 + num(record.attr('tmpcorr', 0.0)):.1f}"
        cmd = "measured-temp"

    if "-from" in cmd or "-to" in cmd:
        val = f"{int(val / 6):02d}:{(val % 6) * 10:02d}"
    elif cmd == "mode":
        val = C2M.get(val, val)
    elif "-temp" in cmd and cmd != "measured-temp":
        val = f"{val / 2:.1f}"
        if cmd == "desired-temp":
            val = "on" if float(val) > 30 else ("off" if float(val) < 6 else val)
    elif cmd == "lowtemp-offset":
        val = f"{val}.0"
    elif cmd.startswith("actuator"):
        val = _actuator(dmsg, val)
    elif cmd == "warnings":
        texts = []
        battery, lowtemp, window, sensor = "ok", "ok", "closed", "ok"
        if val & 1:
            texts.append(("", "Battery low"))
            battery = "low"
        if val & 2:
            texts.append(("; ", "Temperature too low"))
            lowtemp = "warn"
        if val & 32:
            texts.append((", ", "Window open"))
            window = "open"
        if val & 16:
            texts.append((", ", "Fault on window sensor"))
            sensor = "fault"
        text = ""
        for sep, part in texts:
            text += (sep if text else "") + part
        val = text or "none"
        update.bulk("battery", battery)
        update.bulk("batteryState", battery)
        update.bulk("lowtemp", lowtemp)
        update.bulk("window", window)
        update.bulk("windowsensor", sensor)

    if dmsg[24:25] == "7":
        cmd = f"FHZ_{cmd}"
    update.bulk(cmd, val)
    if cmd == "measured-temp":
        update.bulk("state", f"{val} C")
        update.bulk("temperature", val)
    return [device_message(msg, record, model, update.values)]


def commands(record: DeviceRecord) -> list[str]:
    return sorted({*C2BSET, *EXTRA_COMMANDS})


def _expand(a: list[str]) -> list[str]:
    """Perl: refreshvalues -> report1/report2, time/date -> hour/minute/year/month/day."""
    t = time.localtime()
    out: list[str] = []
    for word in a:
        if word == "refreshvalues":
            out += ["report1", "255", "report2", "255"]
        elif word == "adjusthour":
            out += ["hour", str(t.tm_hour)]
        elif word == "adjustminute":
            out += ["minute", str(t.tm_min)]
        elif word == "time":
            out += ["hour", str(t.tm_hour), "minute", str(t.tm_min)]
        elif word == "date":
            out += ["year", str(t.tm_year - 2000), "month", str(t.tm_mon), "day", str(t.tm_mday)]
        else:
            out.append(word)
    return out


# Perl: FHT_Set
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    a = _expand([cmd, *args])
    arg = "020183" + str(record.internals["CODE"])
    lazy = num(record.attr("lazy", 0)) > 0
    ncmd = 0
    done: list[str] = []
    notes: list[str] = []
    while a:
        word = a.pop(0)
        if word not in C2B:
            raise DeviceError(f"Unknown argument {word}, choose one of {' '.join(commands(record))}")
        if word in CANTSET:
            raise DeviceError(f"Readonly parameter {word}")
        if not a:
            raise DeviceError(f'"set {record.device_id} {word}" needs a parameter')
        val = a.pop(0)
        arg += C2B[word]
        if "-temp" in word:
            if not (val in ("on", "off") or (re.fullmatch(r"\d*\.?\d+", val) and 5.5 <= float(val) <= 30.5)):
                choices = [f"{t / 2:.1f}" if t % 2 == 0 else f"{t / 2:g}" for t in range(12, 61)]
                raise DeviceError(f"Invalid temperature {val}, choose one of on off {' '.join(choices)}")
            value = 30.5 if val == "on" else 5.5 if val == "off" else float(val)
            code = int(value * 2)
            arg += f"{code:02x}"
            val = f"{code / 2:.1f}"
        elif "-from" in word or "-to" in word:
            match = re.match(r"([0-2]\d):([0-5]\d)", val)
            if not match:
                raise DeviceError("Invalid timeformat, use HH:MM")
            hours, minutes = int(match.group(1)), int(match.group(2))
            arg += f"{int(hours * 6 + minutes / 10):02x}"
            rounded = f"{hours:02d}:{int(minutes / 10) * 10:02d}"
            if rounded != val:
                notes.append(f"Rounded {word} to {rounded}")
            val = rounded
        elif word == "mode":
            if val not in M2C:
                raise DeviceError(f"Invalid mode, choose one of {' '.join(sorted(M2C))}")
            arg += f"{M2C[val]:02x}"
        elif word == "lowtemp-offset":
            if not re.fullmatch(r"[1-5]", val):
                raise DeviceError("Invalid lowtemperature-offset, must between 1 and 5")
            arg += f"{int(val):02x}"
            val = f"{val}.0"
        else:
            if not re.fullmatch(r"\d+", val) or int(val) > 255:
                raise DeviceError("Invalid argument, must be between 1 and 255")
            arg += f"{int(val):02x}"
        if lazy and word not in ("report1", "report2") and str(record.reading(word, "\0")) == val:
            notes.append(f"Lazy mode ignores {word}")
        else:
            ncmd += 1
            done.append(f"{word} {val}")
    if ncmd > 8:
        raise DeviceError("Too many commands specified, an FHT only supports up to 8")
    message = DeviceMessage(record.device_id, MODULE, str(record.attr("model", "fht80b")), "", ())
    if not ncmd:
        return SetResult((), message)
    # FHEM sets no readings here: the FHT80b confirms the values by radio
    return SetResult((Write("04", arg),), message)


register(
    MODULE, parse, match=r"^81..(04|09|0d)..(0909a001|83098301|c409c401)..", define=define, set_=set_, commands=commands
)
