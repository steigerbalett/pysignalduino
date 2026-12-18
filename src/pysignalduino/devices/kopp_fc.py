"""Port of FHEM/10_KOPP_FC.pm: Kopp Free Control switches, dimmers and blinds (868 MHz, P102).

FHEM has no autocreate for KOPP_FC: a device must be defined (``keycode
transmittercode1 transmittercode2 [keycode2] [keycode3]``). The device id is
``KOPP_FC_<transmittercode1>_<keycode>``.

Sending: FHEM's SIGNALduino_Write ``k`` looks up the device by its codes and
keeps the block counter ``blkctr`` there; here it is kept on the device that
sends (FHEM finds no device for the stop key F7 and long presses).
"""

from __future__ import annotations

import re

from .._perl import hex_
from ..parser import DecodedMessage
from ..sd_protocols import preparing_send_kopp_fc
from . import DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "KOPP_FC"

CODES = {
    "01": "on",
    "02": "off",
    "03": "toggle",
    "04": "dimm",
    "05": "stop",
    "06": "up",
    "07": "down",
    "08": "top",
    "09": "bottom",
}
C2B = {v: k for k, v in CODES.items()}
MODELS = {
    "Switch_8080_01": "Switch",
    "Switch_8080_01_2Key": "Switch_2KeyMode",
    "Blind_8080_02": "Blind",
    "Timer_8080_04": "TimerSwitch",
    "Dimm_8011_00": "Dimmer",
    "Dimm_8011_00_3Key": "Dimmer_3KeyMode",
}
MODEL_SETS = {
    "Dimmer": "dimm stop on off",
    "Dimmer_3KeyMode": "dimm stop on off",
    "TimerSwitch": "on off short",
    "Blind": "top bottom up down stop",
    "Switch": "on off",
    "Switch_2KeyMode": "on off",
}


# Perl: KOPP_FC_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    usage = "wrong syntax: define <name> KOPP_FC keycode(Byte) transmittercode1(2Byte) transmittercode2(Byte)"
    if len(words) < 2:
        raise DeviceError(usage)
    if not re.fullmatch(r"[a-fA-F0-9]{2}", words[0]):
        raise DeviceError("Define: wrong keycode format: specify a 2 digit hex value ")
    if not re.fullmatch(r"[a-fA-F0-9]{4}", words[1]):
        raise DeviceError("Define: wrong transmittercode1 format: specify a 4 digit hex value ")
    if len(words) < 3 or not re.fullmatch(r"[a-fA-F0-9]{2}", words[2]):
        raise DeviceError("Define: wrong transmittercode2 format: specify a 2 digit hex value ")
    keycode, tc1, tc2 = words[0].upper(), words[1].upper(), words[2].upper()
    record = ctx.define(f"KOPP_FC_{tc1}_{keycode}", MODULE)
    codes = {"1": f"{tc1} {keycode}"}
    record.internals.update(DEF=" ".join(words), KEYCODE=keycode, TRANSMITTERCODE1=tc1, TRANSMITTERCODE2=tc2)
    record.internals["KEYCODE2"] = ""
    record.internals["KEYCODE3"] = ""
    n = 2
    if len(words) > 3 and re.fullmatch(r"[a-fA-F0-9]{2}", words[3]):
        record.internals["KEYCODE2"] = words[3].upper()
        codes[str(n)] = f"{tc1} {words[3].upper()}"
        n += 1
    if len(words) > 4 and re.fullmatch(r"[a-fA-F0-9]{2}", words[3]):  # Perl checks $a[5] here too
        record.internals["KEYCODE3"] = words[4].upper()
        codes[str(n)] = f"{tc1} {words[4].upper()}"
    codes["stop"] = f"{tc1} F7"
    record.internals["CODE"] = codes
    record.internals["TIMEOUT"] = "00000"
    return record


def _by_code(ctx: DeviceContext, code: str) -> list[DeviceRecord]:
    """Perl: $modules{KOPP_FC}{defptr}{$code}."""
    return [d for d in ctx.devices.values() if d.module == MODULE and code in d.internals.get("CODE", {}).values()]


def _long(keycode: str) -> str:
    return f"{hex_(keycode) + 128:x}".upper()


# Perl: KOPP_FC_Set + KOPP_FC_SendCommand + SIGNALduino_Write 'k'
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    cmd_lc = cmd.lower()
    modl = MODELS.get(str(record.attr("model"))) if record.attr("model") is not None else None
    if cmd not in C2B:
        choices = MODEL_SETS.get(modl or "") or (" ".join(sorted(C2B)) + " Claus")
        raise DeviceError(f"[Kopp_FC_Set] unknown command <{cmd_lc}>, choose one of {choices}")
    others = []
    message = None
    code = record.internals["CODE"]["1"]
    for other in _by_code(ctx, code):  # devices with the same code and model get the new state too
        if modl is not None and other.attr("model") is not None and MODELS.get(str(other.attr("model"))) == modl:
            update = ReadingsUpdate(other, ctx.clock())
            update.bulk("state", cmd_lc)
            other.internals["STATE"] = cmd_lc
            dm = device_message(_SET_MSG, other, MODULE, update.values)
            if other is record:
                message = dm
            else:
                others.append(dm)
    keycode = str(record.internals["KEYCODE"])
    key2, key3 = str(record.internals.get("KEYCODE2", "")), str(record.internals.get("KEYCODE3", ""))
    keycodehex: str | None = None
    if cmd_lc == "stop":
        keycodehex = "F7"
    elif cmd_lc == "dimm":
        keycodehex = _long(keycode)
    elif modl in ("Dimmer", "Switch"):
        if cmd_lc in ("on", "off"):
            keycodehex = keycode
    elif modl == "Dimmer_3KeyMode":
        if cmd_lc == "on" and key2 != "":
            keycodehex = key2
        if cmd_lc == "off" and key3 != "":
            keycodehex = key3
    elif modl == "Switch_2KeyMode":
        if cmd_lc == "on":
            keycodehex = keycode
        elif cmd_lc == "off" and key2 != "":
            keycodehex = key2
    elif modl == "Blind":
        if cmd_lc == "top":
            keycodehex = keycode
        elif cmd_lc == "bottom" and key2 != "":
            keycodehex = key2
        elif cmd_lc == "up":
            keycodehex = _long(keycode)
        elif cmd_lc == "down" and key2 != "":
            keycodehex = _long(key2)
    else:  # Perl: elsif($cmd eq 'on'|| 'off' || 'toggle') is always true
        keycodehex = keycode
    if keycodehex is None:
        raise DeviceError(f"{record.device_id}: no key code for {cmd_lc}")  # Perl sends an undefined key code
    blkctr = int(record.internals.get("blkctr", 0))
    raw = preparing_send_kopp_fc(
        f"{blkctr:02x}",
        keycodehex,
        str(record.internals["TRANSMITTERCODE1"]),
        str(record.internals["TRANSMITTERCODE2"]),
    )
    record.internals["blkctr"] = blkctr + 1
    if message is None:
        message = device_message(_SET_MSG, record, MODULE, [])
    return SetResult((Write("raw", raw),), message, tuple(others))


def _toggle(old: str) -> str:
    return {"off": "on", "on": "off", "stop": "off"}.get(old, "on")


# Perl: KOPP_FC_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    data = msg.dmsg
    if not data.startswith("kr"):
        return []
    tc1 = data[4:8].upper()
    keycode = data[10:12].upper()
    special = "short"
    if keycode == "F7":
        code = f"{tc1} F7"
        special = "stop"
    else:
        dez = hex_(keycode)
        if dez >= 128:
            special = "long"
            keycode = f"{dez - 128:02x}".upper()
        code = f"{tc1} {keycode}"
    found = []
    for record in _by_code(ctx, code):
        if record.ignored:
            return []
        old = str(record.reading("state", ""))
        model = record.attr("model")
        key1 = record.internals["KEYCODE"]
        key2, key3 = record.internals.get("KEYCODE2", ""), record.internals.get("KEYCODE3", "")
        state = None
        devicefound = True
        if model == "Dimm_8011_00_3Key":
            if special == "short" and keycode == key1:
                state = _toggle(old)
            elif special == "long" and keycode == key1:
                state = "dimm"
            elif special == "stop":
                if old in ("dimm", "stop"):
                    state = "stop"
            elif keycode == key2:
                state = "on"
            elif keycode == key3:
                state = "off"
        elif model == "Dimm_8011_00":
            if special == "short" and keycode == key1:
                state = _toggle(old)
            elif special == "long" and keycode == key1:
                state = "dimm"
            elif special == "stop" and old in ("dimm", "stop"):
                state = "stop"
        elif model == "Blind_8080_02":
            if special == "short" and keycode == key1:
                state = "top"
            elif special == "long" and keycode == key1:
                state = "up"
            if special == "short" and keycode == key2:
                state = "bottom"
            elif special == "long" and keycode == key2:
                state = "down"
            elif special == "stop" and old in ("up", "down", "stop"):
                state = "stop"
        elif model == "Switch_8080_01_2Key":
            if keycode == key1:
                state = "on"
            elif keycode == key2:
                state = "off"
        elif special != "stop":
            state = "off" if old == "on" else "on"
        else:
            devicefound = False
        if devicefound:
            update = ReadingsUpdate(record, ctx.clock())
            # Perl: readingsSingleUpdate with an undefined state writes an empty reading
            update.bulk("state", "" if state is None else state)
            found.append(device_message(msg, record, str(model or MODULE), update.values))
    return found


def commands(record: DeviceRecord) -> list[str]:
    modl = MODELS.get(str(record.attr("model"))) if record.attr("model") is not None else None
    if modl == "TimerSwitch":
        return ["on", "off"]  # "short" is not a KOPP_FC code
    return MODEL_SETS.get(modl or "", " ".join(sorted(C2B))).split()


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


register(
    MODULE,
    parse,
    match=r"^kr.*",
    define=define,
    set_=set_,
    commands=commands,
)
