"""eQ-3 MAX! thermostats, wall thermostats, window contacts, eco buttons (protocol 1023).

Radio: 868.3 MHz 2-FSK, 10 kBaud, sync C626, length byte, PN9 whitening and
CRC-16 in the CC1101 (rfmode MAX_868, like culfw rf_moritz). Message parsing
after FHEM 14_CUL_MAX.pm (header) and 10_MAX.pm (MAX_Parse) at fhem-mirror
07b4f60, receive only: the states the devices send on their own. Setting a
temperature needs a CUL_MAX with its own address and acknowledges; that is
not ported.
"""

from __future__ import annotations

from ...parser import DecodedMessage
from .. import DeviceMessage, register
from .._context import DeviceContext
from ._bits import payload
from ._common import battery, emit, fmt

MODULE = "MAX"

# Perl: @ctrl_modes
CTRL_MODES = ("auto", "manual", "temporary", "boost")
# Perl: %msgId2Cmd (the messages that carry a state)
DEVICE_TYPES = {
    0x30: "ShutterContact",
    0x50: "PushButton",
    0x60: "HeatingThermostat",
    0x70: "WallMountedThermostat",
    0x42: "WallMountedThermostat",
}


def _bits(byte: int, values: dict[str, object], *, mode: bool = True) -> None:
    if mode:
        values["mode"] = CTRL_MODES[byte & 0x03]
    values["gateway"] = (byte >> 4) & 1
    values["panel"] = "locked" if (byte >> 5) & 1 else "unlocked"
    values["rferror"] = (byte >> 6) & 1
    values["batteryState"] = battery(not (byte >> 7) & 1)


# Perl: CUL_MAX_Parse + MAX_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    data = payload(msg.dmsg)
    if data is None or len(data) < 11 or data[0] < 10 or len(data) < data[0] + 1:
        return []
    m = data[: data[0] + 1]
    mtype = m[3]
    src = f"{m[4]:02X}{m[5]:02X}{m[6]:02X}"
    args = m[11:]
    if mtype not in DEVICE_TYPES or src in ("111111", "222222"):
        return []
    values: dict[str, object] = {}
    state: str | None = None
    if mtype == 0x60 and len(args) >= 3:  # ThermostatState
        _bits(args[0], values)
        values["valveposition"] = args[1]
        desired = (args[2] & 0x7F) / 2.0
        values["desiredTemperature"] = fmt(desired)
        if len(args) >= 5 and args[0] & 0x03 != 2:
            measured = (((args[3] & 0x01) << 8) + args[4]) / 10
            if measured >= 1:
                values["temperature"] = fmt(measured)
        state = fmt(desired)
    elif mtype in (0x70, 0x42) and len(args) >= 2:  # WallThermostatState / Control
        if len(args) == 2:
            desired_raw, temperature = args[0], args[1]
        elif len(args) >= 7:
            _bits(args[0], values)
            desired_raw, temperature = args[2], args[6]
        else:
            return []
        desired = (desired_raw & 0x7F) / 2.0
        values["desiredTemperature"] = fmt(desired)
        values["temperature"] = fmt((((desired_raw & 0x80) << 1) + temperature) / 10)
        state = fmt(desired)
    elif mtype == 0x30 and args:  # ShutterContactState
        is_open = (args[0] & 0x03) != 0
        values["contact"] = "open" if is_open else "closed"
        values["rferror"] = (args[0] >> 6) & 1
        values["batteryState"] = battery(not (args[0] >> 7) & 1)
        state = "opened" if is_open else "closed"
    elif mtype == 0x50 and len(args) >= 2:  # PushButtonState
        _bits(args[0], values, mode=False)
        values["button"] = "on" if args[1] else "off"
        state = str(values["button"])
    else:
        return []
    return emit(msg, ctx, MODULE, f"MAX_{src}", DEVICE_TYPES[mtype], values, state=state)


register(MODULE, parse, match=r"^X1023#[A-Fa-f0-9]+", autocreate={r".*": "1:60"})
