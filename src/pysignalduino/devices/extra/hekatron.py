"""Hekatron Genius Plus X smoke alarms with radio module FM Basis X / FM Pro X (protocol 1021).

Own code after the protocol description of the Genius Gateway project
(https://hmbacher.github.io/genius-gateway/reverse-engineering/), not its
source (AGPL-3.0 with Commons Clause). Radio: 868.035 MHz GFSK, 38.38 kBaud,
deviation 47.6 kHz, sync D391, length byte, PN9 whitening and CRC-16 done by
the CC1101 (rfmode Hekatron_868), so the FIFO holds length, payload, RSSI, LQI.

Receive only: nothing is ever sent to the alarms. Alarm, fault, battery and
mute come as status change telegrams (family 0x00, type 0x00): the bits set
and cleared at offsets 28/30, the serial of the detector at 32 (little
endian). They are sent on change only, a lost telegram shows only with the
next one. Line tests (family 0x66, type 0x04) become the reading lineTest.
"""

from __future__ import annotations

from ...parser import DecodedMessage
from .. import DeviceMessage, register
from .._context import DeviceContext
from ._bits import payload
from ._common import battery, emit

MODULE = "Hekatron"

FLAGS = {0x0001: "smoke", 0x0002: "fault", 0x0004: "batteryLow", 0x0008: "radioFault", 0x0010: "muted"}
LINE_TEST = {0x04: "line_test", 0x06: "network_test", 0x00: "off"}


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    data = payload(msg.dmsg)
    if data is None or len(data) < 2:
        return []
    length = data[0]
    p = data[1 : 1 + length]
    if len(p) != length or length < 28 or p[0] != 0x02:
        return []
    family, kind = p[26], p[27]
    origin = int.from_bytes(p[9:13], "big")
    line_id = int.from_bytes(p[18:22], "big")
    if family == 0x00 and kind == 0x00 and length >= 36:
        set_mask = p[28] | p[29] << 8
        cleared = p[30] | p[31] << 8
        detector = int.from_bytes(p[32:36], "little")
        record = ctx.get(f"Hekatron_{detector}")
        values: dict[str, object] = {}
        for bit, name in FLAGS.items():
            if set_mask & bit:
                values[name] = "on"
            elif cleared & bit:
                values[name] = "off"
        if "batteryLow" in values:
            values["batteryState"] = battery(values.pop("batteryLow") == "off")
        if "smoke" in values:
            values["smoke"] = "alarm" if values["smoke"] == "on" else "off"
        values["radioModule"] = f"{origin}"
        values["line"] = f"{line_id:08X}"
        smoke = values.get("smoke", record.reading("smoke", "off") if record else "off")
        return emit(msg, ctx, MODULE, f"Hekatron_{detector}", "Genius_Plus_X", values, state=str(smoke))
    if family == 0x66 and kind == 0x04 and length >= 29:
        mode = LINE_TEST.get(p[28], f"{p[28]:02X}")
        return emit(msg, ctx, MODULE, f"Hekatron_line_{line_id:08X}", "Genius_line", {"lineTest": mode}, state=mode)
    return []


# a single smoke alarm should create its device on the first telegram (it may be the only one)
register(MODULE, parse, match=r"^X1021#[A-Fa-f0-9]+", autocreate={r".*": "1:60"})
