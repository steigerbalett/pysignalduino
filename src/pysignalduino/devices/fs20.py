"""Port of FHEM/10_FS20.pm (fhem-mirror): ELV FS20 switches, dimmers and remotes (868 MHz).

The device id is FHEM's autocreate name ``FS20_<housecode><button>`` (hex, lower
case). Several devices can listen to one code (button, function group ``fg``,
local master ``lm``, global master ``gm``); a message updates all of them.

Differences: SIGNALduino dispatches the code in upper case, FHEM's lookup is
case sensitive and only finds devices of a lower-case CUL message; here the
lookup ignores the case. The follow timers (``follow-on-for-timer``,
``follow-on-timer``) are context timers instead of FHEM ``at`` devices.
SetExtensions (blink, intervals, ...) are not ported.
"""

from __future__ import annotations

import re
from typing import Any

from .._perl import num
from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "FS20"

# Perl: %codes
CODES: dict[str, str] = {
    "00": "off",
    "01": "dim06%",
    "02": "dim12%",
    "03": "dim18%",
    "04": "dim25%",
    "05": "dim31%",
    "06": "dim37%",
    "07": "dim43%",
    "08": "dim50%",
    "09": "dim56%",
    "0a": "dim62%",
    "0b": "dim68%",
    "0c": "dim75%",
    "0d": "dim81%",
    "0e": "dim87%",
    "0f": "dim93%",
    "10": "dim100%",
    "11": "on",
    "12": "toggle",
    "13": "dimup",
    "14": "dimdown",
    "15": "dimupdown",
    "16": "timer",
    "17": "sendstate",
    "18": "off-for-timer",
    "19": "on-for-timer",
    "1a": "on-old-for-timer",
    "1b": "reset",
    "1c": "ramp-on-time",
    "1d": "ramp-off-time",
    "1e": "on-old-for-timer-prev",
    "1f": "on-100-for-timer-prev",
}
C2B = {v: k for k, v in CODES.items()}
READONLY = ("thermo-on", "thermo-off")
SIMPLE = ("off", "off-for-timer", "on", "on-for-timer", "reset", "timer", "toggle")
_SENDER = [
    "fs20fms",
    "fs20hgs",
    "fs20irl",
    "fs20kse",
    "fs20ls",
    "fs20pira",
    "fs20piri",
    "fs20piru",
    "fs20s16",
    "fs20s20",
    "fs20s4",
    "fs20s4a",
    "fs20s4m",
    "fs20s4u",
    "fs20s4ub",
    "fs20s8",
    "fs20s8m",
    "fs20sd",
    "fs20sn",
    "fs20sr",
    "fs20ss",
    "fs20str",
    "fs20tc1",
    "fs20tc6",
    "fs20tfk",
    "fs20tk",
    "fs20uts",
    "fs20ze",
    "fs20bf",
    "fs20bs",
    "fs20si3",
    "dummySender",
]
_DIMMER = ("fs20di", "fs20di10", "fs20du", "dummyDimmer")
_SIMPLE = [
    "fs20as1",
    "fs20as4",
    "fs20ms2",
    "fs20rgbsa",
    "fs20rst",
    "fs20rsu",
    "fs20sa",
    "fs20sig",
    "fs20sm4",
    "fs20sm8",
    "fs20st",
    "fs20st2",
    "fs20su",
    "fs20sv",
    "fs20ue1",
    "fs20usr",
    "fs20ws1",
    "dummySimple",
]
MODELS: dict[str, str] = {
    **dict.fromkeys(_SENDER, "sender"),
    **dict.fromkeys(_DIMMER, "dimmer"),
    **dict.fromkeys(_SIMPLE, "simple"),
}


# Perl: hex2four
def hex2four(value: str) -> str:
    return "".join(f"{int(x, 16) // 4 + 1}{int(x, 16) % 4 + 1}" for x in value)


# Perl: four2hex
def four2hex(value: str, length: int) -> str:
    r = 0
    for x in value:
        r = r * 4 + int(x) - 1
    return f"{r:0{length}x}"


def _devices(ctx: DeviceContext, code: str) -> list[DeviceRecord]:
    """Perl: ``$modules{FS20}{defptr}{$code}`` (case ignored, see module doc)."""
    code = code.lower()
    return [r for r in ctx.devices.values() if r.module == MODULE and code in r.internals.get("CODE", ())]


# Perl: FS20_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    usage = "wrong syntax: define <name> FS20 housecode addr [fg addr] [lm addr] [gm FF]"
    if len(words) < 2:
        raise DeviceError(usage)
    housecode, btncode = words[0], words[1]
    if not re.fullmatch(r"[a-f0-9]{4}", housecode, re.IGNORECASE) and not re.fullmatch(r"[1-4]{8}", housecode):
        raise DeviceError("wrong housecode format: specify a 4 digit hex value or an 8 digit quad value")
    if not re.fullmatch(r"[a-f0-9]{2}", btncode, re.IGNORECASE) and not re.fullmatch(r"[1-4]{4}", btncode):
        raise DeviceError("wrong btn format: specify a 2 digit hex value or a 4 digit quad value")
    if len(housecode) == 8:
        housecode = four2hex(housecode, 4)
    if len(btncode) == 4:
        btncode = four2hex(btncode, 2)
    codes = [f"{housecode} {btncode}".lower()]
    extra = words[2:]
    for i in range(0, len(extra), 2):
        if i == len(extra) - 1:
            raise DeviceError(f"No address specified for {extra[i]}")
        kind, grpcode = extra[i].lower(), extra[i + 1]
        if kind == "fg":
            if not re.fullmatch(r"f[a-f0-9]", grpcode) and not re.fullmatch(r"44[1-4][1-4]", grpcode):
                raise DeviceError("Bad fg address, see the doc")
        elif kind == "lm":
            if not re.fullmatch(r"[a-f0-9]f", grpcode) and not re.fullmatch(r"[1-4][1-4]44", grpcode):
                raise DeviceError("Bad lm address, see the doc")
        elif kind == "gm":
            if grpcode not in ("ff", "4444"):
                raise DeviceError("Bad gm address, must be ff")
        else:
            raise DeviceError(usage)
        if len(grpcode) == 4:
            grpcode = four2hex(grpcode, 2)
        codes.append(f"{housecode} {grpcode}".lower())
    record = ctx.define(f"FS20_{housecode.lower()}{btncode.lower()}", MODULE)
    record.internals.update(XMIT=housecode.lower(), BTN=btncode.lower(), CODE=tuple(codes), DEF=" ".join(words))
    return record


def _follow_timer(state: str) -> Any:
    def run(record: DeviceRecord, now: float) -> list[tuple[str, Any]]:
        update = ReadingsUpdate(record, now)
        update.bulk("state", state)
        record.internals.pop("TIMED_OnOff", None)
        return update.values

    return run


def _follow(ctx: DeviceContext, record: DeviceRecord, new_state: str, duration: float, command: str) -> None:
    now = ctx.clock()
    ctx.add_timer(record, "follow", now + duration, _follow_timer(new_state))
    record.internals["TIMED_OnOff"] = {"START": now, "DURATION": duration, "CMD": command}


def _cancel_follow(ctx: DeviceContext, record: DeviceRecord) -> None:
    ctx.timers.pop((record.device_id, "follow"), None)
    record.internals.pop("TIMED_OnOff", None)


# Perl: FS20_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    dmsg = msg.dmsg
    dev, btn, cde = dmsg[16:20], dmsg[20:22], dmsg[24:26].lower()
    dur: float = 0
    cx = int(cde, 16) if cde else 0
    if cx & 0x20:  # Timed command
        value = int(dmsg[26:28] or "0", 16)
        dur = (2 ** ((value & 0xF0) // 16)) * (value & 0xF) * 0.25
        cde = f"{cx & ~0x20:02x}"
    state = CODES.get(cde, f"unknown_{cde}")
    if dur:
        state += f" {num(dur):g}"
    found = _devices(ctx, f"{dev} {btn}")
    if not found:
        if dev == "0001" and btn == "00" and cde == "00":  # FHZ initialization
            return []
        define(ctx, [dev, btn])
        found = _devices(ctx, f"{dev} {btn}")
    now = ctx.clock()
    result = []
    for record in found:
        if record.ignored:
            return []  # Perl: "Little strange."
        update = ReadingsUpdate(record, now)
        update.bulk("state", state)
        _cancel_follow(ctx, record)
        follow = re.match(r"(on|off).*-for-timer", state)
        if follow and dur and record.attr("follow-on-for-timer"):
            _follow(ctx, record, "off" if follow.group(1) == "on" else "on", dur, state)
        elif state == "on" and record.attr("follow-on-timer"):
            _follow(ctx, record, "off", num(record.attr("follow-on-timer")), state)
        result.append(device_message(msg, record, str(record.attr("model", MODULE)), update.values))
    return result


def commands(record: DeviceRecord) -> list[str]:
    """Perl: the set list of FS20_Set: none for senders, the simple list or all codes + dim."""
    kind = MODELS.get(str(record.attr("model", "")))
    if kind == "sender":
        return []
    if kind == "simple":
        return list(SIMPLE)
    return [*sorted(C2B), "dim"]


# Perl: FS20_Set
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    if cmd in READONLY:
        raise DeviceError(f"Readonly value {cmd}")
    a = [cmd, *args]
    if len(a) > 1 and a[0] == "dim":
        a = ["off" if a[1] == "0" else f"dim{int(num(a[1])):02d}%", *a[2:]]
    c = C2B.get(a[0])
    if c is None or a[0] not in commands(record):
        raise DeviceError(f"Unknown argument {a[0]}, choose one of {' '.join(commands(record))}")
    if len(a) > 2:
        raise DeviceError(f"{a[0]}: too many arguments (FHEM's SetExtensions are not ported)")
    duration: float | None = None
    if len(a) == 2:  # Timed command
        if not re.fullmatch(r"\d*\.?\d+", a[1]):
            raise DeviceError("Bad time spec")
        wanted = float(a[1])
        code = f"{int(c, 16) | 0x20:02X}"
        for i in range(13):
            for j in range(16):
                val = (2**i) * j * 0.25
                if val >= wanted:
                    duration = val
                    code += f"{i:x}{j:x}"
                    break
            if duration is not None:
                break
        if duration is None:
            raise DeviceError("Specified timeout too large, max is 15360")
        c = code
    state = " ".join(a)
    write = Write("04", f"010101{record.internals['XMIT']}{record.internals['BTN']}{c}")
    now = ctx.clock()
    messages = []
    for lh in _devices(ctx, f"{record.internals['XMIT']} {record.internals['BTN']}"):
        _follow_set(ctx, lh, a, duration)
        update = ReadingsUpdate(lh, now)
        update.bulk("state", state)
        messages.append(device_message(_SET_MSG, lh, str(lh.attr("model", MODULE)), update.values))
    main = next(m for m in messages if m.device_id == record.device_id)
    return SetResult((write,), main, tuple(m for m in messages if m is not main))


# Perl: FS20_Follow
def _follow_set(ctx: DeviceContext, record: DeviceRecord, a: list[str], duration: float | None) -> None:
    _cancel_follow(ctx, record)
    on_time = record.attr("follow-on-timer")
    new_state = ""
    value: float = duration or 0
    follow = re.match(r"(on|off).*-for-timer", a[0])
    if (a[0] == "on" or "dim" in a[0]) and len(a) == 1 and on_time:
        new_state, value = "off", num(on_time)
    elif follow and len(a) == 2 and record.attr("follow-on-for-timer"):
        new_state = "off" if follow.group(1) == "on" else "on"
    if new_state:
        _follow(ctx, record, new_state, value, a[0])


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


register(MODULE, parse, match=r"^81..(04|0c)..0101a001", define=define, set_=set_, commands=commands)
