"""Port of FHEM/14_SD_BELL.pm: wireless doorbells (and Grothe Mistral SE alarm button).

The device id is FHEM's name ``SD_BELL_<code>``. Protocol 41 bells send two
alternating codes; the device is ``SD_BELL_<code1>_<code2>`` and is only
created after both codes came within 15 seconds (FHEM keeps that state in
``$modules{SD_BELL}{defptr}{doubleCode}``, here in ``ctx.module_data``).
"""

from __future__ import annotations

import re
from typing import Any

from .._perl import bin_str, hex_
from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "SD_BELL"

# Perl: %models (table order; Perl picks the model of a protocol in hash order)
MODELS: dict[str, dict[str, str]] = {
    "unknown": {"hex_lengh": "99", "Protocol": "00", "doubleCode": "no"},
    "TCM_234759": {"hex_lengh": "3,4,5", "Protocol": "15", "doubleCode": "no"},
    "FreeTec_PE-6946": {"hex_lengh": "6", "Protocol": "32", "doubleCode": "no"},
    "Elro_DB200_/_KANGTAI_/_unitec": {"hex_lengh": "8", "Protocol": "41", "doubleCode": "yes"},
    "Pollin_551227": {"hex_lengh": "7", "Protocol": "42", "doubleCode": "no"},
    "FG_/_Basic-Serie": {"hex_lengh": "6", "Protocol": "57", "doubleCode": "no"},
    "Heidemann_|_Heidemann_HX_|_VTX-BELL": {"hex_lengh": "3", "Protocol": "79", "doubleCode": "no"},
    "Grothe_Mistral_SE_01": {"hex_lengh": "6", "Protocol": "96", "doubleCode": "no"},
    "Grothe_Mistral_SE_03": {"hex_lengh": "6", "Protocol": "96", "doubleCode": "no"},
    "GEA-028DB": {"hex_lengh": "4", "Protocol": "98", "doubleCode": "no"},
    "AVANTEK": {"hex_lengh": "9", "Protocol": "112", "doubleCode": "no"},
}
_PROTOCOLS = r"^(?:15|32|41|42|57|79|96|98|112)"


def _model_of(protocol: str) -> str:
    return next((name for name, m in MODELS.items() if m["Protocol"] == protocol), "unknown")


# Perl: Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if not 2 <= len(words) <= 3:
        raise DeviceError("wrong syntax: define <name> SD_BELL <Protocol> <HEX-Value> <optional IODEV>")
    protocol, code = words[0], words[1]
    if not re.match(_PROTOCOLS, protocol):
        raise DeviceError(f"wrong <protocol> {protocol}")
    if protocol != "41" and not re.fullmatch(r"[0-9a-fA-F]*", code):
        raise DeviceError(f"wrong HEX-Value! Protocol {protocol} HEX-Value <{code}> not HEX (0-9 | a-f | A-F)")
    if protocol == "41" and not re.fullmatch(r"[0-9a-fA-F]{8}_[0-9a-fA-F]{8}", code):
        raise DeviceError(f"wrong HEX-Value! Protocol {protocol} HEX-Value <{code}> not HEX or length wrong!")
    record = ctx.define(f"SD_BELL_{code}", MODULE)
    record.internals["DEF"] = f"{protocol} {code}"
    if protocol == "41":
        record.internals["doubleCode"] = "Code alternates between two RAWMSG"
    record.attributes.setdefault("model", _model_of(protocol))
    return record


def check_attr(record: DeviceRecord, name: str, value: str) -> None:
    """Perl: SD_BELL_Attr (model)."""
    if name == "model":
        check_model(record, value)


def check_model(record: DeviceRecord, model: str) -> None:
    """Perl: Attr model: the HEX-Value of the DEF must fit the model."""
    code = str(record.internals.get("DEF", "")).split(" ")[1:2]
    length = len(code[0]) if code else 0
    old = record.attr("model", "unknown")
    if model != old and model in MODELS and length != 0 and str(length) not in MODELS[model]["hex_lengh"]:
        raise DeviceError(
            f"You want to choose the {old} model to {model}. Your HEX-Value in DEF with a length of "
            f"{length} are not allowed on this model!"
        )


def _by_def(ctx: DeviceContext, definition: str) -> DeviceRecord | None:
    return next((r for r in ctx.devices.values() if r.module == MODULE and r.internals.get("DEF") == definition), None)


# Perl: Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    protocol_text, raw = msg.dmsg.split("#")[0:2]
    protocol = re.sub(r"^[u|U|P](\d+)", r"\1", protocol_text)
    hlen = len(raw)
    bits = bin_str(raw)
    model_name = _model_of(protocol)
    device_code = raw
    state = "ring"
    battery: str | None = None
    data: dict[str, Any] = ctx.module_data.setdefault(MODULE, {})
    now = ctx.clock()

    if protocol == "41":
        known = "0"
        for definition in sorted(str(r.internals.get("DEF", "")) for r in ctx.devices.values() if r.module == MODULE):
            if raw in definition:
                known = definition.split(" ")[1]
        data.setdefault("doubleCode_Time", 0.0)
        if now - data["doubleCode_Time"] > 15 and known == "0":
            data.pop("doubleCode", None)
            data["doubleCode_Time"] = now
            return []
        if MODELS[model_name]["doubleCode"] == "yes" and known == "0":
            if "doubleCode" not in data:
                data["doubleCode"] = f"{raw}_doubleCode"
                data["doubleCode_Time"] = now
                return []
            if "_doubleCode" in data["doubleCode"]:  # check of 2 RAWMSG
                if raw not in data["doubleCode"]:
                    data["doubleCode"] = data["doubleCode"].split("_")[0] + "_" + raw
            elif raw not in data["doubleCode"]:  # Other MSG are registered
                return []
            device_code = data["doubleCode"]
        else:
            device_code = known
    elif protocol == "42":
        if hlen > 7:
            device_code = device_code[:7]
    elif protocol == "96":
        checksum = (hex_(raw[0:2]) + hex_(raw[2:4]) + hex_(raw[4:6]) + hex_(raw[6:8])) & 0xFF
        if checksum != hex_(raw[8:10]):
            return []
        device_code = f"{hex_(raw[2:8]) & 0x7FFFFF:06X}"  # mask alarm bit
        if bits[8:9] == "1":
            state = "Alarm"
        if hlen == 12:
            battery = "ok" if bits[41:42] == "0" else "low"
    elif protocol == "112":
        device_code = device_code[:9]
    devicedef = f"{protocol} {device_code}"

    record = _by_def(ctx, devicedef)
    if record is None:  # FHEM: UNDEFINED -> autocreate
        try:
            record = define(ctx, [protocol, device_code])
        except DeviceError:
            return []
        if protocol == "96":  # FHEM sets the model with the first message (STATE ???)
            record.attributes["model"] = "Grothe_Mistral_SE_03" if hlen == 12 else "Grothe_Mistral_SE_01"
    if record.ignored:
        return []
    record.internals["lastMSG"] = raw
    record.internals["bitMSG"] = bits
    update = ReadingsUpdate(record, now)
    update.bulk("state", state)
    if battery:
        update.bulk("batteryState", battery)
    return [device_message(msg, record, str(record.attr("model", "unknown")), update.values)]


def commands(record: DeviceRecord) -> list[str]:
    protocol = str(record.internals.get("DEF", "")).split(" ")[0]
    return ["ring", "Alarm"] if protocol == "96" else ["ring"]


# Perl: Set
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    if cmd not in commands(record):
        raise DeviceError(f"Unknown argument {cmd}, choose one of {' '.join(commands(record))}")
    protocol, _, code = str(record.internals.get("DEF", "")).partition(" ")
    model = str(record.attr("model", "unknown"))
    repeats = str(record.attr("repeats", "5"))
    if protocol == "96":  # only Grothe_Mistral_SE
        ident = code
        if cmd == "Alarm":  # set alarm bit
            ident = f"{hex_(ident[0:6]) | 0x800000:06X}"
        checksum = (0x47 + hex_(ident[0:2]) + hex_(ident[2:4]) + hex_(ident[4:6])) & 0xFF
        msg = f"SC;;R={repeats};SR;R=1;P0=1500;P1=-215;D=01;SM;R=1;C=215;D=47{ident}{checksum:02X}"
        if record.attr("model", "Grothe_Mistral_SE_01") == "Grothe_Mistral_SE_03":
            msg += "3F"
        write = Write("raw", msg + ";")
    else:
        raw = code.split("_")[0] if re.search(r"[0-9a-fA-F]_[0-9a-fA-F]", code) else code
        msg = f"P{protocol}#" + (raw + "0123456" if protocol == "112" else bin_str(raw))  # 112: cc1101 RX FIFO
        msg += "#R135" if model == "Heidemann_|_Heidemann_HX_|_VTX-BELL" else f"#R{repeats}"
        write = Write("sendMsg", msg)
    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("state", cmd)
    return SetResult((write,), device_message(_SET_MSG, record, model, update.values))


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


register(
    MODULE,
    parse,
    match=r"^P(?:15|32|41|42|57|79|96|98|112)#.*",
    autocreate={r"SD_BELL.*": "4:180"},
    define=define,
    set_=set_,
    commands=commands,
    attr=check_attr,
)
