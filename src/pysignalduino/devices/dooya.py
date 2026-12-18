"""Port of FHEM/98_Dooya.pm: Dooya, Rohrmotor24 and other tubular motors (P16).

The position logic (drive times) is shared with SOMFY in :mod:`._drive`. A
received command sets the position as FHEM's ``set <name> virtual <cmd>``.
"""

from __future__ import annotations

import re

from .._perl import bin_str, num, oct_
from ..parser import DecodedMessage
from . import Cover, DeviceError, DeviceMessage, SetResult, Write, device_message, register
from . import _drive as drive_mod
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "Dooya"

CODES = {"01010101": "stop", "00010001": "off", "00110011": "on", "11001100": "prog"}
C2B = {v: k for k, v in CODES.items()}
SETS = {"off": "noArg", "on": "noArg", "down": "noArg", "stop": "noArg", "prog": "noArg", "pos": "slider,0,10,100"}
SEND_COMMANDS = {"off": "off", "open": "off", "on": "on", "close": "on", "prog": "prog", "stop": "stop"}
POSITIONS = {"moving": 50, "open": 0, "off": 0, "down": 150, "closed": 200, "on": 200}


# Perl: Dooya_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if not words:
        raise DeviceError("wrong syntax: define <name> Dooya id ")
    ident, _, channel = words[0].partition("_")
    if not re.fullmatch(r"[0-1]{28}", ident):
        raise DeviceError("Define: wrong address format: specify a 28 binaer id value ")
    code = words[0].upper()
    record = ctx.define(f"Dooya_{code}", MODULE)
    record.internals.update(DEF=words[0], ID=ident.upper(), CHANNEL=channel, CODE=code)
    record.internals.setdefault("move", "stop")
    return record


# Perl: Dooya_SendCommand
def send_command(ctx: DeviceContext, record: DeviceRecord, args: list[str]) -> list[Write]:
    command = C2B.get(args[0])
    if command is None:
        raise DeviceError(f"Unknown argument {args[0]}, choose one of {' '.join(sorted(C2B))}")
    repeats = record.attr("SignalRepeats", "10")
    chan = record.attr("channel")
    if chan is None:
        chan = record.internals.get("CHANNEL")
    channel = f"{int(num(chan)):04b}"
    return [Write("sendMsg", f"P16#{str(record.internals['ID']).upper()}{channel}{command}#R{repeats}")]


DRIVE = drive_mod.Drive(MODULE, send_command, SEND_COMMANDS, send_unknown_moves=False, positions=POSITIONS)


def _allowed(cmd: str) -> bool:
    return cmd in SETS


def _choices() -> str:
    return " ".join(f"{k}:{v}" for k, v in sorted(SETS.items()))


# Perl: Dooya_Set
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    words = [cmd, *args]
    if re.search("(virtual|send)", cmd.lower()):
        mode, words = cmd, args
    else:
        mode = "send"
    writes, values = drive_mod.internal_set(DRIVE, ctx, record, mode, words, _allowed, _choices)
    return SetResult(tuple(writes), device_message(_SET_MSG, record, MODULE, values))


def check_attr(record: DeviceRecord, name: str, value: str) -> dict[str, str]:
    """Perl: Dooya_Attr (the drive times)."""
    return drive_mod.check_timing_attr(record, name, value, MODULE)


# Perl: Dooya_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    raw = msg.dmsg.split("#")[1]
    bits = bin_str(raw)
    ident = bits[:28]
    channel = oct_("0b" + bits[28:32])
    cmd = bits[32:36]
    new_state = CODES.get(cmd + cmd)
    code = f"{ident}_{channel}"
    record = ctx.get(f"Dooya_{code}")
    if record is None:  # FHEM: UNDEFINED -> autocreate (fails for a short message)
        try:
            record = define(ctx, [code])
        except DeviceError:
            return []
    if record.ignored:
        return []
    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("parsestate", new_state)
    values = list(update.values)
    if new_state is not None:
        _, set_values = drive_mod.internal_set(DRIVE, ctx, record, "virtual", [new_state], _allowed, _choices)
        values = [*values, *set_values]
    return [device_message(msg, record, MODULE, values)]


def commands(record: DeviceRecord) -> list[str]:
    return sorted(SETS)


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


def _position(record: DeviceRecord, percent: int) -> list[str] | None:
    if drive_mod.timing_values(record) is None:
        return None
    if percent >= 100:
        return ["on"]
    if percent <= 0:
        return ["off"]
    return ["pos", str(min(100, drive_mod.pos_for_closed_percent(record, percent)))]


def _moving(record: DeviceRecord) -> str | None:
    if record.internals.get("updateState") is None:
        return None
    return {"on": "closing", "off": "opening"}.get(str(record.internals.get("move")))


register(
    MODULE,
    parse,
    match=r"^P16#[A-Fa-f0-9]+",
    autocreate={r"Dooya.*": "2:10"},
    define=define,
    set_=set_,
    commands=commands,
    cover=Cover("off", "on", "stop", lambda r: drive_mod.closed_percent(r, POSITIONS), _position, _moving),
    attr=check_attr,
)
