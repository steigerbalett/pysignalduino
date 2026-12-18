"""Port of FHEM/09_CUL_FHTTK.pm (fhem-mirror): ELV FHT80TF / FHT80TF-2 window contacts (868 MHz).

The device id is FHEM's autocreate name ``CUL_FHTTK_<sensor>`` (6 hex digits,
lower case). A repeat of the same state within 5 s is dropped. ``Reliability``
is always ``ok`` as in FHEM (it compares with the time it has just set).

Differences: the ``set`` commands of a ``virtual`` contact (FHEM sends
``T<code>01`` as raw command, which a SIGNALduino does not understand) and
``ReSync`` are not ported: receive only.
"""

from __future__ import annotations

import re
from typing import Any

from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, device_message, register
from ._context import DeviceContext, DeviceRecord, Reading, ReadingsUpdate

MODULE = "CUL_FHTTK"

# Perl: %fhttfk_codes
CODES = {
    "02": "Window:Closed",
    "82": "Window:Closed",
    "01": "Window:Open",
    "81": "Window:Open",
    "0c": "Sync:Syncing",
    "91": "Window:Open",  # Low Batt
    "11": "Window:Open",  # Low Batt
    "92": "Window:Closed",  # Low Batt
    "12": "Window:Closed",  # Low Batt
    "0f": "Test:Success",
}
# Perl: %fhttfk_translatedcodes
TRANSLATED = {
    "01": "01", "11": "11", "12": "12", "02": "02", "0c": "0c", "0f": "0f",
    "81": "01", "82": "02", "91": "11", "92": "12",
}  # fmt: skip
MODELS = ("FHT80TF", "FHT80TF-2", "virtual")


def _device(ctx: DeviceContext, code: str) -> DeviceRecord | None:
    return next((r for r in ctx.devices.values() if r.module == MODULE and r.internals.get("CODE") == code), None)


# Perl: CUL_FHTTK_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if len(words) != 1:
        raise DeviceError("wrong syntax: define <name> CUL_FHTTK <sensor>")
    sensor = words[0].lower()
    if not re.fullmatch(r"[0-9a-f]{6}", sensor):
        raise DeviceError(f"wrong sensor specification {sensor}, need a 6 digit hex number!")
    record = ctx.define(f"CUL_FHTTK_{sensor}", MODULE)
    record.internals.update(CODE=sensor, DEF=sensor)
    return record


# Perl: CUL_FHTTK_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    dmsg = msg.dmsg
    sensor = dmsg[1:7].lower()
    record = _device(ctx, sensor) or define(ctx, [sensor])
    state = dmsg[7:9].lower()
    if record.ignored:
        return []
    now = ctx.clock()
    if state not in TRANSLATED:
        record.readings["Unknown"] = Reading(state, now)
        return []
    state = TRANSLATED[state]
    prev: dict[str, Any] = record.internals.setdefault("PREV", {})
    if prev.get("TIMESTAMP") is not None and prev["TIMESTAMP"] > now - 5 and prev.get("STATE") == state:
        return []  # the same telegram less than 5 s ago
    if "Previous" not in record.readings:
        record.readings["Previous"] = Reading("", 0.0)
    if prev.get("STATE") is not None and prev["STATE"] != state:
        _, _, window_state = CODES[prev["STATE"]].partition(":")
        if window_state:
            record.readings["Previous"] = Reading(window_state, now)
    record.internals["PREVTIMESTAMP"] = prev.get("TIMESTAMP", now)
    record.internals["PREVSTATE"] = record.reading("state", "Unknown")
    prev["STATE"] = state

    update = ReadingsUpdate(record, now)
    reading, _, val = CODES[state].partition(":")
    update.bulk(reading, val)
    prev["TIMESTAMP"] = now
    update.bulk("Reliability", "ok")  # Perl: compares with the timestamp it has just set
    battery = "low" if state in ("11", "12", "91", "92") else "ok"
    update.delete("Battery")
    update.bulk("batteryState", battery)
    update.bulk("state", val)
    record.internals["OPEN"] = 1 if val.lower() == "open" else 0
    return [device_message(msg, record, str(record.attr("model", MODULE)), update.values)]


register(MODULE, parse, match=r"^T[A-F0-9]{8}", define=define)
