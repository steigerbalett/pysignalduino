"""Port of FHEM/14_SD_WS07.pm: Nexus / Eurochron / Auriol sensors of protocol 7."""

from __future__ import annotations

from .._perl import num, oct_bin, substr
from ..parser import DecodedMessage
from . import DeviceMessage, device_message, register
from ._context import DeviceContext, ReadingsUpdate, pstr

MODULE = "SD_WS07"
MODELS = {0: "T", 1: "TH"}


def uses_longid(longids: str, model: str) -> bool:
    """The ``longids`` attribute of the IO device: 0, 1, ALL or a list of models."""
    return longids != "0" and (longids in ("1", "ALL") or f",{model}," in f",{longids},")


# Perl: SD_WS07_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    raw_data = msg.dmsg.split("#")[1]
    bit_data = "".join(format(int(c, 16), "04b") for c in raw_data)

    device_id = substr(raw_data, 0, 2)
    bat = "ok" if substr(bit_data, 8, 1) == "1" else "low"
    sendmode = None
    channel = oct_bin(substr(bit_data, 9, 3)) + 1
    if substr(bit_data, 24, 4) == "1010":
        sendmode = "manual" if substr(bit_data, 9, 1) == "1" else "auto"
        channel = oct_bin(substr(bit_data, 10, 2)) + 1
    temp: float = oct_bin(substr(bit_data, 12, 12))
    hum: float = oct_bin(substr(bit_data, 28, 8))
    modelkey = 0 if hum == 0 else 1

    model = f"{MODULE}_{MODELS[modelkey]}"
    longids = str(ctx.io_attr("longids", "0"))
    device_code = f"{device_id}{channel}" if uses_longid(longids, model) else str(channel)
    device_code = f"{model}_{device_code}"
    record = ctx.record(device_code, MODULE)
    if record.ignored:
        return []
    now = ctx.clock()

    if record.attr("event-min-interval") is None:
        minsecs = num(ctx.io_attr("minsecs", 0))
        last = record.internals.get("lastReceive")
        if last and now - last < minsecs:
            return []

    hum += num(record.attr("offset-hum", 0))
    if model != "SD_WS07_T" and (hum > 100 or hum < 0):
        return []

    if 700 < temp < 3840:
        return []
    if temp >= 3840:
        temp -= 4096
    temp /= 10
    temp += num(record.attr("offset-temp", 0))

    # Sanity check temperature and humidity
    age = abs(record.reading_age("state", 0, now))
    old_temp = record.reading("temperature")
    if num(old_temp) and record.attr("max-deviation-temp") is not None:
        maxdeviation = num(record.attr("max-deviation-temp", 1))
        diff_temp = float(f"{abs(temp - num(old_temp)):.1f}")
        max_diff_temp = float(f"{age / 60 + maxdeviation + 0.05:.1f}")
        if diff_temp > max_diff_temp:
            return []
    old_hum = record.reading("humidity")
    if old_hum is not None and record.attr("max-deviation-hum") is not None and MODELS[modelkey] == "TH":
        maxdeviation = num(record.attr("max-deviation-hum", 1))
        diff_hum = abs(hum - num(old_hum))
        max_diff_hum = float(f"{age / 60 + maxdeviation + 0.5:1.0f}")
        if diff_hum > max_diff_hum:
            return []

    record.internals["lastReceive"] = now
    record.internals["lastMSG"] = raw_data

    if record.attr("negation-batt", "no") == "yes":
        bat = "ok"

    temp = _number(temp)
    hum = _number(hum)
    state = f"T: {pstr(temp)}" + (f" H: {pstr(hum)}" if hum > 0 else "")
    update = ReadingsUpdate(record, now)
    update.bulk("state", state)
    update.bulk("temperature", temp)
    if MODELS[modelkey] == "TH":
        update.bulk("humidity", hum)
    update.bulk("batteryState", bat)
    update.bulk("sendmode", sendmode)
    update.bulk("channel", channel)
    if MODELS[modelkey] == "T":
        update.delete("humidity")
    return [device_message(msg, record, model, update.values)]


def _number(value: float) -> float:
    """Perl prints 25.0 as 25; keep the value numeric but drop float noise."""
    return float(pstr(value))


register(
    MODULE,
    parse,
    match=r"^P7#[A-Fa-f0-9]{6}[AFaf][A-Fa-f0-9]{2,3}",
    autocreate={r"SD_WS07_TH_.*": "2:180", r"SD_WS07_T_.*": "2:180"},
)
