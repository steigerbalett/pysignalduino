"""Funkbus / Instafunk remotes (Berker, Gira, Jung, Insta; 433.42 MHz, protocol 119).

Own implementation: FHEM's 10_IFB.pm (Ralf9, forum topic 127189) is not part
of RFFHEM or the FHEM repository. The field layout is the one documented in
rtl_433 ``src/devices/funkbus.c`` (GPL-2.0-or-later); the device names and
readings follow the recordings in SD_Device_ProtocolList (``IFB43_FAE8_A_1``,
readings ``action``, ``long``, ``batteryState``, ``state``).

The dmsg is the hex of the 48 bits; each field is sent LSB first:
type 4 bit, subtype 4, serial 20, r1 2, battery 1 (1 = low), r2 2, button 3,
group 2 (0-2 = A-C, 3 = light scene), r3 1, action 2, repeat 1, long press 1,
parity 1, check 4. SD_Protocols already checked parity and check.

Device id: ``IFB<type><subtype>_<serial low 16 bits>_<group>_<button 1..8>``.
``action``: ``S`` stop, ``U`` up/on, ``D`` down/off, ``L`` scene; lower case
for a repeated packet. Receive only.
"""

from __future__ import annotations

from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "IFB"
ACTIONS = ("S", "U", "D", "L")
STATES = ("stop", "on", "off", "scene")
GROUPS = "ABCL"


def _field(bits: str, start: int, length: int) -> int:
    """rtl_433 get_bits_reflect: a field sent LSB first."""
    return int(bits[start : start + length][::-1], 2)


def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if len(words) != 1 or not words[0].startswith("IFB"):
        raise DeviceError("wrong syntax: define <name> IFB IFB<type>_<serial>_<group>_<button>")
    record = ctx.define(words[0], MODULE)
    record.internals["DEF"] = words[0]
    return record


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    data = msg.dmsg[1:] if msg.dmsg.startswith("J") else msg.dmsg
    if len(data) < 12:
        return []
    try:
        bits = f"{int(data[:12], 16):048b}"
    except ValueError:
        return []
    typ, subtyp = _field(bits, 0, 4), _field(bits, 4, 4)
    serial = _field(bits, 8, 20)
    battery = _field(bits, 30, 1)
    button = _field(bits, 33, 3)
    group = _field(bits, 36, 2)
    action = _field(bits, 39, 2)
    repeat = _field(bits, 41, 1)
    long_press = _field(bits, 42, 1)
    device_id = f"IFB{typ:X}{subtyp:X}_{serial & 0xFFFF:04X}_{GROUPS[group]}_{button + 1}"
    record = ctx.devices.get(device_id) or define(ctx, [device_id])
    if record.ignored:
        return []
    update = ReadingsUpdate(record, ctx.clock())
    letter = ACTIONS[action]
    update.bulk("action", letter.lower() if repeat else letter)
    update.bulk("long", str(long_press))
    update.bulk("batteryState", "low" if battery else "ok")
    update.bulk("state", STATES[action])
    return [device_message(msg, record, "Funkbus", update.values)]


register(MODULE, parse, match=r"^J[0-9A-Fa-f]{12}")
