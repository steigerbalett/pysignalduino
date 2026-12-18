"""Port of FHEM/36_PCA301.pm (fhem-mirror): ELV PCA 301 power meter plugs (868 MHz, SIGNALduino protocol 101).

Receive only: the module sends with ``IOWrite($hash, $msg)`` (no function
argument); SIGNALduino_Write then takes the message as function and returns
without sending, so FHEM cannot switch a PCA301 through a SIGNALduino either.
``forceOn`` (send on after off) is not ported for the same reason.
"""

from __future__ import annotations

import re

from .._perl import num
from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "PCA301"


# Perl: PCA301_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if len(words) != 2:
        raise DeviceError("wrong syntax: define <name> PCA301 <addr> <channel>")
    addr, channel = words
    if not re.fullmatch(r"[\da-fA-F]{6}", addr):
        raise DeviceError(f"{addr} is not a valid PCA301 address")
    if not re.fullmatch(r"[\da-fA-F]{2}", channel):
        raise DeviceError(f"{channel} is not a valid PCA301 channel")
    record = ctx.define(f"PCA301_{addr}", MODULE)
    record.internals.update(DEF=f"{addr} {channel}", addr=addr, channel=channel)
    return record


# Perl: PCA301_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    text = msg.dmsg
    if text.startswith("L"):
        parts = text[5:].split(" ", 3)
        text = f"OK 24 {parts[3] if len(parts) > 3 else ''}"
    if not text.startswith("OK"):
        return []
    try:
        data = [int(b) for b in text[6:].split()[:10]]  # the CRC after the 10 bytes is not used
    except ValueError:
        return []
    if len(data) < 10:
        return []
    channel, cmd, value = f"{data[0]:02X}", data[1], data[5]
    addr = f"{data[2]:02X}{data[3]:02X}{data[4]:02X}"
    from_display = all(b == 170 for b in data[6:10])
    if cmd == 0x04 and from_display:  # ignore commands from display unit
        return []
    if cmd == 0x05 and not from_display:  # ignore commands not from the plug
        return []
    record = next((r for r in ctx.devices.values() if r.module == MODULE and r.internals.get("addr") == addr), None)
    if record is None:  # FHEM: UNDEFINED -> autocreate
        record = define(ctx, [addr, channel])
    if record.ignored:
        return []
    if record.internals.get("channel") != channel:  # channel changed
        record.internals.update(channel=channel, DEF=f"{record.internals['addr']} {channel}")
    readonly = str(record.attr("readonly", "0")) not in ("0", "")
    update = ReadingsUpdate(record, ctx.clock())
    if cmd == 0x04:
        state: object = "off" if value == 0 else "on"
        power = (data[6] * 256 + data[7]) / 10.0
        consumption = (data[8] * 256 + data[9]) / 100.0
        if readonly:
            state = power
            off_level = num(record.attr("offLevel", 0))
            if off_level and power <= off_level:
                state = "off"
        if power != num(record.reading("power", 0)):
            update.bulk("power", power)
        if consumption != num(record.reading("consumption", 0)):
            update.bulk("consumption", consumption)
        if str(state) != str(record.reading("state", "")):
            update.bulk("state", state)
    elif cmd == 0x05:
        update.bulk("state", "off" if value == 0 else "on")
    return [device_message(msg, record, MODULE, update.values)]


register(MODULE, parse, match=r"^\S+\s+24", autocreate={}, define=define)
