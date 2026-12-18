"""Port of FHEM/14_SD_RSL.pm (fhem-mirror): Conrad RSL switches and remotes.

The device id is FHEM's name ``RSL_<code>_<channel>_<button>`` (or
``RSL_<code>_ALL``). SetExtensions are not ported.
"""

from __future__ import annotations

import re

from .._perl import hex_
from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "SD_RSL"

# Perl: @RSLCodes[channel][button] = (off, on)
RSL_CODES: dict[tuple[int, int], tuple[int, int]] = {
    (0, 0): (0xBE, 0xB6),
    (1, 1): (0x81, 0x8E),
    (1, 2): (0xAE, 0xA6),
    (1, 3): (0x9E, 0x96),
    (1, 4): (0xB5, 0xB9),
    (2, 1): (0x8D, 0x85),
    (2, 2): (0xA5, 0xA9),
    (2, 3): (0x95, 0x99),
    (2, 4): (0xB8, 0xB0),
    (3, 1): (0x84, 0x88),
    (3, 2): (0xA8, 0xA0),
    (3, 3): (0x98, 0x90),
    (3, 4): (0xB2, 0xBC),
    (4, 1): (0x8A, 0x82),
    (4, 2): (0xA2, 0xAC),
    (4, 3): (0x92, 0x9C),
    (4, 4): (0xA3, 0x93),
}


# Perl: SD_RSL_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if not 1 <= len(words) <= 2:
        raise DeviceError(
            "wrong syntax: define <name> SD_RSL <code (00000-FFFFFF)_channel (1-4)_button (1-4)> <optional IODEV>"
        )
    parts = words[0].split("_")
    device, channel_text, button_text = [*parts, "", ""][:3]
    if channel_text.upper() == "ALL":
        channel_text = button_text = "4"
    if not channel_text.isdigit() or int(channel_text) > 4:
        raise DeviceError("wrong syntax: use channel 1 - 4")
    if not button_text.isdigit() or int(button_text) > 4:
        raise DeviceError("wrong syntax: use button 1 - 4")
    if len(device) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", device):
        raise DeviceError(f"wrong Device Code {device} , please use 000000 - FFFFFF")
    codes = RSL_CODES.get((int(channel_text), int(button_text)))
    if codes is None:
        raise DeviceError("wrong syntax: use channel 1 - 4 and button 1 - 4")
    code = words[0].upper()
    record = ctx.define(f"RSL_{code}", MODULE)
    record.internals.update(DEF=code, OnCode=f"{codes[1]:02X}", OffCode=f"{codes[0]:02X}")
    return record


# Perl: RSL_getButtonCode
def button_code(raw: str) -> tuple[str, str] | None:
    device_code, button = raw[2:8], raw[0:2]
    parsed = hex_(button)
    if (parsed & 0xC0) != 0x80:  # begins not with bin 10
        return None
    found = None
    for (channel, btn), (off, on) in RSL_CODES.items():
        if off == parsed:
            found = (channel, btn, "off")
        if on == parsed:
            found = (channel, btn, "on")
    if found is None:
        return None
    channel, btn, action = found
    if channel == 4 and btn == 4:
        return f"{device_code}_ALL", action
    return f"{device_code}_{channel}_{btn}", action


# Perl: SD_RSL_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    result = button_code(msg.dmsg.split("#")[1])
    if result is None:
        return []
    device_code, action = result
    record = next(
        (r for r in ctx.devices.values() if r.module == MODULE and r.internals.get("DEF") == device_code.upper()), None
    )
    if record is None:  # FHEM: UNDEFINED -> autocreate
        record = define(ctx, [device_code])
    if record.ignored:
        return []
    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("state", action)
    return [device_message(msg, record, MODULE, update.values)]


def commands(record: DeviceRecord) -> list[str]:
    return ["off", "on"]


# Perl: SD_RSL_Set
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    if cmd not in ("on", "off"):
        raise DeviceError(f"Unknown argument {cmd}, choose one of off on")
    code = record.internals["OnCode" if cmd == "on" else "OffCode"]
    device = str(record.internals["DEF"])[:6]
    message = f"P1#0x{code}{device}#R{record.attr('RSLrepetition', 6)}"
    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("state", cmd)
    return SetResult((Write("sendMsg", message),), device_message(_SET_MSG, record, MODULE, update.values))


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


register(
    MODULE,
    parse,
    match=r"^P1#[A-Fa-f0-9]+",
    autocreate={r"RSL.*": "2:30"},
    define=define,
    set_=set_,
    commands=commands,
)
