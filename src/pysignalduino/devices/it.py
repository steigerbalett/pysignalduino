"""Port of FHEM/10_IT.pm (fhem-mirror): InterTechno V1/V3, HomeEasy HE_EU/HE800, EV1527, SBC/FreeTec.

The device id is FHEM's autocreate name (``IT_<housecode>``, ``IT_V3_<hex>``,
``IT_HE800_<transmitter>_<receiver>``), computed from the define. Several FHEM
devices can share one code (``$modules{IT}{defptr}{$code}{$name}``): a message
or a set command updates all of them.

Not ported: FHEM's SetExtensions (on-for-timer, blink, ...; Home Assistant has
its own timers), ``on-till`` (defines an ``at``), the timed V3 dim command
(FHEM logs "NOT Implemented now") and the CUL/TSCUL send path. The attribute
hooks of ``model`` and ``userV1setCodes`` (IT_Attr) are evaluated from the
attributes when they are needed.
"""

from __future__ import annotations

import re
from typing import Any

from .._perl import num, oct_
from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, Reading, ReadingsUpdate

MODULE = "IT"

# Perl: %codes (code -> state); %it_c2b is the inverse
CODES: dict[str, str] = {
    "XMIToff": "off",
    "XMITon": "on",
    "00": "dim00%",
    "01": "dim06%",
    "02": "dim12%",
    "03": "dim18%",
    "04": "dim25%",
    "05": "dim31%",
    "06": "dim37%",
    "07": "dim43%",
    "08": "dim50%",
    "09": "dim56%",
    "0a": "dim62%",
    "0b": "dim68%",
    "0c": "dim75%",
    "0d": "dim81%",
    "0e": "dim87%",
    "0f": "dim93%",
    "10": "dim100%",
    "XMITdimup": "dimup",
    "XMITdimdown": "dimdown",
    "99": "on-till",
}
CODES_HE800: dict[str, str] = {
    "XMIToff": "off",
    "XMITon": "on",
    "00": "dim00%",
    "02": "dim12%",
    "03": "dim25%",
    "04": "dim37%",
    "05": "dim50%",
    "06": "dim62%",
    "07": "dim75%",
    "08": "dim87%",
    "09": "dim100%",
    "XMITdimup": "dimup",
    "XMITdimdown": "dimdown",
    "99": "on-till",
}
IT_C2B = {v: k for k, v in CODES.items()}
IT_C2B_HE800 = {v: k for k, v in CODES_HE800.items()}
MODELS = {
    "itremote": "sender",
    "itswitch": "simple",
    "itdimmer": "dimmer",
    "ev1527": "ev1527",
    "itswitch_CHN": "itswitch_CHN",
}
BINTOTRISTATE = {"00": "0", "01": "F", "10": "D", "11": "1"}
BINTOTRISTATE_V3 = {"10": "1", "01": "0", "00": "D", "11": "2"}
EV_ACTION = {"on": "0011", "off": "0000"}
CHN_CODES = {"open": "1010", "closed": "1110", "tamper": "0111"}
HE800_RECEIVE = {0: 0, 2: 12, 3: 25, 4: 37, 5: 50, 6: 62, 7: 75, 8: 87, 9: 100}
HE800_SEND = {0: 0, 12: 2, 25: 3, 37: 4, 50: 5, 62: 6, 75: 7, 87: 8, 100: 9}
_IKEY = (5, 12, 6, 2, 8, 11, 1, 10, 3, 0, 4, 14, 7, 15, 9, 13)
_KEY = (9, 6, 3, 8, 10, 0, 2, 12, 4, 14, 7, 5, 1, 15, 11, 13, 9)
_IT_1ST = dict(
    zip(
        "ABCDEFGHIJKLMNOP",
        (
            "0000",
            "F000",
            "0F00",
            "FF00",
            "00F0",
            "F0F0",
            "0FF0",
            "FFF0",
            "000F",
            "F00F",
            "0F0F",
            "FF0F",
            "00FF",
            "F0FF",
            "0FFF",
            "FFFF",
        ),
        strict=True,
    )
)
_IT_2ND = dict(zip(range(1, 17), _IT_1ST.values(), strict=True))
_FLS_1ST = {"I": "0FFF", "II": "F0FF", "III": "FF0F", "IV": "FFF0"}
_FLS_2ND = {1: "0FFF", 2: "F0FF", 3: "FF0F", 4: "FFF0"}


def _b24(value: int, width: int) -> str:
    """Perl: ``sprintf("%024b", $v)`` and left padding with 0 to ``width``."""
    return f"{value:024b}".rjust(width, "0")


def _hex(text: str) -> int:
    """Perl: hex() of a part of the message (empty = 0)."""
    return int(text, 16) if text else 0


# Perl: bin2dec (pack "B32": the low bit of each character)
def bin2dec(bits: str) -> int:
    return int("".join(str(ord(c) & 1) for c in bits[-32:]) or "0", 2)


def _protocol(record: DeviceRecord) -> str:
    return str(record.reading("protocol", ""))


def user_codes(record: DeviceRecord) -> dict[str, str]:
    """Perl: ``$hash->{userV1setCodes}`` as IT_Attr sets it from ``model`` and ``userV1setCodes``."""
    text = record.attr("userV1setCodes")
    if text is not None:
        codes: dict[str, str] = {}
        for item in str(text).split():
            name, _, code = item.partition(":")
            codes[name] = code
        return codes
    if record.attr("model") == "itswitch_CHN":
        return dict(CHN_CODES)
    return {}


def check_attr(record: DeviceRecord, name: str, value: str) -> None:
    """Perl: IT_Attr (userV1setCodes)."""
    if name == "userV1setCodes":
        check_user_codes(value)


def check_user_codes(text: str) -> None:
    """Perl: IT_Attr userV1setCodes: the check of the attribute value."""
    for item in text.split():
        name, _, code = item.partition(":")
        if not re.fullmatch(r"[0-9a-z\-_]+", name, re.IGNORECASE):
            raise DeviceError(f"{name} wrong chars in setname (only [0-9a-zA-Z-_])")
        if len(code) != 4:
            if not re.fullmatch(r"[df0-1]{2}", code, re.IGNORECASE):
                raise DeviceError(f"{code} wrong setcode format: specify a 2 digits 0/1/f/d ")
        elif not re.fullmatch(r"[0-1]{4}", code):
            raise DeviceError(f"{code} wrong setcode format: specify a 4 digits 0/1 ")


def _devices(ctx: DeviceContext, code: str) -> list[DeviceRecord]:
    """Perl: ``keys %{$modules{IT}{defptr}{$code}}``."""
    return [r for r in ctx.devices.values() if r.module == MODULE and r.internals.get("CODE") == code]


def device_name(housecode: str, protocol: str) -> str:
    """FHEM's autocreate name of the device with this housecode."""
    if protocol == "HE800":
        return f"IT_HE800_{housecode}"
    if protocol == "V3":
        return f"IT_V3_{oct_('0b' + housecode):x}"
    return f"IT_{housecode}"


# Perl: IT_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    a = ["", "IT", *words]
    rotary = re.match(r"^([A-O])(([0]?[1-9])|(1[0-6]))$", a[2], re.IGNORECASE)
    fls = re.match(r"^(I|II|III|IV)([1-4])$", a[2], re.IGNORECASE)
    if rotary or fls:
        if rotary:
            a[2] = _IT_1ST[rotary.group(1).upper()] + _IT_2ND[int(rotary.group(2))] + "0F"
        elif fls:
            a[2] = _FLS_1ST[fls.group(1).upper()] + _FLS_2ND[int(fls.group(2))] + "0F"
        for n, default in ((3, "FF"), (4, "F0"), (5, "0F"), (6, "00")):
            if len(a) <= n:
                a.append(default)
    if len(a) < 5:
        raise DeviceError(
            "wrong syntax: define <name> IT 10-bit-housecode off-code on-code [dimup-code] [dimdown-code] "
            "or for protocol V3 define <name> IT <26 bit Address> <1 bit group bit> <4 bit unit>"
        )
    internals: dict[str, Any] = {}
    readings: dict[str, str] = {}
    unit = group = None
    if a[3] == "HE800":  # OLD, do not use anymore
        housecode, protocol = a[2], "HE800"
        oncode = offcode = "N/A"
        internals["count"] = 0
    elif a[2] == "HE800":
        housecode, protocol = f"{num(a[3]):g}_{num(a[4]):g}", "HE800"
        oncode = offcode = "N/A"
        internals["count"] = 0
    elif len(a[2]) == 26:
        if not re.fullmatch(r"[0-1]{26}", a[2]):
            raise DeviceError("wrong ITv3-Code format: specify a 26 digits 0/1 ")
        if not re.fullmatch(r"[0-1]", a[3]):
            raise DeviceError("wrong Bit Group format: specify a 1 digits 0/1 ")
        if not re.fullmatch(r"[0-1]{4}", a[4]):
            raise DeviceError("wrong Unit format: specify 4 digits 0/1 ")
        housecode, protocol, group, unit = a[2] + a[3] + a[4], "V3", a[3], a[4]
        oncode, offcode = "1", "0"
    elif len(a[2]) == 46:
        if not re.fullmatch(r"[0-1]{46}", a[2]):
            raise DeviceError("wrong IT-Code format: specify a 29 digits 0/1 ")
        if not re.fullmatch(r"[0-1]", a[3]):
            raise DeviceError("wrong group format: specify a 1 digits 0/1 ")
        if not re.fullmatch(r"[0-1]{7}", a[4]):
            raise DeviceError("wrong unit format: specify a 7 digits 0/1 ")
        housecode, protocol, unit = a[2] + a[4], "HE_EU", a[4]
        if a[3] == "1":  # looks like a master key
            readings["mode"] = "master"
            oncode, offcode = "01", "00"
        else:
            readings["mode"] = "single"
            oncode, offcode = "10", "01"
    elif len(a[2]) == 10 and (a[2][:4] == "1527" or len(a[3]) == 4):
        housecode, protocol = a[2], "EV1527"
        if housecode[:4] == "1527":
            bits = f"{_hex(housecode[5:]):020b}"
            internals["XMIT"] = "".join(BINTOTRISTATE[bits[n : n + 2]] for n in range(0, 20, 2)).lower()
        else:
            internals["XMIT"] = housecode.lower()
        if not re.fullmatch(r"[0-1]{4}", a[3]) or not re.fullmatch(r"[0-1]{4}", a[4]):
            raise DeviceError("wrong dimup-code format: specify a 4 digits 0/1 ")
        oncode, offcode = a[3], a[4]
    elif len(a[2]) == 8:  # SBC, FreeTec
        if not re.fullmatch(r"[f0-1]{8}", a[2], re.IGNORECASE):
            raise DeviceError("wrong IT-Code format: specify a 8 digits 0/1/f ")
        if not re.fullmatch(r"[f0-1]{4}", a[3], re.IGNORECASE):
            raise DeviceError("wrong ON format: specify a 4 digits 0/1/f ")
        if not re.fullmatch(r"[f0-1]{4}", a[4], re.IGNORECASE):
            raise DeviceError("wrong OFF format: specify a 4 digits 0/1/f ")
        housecode, protocol, oncode, offcode = a[2], "SBC_FreeTec", a[3], a[4]
    else:
        if not re.fullmatch(r"[f0-1]{10}", a[2], re.IGNORECASE):
            raise DeviceError("wrong IT-Code format: specify a 10 digits 0/1/f ")
        if not re.fullmatch(r"[df0-1]{2}", a[3], re.IGNORECASE):
            raise DeviceError("wrong ON format: specify a 2 digits 0/1/f/d ")
        if not re.fullmatch(r"[df0-1]{2}", a[4], re.IGNORECASE):
            raise DeviceError("wrong OFF format: specify a 2 digits 0/1/f/d ")
        housecode, protocol, oncode, offcode = a[2], "V1", a[3], a[4]

    if protocol != "EV1527":
        internals["XMIT"] = housecode.lower()
    internals["XMITon"] = oncode.lower()
    internals["XMIToff"] = offcode.lower()
    if len(a) > 5:
        pattern = r"[df0-1]{2}" if len(a[5]) != 4 else r"[0-1]{4}"
        if not re.fullmatch(pattern, a[5], re.IGNORECASE):
            raise DeviceError("wrong dimup-code format")
        internals["XMITdimup"] = a[5].lower()
        if len(a) == 7:
            pattern = r"[df0-1]{2}" if len(a[6]) != 4 else r"[0-1]{4}"
            if not re.fullmatch(pattern, a[6], re.IGNORECASE):
                raise DeviceError("wrong dimdown-code format")
        internals["XMITdimdown"] = a[6].lower() if len(a) > 6 else ""
    else:
        internals["XMITdimup"] = internals["XMITdimdown"] = "00"

    record = ctx.define(device_name(housecode, protocol), MODULE)
    for name in [k for k in record.internals if k.startswith("XMIT")]:
        del record.internals[name]
    for name in ("protocol", "mode", "unit", "group"):
        record.readings.pop(name, None)
    now = ctx.clock()
    readings["protocol"] = protocol
    if unit is not None:
        readings["unit"] = unit
    if group is not None:
        readings["group"] = group
    for name, value in readings.items():
        record.readings[name] = Reading(value, now)
    record.internals.update(internals)
    record.internals["CODE"] = housecode.lower()
    record.internals["DEF"] = " ".join(words)
    return record


class _Undefined(Exception):
    def __init__(self, definition: str) -> None:
        super().__init__(definition)
        self.definition = definition


# Perl: IT_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    try:
        return _parse(msg, ctx)
    except _Undefined as new:
        # FHEM: UNDEFINED -> autocreate defines the device, the next message reaches it
        try:
            define(ctx, new.definition.split())
        except DeviceError:
            return []
        return _parse(msg, ctx)


def _parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    dmsg = msg.dmsg
    if dmsg[:1] != "i":
        return []
    ishe = dmsg[1:2] == "h"
    if ishe:
        if len(dmsg) in (9, 17):  # from sduino
            dmsg += "0"
        if len(dmsg) in (18, 20):  # HomeEasy EU
            bits = _b24(_hex(dmsg[2:10]), 32) + _b24(_hex(dmsg[10:17]), 28)
        elif len(dmsg) in (10, 12):  # HomeEasy HE800
            bits = _b24(_hex(dmsg[2:10]), 0)
        else:
            return []
    elif len(dmsg) == 17:  # IT V3
        bits = _b24(_hex(dmsg[1:9]), 32) + _b24(_hex(dmsg[9:]), 32)
    elif len(dmsg) == 19:  # IT V3 Dimm
        bits = (_b24(_hex(dmsg[1:3]), 32) + _b24(_hex(dmsg[3:11]), 32) + _b24(_hex(dmsg[11:]), 32))[24:]
    elif len(dmsg) == 7:  # IT
        bits = _b24(_hex(dmsg[1:]), 0)
    else:
        return []
    if len(bits) % 2:
        bits = "0" + bits
    binorg = bits
    msgcode = ""
    if ishe:
        msgcode = bits[:57] if len(dmsg) >= 18 else bits
    else:
        for n in range(0, len(bits) - 1, 2):
            pair = bits[n : n + 2]
            if len(dmsg) == 7:
                if pair != "10":
                    msgcode += BINTOTRISTATE[pair]
                else:
                    if len(msgcode) >= 10:
                        # is evtl a EV1527 sensor
                        msgcode = msgcode[:10] + BINTOTRISTATE[binorg[20:22]] + BINTOTRISTATE[binorg[22:24]]
                    else:
                        msgcode = ""
                    break
            else:
                msgcode += BINTOTRISTATE_V3[pair]

    is_ev1527 = False
    group_bit = unit_code = dim_code = transmitter = ""
    if len(dmsg) == 7:
        if msgcode:  # ITv1 or SBC_FreeTec
            sbc = msgcode[:8]
            if _devices(ctx, sbc.lower()) or (dmsg[6:7] == "0" and msgcode[8:10] != "FF"):
                housecode, onoffcode = sbc, msgcode[-4:]
            else:
                housecode, onoffcode = msgcode[:10], msgcode[-2:]
        else:
            is_ev1527 = True
            housecode = f"1527x{oct_('0b' + binorg[:20]):05x}"
            onoffcode = binorg[20:]
    elif len(dmsg) in (17, 19):
        group_bit, onoffcode, unit_code = msgcode[26:27], msgcode[27:28], msgcode[28:32]
        housecode = msgcode[:26] + group_bit + unit_code
        if len(dmsg) == 19:
            dim_code = msgcode[32:36]
    elif ishe and len(dmsg) >= 18:
        onoffcode, group_bit, unit_code = msgcode[46:48], msgcode[48:50], msgcode[50:57]
        housecode = msgcode[:46] + unit_code
    elif ishe:  # HomeEasy HE800
        value = ~(_hex(dmsg[2:10]) >> 4) & 0xFFFFFFF
        value = ((value << 2) & 0x0FFFFFFF) | ((value & 0xC000000) >> 0x1A)
        mn = [(value >> (4 * n)) & 0xF for n in range(7)]
        mn[6] ^= 9
        for r in range(2):  # XOR decryption 2 rounds
            for i in range(5, 0, -1):
                mn[i] = ((_IKEY[mn[i]] - r) & 0x0F) ^ mn[i - 1]
            mn[0] = (_IKEY[mn[0]] - r) & 0x0F
        receiver = mn[0]
        mode = ((mn[1] >> 1) & 1) + (mn[6] & 0x7) + ((mn[6] & 0x8) >> 3)
        transmitter = str((mn[5] << 12) + (mn[4] << 8) + (mn[3] << 4) + mn[2])
        housecode = f"{transmitter}_{receiver}"
        unit_code = str(receiver)
        onoffcode = str(mode)
    else:
        return []

    found = _devices(ctx, housecode.lower())
    if not found:
        if len(dmsg) == 7:
            if not is_ev1527:  # itv1
                if onoffcode == "F0":  # For autocreate please use the on button.
                    return []
                off, on = "F0", ("FF" if onoffcode == "FF" else "0F")
            else:
                off, on = EV_ACTION["off"], onoffcode
            if len(housecode) == 8:
                off, on = "1000", "0100"
            raise _Undefined(f"{housecode} {on} {off}")
        if ishe and len(dmsg) >= 18:
            group_code = (
                "1"
                if (num(onoffcode) == 1 and num(group_bit) == 1) or (num(onoffcode) == 0 and num(group_bit) == 11)
                else "0"
            )
            raise _Undefined(f"{msgcode[:46]} {group_code} {unit_code}")
        if ishe:
            raise _Undefined(f"HE800 {transmitter} {unit_code}")
        raise _Undefined(f"{msgcode[:26]} {group_bit} {unit_code}")

    now = ctx.clock()
    result = []
    for record in found:
        if record.ignored:
            continue
        model = str(record.attr("model", ""))
        if len(dmsg) in (17, 19):
            if num(record.reading("group", "")) != num(group_bit) or num(record.reading("unit", "")) != num(unit_code):
                continue
        elif len(dmsg) == 7 and not is_ev1527 and model == "ev1527":
            onoffcode = binorg[20:]
            record.readings["protocol"] = Reading("EV1527", now)
        protocol = _protocol(record)
        update = ReadingsUpdate(record, now)
        newstate = ""
        codes = user_codes(record)
        if codes and protocol in ("EV1527", "V1"):
            newstate = next((name for name, code in codes.items() if code == onoffcode), "")
        if newstate == "":
            lower = onoffcode.lower()
            if protocol == "HE800":
                mode_no = int(num(onoffcode))
                if mode_no == 0:
                    newstate = "off"
                    if model == "itdimmer":
                        update.bulk("dim", 0)
                elif mode_no == 1:
                    newstate = "on"
                    if model == "itdimmer":
                        _dim_on(record, update)
                else:
                    value = HE800_RECEIVE.get(mode_no, 0)
                    newstate = f"dim{value:02d}%"
                    update.bulk("dim", value)
                    update.bulk("lastDimValue", newstate)
                    if value == 0:
                        newstate = "off"
                    elif value == 100:
                        newstate = "on"
            elif record.internals.get("XMITon") == lower:
                newstate = "on"
                if model == "itdimmer":
                    _dim_on(record, update)
            elif record.internals.get("XMIToff") == lower:
                newstate = "off"
                if model == "itdimmer":
                    update.bulk("dim", 0)
            elif record.internals.get("XMITdimup") == lower:
                newstate = "dimup"
                if model == "itdimmer":
                    update.bulk("dim", "dimup")
            elif record.internals.get("XMITdimdown") == lower:
                newstate = "dimdown"
                if model == "itdimmer":
                    update.bulk("dim", "dimdown")
            elif lower == "d":
                value = int(((bin2dec(dim_code) + 1) * 100) / 16)
                newstate = f"dim{value:02d}%"
                update.bulk("dim", value)
                update.bulk("lastDimValue", newstate)
                if value == 100:
                    newstate = "on"
                elif value == 0:
                    newstate = "off"
            else:
                continue  # Code not supported by the device
        update.bulk("state", newstate)
        result.append(device_message(msg, record, model or MODULE, update.values))
    return result


def _dim_on(record: DeviceRecord, update: ReadingsUpdate) -> None:
    last = record.reading("lastDimValue")
    if last is not None and last != "":
        update.bulk("dim", str(last)[3:-1])
        update.bulk("lastDimValue", "")
    else:
        update.bulk("dim", 100)


def commands(record: DeviceRecord) -> list[str]:
    """Perl: the set list of IT_Set (without on-till: not ported)."""
    model = str(record.attr("model", ""))
    protocol = _protocol(record)
    found: list[str] = []
    if model not in ("itremote", "itswitch_CHN"):
        found += ["off", "on"]
        if protocol in ("EV1527", "V1"):
            found += list(user_codes(record))
    if model == "itdimmer":
        if protocol == "V3":
            found = [*sorted(IT_C2B), "dim"]
        elif protocol == "HE800":
            found = [*sorted(IT_C2B_HE800), "dim"]
        else:
            found += ["dimup", "dimdown"]
    return [c for c in found if c != "on-till"]


def _frequency(value: str) -> str:
    f = num(value) / 26 * 65536
    fi = int(f)
    return f"#F{int(f / 65536):02x}{int((fi % 65536) / 256):02x}{fi % 256:02x}"


# Perl: IT_Set (SIGNALduino path)
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    name = record.device_id
    if str(record.attr("dummy", "0")) not in ("0", ""):
        raise DeviceError(f"Dummydevice {name}: will not set data")
    protocol = _protocol(record)
    model = str(record.attr("model", ""))
    a = [cmd, *args]
    if protocol in ("V3", "HE800") and len(a) > 1 and a[0] == "dim":
        a = ["off" if a[1] == "0" else f"dim{int(num(a[1])):02d}%", *a[2:]]
    if len(a) > 1:
        raise DeviceError(f"{name}: {a[0]} takes no arguments (FHEM's SetExtensions are not ported)")
    cmd = a[0]
    if cmd not in commands(record) or cmd == "dim":
        raise DeviceError(f"Unknown argument {cmd}, choose one of {' '.join(commands(record))}")
    c = IT_C2B_HE800.get(cmd) if protocol == "HE800" else IT_C2B.get(cmd)
    now = ctx.clock()
    updates: dict[str, ReadingsUpdate] = {}

    def upd(target: DeviceRecord) -> ReadingsUpdate:
        if target.device_id not in updates:
            updates[target.device_id] = ReadingsUpdate(target, now)
        return updates[target.device_id]

    for lh in _devices(ctx, str(record.internals.get("CODE"))):
        u = upd(lh)
        if protocol == "HE800":
            count = int(num(record.internals.get("count", 0))) + 1
            record.internals["count"] = 0 if count > 3 else count
        if protocol in ("V3", "HE800"):
            if model == "itdimmer":
                if cmd == "on":
                    last = record.reading("lastDimValue")
                    u.bulk("dim", str(last)[3:-1] if last is not None and last != "" else "100")
                    u.bulk("state", "on")
                elif cmd == "off":
                    u.bulk("dim", "0")
                    u.bulk("state", "off")
                else:
                    if cmd == "dim00%":
                        u.bulk("lastDimValue", "")
                        u.bulk("state", "off")
                    else:
                        u.bulk("state", "on" if cmd == "dim100%" else cmd)
                    if cmd == "dimup":
                        u.bulk("lastDimValue", "dim100%")
                    elif cmd == "dimdown":
                        u.bulk("lastDimValue", "dim12%" if protocol == "HE800" else "dim06%")
                    else:
                        u.bulk("lastDimValue", cmd)
            else:
                u.bulk("state", cmd)
        else:
            u.bulk("state", cmd)
            if model == "itdimmer":
                u.bulk("dim", cmd)

    own = upd(record)
    xmit = str(record.internals.get("XMIT", ""))
    group = str(record.reading("group", ""))
    unit = str(record.reading("unit", ""))
    if protocol == "V3":
        address = xmit[:-5]
        if model == "itdimmer":
            if cmd == "dimup":
                own.bulk("state", cmd)
                own.bulk("dim", 100)
                message = f"is{address}{group}D{unit}1111"
            elif cmd == "dimdown":
                own.bulk("state", cmd)
                own.bulk("dim", 6)
                message = f"is{address}{group}D{unit}0000"
            elif "dim" in cmd:
                dperc = cmd[3:-1]
                own.bulk("dim", dperc)
                if num(dperc) == 0:
                    message = f"is{address}{group}0{unit}"
                else:
                    message = f"is{address}{group}D{unit}{int(15 * num(dperc) / 100):04b}"
            else:
                state_val = "0" if cmd == "off" else str(record.internals.get(str(c), ""))
                if cmd != "off":
                    own.bulk("lastDimValue", "")
                message = f"is{address}{group}{state_val}{unit}"
        else:
            message = f"is{address}{group}{record.internals.get(str(c), '')}{unit}"
        message = "is" + message[2:].upper()
    elif protocol == "HE_EU":
        code = str(record.internals.get(str(c), ""))
        master = "01" if record.reading("mode") == "master" and code == "01" else "11"
        message = "ise" + f"{xmit[:-7]}{code}{master}{unit}".upper()
    elif protocol == "HE800":
        message = _he800_message(record, cmd, model, own)
    else:
        onoffcode = ""
        if c is not None and c in record.internals:
            onoffcode = str(record.internals[c])
        else:
            onoffcode = user_codes(record).get(cmd, "")
        if len(onoffcode) == 4 and protocol != "SBC_FreeTec":
            onoffcode = BINTOTRISTATE.get(onoffcode[:2], "") + BINTOTRISTATE.get(onoffcode[2:], "")
        message = "is" + f"{xmit}{onoffcode}".upper()

    repeats = str(record.attr("ITrepetition", "6"))
    clock = record.attr("ITclock")
    frequency = record.attr("ITfrequency")
    pid = record.attr("SIGNALduinoProtocolId")
    if pid is not None:
        prefix = f"P{pid}#"
    else:
        prefix = {"V3": "P17#", "HE800": "P35#", "HE_EU": "P65#"}.get(protocol, "P3#")
    if protocol not in ("EV1527", "V1", "SBC_FreeTec"):  # bei ITv1, SBC_FreeTec und EV1527 bleibt das "is"
        message = re.sub(r"^is", "", message)
        if message[:1] in ("h", "e"):
            message = message[1:]
    send = f"{prefix}{message}#R{repeats}"
    if clock is not None:
        send += f"#C{clock}"
    if frequency is not None:
        send += _frequency(str(frequency))

    msgs = [device_message(_SET_MSG, r.record, str(r.record.attr("model", MODULE)), r.values) for r in updates.values()]
    main = next(m for m in msgs if m.device_id == record.device_id)
    return SetResult((Write("sendMsg", send),), main, tuple(m for m in msgs if m is not main))


def _he800_message(record: DeviceRecord, cmd: str, model: str, own: ReadingsUpdate) -> str:
    rolling = int(num(record.internals.get("count", 0)))
    if rolling > 3:
        rolling = 0
    mode: int | None = None
    if cmd in ("on", "off"):
        old = record.reading(f"{cmd}_{rolling}")
        if old is not None and str(old) not in ("", "0"):
            return "ish" + str(old).upper()  # old mode
        if cmd == "on":
            own.bulk("lastDimValue", "")
            mode = 1
        else:
            mode = 0
    elif model == "itdimmer":
        if cmd == "dimup":
            own.bulk("state", cmd)
            own.bulk("dim", 100)
            mode = 9
        elif cmd == "dimdown":
            own.bulk("state", cmd)
            own.bulk("dim", 12)
            mode = 2
        elif "dim" in cmd:
            dperc = cmd[3:-1]
            dec = HE800_SEND.get(int(dperc)) if dperc.isdigit() and str(int(dperc)) == dperc else None
            own.bulk("dim", dperc)
            mode = 0 if num(dperc) == 0 else dec
    mode = mode or 0
    transmitter_text, _, receiver_text = str(record.internals.get("XMIT", "")).partition("_")
    transmitter = int(num(transmitter_text))
    mn = [int(num(receiver_text)), (rolling << 2) & 15]
    if mode > 0:
        mn[1] |= 2
    mn += [(transmitter >> s) & 15 for s in (0, 4, 8, 12)]
    mn.append(((mode - 2) | 8) if 2 <= mode <= 9 else 0)
    for r in range(2):  # XOR encryption 2 rounds
        mn[0] = _KEY[mn[0] - r + 1]
        for i in range(1, 6):
            mn[i] = _KEY[(mn[i] ^ mn[i - 1]) - r + 1]
    mn[6] ^= 9
    value = sum(mn[n] << (4 * n) for n in range(7))
    value = (value >> 2) | ((value & 3) << 0x1A)
    value = ~value & 0xFFFFFFF
    return "ish" + _b24(value, 28)


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


register(
    MODULE,
    parse,
    match=r"^i......",
    autocreate={r"IT.*": "2:30"},
    define=define,
    set_=set_,
    commands=commands,
    attr=check_attr,
)
