"""Port of FHEM/14_FLAMINGO.pm: smoke alarms FA20RF, FA21RF, FA22RF, KD-101LA, LM-101LD.

Receive only: FHEM's ``set Testalarm`` sends the alarm code, and every smoke
alarm of the group then sounds. This port never sends to smoke alarms; only
``Counterreset`` (resets the reading ``alarmcounter``, nothing is sent) is
available. The state goes back to ``no Alarm`` 15 seconds after the last alarm
message (FHEM's InternalTimer, here a context timer).
"""

from __future__ import annotations

import re
from typing import Any

from .._perl import bin_str, num
from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, SetResult, device_message, register
from ._context import DeviceContext, DeviceRecord, Reading, ReadingsUpdate

MODULE = "FLAMINGO"
MODELS = ("FA20RF", "FA21RF", "FA22RF", "KD-101LA", "LM-101LD", "unknown")
NEVER_SENT = "Testalarm"


# Perl: FLAMINGO_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if not 1 <= len(words) <= 3:
        raise DeviceError("ERROR: wrong syntax, define <name> FLAMINGO <code> <model> <optional IODev>")
    code = words[0]
    if len(code) != 6:
        raise DeviceError(f"ERROR: wrong hex length {len(code)}, you need 6")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", code):
        raise DeviceError(f"ERROR: wrong hex value {code}")
    model = words[1] if len(words) > 1 else None
    if model and model not in MODELS:
        raise DeviceError(f"ERROR: wrong model: {model} (allowed modelvalues: {' | '.join(sorted(MODELS))})")
    record = ctx.define(f"FLAMINGO_{code}", MODULE)
    record.internals.update(DEF=" ".join(words), CODE=code)
    record.attributes.setdefault("model", model or "unknown")
    return record


def _update_state(record: DeviceRecord, now: float) -> list[tuple[str, Any]]:
    """Perl: FLAMINGO_UpdateState."""
    update = ReadingsUpdate(record, now)
    update.bulk("state", "no Alarm")
    return update.values


# Perl: FLAMINGO_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    protocol_text, raw = msg.dmsg.split("#")[0:2]
    protocol = re.sub(r"^[P](\d+)", r"\1", protocol_text)
    record = next((r for r in ctx.devices.values() if r.module == MODULE and r.internals.get("CODE") == raw), None)
    if record is None:  # FHEM: UNDEFINED -> autocreate
        try:
            record = define(ctx, [raw])
        except DeviceError:
            return []
    if record.ignored:
        return []
    now = ctx.clock()
    record.internals.update(bitMSG=bin_str(raw), lastMSG=raw, lastReceive=now)
    record.readings["lastReceive_ID"] = Reading(protocol, now)
    counter = int(num(record.reading("alarmcounter", 0)))
    if record.reading("state", "") != "Alarm":
        counter += 1
    update = ReadingsUpdate(record, now)
    update.bulk("state", "Alarm")
    update.bulk("alarmcounter", counter)
    ctx.add_timer(record, "FLAMINGO_UpdateState", now + 15, _update_state)
    return [
        device_message(
            msg, record, str(record.attr("model", "unknown")), [("lastReceive_ID", protocol), *update.values]
        )
    ]


def commands(record: DeviceRecord) -> list[str]:
    return [] if record.attr("model", "unknown") == "unknown" else ["Counterreset"]


# Perl: FLAMINGO_Set, without Testalarm
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    if cmd == NEVER_SENT:
        raise DeviceError("Testalarm is not supported: nothing is ever sent to smoke alarms")
    if cmd != "Counterreset":
        raise DeviceError("ERROR: wrong command! (only Counterreset)")
    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("alarmcounter", 0)
    return SetResult((), device_message(_SET_MSG, record, str(record.attr("model", "unknown")), update.values))


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


register(MODULE, parse, match=r"^P13\.?1?#[A-Fa-f0-9]+", define=define, set_=set_, commands=commands, sends=False)
