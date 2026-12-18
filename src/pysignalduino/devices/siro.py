"""Siro shutters and blinds (P72): own implementation, not a port.

FHEM's 98_Siro.pm (Dr.Smag, Byte09) is not in the FHEM repository and has no
published license, so this module is written anew from the protocol: 28 bit
ID, 4 bit channel (0 = all channels of the ID) and the command byte, as
Dooya (P16). The high nibble of the command byte is the command (1 up, 3
down, 5 stop, C prog); newer remotes send another low nibble.

The device is ``Siro_<ID><channel>`` (8 hex digits, as FHEM's DEF). The
readings differ from FHEM's Siro module: ``state`` (open, closed, a position or
the command), ``pct`` (0 = open .. 100 = closed), ``motor`` (up, down, stop)
and ``received``. With ``time_to_close`` and ``time_to_open`` (seconds) the
position follows the drive time and ``set pct`` drives to a position (stop
after the time). ``fav`` sends stop ``SignalLongStopRepeats`` times (default
15), which moves the motor to its favourite position.
"""

from __future__ import annotations

import re
from typing import Any

from .._perl import num
from ..parser import DecodedMessage
from . import Cover, DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "Siro"

COMMANDS = {"1": "up", "3": "down", "5": "stop", "C": "prog"}
SEND_CODES = {"up": "11", "down": "33", "stop": "55", "prog": "CC"}
ALIASES = {"off": "up", "open": "up", "on": "down", "close": "down"}
SET_COMMANDS = ("up", "down", "stop", "prog", "fav", "pct", "open", "close", "on", "off")


def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if not words or not re.fullmatch(r"[a-fA-F0-9]{8}", words[0]):
        raise DeviceError("wrong syntax: define <name> Siro <ID (7 hex digits)><channel (1 hex digit)>")
    code = words[0].upper()
    record = ctx.define(f"Siro_{code}", MODULE)
    record.internals.update(DEF=code, CODE=code, ID=code[:7], CHANNEL=code[7])
    return record


def _times(record: DeviceRecord) -> tuple[float, float] | None:
    close, open_ = num(record.attr("time_to_close", 0)), num(record.attr("time_to_open", 0))
    return (close, open_) if close > 0 and open_ > 0 else None


def _current(ctx: DeviceContext, record: DeviceRecord) -> float:
    """The position now: the last one plus what the motor did since it started."""
    pos = num(record.reading("pct", 0))
    motor = str(record.reading("motor", "stop"))
    times = _times(record)
    start = record.internals.get("start")
    if times is None or start is None or motor == "stop":
        return pos
    elapsed = ctx.clock() - num(start)
    if motor == "down":
        return min(100.0, pos + elapsed * 100 / times[0])
    return max(0.0, pos - elapsed * 100 / times[1])


def _state(pct: float) -> Any:
    value = round(pct)
    return "open" if value == 0 else "closed" if value == 100 else value


def _move(
    ctx: DeviceContext, record: DeviceRecord, update: ReadingsUpdate, direction: str, target: float | None
) -> None:
    """Note the start of a move and when it ends (end position or the target of set pct)."""
    pos = _current(ctx, record)
    update.bulk("pct", round(pos))
    record.internals["start"] = ctx.clock()
    ctx.timers.pop((record.device_id, "stop"), None)
    ctx.timers.pop((record.device_id, "end"), None)
    if direction == "stop":
        update.bulk("motor", "stop")
        update.bulk("state", _state(pos))
        record.internals.pop("start", None)
        return
    update.bulk("motor", direction)
    update.bulk("state", direction)
    times = _times(record)
    if times is None:
        update.bulk("pct", 100 if direction == "down" else 0)
        update.bulk("state", "closed" if direction == "down" else "open")
        update.bulk("motor", "stop")
        record.internals.pop("start", None)
        return
    end = 100.0 if direction == "down" else 0.0
    if target is not None:
        end = target
    duration = abs(end - pos) * (times[0] if direction == "down" else times[1]) / 100
    name = "end" if target is None or target in (0, 100) else "stop"
    ctx.add_timer(record, name, ctx.clock() + duration, lambda r, now: _arrived(ctx, r, end, name == "stop"))


def _arrived(ctx: DeviceContext, record: DeviceRecord, pos: float, send_stop: bool) -> list[tuple[str, Any]]:
    if send_stop:
        ctx.outbox.append((record.device_id, _write(record, "stop")))
    record.internals.pop("start", None)
    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("pct", round(pos))
    update.bulk("motor", "stop")
    update.bulk("state", _state(pos))
    return update.values


def _write(record: DeviceRecord, command: str, repeats: Any = None) -> Write:
    bits = f"{int(str(record.internals['ID']), 16):028b}{int(str(record.internals['CHANNEL']), 16):04b}"
    bits += f"{int(SEND_CODES[command], 16):08b}"
    count = repeats if repeats is not None else record.attr("SignalRepeats", "10")
    return Write("sendMsg", f"P72#{bits}#R{count}")


def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    cmd = ALIASES.get(cmd, cmd)
    if cmd not in SET_COMMANDS:
        raise DeviceError(f"Unknown argument {cmd}, choose one of {' '.join(commands(record))}")
    update = ReadingsUpdate(record, ctx.clock())
    if cmd == "pct":
        if not args or not re.fullmatch(r"\d{1,3}", args[0]) or int(args[0]) > 100:
            raise DeviceError("pct needs a value 0..100")
        if _times(record) is None:
            raise DeviceError("pct needs the attributes time_to_close and time_to_open")
        target = float(args[0])
        pos = _current(ctx, record)
        if target in (0, 100):
            cmd = "up" if target == 0 else "down"
        elif target == pos:
            return SetResult((), device_message(_SET_MSG, record, MODULE, []))
        else:
            direction = "down" if target > pos else "up"
            _move(ctx, record, update, direction, target)
            return SetResult((_write(record, direction),), device_message(_SET_MSG, record, MODULE, update.values))
    if cmd == "fav":
        _move(ctx, record, update, "stop", None)
        update.bulk("state", "fav")
        write = _write(record, "stop", record.attr("SignalLongStopRepeats", "15"))
        return SetResult((write,), device_message(_SET_MSG, record, MODULE, update.values))
    if cmd == "prog":
        update.bulk("state", "prog")
    else:
        _move(ctx, record, update, cmd, None)
    return SetResult((_write(record, cmd),), device_message(_SET_MSG, record, MODULE, update.values))


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    raw = msg.dmsg.split("#")[1].upper()
    if not re.fullmatch(r"[0-9A-F]{10}", raw):
        return []
    code, command = raw[:8], COMMANDS.get(raw[8])
    record = ctx.get(f"Siro_{code}")
    if record is None:
        record = define(ctx, [code])
    if record.ignored:
        return []
    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("received", raw[8:10])
    if command in ("up", "down", "stop"):
        _move(ctx, record, update, command, None)
    elif command is not None:
        update.bulk("state", command)
    found = [device_message(msg, record, MODULE, update.values)]
    if raw[7] == "0" and command in ("up", "down", "stop"):  # channel 0: all channels of the ID
        for other in [d for d in ctx.devices.values() if d.module == MODULE and d is not record]:
            if str(other.internals.get("ID")) == raw[:7]:
                other_update = ReadingsUpdate(other, ctx.clock())
                _move(ctx, other, other_update, command, None)
                found.append(device_message(msg, other, MODULE, other_update.values))
    return found


def commands(record: DeviceRecord) -> list[str]:
    found = ["up", "down", "stop", "fav", "prog"]
    if _times(record) is not None:
        found.append("pct")
    return found


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


def _closed(record: DeviceRecord) -> int | None:
    value = record.reading("pct")
    return None if value is None else int(num(value))


def _moving(record: DeviceRecord) -> str | None:
    return {"up": "opening", "down": "closing"}.get(str(record.reading("motor", "stop")))


def _position(record: DeviceRecord, percent: int) -> list[str] | None:
    return ["pct", str(percent)] if _times(record) is not None else None


register(
    MODULE,
    parse,
    match=r"^P72#[A-Fa-f0-9]+",
    autocreate={r"Siro.*": "2:30"},
    define=define,
    set_=set_,
    commands=commands,
    cover=Cover("up", "down", "stop", _closed, _position, _moving),
)
