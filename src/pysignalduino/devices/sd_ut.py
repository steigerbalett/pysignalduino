"""Port of FHEM/14_SD_UT.pm: remote controls, switches and alarm sensors of many brands.

The model table ``%models`` is generated into ``data/sd_ut_models.json`` by
``tools/export_module_data.py``. FHEM's device is ``define <name> SD_UT <model>
<code>``; the device id here is FHEM's name ``<model>_<code>``.

A message FHEM cannot assign to a model goes to the device
``unknown_please_select_model``; :func:`select_model` is FHEM's ``attr <device>
model <model>`` on it and gives the device of that model. Perl iterates
``%models`` in hash order; here the order of the table is used.
"""

from __future__ import annotations

import json
import re
from functools import cache
from importlib import resources
from typing import Any

from .._perl import bin_str, num, oct_, oct_bin
from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, Reading, ReadingsUpdate

MODULE = "SD_UT"
UNKNOWN = "unknown_please_select_model"
_BUTTON_KEY = re.compile(r"^[0-1]+")


@cache
def models() -> dict[str, dict[str, Any]]:
    """``%models`` of 14_SD_UT.pm."""
    text = resources.files(__package__).joinpath("data/sd_ut_models.json").read_text(encoding="utf-8")
    data: dict[str, dict[str, Any]] = json.loads(text)["data"]
    return data


models()  # read with the module (Home Assistant imports the device modules in its executor), not in an event loop


def _typ(model: str) -> str:
    return str(models().get(model, {}).get("Typ", ""))


def device_id(model: str, code: str | None) -> str:
    return UNKNOWN if model == "unknown" else f"{model}_{code}"


# Perl: SD_UT_bin2tristate
def bin2tristate(bits: str) -> str:
    table = {"00": "0", "10": "F", "11": "1"}
    return "".join(table.get(bits[n : n + 2], "") for n in range(0, len(bits), 2))


# Perl: SD_UT_tristate2bin
def tristate2bin(code: str) -> str:
    table = {"0": "00", "F": "10", "1": "11"}
    return "".join(table.get(c, "") for c in code)


def _hex(text: str) -> int:
    return int(text, 16) if text and all(c in "0123456789abcdefABCDEF" for c in text) else 0


def _onoff(bits: str, one: str, zero: str) -> str:
    return "|".join(one if b == "1" else zero for b in bits)


_DEFINE_CHECKS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("CAME_TOP_432EV", "Novy_840029", "Novy_840039", "Unitec_47031"), r"^[0-9a-fA-F]{2}", "{2}"),
    (("SA_434_1_mini", "QUIGG_DMV", "TR_502MSV", "BeSmart_S4", "BeEasy_TX"), r"^[0-9a-fA-F]{3}", "{3}"),
    (
        (
            "SF01_01319004",
            "SF01_01319004_Typ2",
            "Chilitec_22640",
            "KL_RF01",
            "RCnoName20",
            "RCnoName20_09",
            "RCnoName20_10",
            "RCnoName128",
            "DC_1961_TG",
            "xavax",
            "BF_301",
            "Meikee_21",
            "Meikee_24",
            "Lumention_RFSETCCT",
            "RCnoName130",
            "CREATE_6601TL",
            "HA_HX2",
            "Hamulight_AB",
        ),
        r"^[0-9a-fA-F]{4}",
        "{4}",
    ),
    (("CREATE_6601L", "RCnoName127", "RCnoName20_15"), r"^[0-9a-fA-F]{5}", "{5}"),
    (("RC_10",), r"^[0-9a-fA-F]{4}_([ABCD]|all)$", "{4}_[ABCD]|[all]"),
    (("MD_2003R", "MD_210R", "MD_2018R", "Navaris", "AC114_01B", "Visivo"), r"^[0-9a-fA-F]{6}", "{6}"),
    (("HSM4", "Krinner_LUMIX", "Momento"), r"^[0-9a-fA-F]{7}", "{7}"),
    (("Tedsen_SKX1xx", "Tedsen_SKX2xx", "Tedsen_SKX4xx", "Tedsen_SKX6xx"), r"^[01fF]{7}$", "tristate {7}"),
    (("Techmar",), r"^[0-9a-fA-F]{8}$", "{8}"),
    (("HS1_868_BS",), r"^[0-9a-fA-F]{9}", "{9}"),
    (("LED_XM21_0",), r"^[0-9a-fA-F]{14}", "{14}"),
    (("TR401",), r"^[0-9]_[1-4]", "[0-9]_[1-4]"),
    (("TC6861",), r"^[0-9A-F]{3}_[1-3]$", "[0-9A-F]{3}_[1-3]"),
)


# Perl: SD_UT_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if len(words) < 1 or len(words) > 3:
        raise DeviceError("wrong syntax: define <name> SD_UT <model> <HEX-Value> <optional IODEV>")
    model = words[0]
    code = words[1] if len(words) > 1 else ""
    if model not in models():
        raise DeviceError(f"wrong <model> {model} (allowed modelvalues: {' | '.join(sorted(models()))})")
    if model == "unknown" and code:
        raise DeviceError(f"wrong define: <model> {model} need no HEX-Value to define!")
    if model in ("RH787T", "Buttons_five", "Buttons_six", "TR60C1"):
        if len(code) > 1:
            raise DeviceError(f"wrong HEX-Value! {model} must have one HEX-Value")
        if not re.match(r"^[0-9a-fA-F]", code):
            raise DeviceError(f"wrong HEX-Value! ({code}) {model} HEX-Value are not (0-9 | a-f | A-F)")
    if model == "OR28V" and (len(code) > 2 or not code.isdigit() or not 1 <= int(code) <= 16):
        raise DeviceError(f"wrong address! ({code}) {model} must be an number between 1 - 16")
    for names, pattern, text in _DEFINE_CHECKS:
        if model in names and not re.match(pattern, code):
            raise DeviceError(f"wrong HEX-Value! ({code}) {model} HEX-Value to short | long or not {text}")

    record = ctx.define(device_id(model, code), MODULE)
    record.internals["DEF"] = model if model == "unknown" else f"{model} {code}"
    record.internals.setdefault("lastMSG", "no data")
    record.internals.setdefault("bitMSG", "no data")
    record.attributes.setdefault("model", model)
    return record


def _by_def(ctx: DeviceContext, definition: str) -> DeviceRecord | None:
    """Perl: ``$modules{SD_UT}{defptr}{$devicedef}``."""
    for record in ctx.devices.values():
        if record.module == MODULE and record.internals.get("DEF") == definition:
            return record
    return None


class _Undefined(Exception):
    def __init__(self, model: str, code: str) -> None:
        super().__init__(model)
        self.model = model
        self.code = code


# Perl: SD_UT_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    try:
        return _parse(msg, ctx)
    except _Undefined as new:
        # FHEM: UNDEFINED -> autocreate defines the device, the next message reaches it
        define(ctx, [new.model] if new.model == "unknown" else [new.model, new.code])
        return _parse(msg, ctx)


def _parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    m = models()
    protocol_text, raw = msg.dmsg.split("#", 1)[0], msg.dmsg.split("#")[1]
    protocol_text = re.sub(r"^[u|U|P](\d+)", r"\1", protocol_text)
    protocol = num(protocol_text)
    hlen = len(raw)
    bits = bin_str(raw)
    blen = hlen * 4
    model = "unknown"

    found: DeviceRecord | None = None
    device_code: Any = ""
    devicedef: str | None = None
    zone_read = usersystem = device_typ = contact = keepalive = sabotage = battery_state = None
    state: Any = "unknown"
    tristate_code = None
    rolling_code: int | None = None

    def look(definition: str) -> None:
        nonlocal devicedef, found
        devicedef = definition
        found = _by_def(ctx, definition)

    if hlen == 3:
        if not found and protocol in (29, 30):
            device_code = raw[2:3]
            look(f"Buttons_five {device_code}")
        if not found and protocol in (29, 30):
            device_code = raw[2:3]
            look(f"Buttons_six {device_code}")
        if not found and protocol in (81, 83, 86):
            device_code = raw
            look(f"SA_434_1_mini {device_code}")
        if protocol in (30, 83):
            if not found:
                device_code = raw[0:2]
                look(f"Unitec_47031 {device_code}")
            if not found:
                button = bits[6:12]
                if button in m["RH787T"]:
                    device_code = f"{oct_bin(bits[1:5]):X}"
                    look(f"RH787T {device_code}")
                button = bits[10:12]
                if button in m["BeEasy_TX"]:
                    device_code = f"{oct_bin(bits[0:10] + '00'):03X}"
                    look(f"BeEasy_TX {device_code}")
        if not found and protocol in (86, 81):
            device_code = raw[0:2]
            look(f"CAME_TOP_432EV {device_code}")
        if not found and protocol == 114 and bits[-5:] == "11111":
            model = "TR401"
            house_no = int(num(raw[1:2])) >> 1
            ch = bits[1:4]
            if ch not in m[model]["ch"]:
                return []
            ch = m[model]["ch"][ch]
            device_code = f"{house_no}_{ch}"
            look(f"{model} {device_code}")

    if hlen in (3, 5):
        if not found and protocol in (86, 81):
            device_code = raw[0:2]
            look(f"Novy_840029 {device_code}")
        if not found and protocol in (86, 81):
            device_code = raw[0:2]
            look(f"Novy_840039 {device_code}")

    if hlen == 4 and not found and protocol == 104:
        device_code = raw[0:1]
        look(f"TR60C1 {device_code}")

    if hlen == 5:
        if not found and protocol == 14:
            device_code = raw[0:4]
            look(f"Chilitec_22640 {device_code}")
        if not found and protocol == 34:
            device_code = raw[0:3]
            look(f"QUIGG_DMV {device_code}")
        if not found and protocol == 34:
            device_code = raw[0:3]
            look(f"TR_502MSV {device_code}")
        if not found and protocol == 46:
            device_code = bin2tristate(bits[0:14])
            for variant in ("Tedsen_SKX1xx", "Tedsen_SKX2xx", "Tedsen_SKX4xx", "Tedsen_SKX6xx"):
                if not found:
                    look(f"{variant} {device_code}")
        if protocol == 68:
            check = (oct_bin(bits[9:16]) + oct_bin(bits[16:20] + "0000") + 85) & 0x7F
            if check != oct_bin(bits[1:8]):
                return []  # OR28V checksum error
            device_code = oct_(raw[4:5]) + 1
            look(f"OR28V {device_code}")
            model = "OR28V"
        if not found and protocol == 78:
            device_code = raw[0:3]
            look(f"BeSmart_S4 {device_code}")
        if not found and protocol == 86:
            device_code = f"{oct_bin(bits[0:14] + '00'):X}"
            for variant in ("SF01_01319004", "SF01_01319004_Typ2"):
                if not found:
                    look(f"{variant} {device_code}")

    if hlen == 6:
        if not found and protocol == 99:
            device_code = raw[0:6]
            look(f"Navaris {device_code}")
        if not found and protocol == 121:
            model = "TC6861"
            housecode = raw[1:4]
            ch = bits[16:24]
            if ch not in m[model]["ch"]:
                return []
            ch = m[model]["ch"][ch]
            device_code = f"{housecode}_{ch}"
            look(f"{model} {device_code}")
        if not found and protocol == 128:
            device_code = raw[0:4]
            look(f"RCnoName128 {device_code}")
        if not found and protocol == 130:
            device_code = raw[0:4]
            for variant in ("CREATE_6601TL", "Lumention_RFSETCCT", "RCnoName130"):
                if not found:
                    look(f"{variant} {device_code}")
        if not found and protocol == 132:
            device_code = raw[0:4]
            look(f"HA_HX2 {device_code}")

    if hlen in (6, 7) and not found and protocol == 118:
        device_code = raw[0:4]
        for variant in ("Meikee_21", "Meikee_24"):
            if not found:
                look(f"{variant} {device_code}")

    if hlen == 8:
        if not found and protocol == 20:
            device_code = raw[0:4]
            button = bits[16:31]
            if button in m["RCnoName20"]:
                model = "RCnoName20"
                look(f"{model} {device_code}")
            xor = 0
            for n in range(8):
                xor ^= _hex(raw[n : n + 1])
            if xor == 10:
                button = bits[16:24]
                for variant in ("RCnoName20_09", "RCnoName20_10", "DC_1961_TG"):
                    if button in m[variant] and not found:
                        model = variant
                        look(f"{model} {device_code}")
                if not found:
                    button = bits[20:24]
                if button in m["CREATE_6601L"] and not found:
                    device_code = raw[0:5]
                    model = "CREATE_6601L"
                    look(f"{model} {device_code}")
                if not found:
                    button = bits[20:25]
                if button in m["RCnoName20_15"] and not found:
                    device_code = raw[0:5]
                    model = "RCnoName20_15"
                    look(f"{model} {device_code}")
        if not found and protocol == 22:
            total = sum(_hex(raw[n : n + 2]) for n in range(0, 6, 2))
            if (total - 83) & 0xFF != _hex(raw[6:8]):
                return []  # Hamulight_AB checksum error
            device_code = raw[0:4]
            state = bits[16:24]
            model = "Hamulight_AB"
            look(f"Hamulight_AB {device_code}")
        if not found and protocol == 92:
            device_code = raw[0:7]
            look(f"Krinner_LUMIX {device_code}")
        if not found and protocol == 127:
            device_code = raw[0:5]
            look(f"RCnoName127 {device_code}")

    if hlen == 9:
        if protocol in (91, 91.1):
            xor_check = 0
            for nibble in raw[0:9]:
                xor_check ^= _hex(nibble)
            if xor_check != 0:
                return []  # Atlantic Security XOR check failed
            model = {"E": "MD_210R", "4": "MD_2018R", "C": "MD_2003R"}.get(raw[7:8], "")
            if not model:
                return []  # unknown model of Atlantic Security
            device_typ = m[model]["Typ"]
            device_code = raw[0:6]
            if not found:
                look(f"{model} {device_code}")
        if not found and protocol == 90:
            button = m["RC_10"]["buttons"].get(bits[20:23])
            if button is None:
                return []
            device_code = raw[0:4]
            look(f"RC_10 {device_code}_{button}")
            if button != "all":
                state = "on" if bits[23:24] == "1" else "off"
            else:
                state = bits[20:24]
                state = {"0100": "on", "1000": "off"}.get(state, state)
                # a message of the device _all sets the channels A-D
                for channel in "ABCD":
                    other = _by_def(ctx, f"RC_10 {device_code}_{channel}")
                    if other is not None:
                        other.readings["state"] = Reading(state, ctx.clock())
        if not found and protocol in (93, 90):
            device_code = raw[0:4]
            look(f"KL_RF01 {device_code}")

    if hlen == 10:
        if not found and protocol == 26:
            if _hex(raw[0:4]) + _hex(raw[4:8]) != 65535:
                return []  # xavax: nibble 0-3 must be inverted 5-8
            if _hex(raw[8:9]) + _hex(raw[9:10]) != 15:
                return []
            device_code = raw[0:4]
            look(f"xavax {device_code}")
            model = "xavax"
        elif not found and protocol == 97:
            total = sum(_hex(raw[n : n + 2]) for n in range(0, 8, 2))
            if total != _hex(raw[8:10]):
                return []  # Momento checksum error
            device_code = raw[0:7]
            look(f"Momento {device_code}")
            model = "Momento"
        elif not found and protocol == 105:
            total = sum(oct_bin(bits[n : n + 8][::-1]) for n in range(0, 40, 8))
            if total & 0xFF != 1:
                return []  # BF_301 checksum error
            if raw[6:8] != "83":
                return []  # not a BF-301
            device_code = raw[0:4]
            look(f"BF_301 {device_code}")
            model = "BF_301"

    if hlen == 11 and protocol == 69:
        device_code = raw[2:11]
        if not found:
            look(f"HS1_868_BS {device_code}")
        device_code = raw[2:9]
        if not found:
            look(f"HSM4 {device_code}")

    if hlen == 13 and protocol == 95:
        if _hex(raw[8:10]) ^ _hex(raw[10:12]) != 255:
            return []  # Techmar: byte 5 must be inverted byte 4
        device_code = raw[0:8]
        look(f"Techmar {device_code}")
        model = "Techmar"

    if hlen == 14 and protocol == 24:
        total = (97 + sum(_hex(raw[n : n + 2]) for n in range(0, 10, 2))) & 0xFF
        if total != _hex(raw[10:12]):
            return []  # Visivo checksum error
        device_code = raw[2:8]
        if not found:
            look(f"Visivo {device_code}")
        model = "Visivo"

    if hlen in (15, 16) and not found and protocol == 76:
        device_code = raw[0:14]
        look(f"LED_XM21_0 {device_code}")

    if hlen == 17 and protocol == 56:
        total = (93 + sum(_hex(raw[n : n + 2]) for n in range(0, 14, 2))) & 0xFF
        if total != _hex(raw[14:16]):
            return []  # Celexon/Alphavision checksum error
        device_code = raw[2:8]
        if not found:
            look(f"AC114_01B {device_code}")
        model = "AC114_01B"

    # unknown
    if not found:
        look("unknown")
    if not found:
        raise _Undefined(model, str(device_code))

    record = found
    assert record is not None
    if record.ignored:
        return []
    record.internals["lastMSG"] = raw
    record.internals["bitMSG"] = bits
    record.internals["protocol"] = protocol_text
    device_code = None
    model = str(record.attr("model", "unknown"))
    now = ctx.clock()
    update = ReadingsUpdate(record, now)

    if protocol in (30, 83):
        if model == "RH787T":
            state = bits[6:12]
            device_code = bits[1:5]
            if bits[0:1] != "0" or bits[5:6] != "1":
                return []  # fixed bits wrong
            device_code = f"{device_code} ({_onoff(device_code, 'off', 'on')})"
        elif model == "BeEasy_TX":
            state = bits[10:12]
            device_code = bits[0:10] + "00"
        elif model == "Unitec_47031":
            state = bits[11:12]
            device_code = bits[0:8]
            device_code = f"{device_code} ({_onoff(device_code, 'on', 'off')})"
            zone = bits[8:11]
            zone_read = f"{zone} ({_onoff(zone, 'on', 'off')}) - Zone "
            if oct_bin(zone) < 6:
                zone_read += str(oct_bin(zone) + 1)
                usersystem = "Unitec 47121"
            else:
                zone_read += str(oct_bin(zone) - 5)
                if oct_bin(zone) == 6:
                    usersystem = "Unitec 47125 or Friedland"
                if oct_bin(zone) == 7:
                    usersystem = "Unitec 47125"
    elif model in ("Buttons_five", "Buttons_six") and protocol in (29, 30):
        state = bits[0:6]
        device_code = bits[8:12]
        if bits[6:7] != "1" or bits[7:8] != "1":
            return []  # fixed bits wrong
        device_code = f"{device_code} ({_onoff(device_code, 'off', 'on')})"
    elif model.startswith("Tedsen_SKX") and protocol == 46:
        state = bits[14:18]
        tristate_code = bin2tristate(bits[:-2])
    elif model == "SA_434_1_mini" and protocol in (81, 83, 86):
        state = "receive"
    elif model in ("QUIGG_DMV", "TR_502MSV", "BeSmart_S4") and protocol == {"BeSmart_S4": 78}.get(model, 34):
        state = bits[12:20]
        device_code = bits[0:12]
    elif model == "Novy_840029" or (model == "Novy_840039" and protocol in (86, 81)):
        state = bits[8:] if hlen == 3 else bits[8:18]
        device_code = bits[0:8]
    elif model == "CAME_TOP_432EV" and protocol in (86, 81):
        state = bits[8:]
        device_code = bits[0:8]
    elif model in ("SF01_01319004", "SF01_01319004_Typ2") and protocol == 86:
        state = bits[14:18]
        if blen >= 14:
            device_code = bits[0:14] + "00"
        device_code = f"{oct_bin(device_code or ''):X}"
    elif model == "OR28V" and protocol == 68:
        state = bits[10:16]
        device_code = raw[4:5]
    elif model == "HS1_868_BS" and protocol == 69:
        state = "receive"
        device_code = bits[8:36]
    elif model == "HSM4" and protocol == 69:
        state = bits[36:40]
        device_code = bits[8:36]
    elif model == "Chilitec_22640" and protocol == 14:
        state = bits[16:20]
        device_code = bits[0:16]
    elif model == "LED_XM21_0" and protocol == 76:
        device_code = bits[0:56]
        state = bits[56:64]
    elif model == "Krinner_LUMIX" and protocol == 92:
        device_code = bits[0:28]
        state = bits[28:32]
    elif protocol in (91, 91.1):
        sabotage = ("closed", "open")[int(bits[24:25] or 0)]
        contact_bit = int(bits[25:26] or 0)
        battery_state = ("ok", "warning")[int(bits[26:27] or 0)]
        keepalive = ("event", "periodically")[int(bits[27:28] or 0)]
        if model == "MD_210R":
            contact = ("closed", "open")[contact_bit]
            state = "normal" if sabotage == "closed" and contact == "closed" else "warning"
        elif model in ("MD_2018R", "MD_2003R"):
            contact = ("no Alarm", "Alarm")[contact_bit]
            sabotage = None
            state = "normal" if contact == "no Alarm" else "warning"
    elif model == "RC_10" and protocol == 90:
        nibble4 = bits[16:20]
        nibble5 = bits[20:24]
        nibble6to8 = bits[24:33]
        update.bulk("x_n4", nibble4)
        if state == "on":
            update.bulk("x_n5-8_on", nibble5 + nibble6to8)
        if state == "off":
            update.bulk("x_n5-8_off", nibble5 + nibble6to8)
        device_code = bits[0:16]
    elif model == "KL_RF01" and protocol == 93:
        state = bits[16:20]
        inverted = bits[24:28].translate(str.maketrans("01", "10"))
        device_code = bits[0:16]
        if state != inverted:
            return []  # nibble 4 must be inverted nibble 6
    elif model == "Techmar" and protocol == 95:
        state = bits[32:40]
        device_code = raw[0:8]
    elif model == "RCnoName20" and protocol == 20:
        state = bits[16:31]
        device_code = raw[0:4]
    elif model in ("RCnoName20_09", "RCnoName20_10", "DC_1961_TG") and protocol == 20:
        state = bits[16:24]
        device_code = raw[0:4]
        rolling_code = _hex(raw[6:7])
        update.bulk("rollingCode", rolling_code)
    elif model == "CREATE_6601L" and protocol == 20:
        state = bits[20:24]
        device_code = raw[0:5]
        rolling_code = _hex(raw[6:7])
        update.bulk("rollingCode", rolling_code)
    elif model == "RCnoName20_15" and protocol == 20:
        state = bits[20:25]
        device_code = raw[0:5]
        rolling_code = oct_bin(bits[25:28])
        update.bulk("rollingCode", rolling_code)
    elif model == "xavax" and protocol == 26:
        state = bits[32:40]
        device_code = raw[0:4]
    elif model == "Momento" and protocol == 97:
        state = bits[28:32]
        device_code = raw[0:7]
    elif model == "Navaris" and protocol == 99:
        state = "receive"
    elif model == "TR60C1" and protocol == 104:
        state = bits[4:16]
        device_code = raw[0:1]
    elif model == "BF_301" and protocol == 105:
        state = bits[20:24]
        device_code = raw[0:4]
    elif model == "AC114_01B" and protocol == 56:
        state = bits[48:56]
        device_code = raw[2:8]
        if state == "00100100":  # command 2, the remote sends it after up or down
            return [device_message(msg, record, model, update.values)]
    elif model == "Visivo" and protocol == 24:
        state = bits[32:40]
        device_code = raw[2:8]
        if state == "00000001":  # command 2, the remote sends it after up
            return [device_message(msg, record, model, update.values)]
    elif model == "TR401":
        state = bits[0:1]
        device_code = int(num(raw[1:2])) >> 1
    elif model == "TC6861":
        state = bits[0:4]
        device_code = raw[1:4]
    elif model in (
        "RCnoName130",
        "Meikee_21",
        "Meikee_24",
        "RCnoName128",
        "CREATE_6601TL",
        "HA_HX2",
        "Hamulight_AB",
        "Lumention_RFSETCCT",
    ):
        state = bits[16:24]
        device_code = raw[0:4]
    elif model == "RCnoName127":
        state = bits[20:28]
        device_code = raw[0:5]
    else:
        update.bulk("state", "???")
        if record.attr("model", "unknown") == "unknown":
            update.bulk("unknownMSG", f"{bits}  (protocol: {protocol_text})")

    typ = _typ(model)
    if typ == "remote":
        entry = m.get(model, {})
        for key in sorted(entry):
            if key == state:
                state = entry[key]
                break
        if model == "Hamulight_AB" and isinstance(state, str) and re.match(r"^[0|1]{8}$", state):
            state = "dim"
        if model in ("Novy_840029", "Novy_840039") and isinstance(state, str) and re.match(r"^[01]+$", state):
            state = f"Please check your model. The code {device_code} is not supported."
        if model == "CREATE_6601L":
            if state == "fan_5,beeper_on_off":
                state = "beeper_on_off" if (rolling_code or 0) < 8 else "fan_5"
            if state == "fan_2,fan_direction":
                state = "fan_2" if (rolling_code or 0) < 8 else "fan_direction"

    md = model in ("MD_210R", "MD_2018R", "MD_2003R")
    if device_code is not None and typ == "remote":
        update.bulk("deviceCode", device_code)
    if contact is not None and md:
        update.bulk("contact", contact)
    update.bulk("batteryState", battery_state)
    if device_typ is not None and md:
        update.bulk("deviceTyp", device_typ)
    if keepalive is not None and md:
        update.bulk("keepalive", keepalive)
    if sabotage is not None and md:
        update.bulk("sabotage", sabotage)
    if device_code is not None and model == "Unitec_47031":
        update.bulk("System-Housecode", device_code)
    if zone_read is not None and model == "Unitec_47031":
        update.bulk("Zone", zone_read)
        update.bulk("Usersystem", usersystem)
    if state is not None and typ == "remote":
        update.bulk("LastAction", "receive")
    if state is not None and state != "unknown":
        update.bulk("state", state)
    update.bulk("tristateCode", tristate_code)
    return [device_message(msg, record, model, update.values)]


# Perl: SD_UT_Attr, attr <device> model <model> on a device with a received message
def select_model(ctx: DeviceContext, device_id_: str, new_model: str) -> DeviceRecord:
    """FHEM's ``attr <device> model <model>``: the device of that model for the last received message.

    Raises DeviceError if the model does not fit the length of the message.
    """
    m = models()
    record = ctx.get(device_id_)
    if record is None:
        raise DeviceError(f"unknown device {device_id_}")
    if new_model not in m:
        raise DeviceError(f"{device_id_}: The model {new_model} is not supported!")
    bits = record.internals.get("bitMSG", "no data")
    if bits == "no data":
        raise DeviceError(
            "Please press button again or receive more messages! Only with another message can the model be defined."
        )
    hex_length = len(str(record.internals.get("lastMSG", "0")))
    allowed = sorted(name for name, entry in m.items() if hex_length in entry.get("hex_length", []))
    if new_model not in allowed:
        raise DeviceError(f"The length of DMSG must be the same! Allowed models are: {', '.join(allowed)}")
    code = _model_code(new_model, bits)
    if code is None:
        new = define(ctx, ["unknown"])
    else:
        new = define(ctx, [new_model, code])
    new.attributes["model"] = new_model
    new.internals["lastMSG"] = record.internals.get("lastMSG")
    new.internals["bitMSG"] = bits
    return new


def _model_code(model: str, bits: str) -> str | None:
    """The device code of a model in the bits of a message (Perl: the branches of SD_UT_Attr)."""
    if model in ("RH787T",):
        return f"{oct_bin(bits[1:5]):X}"
    if model == "BeEasy_TX":
        return f"{oct_bin(bits[0:10] + '00'):03X}"
    if model == "TR60C1":
        return f"{oct_bin(bits[0:4]):X}"
    if model in ("Buttons_five", "Buttons_six"):
        return f"{oct_bin(bits[8:12]):X}"
    if model == "SA_434_1_mini":
        return f"{oct_bin(bits):03X}"
    if model.startswith("Tedsen_SKX"):
        return bin2tristate(bits[0:14])
    if model in ("Unitec_47031", "Novy_840029", "Novy_840039"):
        return f"{oct_bin(bits[0:8]):02X}"
    if model in ("QUIGG_DMV", "TR_502MSV", "BeSmart_S4"):
        return f"{oct_bin(bits[0:12]):03X}"
    if model == "CAME_TOP_432EV":
        return f"{oct_bin(bits[0:8]):X}"
    if model in ("SF01_01319004", "SF01_01319004_Typ2"):
        return f"{oct_bin(bits[0:14] + '00'):04X}"
    if model == "HS1_868_BS":
        return f"{oct_bin(bits):09X}"
    if model in ("HSM4",):
        return f"{oct_bin(bits[8:36]):07X}"
    if model == "Chilitec_22640":
        return f"{oct_bin(bits[0:16]):04X}"
    if model == "LED_XM21_0":
        return f"{oct_bin(bits[0:56]):14X}"
    if model == "Krinner_LUMIX":
        return f"{oct_bin(bits[0:28]):07X}"
    if model == "RC_10":
        code = f"{oct_bin(bits[0:16]):04X}"
        button = models()["RC_10"]["buttons"].get(bits[20:23])
        return f"{code}_{button}" if button else code
    if model == "KL_RF01":
        return f"{oct_bin(bits[0:16]):04X}"
    if model == "Techmar":
        return f"{oct_bin(bits[0:32]):08X}"
    if model == "Navaris":
        return f"{oct_bin(bits):06X}"
    if model in ("AC114_01B", "Visivo"):
        # FHEM formats all bits here, not the 24 bits it cut out first
        return f"{oct_bin(bits):06X}"
    if model in (
        "RCnoName130",
        "Meikee_21",
        "Meikee_24",
        "RCnoName20",
        "RCnoName20_09",
        "Lumention_RFSETCCT",
        "RCnoName20_10",
        "RCnoName128",
        "DC_1961_TG",
        "CREATE_6601TL",
        "HA_HX2",
    ):
        return f"{oct_bin(bits[0:16]):04X}"
    if model in ("CREATE_6601L", "RCnoName127", "RCnoName20_15"):
        return f"{oct_bin(bits[0:20]):05X}"
    return None


def _buttons(model: str) -> list[tuple[str, str]]:
    """(bits, command) of a model, in table order; CREATE_6601L has two commands on some codes."""
    result = []
    for key, value in models().get(model, {}).items():
        if _BUTTON_KEY.match(key) and isinstance(value, str):
            for command in value.split(",") if model == "CREATE_6601L" else [value]:
                result.append((key, command))
    return result


# Perl: SD_UT_Set with "?"
def commands(record: DeviceRecord) -> list[str]:
    if record.internals.get("DEF") == "unknown":
        return []
    model = str(record.attr("model", "unknown"))
    result = [command for _bits, command in _buttons(model)]
    if model == "Hamulight_AB":
        result.append("dim")
    return result


def _b(value: int, width: int) -> str:
    return format(value, f"0{width}b")


# Perl: SD_UT_Set
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    m = models()
    model = str(record.attr("model", "unknown"))
    if record.internals.get("DEF") == "unknown" or model not in m:
        raise DeviceError(f"{record.device_id}: select a model first")
    repeats = str(record.attr("repeats", "5"))
    ut_clock = record.attr("UTclock")
    definition = str(record.internals.get("DEF", "")).split(" ")
    code = definition[1] if len(definition) > 1 else ""
    proto = m[model]["Protocol"]
    msg: str | None = None
    msg_end: str | None = None
    now = ctx.clock()
    update = ReadingsUpdate(record, now)

    if model == "RH787T":
        msg, msg_end = f"{proto}#0{_b(_hex(code), 4)}1", f"#R{repeats}"
    elif model == "BeEasy_TX":
        msg, msg_end = f"{proto}#{_b(_hex(code), 12)[0:10]}", f"#R{repeats}"
    elif model == "TR60C1":
        msg = f"{proto}#{_b(_hex(code), 4)}"
        if len(cmd) < 10:
            oldstate = str(record.reading("state", "light_off_fan_off")).split("_")
            if len(oldstate) == 4:
                cmd = f"{oldstate[0]}_{oldstate[1]}_{cmd}" if len(cmd) < 8 else f"{cmd}_{oldstate[2]}_{oldstate[3]}"
        msg_end = f"#R{repeats}"
    elif model in ("Buttons_five", "Buttons_six"):
        msg, msg_end = f"{proto}#", f"11{_b(_hex(code), 4)}#R{repeats}"
    elif model == "SA_434_1_mini":
        msg, cmd = f"{proto}#{_b(_hex(code), 12)}#R{repeats}", "send"
    elif model.startswith("Tedsen_SKX"):
        msg, msg_end = f"{proto}#{tristate2bin(code)}", f"#R{repeats}"
    elif model in ("QUIGG_DMV", "TR_502MSV"):
        msg, msg_end = f"{proto}#{_b(_hex(code), 12)}", f"P#R{repeats}"
    elif model in ("Novy_840029", "Novy_840039", "CAME_TOP_432EV"):
        msg, msg_end = f"{proto}#{_b(_hex(code), 8)}", f"#R{repeats}"
        if model == "Novy_840039" and ut_clock is None:
            ut_clock = 375
    elif model in ("SF01_01319004", "SF01_01319004_Typ2"):
        msg, msg_end = f"{proto}#{_b(_hex(code), 16)[0:14]}", f"#R{repeats}"
    elif model == "HS1_868_BS":
        msg, cmd = f"{proto}#00000000{_b(_hex(code), 36)}#R{repeats}", "send"
    elif model == "HSM4":
        msg, msg_end = f"{proto}#00000000{_b(_hex(code), 28)}", f"1100#R{repeats}"
    elif model == "Chilitec_22640":
        msg, msg_end = f"{proto}#{_b(_hex(code), 16)}", f"#R{repeats}"
    elif model == "LED_XM21_0":
        msg, msg_end = f"{proto}#{_b(_hex(code), 14)}", f"#R{repeats}"
    elif model == "Krinner_LUMIX":
        msg, msg_end = f"{proto}#{_b(_hex(code), 28)}", f"#R{repeats}"
    elif model == "RC_10":
        if "0" in (
            str(record.reading("x_n5-8_on", "0")),
            str(record.reading("x_n5-8_off", "0")),
            str(record.reading("x_n4", "0")),
        ):
            raise DeviceError(f"ERROR! {record.device_id}: To send, please push button on and off again on remote.")
        code = code[0:4]
        unknown2 = str(record.reading(f"x_n5-8_{cmd}", "0"))
        msg, msg_end = f"{proto}#{_b(_hex(code), 16)}{record.reading('x_n4', '0')}{unknown2}", f"#R{repeats}"
        if str(record.internals.get("DEF", "")).endswith("_all"):
            for other in ctx.devices.values():
                other_def = str(other.internals.get("DEF", ""))
                if (
                    other.module == MODULE
                    and code in other_def
                    and re.search(r"[ABCD]$", other_def)
                    and other.reading("state", "") != cmd
                ):
                    other.readings["state"] = Reading(cmd, now)
    elif model == "KL_RF01":
        msg, msg_end = f"{proto}#{_b(_hex(code), 16)}", f"11110#R{repeats}"
    elif model == "Techmar":
        msg, msg_end = f"{proto}#{_b(_hex(code), 32)}", f"00#R{repeats}"
    elif model == "OR28V":
        msg, msg_end = f"{proto}#", f"#R{repeats}"
    elif model == "Momento":
        msg, msg_end = f"{proto}#{_b(_hex(code), 28)}", f"#R{repeats}"
    elif model == "Navaris":
        msg, cmd = f"{proto}#{_b(_hex(code), 24)}#R{repeats}", "send"
    elif model == "xavax":
        adr = _b(_hex(code), 16)
        msg, msg_end = f"{proto}#{adr}{adr.translate(str.maketrans('01', '10'))}", f"0P#R{repeats}"
    elif model == "BF_301":
        msg, msg_end = f"{proto}#{_b(_hex(code), 16)}1000", f"#R{repeats}"
    elif model == "AC114_01B":
        msg, msg_end = f"{proto}#10100011{_b(_hex(code), 24)}0000000100000000", f"1P#R{repeats}"
    elif model == "Visivo":
        msg, msg_end = f"{proto}#10011111{_b(_hex(code), 24)}", f"00010000#R{repeats}"
    elif model == "BeSmart_S4":
        msg, msg_end = f"{proto}#{_b(_hex(code), 12)}", f"#R{repeats}"
    elif model == "TR401":
        msg, msg_end = f"{proto}#", f"#R{repeats}"
    elif model == "TC6861":
        msg, msg_end = f"{proto}#P", f"#R{repeats}"
    elif model == "Hamulight_AB":
        msg, msg_end = f"{proto}#{_b(_hex(code), 16)}", "#R10"
    elif model in (
        "RCnoName130",
        "Meikee_21",
        "Meikee_24",
        "RCnoName128",
        "RCnoName20",
        "RCnoName20_09",
        "Lumention_RFSETCCT",
        "RCnoName20_10",
        "DC_1961_TG",
        "CREATE_6601TL",
        "HA_HX2",
    ):
        msg, msg_end = f"{proto}#{_b(_hex(code), 16)}", f"#R{repeats}"
    elif model in ("CREATE_6601L", "RCnoName127", "RCnoName20_15"):
        msg, msg_end = f"{proto}#{_b(_hex(code), 20)}", f"#R{repeats}"

    if msg is None:
        raise DeviceError(f"{record.device_id}: the model {model} cannot send")  # FHEM would send nothing useful

    if msg_end is not None:
        value = ""
        save = ""
        for bits, command in _buttons(model):
            value, save = command, bits
            if value == cmd:
                break
        if model == "Hamulight_AB" and cmd == "dim":
            dim = num(args[0]) if args else 0
            if dim < 5 or dim > 100:
                raise DeviceError(
                    f"{record.device_id}: The value for the dimming command is not in the allowed range of 5 to 100!"
                )
            value = "dim"
            dim_val = int(f"{dim * 1.17 + 170:.0f}")
            if dim_val > 254:
                dim_val -= 127
            save = _b(dim_val, 8)
        if value != cmd:
            raise DeviceError(f"{record.device_id} Unkown set command!")

        if model == "KL_RF01":
            msg += save + "0000" + save.translate(str.maketrans("01", "10")) + msg_end
        elif model == "Momento":
            full = code + f"{oct_bin(save):X}"
            momento_sum = sum(_hex(full[n : n + 2]) for n in range(0, 8, 2))
            msg += save + _b(momento_sum, 8) + msg_end
        elif model == "Techmar":
            msg += save + save.translate(str.maketrans("01", "10")) + msg_end
        elif model == "OR28V":
            address = int(num(code)) - 1
            checksum = (address * 16 + oct_bin(save) + 85) & 0x7F
            laststate = record.reading("state", "fehlt")
            lastbit0 = str(record.reading("bit0", "fehlt"))
            bit0 = "0"  # first press of a new button
            if cmd == laststate and cmd != "power":
                bit0 = "1" if lastbit0 == "0" else "0"  # toggle when the same button is pressed again
            if cmd == "power":
                bit0 = "1"
            msg += bit0 + _b(checksum, 7)
            msg += bit0 if oct_bin(save) > 42 else ("1" if bit0 == "0" else "0")
            msg += "0" + save + _b(address, 4) + msg_end
            record.readings["bit0"] = Reading(bit0, now)
        elif model == "BF_301":
            msg += save + "10000011"
            data = msg.split("#")[1]
            total = sum(oct_bin(data[n : n + 8][::-1]) for n in range(0, 32, 8))
            total = 257 - (total & 0xFF)
            msg += _b(total, 8)[::-1] + msg_end
        elif model in ("AC114_01B", "Visivo", "Hamulight_AB"):
            msg += save
            data = msg.split("#")[1]
            count, offset = {"AC114_01B": (7, 93), "Visivo": (5, 97), "Hamulight_AB": (3, -83)}[model]
            total = (offset + sum(oct_bin(data[n : n + 8]) for n in range(0, count * 8, 8))) & 0xFF
            msg += _b(total, 8) + msg_end
        elif model == "TR401":
            house_text, ch = [*code.split("_"), ""][:2]
            msg += save + str(m[model]["ch"].get(ch, "")) + _b(int(num(house_text)), 3) + "11111" + msg_end
        elif model == "TC6861":
            house_text, ch = [*code.split("_"), ""][:2]
            msg += save + _b(_hex(house_text), 12) + str(m[model]["ch"].get(ch, "")) + msg_end
        elif model in ("RCnoName20_09", "RCnoName20_10", "DC_1961_TG", "CREATE_6601L", "RCnoName20_15"):
            msg += save
            rolling = int(num(record.reading("rollingCode", 0))) + 1
            if model == "CREATE_6601L" and cmd in ("fan_5", "fan_6", "fan_direction", "time_2h"):  # rolling code 8-15
                if rolling < 8:
                    rolling += 8
                if rolling > 15:
                    rolling = 8
            else:  # rolling code 0-7
                if rolling > 7:
                    rolling -= 8
                if rolling > 7:
                    rolling = 0
            record.readings["rollingCode"] = Reading(rolling, now)
            msg += _b(rolling, 3) if model == "RCnoName20_15" else _b(rolling, 4)
            xor = 10
            for n in range(4, 32, 4):  # without P20#
                xor ^= oct_bin(msg[n : n + 4])
            msg += _b(xor, 4) + msg_end
        elif model == "RCnoName127":
            msg += save
            msg += "1" if save[2:3] == "0" else "0"
            msg += "1" if save[3:4] == "0" else "0"
            msg += msg_end
        else:
            msg += save + msg_end

    if ut_clock is not None:
        msg += f"#C{ut_clock}"
    frequency = record.attr("UTfrequency")
    if frequency is not None:
        f = num(frequency) / 26 * 65536
        fi = int(f)
        msg += f"#F{int(f / 65536):02x}{int((fi % 65536) / 256):02x}{fi % 256:02x}"

    if _typ(model) == "remote":
        update.bulk("LastAction", "send")
    update.bulk("state", cmd)
    return SetResult((Write("sendMsg", msg),), device_message(_SET_MSG, record, model, update.values))


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


register(
    MODULE,
    parse,
    match=r"^P(?:14|20|20.1|22|24|26|29|30|34|46|56|68|69|76|78|81|83|86|90|91|91.1|92|93|95|97|99|104|105|114|118|121"
    r"|127|128|130|132)#.*",
    autocreate={
        **{
            rf"{model}.*": "3:180"
            for model in (
                "AC114_01B",
                "BF_301",
                "MD_2003R",
                "MD_2018R",
                "MD_210R",
                "Momento",
                "OR28V",
                "TC6861",
                "TR401",
                "Techmar",
                "Visivo",
                "xavax",
                "Hamulight_AB",
            )
        },
        UNKNOWN: "5:180",
    },
    define=define,
    set_=set_,
    commands=commands,
)
