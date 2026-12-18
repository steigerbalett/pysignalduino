"""Port of FHEM/10_SD_Rojaflex.pm: Rojaflex HSR-15 / HSTR-15 tubular motors and remotes (P109).

Readings as in FHEM: ``cpos`` (current position, 0 = open .. 100 = closed),
``tpos`` (target), ``pct``, ``motor``. Bidirectional motors report their
position; with ``bidirectional 0`` the target is taken at once. The timers of
``set pct`` (stop after the drive time) and ``set clearfav`` are context
timers; their writes go to ``ctx.outbox``.
"""

from __future__ import annotations

import re
from typing import Any

from .._perl import hex_, num
from ..parser import DecodedMessage
from . import Cover, DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "SD_Rojaflex"

CODES = {
    "0": "stop",
    "1": "up",
    "8": "down",
    "9": "savefav",
    "D": "gotofav",
    "E": "request",
    "x": "pct",
    "y": "clearfav",
}
REV_CODES = {v: k for k, v in CODES.items()}
SET_LIST = (
    "down:noArg stop:noArg up:noArg savefav:noArg gotofav:noArg clearfav:noArg pct:0,10,20,30,40,50,60,70,80,90,100"
)


def _inverse(record: DeviceRecord) -> bool:
    return str(record.attr("inversePosition", "0")) == "1"


def _bidirectional(record: DeviceRecord) -> bool:
    return str(record.attr("bidirectional", "1")) != "0"


# Perl: Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if not words:
        raise DeviceError("Define SD_Rojaflex wrong syntax: define <name> SD_Rojaflex housecode_channel")
    housecode, sep, channel = words[0].partition("_")
    if not sep:
        raise DeviceError("Define SD_Rojaflex wrong syntax, must be: housecode_channel")
    if not re.fullmatch(r"[a-fA-F0-9]{7}", housecode):
        raise DeviceError("Define SD_Rojaflex wrong housecode format: specify a 7 digit hex value [a-fA-F0-9]")
    if not re.fullmatch(r"[0-9]{1,2}", channel) or int(channel) > 15:
        raise DeviceError("Define SD_Rojaflex wrong channel format: specify a decimal value [0-15]")
    record = ctx.define(f"SD_Rojaflex_{words[0]}", MODULE)
    record.internals.update(DEF=words[0], CODE=words[0])
    return record


def check_attr(record: DeviceRecord, name: str, value: str) -> None:
    """Perl: Attr (value checks; switching inversePosition converts the readings in FHEM, here on the next update)."""
    if name == "repetition" and not re.fullmatch(r"[1-9]", value):
        raise DeviceError(f"{record.device_id}: Unallowed value {value} for the attribute repetition (must be 1 - 9)!")
    if name == "bidirectional" and not re.fullmatch(r"[0-1]", value):
        raise DeviceError(
            f"{record.device_id}: Unallowed value {value} for the attribute bidirectional (must be 0 - 1)!"
        )
    if name in ("timeToClose", "timeToOpen") and (not re.fullmatch(r"\d{1,3}", value) or int(value) < 1):
        raise DeviceError(f"{record.device_id}: Unallowed value {value} for the attribute {name} (must be 1 - 999)!")


def _others(ctx: DeviceContext, record: DeviceRecord, housecode: str) -> list[DeviceRecord]:
    """Perl: devspec2array("TYPE=SD_Rojaflex:FILTER=DEF=^$housecode(?!(_0$)).*$")."""
    pattern = re.compile(f"^{re.escape(housecode)}(?!(_0$)).*$")
    return [
        d
        for d in ctx.devices.values()
        if d.module == MODULE and pattern.match(str(d.internals.get("DEF", ""))) and d is not record
    ]


def _update_group(update: ReadingsUpdate, record: DeviceRecord, state: str, motor: str, tpos: Any, cpos: Any) -> None:
    update.bulk("state", state)
    if state not in ("clearfav", "gotofav"):
        update.bulk("motor", motor)
        update.bulk("tpos", tpos)
        if not _bidirectional(record):
            update.bulk("pct", cpos)
            update.bulk("cpos", cpos)


# Perl: Set
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    na = 1 + len(args)
    if cmd not in REV_CODES:
        raise DeviceError(f"{record.device_id}, invalid set command")
    if cmd == "pct" and (na < 2 or not re.fullmatch(r"\d+", args[0]) or int(args[0]) > 100):
        raise DeviceError(f"{record.device_id}, invalid parameter for command pct, must be 0-100")
    if str(record.attr("dummy", "0")) not in ("0", ""):
        raise DeviceError(f"Dummydevice {record.device_id}: will not set data")
    motor = record.reading("motor", "stop")
    cpos: Any = record.reading("cpos")
    tpos: Any = record.reading("tpos", 50)
    if cpos is None:
        cpos = tpos
    if _inverse(record):
        cpos, tpos = 100 - num(cpos), 100 - num(tpos)
    time_to_close = num(record.attr("timeToClose", 30))
    time_to_open = num(record.attr("timeToOpen", 30))

    if cmd == "pct":
        tpos = args[0]
        if _inverse(record):
            tpos = 100 - num(tpos)
        if str(tpos) == "0":
            cmd = "up"
        elif str(tpos) == "100":
            cmd = "down"
        if num(tpos) != num(cpos):
            if 0 < num(tpos) < 100:
                if num(tpos) > num(cpos):
                    cmd = "down"
                    duration = (num(tpos) - num(cpos)) * time_to_close / 100
                else:
                    cmd = "up"
                    duration = (num(cpos) - num(tpos)) * time_to_open / 100
                ctx.add_timer(record, "pctStop", ctx.clock() + duration, lambda r, now: _pct_stop(ctx, r))
        else:
            cmd = "stop"

    housecode, _, channel = str(record.internals["DEF"]).partition("_")
    msg = "P109#08" + housecode + f"{int(channel):X}"
    msg += "DA01D" if cmd == "clearfav" else REV_CODES[cmd] + "A01" + REV_CODES[cmd]
    msg += "A"
    total = sum(hex_(msg[i : i + 2]) for i in range(7, 20, 2)) & 0xFF
    msg += f"{total:02X}"
    writes = tuple(Write("sendMsg", msg) for _ in range(int(num(record.attr("repetition", 1)))))

    if cmd == "clearfav":
        record.internals["clearfavcount"] = 0
        ctx.add_timer(
            record, "clearfav", ctx.clock() + max(time_to_open, time_to_close), lambda r, now: _clearfav(ctx, r)
        )
    elif cmd == "down":
        if na == 1:
            tpos = "100"
        motor = "down" if str(cpos) != str(tpos) else "stop"
    elif cmd == "up":
        if na == 1:
            tpos = "0"
        motor = "up" if str(cpos) != str(tpos) else "stop"
    elif cmd in ("stop", "savefav"):
        motor = "stop"

    state = cmd
    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("state", state)
    if state not in ("clearfav", "gotofav"):
        if not _bidirectional(record):  # no position updates: jump to the final position
            cpos = tpos
            motor = "stop"
            if _inverse(record):
                cpos = 100 - num(cpos)
            update.bulk("pct", cpos)
            update.bulk("cpos", cpos)
        update.bulk("motor", motor)
        if _inverse(record):
            tpos = 100 - num(tpos)
        update.bulk("tpos", tpos)
    others = []
    if channel == "0":  # channel 0 sets all devices with the same housecode
        for other in _others(ctx, record, housecode):
            other_update = ReadingsUpdate(other, ctx.clock())
            _update_group(other_update, other, state, motor, tpos, cpos)
            others.append(device_message(_SET_MSG, other, MODULE, other_update.values))
    return SetResult(writes, device_message(_SET_MSG, record, MODULE, update.values), tuple(others))


def _timer_set(ctx: DeviceContext, record: DeviceRecord, cmd: str) -> list[tuple[str, Any]]:
    result = set_(ctx, record, cmd, [])
    for write in result.writes:
        ctx.outbox.append((record.device_id, write))
    return [(v.name, v.value) for v in result.message.values]


# Perl: SD_Rojaflex_pctStop
def _pct_stop(ctx: DeviceContext, record: DeviceRecord) -> list[tuple[str, Any]]:
    return _timer_set(ctx, record, "stop")


# Perl: SD_Rojaflex_clearfav
def _clearfav(ctx: DeviceContext, record: DeviceRecord) -> list[tuple[str, Any]]:
    record.internals["clearfavcount"] = int(record.internals.get("clearfavcount", 0)) + 1
    if record.internals["clearfavcount"] < 4:  # 3 mal stop senden
        values = _timer_set(ctx, record, "stop")
        ctx.add_timer(record, "clearfav", ctx.clock() + 1, lambda r, now: _clearfav(ctx, r))
        return values
    record.internals.pop("clearfavcount", None)
    return _timer_set(ctx, record, "savefav")


# Perl: Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    raw = msg.dmsg.split("#")[1]
    if len(raw) < 18:
        return []
    housecode = raw[2:9]
    channel = hex_(raw[9:10])
    code = f"{housecode}_{channel}"
    record = ctx.get(f"SD_Rojaflex_{code}")
    if record is None:  # FHEM: UNDEFINED -> autocreate
        record = define(ctx, [code])
    if record.ignored:
        return []
    state: Any = None
    cmd = raw[10:11]
    dev = raw[11:12]
    motor = record.reading("motor", "stop")
    cpos: Any = record.reading("cpos", 50)
    tpos: Any = record.reading("tpos", 50)
    if _inverse(record):
        cpos, tpos = 100 - num(cpos), 100 - num(tpos)
    if dev == "A":  # remote control
        state = CODES.get(cmd)
        if cmd == "8":
            tpos = "100"
            if not _bidirectional(record):
                cpos = tpos
            motor = "down" if str(cpos) != str(tpos) else "stop"
        elif cmd == "1":
            tpos = "0"
            if not _bidirectional(record):
                cpos = tpos
            motor = "up" if str(cpos) != str(tpos) else "stop"
        elif cmd in ("0", "9"):
            motor = "stop"
    elif dev == "5":  # tubular motor
        cpos = hex_(raw[12:14])
        state = "closed" if cpos == 100 else "open" if cpos == 0 else cpos
        if (cpos == 0 and motor == "up") or (cpos == 100 and motor == "down"):
            motor = "stop"
    if _inverse(record):
        cpos, tpos = 100 - num(cpos), 100 - num(tpos)
    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("state", state)
    if state not in ("clearfav", "gotofav", "request"):
        update.bulk("motor", motor)
        update.bulk("tpos", tpos)
        if not _bidirectional(record) or dev == "5":
            update.bulk("pct", cpos)
            update.bulk("cpos", cpos)
    found = [device_message(msg, record, MODULE, update.values)]
    if channel == 0 and state != "request":
        for other in _others(ctx, record, housecode):
            other_update = ReadingsUpdate(other, ctx.clock())
            _update_group(other_update, other, str(state), motor, tpos, cpos)
            found.append(device_message(msg, other, MODULE, other_update.values))
    return found


def commands(record: DeviceRecord) -> list[str]:
    return [item.split(":")[0] for item in SET_LIST.split()]


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


def _closed(record: DeviceRecord) -> int | None:
    value = record.reading("pct", record.reading("cpos"))
    if value is None:
        return None
    value = num(value)
    return int(100 - value if _inverse(record) else value)


def _moving(record: DeviceRecord) -> str | None:
    return {"up": "opening", "down": "closing"}.get(str(record.reading("motor", "stop")))


def _position(record: DeviceRecord, percent: int) -> list[str]:
    return ["pct", str(100 - percent if _inverse(record) else percent)]


register(
    MODULE,
    parse,
    match=r"^P109#[a-fA-F0-9]{18}",
    autocreate={r"SD_Rojaflex.*": "5:180"},
    define=define,
    set_=set_,
    commands=commands,
    cover=Cover("up", "down", "stop", _closed, _position, _moving),
    attr=check_attr,
)
