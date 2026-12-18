"""Port of FHEM/10_SD_GT.pm: remote controls with the QUIGG GT-9000 protocol (Tec Star, Globaltronics).

The codes roll, so the device ``SD_GT_LEARN`` first collects them until the
version (1 or 2) and the system code are known; then the buttons A-D and
``all`` become devices ``SD_GT_<systemcode>_<button>`` that learn the codes they
can send (``CodesOn`` / ``CodesOff``).
"""

from __future__ import annotations

from typing import Any

from .._perl import hex_, num
from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, Reading, ReadingsUpdate

MODULE = "SD_GT"

_ON_OFF_1 = {
    "C": ("A", "15 6A", "27 8B"),
    "5": ("B", "03 EF", "49 CD"),
    "E": ("C", "27 8B", "15 6A"),
    "7": ("D", "49 CD", "03 EF"),
    "2": ("all", "27 8B", "15 6A"),
}
_ON_OFF_2 = {
    "0": ("A", "34 7B", "12 9A"),
    "4": ("B", "34 7B", "12 9A"),
    "C": ("C", "34 7B", "12 9A"),
    "2": ("D", "12 9A", "34 7B"),
    "A": ("all", "12 9A", "34 7B"),
}


def _table(spec: dict[str, tuple[str, str, str]]) -> dict[str, dict[str, str]]:
    table: dict[str, dict[str, str]] = {}
    for unit, (level, on, off) in spec.items():
        entry = {"unit": level}
        entry.update(dict.fromkeys(on.replace(" ", ""), "on"))
        entry.update(dict.fromkeys(off.replace(" ", ""), "off"))
        table[unit] = entry
    return table


# Perl: %buttons
BUTTONS: dict[int, dict[str, Any]] = {
    1: {"hash": (0x0, 0x9, 0xF, 0x4, 0xA, 0xD, 0x5, 0xB, 0x3, 0x2, 0x1, 0x7, 0xE, 0x6, 0xC, 0x8), **_table(_ON_OFF_1)},
    2: {"hash": (0x0, 0x9, 0x5, 0xF, 0x3, 0x6, 0xC, 0x7, 0xE, 0xD, 0x1, 0xB, 0x2, 0xA, 0x4, 0x8), **_table(_ON_OFF_2)},
}


# Perl: decodePayload
def decode_payload(payload: int, index: int, version: int) -> int:
    return payload ^ BUTTONS[version]["hash"][index] if version >= 1 else -1


# Perl: parseSystemcodeHex
def parse_systemcode_hex(raw: str, version: int) -> str:
    c1 = hex_(raw[0:1])
    c2enc = hex_(raw[1:2])
    c3enc = hex_(raw[2:3])
    c4enc = hex_(raw[3:4])
    c5enc = hex_(raw[4:5])
    c3 = decode_payload(c3enc, c2enc, version)
    c4 = decode_payload(c4enc, c3enc, version)
    c5 = decode_payload(c5enc, c4enc, version)
    return f"{(c1 << 16) + (c3 << 8) + (c4 << 4) + c5:X}"


# Perl: checkVersion
def check_version(raw_data: list[str]) -> tuple[int, str]:
    codes: list[str] = []
    version = 1
    system_code = ""
    for raw in raw_data:
        system_code = parse_systemcode_hex(raw, version)
        if not any(system_code in c for c in codes):
            codes.append(system_code)
    count = len(codes)
    if count > 1:
        version = 2
        codes = []
        for raw in raw_data[:count]:  # Perl loops to the number of codes, not of messages
            system_code = parse_systemcode_hex(raw, version)
            if not any(system_code in c for c in codes):
                codes.append(system_code)
        count = len(codes)
    if count > 1:  # keine eindeutige Version erkannt
        return 0, "0"
    return version, system_code


# Perl: Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    record = ctx.define(f"SD_GT_{words[0]}", MODULE)
    record.internals["DEF"] = words[0]
    now = ctx.clock()
    if len(words) > 2:
        record.readings["SystemCode"] = Reading(words[2], now)
    if len(words) > 3:
        record.readings["Version"] = Reading(words[3], now)
    return record


def _by_def(ctx: DeviceContext, definition: str) -> DeviceRecord | None:
    return next((r for r in ctx.devices.values() if r.module == MODULE and r.internals.get("DEF") == definition), None)


# Perl: Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    raw = msg.dmsg.split("#")[1]
    code1, code2 = parse_systemcode_hex(raw, 1), parse_systemcode_hex(raw, 2)
    version: int = 0
    system_code: str = "0"
    for record in ctx.devices.values():  # sucht Version und SytemCode in bereits angelegten SD_GT
        if record.module == MODULE:
            version = int(num(record.reading("Version", 0)))
            system_code = str(record.reading("SystemCode", 0))
            if (code1 == system_code and version == 1) or (code2 == system_code and version == 2):
                break
        version, system_code = 0, "0"

    state: str | None = None
    level: str | None = None
    if version == 0 and system_code == "0":
        devicedef = "LEARN"
    else:
        unit = BUTTONS[version].get(raw[5:6], {})
        state = unit.get(raw[4:5])
        level = unit.get("unit")
        devicedef = f"{system_code}_{level}"

    record_ = _by_def(ctx, devicedef)
    if record_ is None:  # FHEM: UNDEFINED -> autocreate
        record_ = define(ctx, [devicedef])
    record = record_
    if record.ignored:
        return []

    learn: list[str] = []
    learn_count = 0
    if devicedef == "LEARN":
        learn = [c for c in str(record.reading("LearnCodes", "")).split(",") if c]
        learn_count = len(learn)
        if learn_count == 0:  # erster Code empfangen
            learn.append(raw)
            learn_count += 1
        elif any(raw in c for c in learn):  # Code schon vorhanden
            state = "code already registered, please press another button"
        else:  # Code pruefen und evtl. uebernehmen
            learn.append(raw)
            version, system_code = check_version(learn)
            if version == 0:  # Fehler Version oder Systemcode
                if learn_count == 1:
                    learn = []
                    system_code = "0"
                else:
                    learn.pop()
                state = "version not unique, please press another button"
            else:
                learn_count += 1
        if state is None:
            state = f"learned code {learn_count}, please press another button"
    if state is None:
        state = "status unknown, please press another button"

    if state in ("on", "off"):
        learn = [c for c in str(record.reading("CodesOn" if state == "on" else "CodesOff", "")).split(",") if c]
        if not any(raw in c for c in learn):
            learn.append(raw)

    now = ctx.clock()
    result = []
    if level == "all" and str(record.attr("disableSetAllFunction", "0")) in ("0", ""):  # received button all
        result += _set_all(ctx, msg, system_code, state, now)

    update = ReadingsUpdate(record, now)
    update.bulk("state", state)
    codes = ",".join(learn)
    if devicedef == "LEARN":
        update.bulk("LearnCodes", codes)
    if state == "on":
        update.bulk("CodesOn", codes)
    if state == "off":
        update.bulk("CodesOff", codes)
    if devicedef != "LEARN" or learn_count > 5:
        if version != 0:
            update.bulk("Version", version)
        if system_code != "0":
            update.bulk("SystemCode", system_code)
        if hex_(system_code) != 0:
            update.bulk("SystemCodeDec", hex_(system_code))
    return [device_message(msg, record, MODULE, update.values), *result]


def _set_all(ctx: DeviceContext, msg: DecodedMessage, system_code: str, state: str, now: float) -> list[DeviceMessage]:
    """Perl: the loop over the SD_GT devices with the same system code for button ``all``."""
    result = []
    for other in list(ctx.devices.values()):
        definition = str(other.internals.get("DEF", ""))
        if (
            other.module == MODULE
            and system_code in definition
            and definition[-1:] in ("A", "B", "C", "D")
            and other.reading("state", "") != state
        ):
            update = ReadingsUpdate(other, now)
            update.bulk("state", state)
            result.append(device_message(msg, other, MODULE, update.values))
    return result


def commands(record: DeviceRecord) -> list[str]:
    if record.internals.get("DEF") == "LEARN":
        return []
    return [c for c, reading in (("off", "CodesOff"), ("on", "CodesOn")) if record.reading(reading, "") != ""]


# Perl: Set
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    if cmd not in ("on", "off"):
        raise DeviceError(f"Unknown argument {cmd}, choose one of {' '.join(commands(record))}")
    codes = [c for c in str(record.reading("CodesOn" if cmd == "on" else "CodesOff", "")).split(",") if c]
    if not codes:
        raise DeviceError(
            f"{record.device_id}: No codes available for sending, please press buttons on your remote for learning."
        )
    send_code = str(record.reading("SendCode", ""))
    index = codes.index(send_code) + 1 if send_code in codes else 0
    send_code = codes[index if index < len(codes) else 0]
    now = ctx.clock()
    others = []
    definition = str(record.internals.get("DEF", ""))
    if definition.endswith("_all") and str(record.attr("disableSetAllFunction", "0")) in ("0", ""):
        others = _set_all(ctx, _SET_MSG, str(record.reading("SystemCode", "")), cmd, now)
    repeats = record.attr("repeats", "5")
    writes = (Write("sendMsg", f"P49#0x{send_code}#R{repeats}"), Write("sendMsg", f"P49.1#0x{send_code}#R{repeats}"))
    update = ReadingsUpdate(record, now)
    update.bulk("state", cmd)
    update.bulk("SendCode", send_code)
    return SetResult(writes, device_message(_SET_MSG, record, MODULE, update.values), tuple(others))


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


register(
    MODULE,
    parse,
    match=r"^P49#[A-Fa-f0-9]+",
    autocreate={"SD_GT_LEARN": "5:180"},
    define=define,
    set_=set_,
    commands=commands,
)
