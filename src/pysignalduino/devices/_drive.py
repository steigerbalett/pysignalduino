"""The position logic of 10_SOMFY.pm and 98_Dooya.pm: position by drive time.

Both FHEM modules carry the same code (Dooya took it from SOMFY):
``<X>_InternalSet``, ``<X>_TimedUpdate``, ``<X>_UpdateState``,
``<X>_CalcCurrentPos``, ``<X>_getTimingValues``. It lives here once, with the
differences of the two modules as :class:`Drive` flags.

Positions as in FHEM: 0 = open, 100 = down (blind down, slats open),
200 = closed. When ``drive-down-time-to-close`` equals ``drive-down-time-to-100``
(awnings) 100 is closed. The internals of the device hash (``move``,
``updateState``, ``starttime``, ``runningtime``, ``runningcmd``) are kept in
``record.internals``; ``InternalTimer`` is a context timer that runs every 3 s
while the cover moves. The stop command of a timed move goes to
``ctx.outbox`` (see :func:`pysignalduino.devices.take_writes`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .._perl import num
from . import DeviceError, Write
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

POS_ACCURACY = 2
UPDATE_FREQ = 3

POSITIONS = {"moving": 50, "go-my": 50, "open": 0, "off": 0, "down": 150, "closed": 200, "on": 200}
TRANSLATIONS = {"0": "open", "150": "down", "200": "closed"}
TRANSLATIONS_100_TO_0 = {"100": "open", "10": "down", "0": "closed"}

# Perl: <X>_SendCommand(hash, move args) -> the writes
Sender = Callable[[DeviceContext, DeviceRecord, list[str]], list[Write]]


@dataclass(frozen=True)
class Drive:
    """What differs between SOMFY and Dooya."""

    module: str
    sender: Sender
    # Perl: %sendCommands (Dooya: unknown moves are not sent) / %somfy_sendCommands (else the move itself)
    send_commands: dict[str, str]
    send_unknown_moves: bool
    positions: dict[str, int] = field(default_factory=lambda: dict(POSITIONS))
    somfy: bool = False  # positionInverse, finalPosReading, manual, go-my, switches, pos 0..200


def _fmt_d(value: float) -> int:
    """Perl: sprintf("%d", ...)."""
    return int(value)


# Perl: <X>_Runden
def runden(value: float) -> int:
    if 105 < value < 195:
        return 150
    return _fmt_d(int((value + 5) / 10) * 10)


# Perl: <X>_RoundInternal
def round_internal(value: float) -> int:
    return _fmt_d((value + POS_ACCURACY / 2) / POS_ACCURACY) * POS_ACCURACY


# Perl: SOMFY_Translate / Dooya_Translate
def translate(value: int, table: dict[str, str] = TRANSLATIONS) -> str | int:
    return table.get(str(value), value)


# Perl: SOMFY_ConvertFrom100To0
def convert_from_100_to_0(value: Any) -> Any:
    if value is None or str(value) == "" or str(value) in ("on", "off"):
        return value
    v = min(100, max(0, num(value)))
    return 200 - v * 10.0 if v < 10 else (100 - v) * 10.0 / 9


# Perl: SOMFY_ConvertTo100To0
def convert_to_100_to_0(value: Any) -> Any:
    if value is None or str(value) == "":
        return value
    v = min(200, max(0, num(value)))
    return (200 - v) / 10.0 if v > 100 else 100 - (9 * v / 10.0)


# Perl: <X>_getTimingValues
def timing_values(record: DeviceRecord) -> tuple[float, float, float, float] | None:
    values = [record.attr(name) for name in TIMING_ATTRS]
    if any(v is None for v in values):
        return None
    down100, downclose, upopen, up100 = (num(v) for v in values)
    if downclose < 0 or down100 < 0 or upopen < 0 or up100 < 0:
        return None
    if downclose < down100:
        return None
    if downclose == down100:
        up100 = 0
    if upopen <= up100 or upopen < 1 or downclose < 1:
        return None
    return down100, downclose, upopen, up100


TIMING_ATTRS = ("drive-down-time-to-100", "drive-down-time-to-close", "drive-up-time-to-open", "drive-up-time-to-100")


# Perl: <X>_Attr for the drive-* attributes (checks the value, adjusts the other times)
def check_timing_attr(record: DeviceRecord, name: str, value: str, module: str) -> dict[str, str]:
    """Returns the attributes to set (the given one plus the ones FHEM adjusts)."""
    v = num(value)
    if name == "drive-up-time-to-100":
        if v < 0 or v > 100:
            raise DeviceError(f"{module}_attr: value must be >=0 and <= 100")
    elif name.startswith("drive-") and (v <= 0 or v > 100):
        raise DeviceError(f"{module}_attr: value must be >0 and <= 100")
    result = {name: value}
    attrs = record.attributes
    if name == "drive-down-time-to-100":
        if "drive-down-time-to-close" not in attrs or num(attrs["drive-down-time-to-close"]) < v:
            result["drive-down-time-to-close"] = value
    elif name == "drive-down-time-to-close":
        if "drive-down-time-to-100" not in attrs or num(attrs["drive-down-time-to-100"]) > v:
            result["drive-down-time-to-100"] = value
    elif name == "drive-up-time-to-100":
        if module == "SOMFY" and ("drive-up-time-to-open" not in attrs or num(attrs["drive-up-time-to-open"]) < v):
            result["drive-up-time-to-open"] = value
    elif name == "drive-up-time-to-open" and (
        "drive-up-time-to-100" not in attrs or num(attrs["drive-up-time-to-100"]) > v
    ):
        result["drive-up-time-to-100"] = "0"
    return result


# Perl: <X>_CalcCurrentPos
def calc_current_pos(drive: Drive, record: DeviceRecord, move: str, pos: float, dt: float) -> float:
    timings = timing_values(record)
    if timings is None:
        return drive.positions["moving"]  # no timings set so just assume it is always moving
    down100, downclose, upopen, up100 = timings
    new_pos = pos
    if downclose == down100 and up100 == 0:
        pos = min(100, pos)
        if move == "on":
            new_pos = min(100, pos)
            if pos < 100:
                rem_time = (100 - pos) * down100 / 100
                if rem_time > dt:
                    new_pos = pos + (dt * 100 / down100)
        elif move == "off":
            new_pos = max(0, pos)
            if pos > 0:
                new_pos = max(0, pos - dt * 100 / upopen)
    elif move == "on":
        if pos >= 100:
            new_pos = min(200, pos + dt * 100 / (downclose - down100))
        else:
            rem_time = (100 - pos) * down100 / 100
            if rem_time > dt:
                new_pos = pos + (dt * 100 / down100)
            else:
                new_pos = 100 + ((dt - rem_time) * 100 / (downclose - down100))
    elif move == "off":
        if pos <= 100:
            new_pos = max(0, pos - dt * 100 / (upopen - up100))
        else:
            rem_time = (pos - 100) * up100 / 100
            if rem_time > dt:
                new_pos = pos - (dt * 100 / up100)
            else:
                new_pos = 100 - ((dt - rem_time) * 100 / (upopen - up100))
    return new_pos


# Perl: <X>_UpdateStartTime
def update_start_time(ctx: DeviceContext, record: DeviceRecord) -> float:
    now = ctx.clock()
    before = record.internals.get("starttime", 0)
    record.internals["starttime"] = now
    return float(f"{now - before:.2f}")


def _special_reading(record: DeviceRecord, attr: str) -> str | None:
    name = record.attr(attr)
    if name is None or name in ("", "state", "position", "exact"):
        return None
    return str(name)


# Perl: <X>_UpdateState
def update_state(
    drive: Drive,
    record: DeviceRecord,
    update: ReadingsUpdate,
    new_state: Any,
    move: str,
    update_state_value: Any,
    is_final: bool = False,
) -> None:
    addtl = _special_reading(record, "additionalPosReading")
    final = _special_reading(record, "finalPosReading") if drive.somfy else None
    new_exact = new_state
    if str(new_state) in drive.positions:
        update.bulk("state", new_state)
        record.internals["STATE"] = new_state
        new_exact = drive.positions[str(new_state)]
        update.bulk("position", new_exact)
        if addtl:
            update.bulk(addtl, new_exact)
        if not drive.somfy:
            new_exact = new_state  # Dooya: exact keeps the text ("closed")
    else:
        if drive.somfy and str(record.attr("positionInverse", "0")) not in ("0", ""):
            new_state = convert_to_100_to_0(new_state)
            new_exact = new_state
            rounded = runden(num(new_state))
            state_trans = translate(rounded, TRANSLATIONS_100_TO_0)
        else:
            rounded = runden(num(new_state))
            state_trans = translate(rounded)
        update.bulk("state", state_trans)
        record.internals["STATE"] = state_trans
        update.bulk("position", rounded)
        if addtl and not drive.somfy:
            update.bulk(addtl, rounded)
    update.bulk("exact", new_exact)
    if final and is_final:
        update.bulk(final, new_exact)
    if update_state_value is not None:
        record.internals["updateState"] = update_state_value
    else:
        record.internals.pop("updateState", None)
    record.internals["move"] = move


def _send(drive: Drive, ctx: DeviceContext, record: DeviceRecord, move: str, args: list[str]) -> list[Write]:
    cmd = drive.send_commands.get(move)
    if cmd is None:
        if not drive.send_unknown_moves:
            return []  # Dooya: "Error - unknown move for sendCommands"
        cmd = move
    return drive.sender(ctx, record, [cmd, *args[1:]])


def _timer(drive: Drive, ctx: DeviceContext, record: DeviceRecord, runtime: float) -> None:
    ctx.add_timer(record, "drive", ctx.clock() + min(runtime, UPDATE_FREQ), lambda r, now: timed_update(drive, ctx, r))


# Perl: <X>_TimedUpdate
def timed_update(drive: Drive, ctx: DeviceContext, record: DeviceRecord) -> list[tuple[str, Any]]:
    if drive.somfy and str(record.attr("disable", "0")) not in ("0", ""):
        return []
    pos = num(record.reading("exact"))
    if drive.somfy and str(record.attr("positionInverse", "0")) not in ("0", ""):
        pos = num(convert_from_100_to_0(pos))
    nowt = ctx.clock()
    dt = update_start_time(ctx, record)
    pos = calc_current_pos(drive, record, str(record.internals.get("move", "stop")), pos, dt)
    update = ReadingsUpdate(record, ctx.clock())
    record.internals["runningtime"] = num(record.internals.get("runningtime", 0)) - dt
    if record.internals["runningtime"] <= 0.1:
        if record.internals.get("runningcmd") is not None:
            for write in drive.sender(ctx, record, [str(record.internals["runningcmd"])]):
                ctx.outbox.append((record.device_id, write))
        update_state(drive, record, update, record.internals.get("updateState"), "stop", None, True)
        for key in ("starttime", "runningtime", "runningcmd"):
            record.internals.pop(key, None)
    else:
        utime = min(num(record.internals["runningtime"]), UPDATE_FREQ)
        update_state(drive, record, update, pos, str(record.internals.get("move")), record.internals.get("updateState"))
        when = max(nowt + utime - 0.01, ctx.clock() + 0.1)
        ctx.add_timer(record, "drive", when, lambda r, now: timed_update(drive, ctx, r))
    return update.values


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


# Perl: SOMFY_InternalSet / Dooya_InternalSet
def internal_set(
    drive: Drive,
    ctx: DeviceContext,
    record: DeviceRecord,
    mode: str,
    args: list[str],
    allowed: Callable[[str], bool],
    choices: Callable[[], str],
    is_switch: bool = False,
) -> tuple[list[Write], list[tuple[str, Any]]]:
    """``set <name> [virtual|send] <cmd> <arg>``: the writes and the readings it updated."""
    prefix = f"{drive.module}_set"
    if mode not in ("virtual", "send"):
        raise DeviceError(f"{drive.module}_InternalSet: mode must be virtual or send: {mode} ")
    if not args:
        raise DeviceError(f"{prefix}: No set value specified")
    cmd = args[0].lower()
    if drive.somfy:
        if cmd.isdigit() and len(cmd) <= 3:
            args = ["pos", cmd]
            cmd = "pos"
    elif any(c.isdigit() for c in cmd) and _has_3_digits(cmd):
        args = [*args[:-1], "pos", cmd]  # Perl: pop @args; push pos, cmd
        cmd = "pos"
    if not allowed(cmd):
        raise DeviceError(f"{prefix}: Unknown argument {cmd}, choose one of {choices()}")
    arg1: Any = args[1] if len(args) >= 2 else ""
    if cmd in ("on-for-timer", "off-for-timer") and len(args) == 2 and not _is_time(str(arg1)):
        raise DeviceError(f"{prefix}: Bad time spec")
    if is_switch and "on" not in cmd and "off" not in cmd:
        raise DeviceError(f"{prefix}: Switch: only on/off supported")

    timings = timing_values(record)
    state = record.internals.get("STATE", record.reading("state", "???"))
    pos: Any = record.reading("exact")
    if pos is None:
        pos = record.reading("position")
    inverse = drive.somfy and str(record.attr("positionInverse", "0")) not in ("0", "")
    if inverse:
        if cmd in ("pos", "manual"):
            arg1 = convert_from_100_to_0(arg1)
        pos = convert_from_100_to_0(pos)

    if drive.somfy and cmd == "manual":
        mode = "virtual"
        if str(arg1) not in ("on", "off", "200", "150") and not _re_full(r"[1-9]?0", str(arg1)):
            raise DeviceError(f"{prefix}: {arg1} must be between 0 and 100 or on/off for manual ")
        arg1 = 200 if arg1 == "on" else 0 if arg1 == "off" else arg1
    elif cmd in ("pos", "position"):
        limit = 200 if drive.somfy else 100
        if num(arg1) < 0 or num(arg1) > limit:
            raise DeviceError(f"{prefix}: {arg1} must be between 0 and 100 for pos")
        if timings is None:
            raise DeviceError(f"{prefix}: Please set attr drive-down-time-to-100, drive-down-time-to-close, etc")
        cmd = "pos"
        if drive.somfy:  # avoid my-pos being used since stop signal is sent after automatic stop
            if num(arg1) == 200:
                cmd = "on"
            if num(arg1) == 0:
                cmd = "off"

    drivetime: float = 0
    updatetime: float = 0
    move = cmd
    new_state: Any = None
    upd: Any = None

    if pos is None:
        if str(state) in drive.positions:
            pos = drive.positions[str(state)]
        else:
            pos = state if (not drive.somfy or state != "???") else 0
        pos = _fmt_d(num(pos))
    pos = num(pos)

    if record.internals.get("updateState") is not None:  # timer is running: stop it, update pos
        ctx.timers.pop((record.device_id, "drive"), None)
        pos = calc_current_pos(drive, record, str(record.internals.get("move")), pos, update_start_time(ctx, record))
        for key in ("starttime", "updateState", "runningtime", "runningcmd"):
            record.internals.pop(key, None)

    pos_rounded = round_internal(pos)
    a1 = num(arg1)

    if is_switch:
        if cmd == "on":
            new_state = "closed"
        elif cmd == "off":
            new_state = "open"
    elif timings is None:
        if cmd == "on":
            new_state = "closed"
        elif cmd == "off":
            new_state = "open"
        elif cmd in ("on-for-timer", "off-for-timer"):
            move = cmd[: cmd.index("-")]
            new_state = "moving"
            drivetime = a1
            if drivetime == 0:
                move = "stop"
            else:
                upd = "moving"
        elif drive.somfy and "go-my" in cmd:
            move = "stop"
            new_state = "go-my"
        elif "stop" in cmd:
            move = "stop"
            new_state = state
        elif drive.somfy and "manual" in cmd:
            new_state = arg1
        else:
            new_state = state
    else:
        down100, downclose, upopen, up100 = timings
        new_state = pos_rounded
        if cmd == "on":
            if pos_rounded == 200:
                pass
            elif pos_rounded >= 100:
                updatetime = (downclose - down100) * ((200 - pos) / 100)
                upd = 200
            else:
                updatetime = (downclose - down100) + down100 * ((100 - pos) / 100)
                upd = 200
        elif cmd == "off":
            if pos_rounded == 0:
                pass
            elif pos_rounded <= 100:
                updatetime = (upopen - up100) * (pos / 100)
                upd = 0
            else:
                updatetime = (upopen - up100) + up100 * ((pos - 100) / 100)
                upd = 0
        elif cmd == "pos":
            if pos < a1:
                move = "on"
                drivetime = down100 * ((a1 - pos) / 100)
                upd = arg1
            elif pos >= a1 and pos_rounded <= 100:
                move = "off"
                drivetime = (upopen - up100) * ((pos - a1) / 100)
                if drivetime == 0:
                    move = "none"  # avoid sending stop to move to my-pos
                else:
                    upd = arg1
            elif pos > 100:
                move = "off"
                drivetime = (upopen - up100) * ((100 - a1) / 100) + up100 * ((pos - 100) / 100)
                upd = arg1
        elif "stop" in cmd or (drive.somfy and "go-my" in cmd):
            move = "stop"
        elif cmd in ("off-for-timer", "on-for-timer"):
            move = cmd[: cmd.index("-")]
            drivetime = a1
            if drivetime == 0:
                move = "stop"
            else:
                upd = calc_current_pos(drive, record, move, pos, a1)
        elif drive.somfy and "manual" in cmd:
            new_state = arg1
        if downclose == down100 and up100 == 0:  # special case close is at 100 ("markisen")
            if upd is not None:
                upd = min(100, num(upd))
            new_state = min(100, num(new_state)) if drive.somfy else min(100, pos_rounded)

    is_final = updatetime != 0 or drivetime != 0 or move == "stop"
    update = ReadingsUpdate(record, ctx.clock())
    update_state(drive, record, update, new_state, move, upd, is_final)

    writes: list[Write] = []
    if mode != "virtual":
        if move != "none":
            writes = _send(drive, ctx, record, move, [move, *args[1:]])
    else:
        if updatetime == 0:
            updatetime = drivetime
        drivetime = 0

    update_start_time(ctx, record)
    record.internals["runningtime"] = 0
    if drivetime > 0:
        record.internals["runningcmd"] = "stop"
        record.internals["runningtime"] = drivetime
    elif updatetime > 0:
        record.internals["runningtime"] = updatetime
    if num(record.internals["runningtime"]) > 0:
        _timer(drive, ctx, record, num(record.internals["runningtime"]))
    else:
        record.internals.pop("runningtime", None)
        record.internals.pop("starttime", None)
    return writes, update.values


def _has_3_digits(text: str) -> bool:
    """Perl: ``$cmd =~ m/\\d{1,3}/`` (any digit)."""
    return any(c.isdigit() for c in text)


def _is_time(text: str) -> bool:
    """Perl: ``m/^\\d*\\.?\\d+$/``."""
    return _re_full(r"\d*\.?\d+", text)


def _re_full(pattern: str, text: str) -> bool:
    return re.fullmatch(pattern, text) is not None


def closed_percent(record: DeviceRecord, positions: dict[str, int] = POSITIONS) -> int | None:
    """The position as percent closed (0 = open, 100 = closed) for a cover entity.

    FHEM's 0..200 scale (100 = down, slats open; 200 = closed) is halved; on
    awnings (close time = time to 100) 100 is closed.
    """
    exact = record.reading("exact")
    if exact is None:
        exact = record.reading("position")
    if exact is None:
        return None
    value = positions.get(str(exact), num(exact)) if not _is_number(str(exact)) else num(exact)
    if record.attr("positionInverse") not in (None, "0", ""):
        value = num(convert_from_100_to_0(value))
    timings = timing_values(record)
    if timings is not None and timings[0] == timings[1]:
        return max(0, min(100, math.floor(value + 0.5)))
    return max(0, min(100, math.floor(value / 2 + 0.5)))


def pos_for_closed_percent(record: DeviceRecord, percent: int) -> int:
    """The FHEM pos for a cover position given as percent closed (inverse of :func:`closed_percent`)."""
    timings = timing_values(record)
    value = percent if timings is not None and timings[0] == timings[1] else percent * 2
    if record.attr("positionInverse") not in (None, "0", ""):
        value = round(num(convert_to_100_to_0(value)))
    return int(value)
