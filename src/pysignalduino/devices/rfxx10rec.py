"""Port of FHEM/43_RFXX10REC.pm (fhem-mirror): X10 security sensors (DS10A, MS10A, SD90, KR18) and X10 lighting.

Receive only (FHEM has no SetFn). The device id is FHEM's name
``RFXX10REC_<deviceid>``; a second device id of the define (``deviceid2
devicelog2``) reports into the same device. FHEM sets the device STATE, which
is no reading; here it is also the reading ``state``.
"""

from __future__ import annotations

from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "RFXX10REC"
TYPES = ("ds10a", "sd90", "x10", "ms10a", "ms14a", "kr18")

X10_DEVNAME = {
    0x60: "A", 0x70: "B", 0x40: "C", 0x50: "D", 0x80: "E", 0x90: "F", 0xA0: "G", 0xB0: "H",
    0xE0: "I", 0xF0: "J", 0xC0: "K", 0xD0: "L", 0x00: "M", 0x10: "N", 0x20: "O", 0x30: "P",
}  # fmt: skip
X10_SECURITY: dict[int, tuple[str, str, str]] = {
    0x00: ("alert", "max_delay", "batt_ok"),
    0x01: ("alert", "max_delay", "batt_low"),
    0x04: ("alert", "min_delay", "batt_ok"),
    0x05: ("alert", "min_delay", "batt_low"),
    0x80: ("normal", "max_delay", "batt_ok"),
    0x81: ("normal", "max_delay", "batt_low"),
    0x84: ("normal", "min_delay", "batt_ok"),
    0x85: ("normal", "min_delay", "batt_low"),
    0x26: ("alert", "", ""),
    0x0C: ("alert", "", "batt_ok"),  # MS10a
    0x0D: ("alert", "", "batt_low"),  # MS10a
    0x8C: ("normal", "", "batt_ok"),  # MS10a
    0x8D: ("normal", "", "batt_low"),  # MS10a
    0x06: ("Security-Arm", "", ""),  # kr18
    0x86: ("Security-Disarm", "", ""),  # kr18
    0x42: ("ButtonA-on", "", ""),  # kr18
    0xC2: ("ButtonA-off", "", ""),  # kr18
    0x46: ("ButtonB-on", "", ""),  # kr18
    0xC6: ("ButtonB-off", "", ""),  # kr18
}


# Perl: RFXX10REC_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if len(words) not in (3, 5):
        raise DeviceError(
            "wrong syntax: define <name> RFXX10REC <type> <deviceid> <devicelog> [<deviceid2> <devicelog2>]"
        )
    kind = words[0].lower()
    if kind not in TYPES:
        raise DeviceError(f"RFX10SEC: wrong type: {kind}")
    record = ctx.define(f"RFXX10REC_{words[1]}", MODULE)
    record.internals.update(
        DEF=" ".join(words), RFXX10REC_type=kind, RFXX10REC_deviceid=words[1], RFXX10REC_devicelog=words[2]
    )
    if len(words) == 5:
        record.internals.update(RFXX10REC_deviceid2=words[3], RFXX10REC_devicelog2=words[4])
    return record


def _find(ctx: DeviceContext, device: str) -> tuple[DeviceRecord | None, bool]:
    """Perl: defptr (first device id) or defptr2 (second): the device and whether it is the first id."""
    for record in ctx.devices.values():
        if record.module == MODULE and record.internals.get("RFXX10REC_deviceid") == device:
            return record, True
    for record in ctx.devices.values():
        if record.module == MODULE and record.internals.get("RFXX10REC_deviceid2") == device:
            return record, False
    return None, True


def _x10(data: list[int], ctx: DeviceContext, msg: DecodedMessage) -> list[DeviceMessage]:
    """Perl: RFXX10REC_parse_X10."""
    if len(data) < 4 or (data[0] ^ 0xFF) != data[1] or (data[2] ^ 0xFF) != data[3]:
        return []
    first = X10_DEVNAME.get(data[0] & 0xF0, "?")
    unit = (
        (1 if data[2] & 0x10 else 0)
        + (2 if data[2] & 0x08 else 0)
        + (4 if data[2] & 0x40 else 0)
        + (8 if data[0] & 0x04 else 0)
        + 1
    )
    device = f"{first}{unit}"
    if data[2] in (0x98, 0x88, 0x90, 0x80):  # Dim, Bright, All Lights on/off: not implemented in FHEM
        return []
    command = "off" if data[2] & 0x20 else "on"
    record, firstdevice = _find(ctx, device)
    if record is None:  # FHEM: UNDEFINED -> autocreate
        record, firstdevice = define(ctx, ["x10", device, "Unknown"]), True
    if record.ignored:
        return []
    kind = record.internals["RFXX10REC_type"]
    if kind == "ms14a":
        kind = "x10"
        if firstdevice:
            command = "alert" if command == "on" else "normal"
        else:
            command = "off" if command == "on" else "on"
    if kind != "x10":
        return []
    update = ReadingsUpdate(record, ctx.clock())
    sensor = record.internals["RFXX10REC_devicelog" if firstdevice else "RFXX10REC_devicelog2"]
    update.bulk(sensor, command)
    if firstdevice:
        _state(record, update, command)
    return [device_message(msg, record, kind, update.values)]


def _state(record: DeviceRecord, update: ReadingsUpdate, value: str) -> None:
    record.internals["STATE"] = value
    update.bulk("state", value)


def _x10_sec(data: list[int], ctx: DeviceContext, msg: DecodedMessage) -> list[DeviceMessage]:
    """Perl: RFXX10REC_parse_X10Sec."""
    if len(data) < 5 or (data[0] ^ 0x0F) != data[1] or (data[2] ^ 0xFF) != data[3]:
        return []
    device = f"{data[4]:02x}{data[0]:02x}"
    entry = X10_SECURITY.get(data[2])
    if entry is None:
        return []
    command, delay, battery = entry
    record, firstdevice = _find(ctx, device)
    if record is None:  # FHEM: UNDEFINED -> autocreate
        record, firstdevice = define(ctx, ["ds10a", device, "Window"]), True
    if record.ignored:
        return []
    kind = record.internals["RFXX10REC_type"]
    update = ReadingsUpdate(record, ctx.clock())
    value = ""

    def battery_text(low: str) -> str:
        return "ok" if battery == "batt_ok" else "low" if battery == low else "Error"

    if kind in ("ds10a", "ms10a"):
        current = command
        if kind == "ds10a":
            current = {"alert": "Open", "normal": "Closed"}.get(command, "Error")
        value = current
        update.bulk(record.internals["RFXX10REC_devicelog"], current)
        if record.internals.get("STATE") != value:
            update.bulk("statechange", current)
        if battery:
            update.bulk("battery", battery_text("batt_low"))
        if kind == "ds10a" and delay:
            update.bulk("delay", {"min_delay": "min", "max_delay": "max"}.get(delay, "Error"))
    elif kind == "sd90":
        sensor = record.internals["RFXX10REC_devicelog" if firstdevice else "RFXX10REC_devicelog2"]
        if firstdevice:
            value = command
        update.bulk(sensor, command)
        if battery:
            update.bulk("battery", battery_text("bat_low"))  # Perl compares with "bat_low"
    elif kind == "kr18":
        value = command
        sensor, _, current = command.partition("-")
        update.bulk(sensor, current)
    else:
        return []
    if firstdevice and value:
        _state(record, update, value)
    return [device_message(msg, record, kind, update.values)]


# Perl: RFXX10REC_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    try:
        raw = bytes.fromhex(msg.dmsg)
    except ValueError:
        return []
    if not raw:
        return []
    bits, data = raw[0], list(raw[1:])
    if bits == 41:
        return _x10_sec(data, ctx, msg)
    if bits == 32:
        return _x10(data, ctx, msg)
    return []


register(MODULE, parse, match=r"^(20|29).*", define=define)
