"""Port of FHEM/10_FS10.pm: ELV FS10 switches, dimmers and remotes (433 MHz).

The device id is FHEM's name ``FS10_<housecode>_<button>``. The follow timer
(``follow-on-for-timer`` + ``follow-on-timer``) is a context timer instead of an
FHEM ``at`` device. SetExtensions are not ported.
"""

from __future__ import annotations

import re
from typing import Any

from .._perl import bin_str, num, oct_
from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "FS10"

CODES = {0: "off_1", 2: "off_2", 1: "on_1", 3: "on_2", 8: "dimdown_1", 4: "dimdown_2", 9: "dimup_1", 5: "dimup_2"}
C2B = {v: k for k, v in CODES.items()}
MODELS = {
    "FS10_ST": "simple",
    "FS10_DI": "dimmer",
    "FS10_HD": "dimmer",
    "FS10_SA": "timer",
    "FS10_MS": "simple",
    "FS10_S4": "remote",
    "FS10_S8": "remote",
}


# Perl: nibble2dec
def nibble2dec(nibble: str) -> tuple[int, int]:
    dec = oct_("0b" + nibble[2:])
    parity = 1 + sum(int(c) for c in nibble[1:5])
    err = parity % 2
    if nibble[:1] == "0":  # das erste Bit muss 1 sein
        err += 1
    return err, dec


# Perl: dec2nibble
def dec2nibble(value: int) -> str:
    parity = 1
    result = ""
    for _ in range(3):
        bit = value % 2
        result = f"{bit}{result}"
        parity += bit
        value //= 2
    return f"{parity % 2}{result}1"  # paritybit . bin(num) . checkbit


# Perl: Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if not words:
        raise DeviceError("Define FS10 wrong syntax: define <name> FS10 housecode_button")
    housecode, sep, btncode = words[0].partition("_")
    if not sep:
        raise DeviceError("Define FS10 wrong syntax, must be: housecode_button")
    if not re.fullmatch(r"[1-8]", housecode):
        raise DeviceError("Define FS10 wrong housecode format: specify a 1 digit value [1-8]")
    if not re.fullmatch(r"[0-7]{2}", btncode):
        raise DeviceError("Define FS10 wrong button format: specify a 2 digit value [0-7]")
    record = ctx.define(f"FS10_{words[0]}", MODULE)
    record.internals.update(DEF=words[0], HC=housecode, BTN=btncode, CODE=words[0])
    return record


def check_attr(record: DeviceRecord, name: str, value: str) -> None:
    """Perl: FS10_Attr."""
    if name == "repetition":
        check_repetition(value)


def check_repetition(value: str) -> None:
    """Perl: Attr repetition."""
    if not re.fullmatch(r"[1-9]", value):
        raise DeviceError(f"Unallowed value {value} for the attribute repetition (must be 1 - 9)!")


def _follow(ctx: DeviceContext, record: DeviceRecord) -> None:
    """Perl: the follow timer of Set and Parse (setstate off after follow-on-timer seconds)."""
    ctx.timers.pop((record.device_id, "follow"), None)
    duration = num(record.attr("follow-on-timer", 0))
    if duration > 0:

        def run(device: DeviceRecord, now: float) -> list[tuple[str, Any]]:
            update = ReadingsUpdate(device, now)
            update.bulk("state", "off")
            return update.values

        ctx.add_timer(record, "follow", ctx.clock() + duration, run)


# Perl: Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    raw = msg.dmsg.split("#")[1]
    bits = bin_str(raw)
    start = bits.find("1")
    if start < 0 or start > 12:
        return []
    bits = bits[start:]
    if not 30 <= len(bits) <= 40:
        return []
    fields = [nibble2dec(bits[n : n + 5]) for n in range(0, 30, 5)]
    (e1, cde), (e2, ebenel), (e3, ebeneh), (_, unused), (e5, dev), (e6, rsum) = fields
    errors = e1 + e2 + e3 + e5 + e6 + (1 if unused != 0 else 0)
    if (10 - (cde + ebenel + ebeneh + unused + dev)) & 7 != rsum or errors > 0:
        return []
    state = re.sub(r"_[12]$", "", CODES.get(cde, f"unknown_{cde}"))
    device_code = f"{dev + 1}_{ebeneh}{ebenel}"
    record = next(
        (r for r in ctx.devices.values() if r.module == MODULE and r.internals.get("CODE") == device_code), None
    )
    if record is None:  # FHEM: UNDEFINED -> autocreate
        record = define(ctx, [device_code])
    if record.ignored:
        return []
    if state == "on" and str(record.attr("follow-on-for-timer", "0")) not in ("0", ""):
        _follow(ctx, record)
    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("state", state)
    return [device_message(msg, record, str(record.attr("model", MODULE)), update.values)]


def commands(record: DeviceRecord) -> list[str]:
    kind = MODELS.get(str(record.attr("model", "FS10_ST")))
    found = [] if kind == "remote" else ["off", "on"]
    if kind == "dimmer":
        found += ["dimup", "dimdown"]
    return found


# Perl: Set
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    if str(record.attr("dummy", "0")) not in ("0", ""):
        raise DeviceError(f"Dummydevice {record.device_id}: will not set data")
    if cmd not in commands(record):
        raise DeviceError(f"Unknown argument {cmd}, choose one of {' '.join(commands(record))}")
    btn = str(record.internals["BTN"])
    ebeneh, ebenel = int(btn[0]), int(btn[1])
    housecode = int(record.internals["HC"]) - 1
    repeats = int(num(record.attr("repetition", "0"))) + 1
    if record.attr("model") == "FS10_MS":
        repeats = 1
    repeats = min(repeats, 10)
    dimm = 0
    if args and "dim" in cmd:  # Anzahl dimup / dimdown
        dimm = int(num(args[0]))
        if not 1 <= dimm <= 10:
            raise DeviceError(f"FS10 set {record.device_id} {cmd} {dimm} - ERROR: dimm value too low or high (1-10)")
    writes = []
    newmsg = "P61#"
    for i in (1, 2):
        kc = C2B.get(f"{cmd}_{i}", 0) & 7
        newmsg += "0000000000001"  # 12 Bit Praeambel, 1 Pruefbit
        newmsg += dec2nibble(kc) + dec2nibble(ebenel) + dec2nibble(ebeneh) + "10001" + dec2nibble(housecode)
        newmsg += dec2nibble((10 - (kc + ebenel + ebeneh + housecode)) & 7)
        if dimm == 0:  # ein / aus
            if i == 1:
                newmsg += "PPP"
            else:
                newmsg += "#R1" if repeats == 1 else f"PPPPPP#R{repeats}"
        elif i == 1:  # dimmen, 1. Nachricht
            newmsg += "P" * 16
            if dimm >= 2:
                writes.append(Write("sendMsg", newmsg + "#R1"))
                newmsg = "P61#"
        else:
            newmsg += "#R1" if dimm == 1 else f"PPPPPP#R{dimm}"
    writes.append(Write("sendMsg", newmsg))
    ctx.timers.pop((record.device_id, "follow"), None)
    if cmd == "on" and str(record.attr("follow-on-for-timer", "0")) not in ("0", ""):
        _follow(ctx, record)
    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("state", cmd)
    return SetResult(tuple(writes), device_message(_SET_MSG, record, str(record.attr("model", MODULE)), update.values))


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


register(
    MODULE,
    parse,
    match=r"^P61#[a-fA-F0-9]{8,12}",
    autocreate={r"FS10.*": "5:180"},
    define=define,
    set_=set_,
    commands=commands,
    attr=check_attr,
)
