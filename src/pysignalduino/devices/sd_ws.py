"""Port of FHEM/14_SD_WS.pm: weather sensors of many brands (Bresser, Auriol, TFA, Fine Offset, ...).

FHEM's ``SD_WS_DecodingSubs`` is a table of closures per protocol (prematch,
crcok, id, temp, ...). Here each protocol is one function that runs those
closures in the order ``SD_WS_Parse`` calls them and returns the values, or
None when prematch or crcok fail. Values keep the Perl type: text where Perl
used ``sprintf``/``round`` (``"21.0"``), numbers where it calculated.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .._perl import hex_, num, oct_bin, round_str, substr
from ..parser import DecodedMessage
from ..sd_protocols import _pack_hex, crc
from . import DeviceMessage, device_message, register
from ._context import DeviceContext, ReadingsUpdate, pstr
from .sd_ws07 import uses_longid

MODULE = "SD_WS"
WINDDIRTXTAR = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW", "N")
MOISTURE_MAP = (0, 7, 13, 20, 27, 33, 40, 47, 53, 60, 67, 73, 80, 87, 93, 99)  # ID 115
TRENDS = ("consistent", "rising", "falling", "unknown")
_INVERT = str.maketrans("0123456789ABCDEF", "FEDCBA9876543210")
_DIGITS = re.compile(r"\d+")


# Perl: SD_WS_binaryToNumber
def b2n(bits: str, first: int, last: int | None = None) -> int:
    last = first if last is None else last
    return oct_bin(substr(bits, first, last - first + 1))


# Perl: SD_WS_bin2dec (only the last 32 bits count)
def bin2dec(bits: str) -> int:
    return int(bits[-32:], 2) if bits else 0


def _bits(raw: str) -> str:
    return "".join(format(b, "08b") for b in _pack_hex(raw))[: len(raw) * 4]


def _rev(text: str) -> str:
    return text[::-1]


def _crc8(hex_text: str, init: int = 0) -> int:
    """Digest::CRC->new(width => 8, poly => 0x31, init => ...)."""
    return crc(_pack_hex(hex_text), 8, 0x31, init)


def _winddir(winddir: float) -> tuple[float | int, str]:
    """``($winddir * 1, $winddirtxtar[round($winddir / 22.5, 0)])``."""
    i = int(round_str(winddir / 22.5, 0))
    return winddir, WINDDIRTXTAR[i] if -len(WINDDIRTXTAR) <= i < len(WINDDIRTXTAR) else ""


# Perl: SD_WS_LFSR_digest8_reflect
def lfsr_digest8_reflect(count: int, gen: int, key: int, raw_data: str) -> int:
    total = 0
    for k in range(count - 1, -1, -1):
        data = hex_(substr(raw_data, k * 2, 2))
        for i in range(8):
            if (data >> i) & 0x01:
                total ^= key
            key = ((key << 1) ^ gen) if key & 0x80 else (key << 1)
    return total & 0xFF


# Perl: SD_WS_crc16lsb
def crc16lsb(count: int, polynomial: int, init: int, raw_data: str) -> int:
    remainder = init
    for byte in range(count):
        remainder ^= hex_(substr(raw_data, byte * 2, 2))
        for _ in range(8):
            remainder = ((remainder >> 1) ^ polynomial) if remainder & 1 else (remainder >> 1)
    return remainder


# Perl: SD_WS_WH2SHIFT
def wh2_shift(raw_data: str) -> str:
    bits = ("1" + _bits(raw_data))[:-1]
    return "".join(format(int(bits[i : i + 4], 2), "X") for i in range(0, (len(bits) // 4) * 4, 4))


@dataclass
class Raw:
    """The arguments of the decoding closures; some protocols change them in place."""

    raw: str
    bits: str
    msg: str


Values = dict[str, Any]


@dataclass(frozen=True)
class Decoder:
    sensortype: str
    model: str
    decode: Callable[[Raw], Values | None]
    autocreate: str | None = None


DECODERS: dict[str, Decoder] = {}


def _decoder(pid: str, sensortype: str, model: str) -> Callable[[Callable[[Raw], Values | None]], Any]:
    def wrap(func: Callable[[Raw], Values | None]) -> Callable[[Raw], Values | None]:
        DECODERS[pid] = Decoder(sensortype, model, func)
        return func

    return wrap


# -- the decoding table ---------------------------------------------------------
# Perl: SD_WS_DecodingSubs. Each function: prematch, crcok, then the values in
# the order of SD_WS_Parse (id, temp, temp2-4, hum, windspeed, winddir,
# windgust, channel, modelStat, bat, ...).


@_decoder("27", "EFTH-800, EFS-3110A", "SD_WS_27_TH")
def _p27(r: Raw) -> Values | None:
    if not re.search(r"^[0-9A-F]{7}[08][0-9]{2}[0-9A-F]{2}$", r.raw):
        return None
    if _crc8(substr(r.raw, 0, 10)) != hex_(substr(r.raw, -2)):
        return None
    b = r.bits
    temp = (b2n(b, 18, 27) - 1024) / 10.0 if substr(b, 17, 1) == "0" else b2n(b, 18, 27) / 10.0
    return {
        "id": substr(r.raw, 1, 3),
        "temp": temp,
        "hum": b2n(b, 32, 35) * 10 + b2n(b, 36, 39),
        "channel": b2n(b, 1, 3) + 1,
        "bat": "ok" if substr(b, 16, 1) == "0" else "low",
    }


@_decoder("33", "E0001PA, s014, S522, TCM, TFA 30.3200, TX-EZ6", "SD_WS_33_T")
def _p33(r: Raw) -> Values | None:
    if not re.search(r"^[0-9A-F]{11}$", r.raw):
        return None
    b = r.bits
    c = 0
    for i in range(34):
        c = c >> 1 if num(substr(b, i, 1)) == (c & 1) else (c >> 1) ^ 12
    c ^= bin2dec(_rev(substr(b, 34, 4)))
    if c != bin2dec(_rev(substr(b, 38, 4))):
        return None
    return {
        "id": b2n(b, 0, 9),
        "temp": round_str(((b2n(b, 22, 25) * 256 + b2n(b, 18, 21) * 16 + b2n(b, 14, 17)) - 1220) * 5 / 90.0, 1),
        "hum": b2n(b, 30, 33) * 16 + b2n(b, 26, 29),
        "channel": b2n(b, 12, 13) + 1,
        "bat": "ok" if substr(b, 34, 1) == "0" else "low",
    }


@_decoder("37", "Bresser 7009994", "SD_WS37_TH")
def _p37(r: Raw) -> Values | None:
    if not re.search(r"^[0-9A-F]{2}[1235679ABDEF]{1}[0-9A-F]{3}[0-7][0-9A-F]{3,4}$", r.raw):
        return None
    b = r.bits
    checksum = (b2n(b, 0, 7) + b2n(b, 8, 15) + b2n(b, 16, 23) + b2n(b, 24, 31)) & 0xFF
    if checksum != b2n(b, 32, 39):
        return None
    temp_fh = b2n(b, 12, 23) / 10 - 90
    return {
        "id": substr(r.raw, 0, 2),
        "temp": f"{(temp_fh - 32) * 5 / 9 + 0.05:.1f}",
        "hum": b2n(b, 24, 31),
        "channel": b2n(b, 10, 11),
        "bat": "ok" if int(num(substr(b, 8, 1))) == 0 else "low",
        "sendmode": "manual" if substr(b, 9, 1) == "1" else "auto",
    }


def _nibble_sum_check(msg: str) -> bool:
    n = [hex_(c) for c in msg] + [0] * 8
    sum1 = n[0] + n[2] + n[4] + 6
    sum2 = n[1] + n[3] + n[5] + 6 + (sum1 >> 4)
    return (sum1 & 0x0F) == n[6] and (sum2 & 0x0F) == n[7]


@_decoder("38", "NC-3911", "SD_WS_38_T")
def _p38(r: Raw) -> Values | None:
    if not re.search(r"^[0-9A-F]{9}$", r.raw) or not _nibble_sum_check(r.raw):
        return None
    b = r.bits
    return {
        "id": substr(r.raw, 0, 2),
        "temp": (b2n(b, 12, 23) - 500) / 10.0,
        "channel": b2n(b, 10, 11),
        "bat": "ok" if substr(b, 8, 1) == "1" else "low",
        "beep": "on" if substr(b, 9, 1) == "1" else "off",
    }


@_decoder("44", "BresserTemeo", "BresserTemeo")
def _p44(r: Raw) -> Values | None:
    if len(r.bits) != 72:
        return None
    is_x_variant = re.search(r"^[WP]\d+x", r.msg) is not None  # "x" marks humidity > 79
    r.bits = ("1" if is_x_variant else "0") + r.bits
    b = r.bits
    for start, width in ((0, 8), (10, 2), (9, 1), (13, 7), (12, 1), (21, 11)):
        mask = (1 << width) - 1
        if b2n(b, start, start + width - 1) != b2n(b, start + 32, start + width + 31) ^ mask:
            return None
    temp: Any = num(f"{b2n(b, 21, 23)}{b2n(b, 24, 27)}.{b2n(b, 28, 31)}")
    if temp > 60:
        temp = ""
    elif substr(b, 12, 1) == "1":
        temp = 0 - temp
    hum: Any = f"{b2n(b, 0, 3)}{b2n(b, 4, 7)}"
    if num(hum) < 1 or num(hum) > 100:
        hum = None
    return {
        "id": b2n(b, 13, 19),
        "temp": temp,
        "hum": hum,
        "channel": b2n(b, 10, 11),
        "bat": "ok" if num(substr(b, 9, 1)) == 0 else "low",
    }


@_decoder("48", "Temperature transmitter", "SD_WS_48_T")
def _p48(r: Raw) -> Values | None:
    if not re.search(r"^FF4[0-9A-F]{5}FF[0-9A-F]{2}", r.raw):
        return None
    if _crc8(substr(r.raw, 0, 12), 0xFF) != 0:
        return None
    b = r.bits
    temp = b2n(b, 21, 31) / 10
    if substr(b, 20, 1) == "1":
        temp *= -1
    return {"id": substr(r.raw, 3, 2), "temp": temp, "modelStat": "TFA 30.3212"}


@_decoder("50", "XT300", "SD_WS_50_SM")
def _p50(r: Raw) -> Values | None:
    m = r.raw
    if not re.search(r"^FF5[0-9A-F]{5}FF[0-9A-F]{2}", m):
        return None
    if (hex_(substr(m, 2, 2)) + hex_(substr(m, 4, 2)) + hex_(substr(m, 6, 2)) + hex_(substr(m, 8, 2))) & 0xFF != hex_(
        substr(m, 10, 2)
    ):
        return None
    return {
        "id": hex_(substr(m, 2, 2)) & 0x03,
        "temp": hex_(substr(m, 6, 2)) - 40,
        "hum": hex_(substr(m, 4, 2)),
        "channel": b2n(r.bits, 12, 15) & 0x03,
    }


@_decoder("51", "Auriol IAN 275901, IAN 114324, IAN 60107", "SD_WS_51_TH")
def _p51(r: Raw) -> Values | None:
    if not re.search(r"^[0-9A-F]{9}[1-3]$", r.raw):
        return None
    b = r.bits
    return {
        "id": substr(r.raw, 0, 2),
        "temp": round_str((b2n(b, 16, 27) - 1220) * 5 / 90.0, 1),
        "hum": b2n(b, 28, 31) * 10 + b2n(b, 32, 35),
        "channel": b2n(b, 38, 39),
        "bat": "low" if substr(b, 13, 1) == "1" else "ok",
        "sendmode": "manual" if substr(b, 12, 1) == "1" else "auto",
        "trend": TRENDS[b2n(b, 14, 15)],
    }


@_decoder("53", "Auriol IAN 314695", "SD_WS_53_TH")
def _p53(r: Raw) -> Values | None:
    if not re.search(r"^[0-9A-F]{8}4[0-9A-F]{2}$", r.raw):
        return None
    b = r.bits
    if sum(b2n(b, n, n + 3) for n in range(0, 36, 4)) & 0x3F != b2n(b, 36, 41):
        return None
    temp = (b2n(b, 12, 23) - 4096) / 10.0 if substr(b, 12, 1) == "1" else b2n(b, 12, 23) / 10.0
    return {
        "id": substr(r.raw, 0, 2),
        "temp": temp,
        "hum": b2n(b, 24, 30),
        "channel": b2n(b, 10, 11) + 1,
        "bat": "low" if substr(b, 8, 1) == "1" else "ok",
    }


def _rain_counter(value: int) -> int:
    return value - 65526 if value > 65525 else value + 10


@_decoder("54", "TFA 30.3233.01", "SD_WS_54_R")
def _p54(r: Raw) -> Values | None:
    if not re.search(r"^3[0-9A-F]{9}AA[0-9A-F]{4,5}$", r.raw):
        return None
    if lfsr_digest8_reflect(7, 0x31, 0xF4, r.raw) != hex_(substr(r.raw, 14, 2)):
        return None
    b = r.bits
    counter = _rain_counter(b2n(b, 32, 39) + b2n(b, 48, 55) * 256)
    return {
        "id": substr(r.raw, 1, 5),
        "bat": "ok" if substr(b, 24, 1) == "0" else "low",
        "batChange": substr(b, 25, 1),
        "rawRainCounter": counter,
        "rain_total": counter * 0.254,
        "sendCounter": b2n(b, 28, 30),
    }


@_decoder("58", "TFA 30.3208.02, FT007xx", "SD_WS_58_T")
def _p58(r: Raw) -> Values | None:
    m = r.raw
    if not re.search(r"^4[5|6][0-9A-F]{11}", m):
        return None
    buff = substr(m, 0, 10)
    mask = 0x7C
    checksum = 0x64
    for i in range(0, len(buff), 2):
        data = hex_(buff[i : i + 2])
        for _ in range(8):
            bit = mask & 1
            mask = (mask >> 1) | ((mask << 7) & 0xFF)
            if bit:
                mask ^= 0x18
            if data & 0x80:
                checksum ^= mask & 0xFF
            data <<= 1
    if checksum != hex_(substr(m, 10, 2)):
        return None
    b = r.bits
    return {
        "id": b2n(b, 8, 15),
        "temp": round_str((b2n(b, 20, 31) - 720) * 0.0556, 1),
        "hum": b2n(b, 32, 39) if substr(m, 1, 1) == "5" else 0,
        "channel": b2n(b, 17, 19) + 1,
        "bat": "low" if b2n(b, 16) == 1 else "ok",
    }


@_decoder("64", "WH2, WH2A", "SD_WS_WH2")
def _p64(r: Raw) -> Values | None:
    temptyp = substr(r.bits, 0, 8)
    if temptyp in ("11111110", "11111101"):
        r.raw = wh2_shift(r.raw)
        if temptyp == "11111101":
            r.raw = wh2_shift(r.raw)
        r.msg = "W64#" + r.raw
        r.bits = _bits(r.raw)
        temptyp = substr(r.bits, 0, 8)
    if temptyp != "11111111":
        return None
    if _crc8(substr(r.raw, 2, 10)) != 0:
        return None
    if len(r.raw) == 14:  # WH2a with checksum
        checksum = (1 + sum(hex_(substr(r.raw, i, 2)) for i in range(0, 12, 2))) & 0xFF
        if checksum != hex_(substr(r.raw, 12, 2)):
            return None
    b = r.bits
    temp = bin2dec(substr(b, 21, 11)) / 10
    if bin2dec(substr(b, 20, 1)) != 0:
        temp = -temp
    return {
        "id": f"{bin2dec(substr(b, 12, 6)):03X}",
        "temp": temp,
        "hum": bin2dec(substr(b, 32, 8)),
        "channel": 0,
        "modelStat": "WH2A" if len(r.raw) == 14 else "WH2",
        "bat": "low" if substr(b, 32, 1) == "1" else "ok",
    }


@_decoder("71", "PV-8644", "SD_WS71_T")
def _p71(r: Raw) -> Values | None:
    if not re.search(r"^5[A-F0-9]{6}F[A-F0-9]{2}", r.raw):
        return None
    b = r.bits
    return {"id": b2n(b, 4, 11), "temp": (b2n(b, 12, 23) - 2448) / 10, "channel": b2n(b, 26, 27)}


@_decoder("84", "Auriol IAN 283582, TV-4848", "SD_WS_84_TH")
def _p84(r: Raw) -> Values | None:
    if not re.search(r"^[0-9A-F]{4}[01245689ACDE]{1}[0-9A-F]{5,6}$", r.raw):
        return None
    b = r.bits
    tempraw: float = b2n(b, 20, 31)
    if tempraw > 1023:
        tempraw -= 4096
    return {
        "id": b2n(b, 0, 7),
        "temp": tempraw / 10.0,
        "hum": b2n(b, 8, 15),
        "channel": b2n(b, 18, 19) + 1,
        "bat": "ok" if substr(b, 16, 1) == "0" else "low",
        "sendmode": "manual" if substr(b, 17, 1) == "1" else "auto",
    }


@_decoder("85", "TFA 30.3222.02, TFA 30.3251.10, LaCrosse TX141W", "SD_WS_85_THW")
def _p85(r: Raw) -> Values | None:
    if not re.search(r"^[0-9A-F]{16}", r.raw):
        return None
    if _crc8(substr(r.raw, 0, 14)) != hex_(substr(r.raw, 14, 2)):
        return None
    b = r.bits
    values: Values = {
        "id": substr(r.raw, 1, 5),
        "channel": b2n(b, 26, 27) + 1,
        "bat": "ok" if substr(b, 24, 1) == "0" else "low",
    }
    if substr(b, 30, 2) == "01":  # message 1 thermo/hygro
        values["temp"] = (b2n(b, 32, 43) - 500) / 10.0
        values["hum"] = b2n(b, 48, 55)
    if substr(b, 30, 2) == "10":  # message 2 wind
        values["windspeed"] = b2n(b, 32, 43) / 10.0
        values["winddir"], values["winddirtxt"] = _winddir(b2n(b, 44, 55))
    return values


@_decoder("89", "TFA 30.3221.02", "SD_WS_89_TH")
def _p89(r: Raw) -> Values | None:
    if not re.search(r"^[0-9A-F]{2}[01245689ACDE]{1}[0-9A-F]{7}$", r.raw):
        return None
    b = r.bits
    return {
        "id": substr(r.raw, 0, 2),
        "temp": (b2n(b, 12, 23) - 500) / 10.0,
        "hum": b2n(b, 24, 31),
        "channel": b2n(b, 10, 11) + 1,
        "bat": "ok" if substr(b, 8, 1) == "0" else "low",
        "sendmode": "manual" if substr(b, 9, 1) == "1" else "auto",
    }


@_decoder("94", "Atech", "SD_WS_94_T")
def _p94(r: Raw) -> Values | None:
    r.bits = r.bits.replace("110", "1")  # the id closure changes the bits for all that follow
    b = r.bits
    values: Values = {"id": f"{bin2dec(substr(b, 0, 8)):02X}"}
    t100, t10, t1 = b2n(b, 12, 15), b2n(b, 16, 19), b2n(b, 20, 23)
    if t100 <= 9 and t10 <= 9 and t1 <= 9:
        values["temp"] = (t100 * 10 + t10 + t1 / 10) * (-1.0 if num(substr(b, 10, 1)) == 1 else 1.0)
    else:
        values["temp"] = None
    return values


@_decoder("106", "GT-TMBBQ-01", "SD_WS_106_T")
def _p106(r: Raw) -> Values | None:
    temp_fh = b2n(r.bits, 8, 21) / 20 - 90
    return {"id": substr(r.raw, 0, 2), "temp": round_str((temp_fh - 32) * 5 / 9, 1)}


def _p107_check(raw: str, crc_len: int, sum_len: int) -> bool:
    if _crc8(substr(raw, 0, crc_len)) != hex_(substr(raw, crc_len, 2)):
        return False
    checksum = sum(hex_(substr(raw, i, 2)) for i in range(0, sum_len, 2)) & 255
    return checksum == hex_(substr(raw, sum_len, 2))


@_decoder("107", "WH51, DP100, MISOL/1", "SD_WS_107_H")
def _p107(r: Raw) -> Values | None:
    if not re.search(r"^51[0-9A-F]{26}", r.raw) or not _p107_check(r.raw, 24, 26):
        return None
    b = r.bits
    return {
        "id": substr(r.raw, 2, 6),
        "hum": hex_(substr(r.raw, 12, 2)),
        "batVoltage": round_str(b2n(b, 35, 39) / 10, 1),
        "adc": b2n(b, 62, 71),
    }


def _not_rain_e42(b: str) -> bool:
    return substr(b, 10, 2) in ("01", "11")


@_decoder("108", "Bresser_5in1, Bresser_rain_gauge, Fody_E42, Fody_E43", "SD_WS_108")
def _p108(r: Raw) -> Values | None:
    raw, b = r.raw, r.bits
    if not re.search(r"^[0-9A-F]{8}[0-9]{2}[0-9A-F]{1}[0-9]{3}[0-9A-F]{1}[0-9]{5}[0-9A-F]{1}[0-9]{1}", raw):
        return None
    typ = substr(b, 10, 2)
    sgn = 1 if substr(raw, 23, 1) == "0" else -1
    values: Values = {
        "id": substr(raw, 0, 2),
        "temp": sgn * num(substr(raw, 15, 1) + substr(raw, 12, 1) + "." + substr(raw, 13, 1)),
    }
    values["hum"] = None if typ == "11" else num(substr(raw, 16, 2)) + 0
    if not _not_rain_e42(b):
        values["windspeed"] = num(substr(raw, 11, 1) + substr(raw, 8, 2)) / 10
        winddirraw = hex_(substr(raw, 6, 1))
        values["winddir"], values["winddirtxt"] = winddirraw * 22.5, WINDDIRTXTAR[winddirraw]
        values["windgust"] = (hex_(substr(raw, 7, 1)) * 256 + hex_(substr(raw, 4, 2))) / 10
    values["modelStat"] = {
        "00": "Bresser 5-in-1, Fody E43 outdoor sensor",
        "01": "Fody E42 thermo-/hygro sensor",
        "11": "Bresser rain gauge",
    }.get(typ, "SD_WS_108")
    values["bat"] = "ok" if substr(raw, 22, 1) == "0" else "low"
    values["batChange"] = substr(b, 8, 1)
    if typ != "01":
        rain = num(substr(raw, 20, 2) + substr(raw, 18, 2)) / 10
        if typ == "11":
            rain *= 2.5
        values["rain"] = rain
    return values


@_decoder("110", "ADE WS1907", "SD_WS_110_TR")
def _p110(r: Raw) -> Values | None:
    b = r.bits
    if sum(b2n(b, n, n + 7) for n in range(0, 56, 8)) & 0xFF != b2n(b, 56, 63):
        return None
    counter = _rain_counter(b2n(b, 32, 39) * 256 + b2n(b, 24, 31))
    return {
        "id": substr(r.raw, 0, 4),
        "temp": round_str(((b2n(b, 48, 55) * 256 + b2n(b, 40, 47)) - 1220) * 5 / 90.0, 1),
        "bat": "ok" if substr(b, 16, 1) == "0" else "low",
        "batChange": substr(b, 17, 1),
        "rawRainCounter": counter,
        "rain": counter * 0.1,
        "sendCounter": b2n(b, 20, 22),
    }


@_decoder("111", "TS-FT002", "SD_WS_111_TL")
def _p111(r: Raw) -> Values | None:
    if not re.search(r"^5F[0-9A-F]{2}88[0-9A-F]{12}", r.raw):
        return None
    b = r.bits
    xor = b2n(b, 0, 7)
    for n in range(8, 72, 8):
        xor ^= b2n(b, n, n + 7)
    if xor != 0:
        return None

    def rb(pos: int) -> int:
        return bin2dec(_rev(substr(b, pos, 4)))

    return {
        "id": substr(r.raw, 2, 2),
        "temp": (rb(48) * 16 + rb(52) * 256 + rb(40) - 400) / 10,
        "distance": rb(24) * 16 + rb(28) * 256 + rb(32),
    }


@_decoder("113", "GFGT_433_B1", "SD_WS_113_T")
def _p113(r: Raw) -> Values | None:
    b = r.bits
    temp1 = b2n(b, 12, 13) * 256 + b2n(b, 16, 23) - 90
    temp2 = b2n(b, 14, 15) * 256 + b2n(b, 24, 31) - 90
    return {
        "id": substr(r.raw, 0, 2),
        "temp": round_str((temp1 - 32) * 5 / 9, 0),
        "temp2": round_str((temp2 - 32) * 5 / 9, 0),
    }


def _inverted_number(text: str) -> float | None:
    text = text.translate(_INVERT)
    return None if not _DIGITS.fullmatch(text) else num(text) * 0.1


@_decoder("115", "Bresser_6in1, new Bresser_5in1", "SD_WS_115")
def _p115(r: Raw) -> Values | None:
    raw, b = r.raw, r.bits
    typ = substr(raw, 12, 1)
    weather = typ == "1"
    rain_msg = substr(raw, 33, 1) == "1"
    values: Values = {"id": substr(raw, 4, 8)}

    if not ((weather and rain_msg) or not _DIGITS.fullmatch(substr(raw, 24, 3))):
        raw_temp = num(substr(raw, 24, 3)) * 0.1
        if substr(b, 108, 1) == "1":
            raw_temp = raw_temp - 100 if raw_temp > 60 else raw_temp * -1
        values["temp"] = round_str(raw_temp, 1)
    if not ((weather and rain_msg) or not _DIGITS.fullmatch(substr(raw, 28, 2))):
        hum = num(substr(raw, 28, 2)) * 1
        values["hum"] = MOISTURE_MAP[int(hum) - 1] if typ == "4" and 1 <= hum <= 16 else hum
    if weather:
        values["windspeed"] = _inverted_number(substr(raw, 18, 2) + substr(raw, 17, 1))
        if _DIGITS.fullmatch(substr(raw, 20, 3)):
            values["winddir"], values["winddirtxt"] = _winddir(num(substr(raw, 20, 3)) * 1)
        values["windgust"] = _inverted_number(substr(raw, 14, 3))
    channel = "" if weather else typ
    values["channel"] = f"{channel}{b2n(b, 53, 55)}"
    values["modelStat"] = {
        "1": "Bresser 6-in-1, new 5-in-1, 3-in-1 outdoor sensor",
        "2": "Bresser Thermo-/hygro sensor",
        "3": "Bresser Pool thermometer",
        "4": "Bresser SM60020 Soil moisture/temperature sensor",
    }.get(typ, "SD_WS_115")
    if not (weather and rain_msg):
        values["bat"] = "ok" if substr(b, 110, 1) == "1" else "low"
    values["batChange"] = substr(b, 52, 1)
    if rain_msg and weather:
        values["rain"] = _inverted_number(substr(raw, 24, 6))
    if substr(raw, 33, 1) == "0" and weather:
        values["uv"] = _inverted_number(substr(raw, 30, 3))
    return values


@_decoder("116", "WH57, DP60, WH31L", "SD_WS_116")
def _p116(r: Raw) -> Values | None:
    raw = r.raw
    if not raw.startswith("57") or not _p107_check(raw, 14, 16):
        return None
    identified = substr(raw, 2, 1)
    identified = {"0": "nothing", "1": "noise", "4": "disturbance", "8": "lightning"}.get(identified, identified)
    return {
        "id": substr(raw, 4, 4),
        "batteryPercent": hex_(substr(raw, 9, 1)) * 20,
        "distance": hex_(substr(raw, 10, 2)),
        "count": hex_(substr(raw, 12, 2)),
        "identified": identified,
    }


@_decoder("117", "Bresser_7in1", "SD_WS_117")
def _p117(r: Raw) -> Values | None:
    raw, b = r.raw, r.bits
    if not re.search(r"^[0-9A-F]{8}[0-9]{3}[0-9A-F]{3}[0-9]{12}[0-9A-F]{2}[0-9]{3}[0-9A-F]{1}[0-9]{11}", raw):
        return None
    outdoor = substr(raw, 12, 1) == "B"
    typ = hex_(substr(raw, 12, 1)) ^ 0xA
    values: Values = {"id": substr(raw, 4, 4)}
    if outdoor:
        raw_temp = num(substr(raw, 28, 3)) * 0.1
        if raw_temp > 60:
            raw_temp -= 100
        values["temp"] = round_str(raw_temp, 1)
        values["hum"] = num(substr(raw, 32, 2)) * 1
        values["windspeed"] = num(substr(raw, 17, 3)) * 0.1
        values["winddir"], values["winddirtxt"] = _winddir(num(substr(raw, 8, 3)) * 1)
        values["windgust"] = num(substr(raw, 14, 3)) * 0.1
    else:
        values["channel"] = (hex_(substr(raw, 13, 1)) ^ 0xA) & 0x07
    values["modelStat"] = {1: "Bresser 7-in-1 outdoor sensor", 8: "Bresser PM2.5/10 air quality meter"}.get(
        typ, "SD_WS_117"
    )
    if outdoor:
        values["bat"] = "ok" if substr(b, 125, 2) == "00" else "low"
    else:
        values["batVoltage"] = num(substr(raw, 42, 3)) * 0.01
    values["batChange"] = "1" if substr(b, 52, 1) == "0" else "0"
    if outdoor:
        values["rain"] = num(substr(raw, 20, 6)) * 0.1
        values["uv"] = num(substr(raw, 40, 3)) * 0.1
        values["brightness"] = num(substr(raw, 34, 6)) * 0.001
    else:
        values["pm_2_5"] = num(substr(raw, 22, 3)) * 1
        values["pm_10"] = num(substr(raw, 26, 3)) * 1
    return values


@_decoder("120", "TFA_35.1077", "SD_WS_120")
def _p120(r: Raw) -> Values | None:
    if _crc8(substr(r.raw, 2, len(r.raw) - 2)) != 0:
        return None
    b = r.bits
    values: Values = {"id": b2n(b, 11, 18), "bat": "ok" if substr(b, 20, 1) == "0" else "low"}
    if substr(b, 19, 1) == "1":
        values["dcf"] = (
            f"20{b2n(b, 47, 50)}{b2n(b, 51, 54)}-{substr(b, 58, 1)}{b2n(b, 59, 62)}-"
            f"{b2n(b, 65, 66)}{b2n(b, 67, 70)} {b2n(b, 25, 26)}{b2n(b, 27, 30)}:"
            f"{b2n(b, 32, 34)}{b2n(b, 35, 38)}:{b2n(b, 40, 42)}{b2n(b, 43, 46)}"
        )
    else:
        values["temp"] = b2n(b, 21, 30) * 0.1 - 40
        values["hum"] = b2n(b, 31, 38)
        values["windspeed"] = round_str(b2n(b, 39, 46) / 3.0, 1)
        values["windgust"] = round_str(b2n(b, 47, 54) / 3.0, 1)
        values["rawRainCounter"] = b2n(b, 55, 70)
        values["rain"] = b2n(b, 55, 70) * 0.3
    return values


@_decoder("122", "TM40", "SD_WS_122_T")
def _p122(r: Raw) -> Values | None:
    b = r.bits
    values: Values = {"id": substr(r.raw, 0, 4)}
    for key, flag, start in (("temp", 93, 64), ("temp2", 89, 48), ("temp3", 85, 32), ("temp4", 81, 16)):
        values[key] = b2n(b, start, start + 15) / 10 if substr(b, flag, 3) == "000" else None
    values["bat"] = "ok" if substr(b, 88, 1) == "0" else "low"
    values["transmitter"] = "on" if substr(b, 92, 1) == "0" else "off"
    return values


def _signed16(lo_hex: str, hi_hex: str) -> float:
    return (((hex_(lo_hex) + hex_(hi_hex) * 256) ^ 0x8000) - 0x8000) / 10


@_decoder("123", "IBS-P01R, ITH-20R", "SD_WS_123_T")
def _p123(r: Raw) -> Values | None:
    raw = r.raw
    checksum = hex_(substr(raw, 32, 2)) + hex_(substr(raw, 34, 2)) * 256
    if checksum != crc16lsb(16, 0xA001, 0x86F4, raw):
        return None
    values: Values = {"id": substr(raw, 16, 4), "temp": _signed16(substr(raw, 20, 2), substr(raw, 22, 2))}
    if substr(raw, 24, 4) != "1405":
        values["temp2"] = _signed16(substr(raw, 24, 2), substr(raw, 26, 2))
    if substr(raw, 28, 4) != "1405":
        values["hum"] = (hex_(substr(raw, 28, 2)) + hex_(substr(raw, 30, 2)) * 256) / 10
    values["batChange"] = "1" if substr(r.bits, 24, 1) == "0" else "0"
    values["batteryPercent"] = hex_(substr(raw, 14, 2))
    return values


def _crc_and_sum(raw: str, length: int) -> bool:
    if _crc8(substr(raw, 0, length)) != 0:
        return False
    checksum = sum(hex_(substr(raw, i, 2)) for i in range(0, length - 1, 2))
    checksum -= hex_(substr(raw, length, 2))
    return checksum & 0xFF == 0


@_decoder("125", "WH31e, WH31b, DP50, DNT000005", "SD_WS_125_TH")
def _p125(r: Raw) -> Values | None:
    raw, b = r.raw, r.bits
    if not re.search(r"^(30|37|52)", raw):
        return None
    time_msg = raw.startswith("52")
    if not _crc_and_sum(raw, 20 if time_msg else 12):
        return None
    values: Values = {"id": substr(raw, 2, 2)}
    if time_msg:
        values["dcf"] = (
            f"20{substr(raw, 6, 2)}-{substr(raw, 8, 2)}-{substr(raw, 10, 2)} "
            f"{substr(raw, 12, 2)}:{substr(raw, 14, 2)}:{substr(raw, 16, 2)}"
        )
    else:
        values["temp"] = round_str((b2n(b, 22, 31) - 400) / 10, 1)
        values["hum"] = hex_(substr(raw, 8, 2))
        values["channel"] = b2n(b, 17, 19) + 1
        values["bat"] = "ok" if substr(b, 20, 1) == "0" else "low"
    return values


@_decoder("126", "WH40", "SD_WS_126_R")
def _p126(r: Raw) -> Values | None:
    raw = r.raw
    if not raw.startswith("40") or not _crc_and_sum(raw, 16):
        return None
    v = oct_bin(substr(r.bits, 35, 5))
    return {
        "id": substr(raw, 2, 6),
        "bat": ("ok" if v > 11 else "low") if v != 0 else None,
        "batVoltage": v / 10 if v != 0 else None,
        "rawRainCounter": hex_(substr(raw, 10, 4)),
        "rain_total": 0.1 * hex_(substr(raw, 10, 4)),
    }


@_decoder("129", "FT-0835, FT0300, FT-0310, FT020T, WS019T", "SD_WS_129")
def _p129(r: Raw) -> Values | None:
    raw, b = r.raw, r.bits
    if not raw.startswith("FFD4") or _crc8(substr(raw, 4, 28), 0xC0) != 0:
        return None
    values: Values = {
        "id": substr(raw, 5, 2),
        "temp": round_str((b2n(b, 76, 87) - 320 - 400) * 5 / 90.0, 1),
        "hum": b2n(b, 88, 95),
        "windspeed": round_str((num(substr(b, 31, 1)) * 256 + b2n(b, 32, 39)) / 10.0, 1),
    }
    values["winddir"], values["winddirtxt"] = _winddir(num(substr(b, 29, 1)) * 256 + b2n(b, 48, 55))
    values["windgust"] = round_str((num(substr(b, 30, 1)) * 256 + b2n(b, 40, 47)) / 10.0, 1)
    values["bat"] = "ok" if substr(b, 28, 1) == "0" else "low"
    values["rain"] = 0.1 * hex_(substr(raw, 14, 4))
    if substr(raw, 28, 2) != "FB":
        values["uv"] = 0.1 * hex_(substr(raw, 28, 2))
        values["brightness"] = num(substr(b, 72, 1)) * 65536 + b2n(b, 96, 111)
    return values


@_decoder("131", "Bresser_lightning", "SD_WS_131")
def _p131(r: Raw) -> Values | None:
    raw, b = r.raw, r.bits
    if not re.search(r"^[0-9A-F]{9}[0-9]{2}[0-9A-F]{3}[0-9]{2}", raw):
        return None
    return {
        "id": substr(raw, 4, 4),
        "modelStat": "Bresser lightning detector" if hex_(substr(raw, 12, 1)) == 3 else "SD_WS_131",
        "bat": "low" if substr(b, 44, 1) == "0" else "ok",
        "batChange": "1" if substr(b, 52, 1) == "0" else "0",
        "distance": num(substr(raw, 14, 2)) * 1,
        "count": b2n(b, 32, 35) * 100 + num(substr(raw, 9, 2)) * 1,
    }


@_decoder("135", "TFA 30.3255.02", "SD_WS_135_T")
def _p135(r: Raw) -> Values | None:
    if not re.search(r"^[0-9A-F]{8,9}$", r.raw) or not _nibble_sum_check(r.raw):
        return None
    b = r.bits
    return {
        "id": substr(r.raw, 0, 2),
        "temp": (b2n(b, 12, 23) - 500) / 10.0,
        "channel": b2n(b, 10, 11),
        "bat": "ok" if substr(b, 8, 1) == "1" else "low",
        "sendmode": "manual" if substr(b, 9, 1) == "1" else "auto",
    }


@_decoder("136", "EMOS E06016 wind", "SD_WS_136_THW")
def _p136(r: Raw) -> Values | None:
    if not re.search(r"^[0-9A-F]{26}$", r.raw):
        return None
    b = r.bits
    total = 170 + 165 + sum(b2n(b, n, n + 7) for n in range(0, 88, 8))  # preamble 0xAA + 0xA5
    if total & 0xFF != b2n(b, 88, 95):
        return None
    tempraw: float = b2n(b, 52, 63)
    if tempraw > 1023:
        tempraw -= 4096
    winddirraw = b2n(b, 80, 83)
    return {
        "id": substr(r.raw, 2, 2),
        "temp": tempraw / 10.0,
        "hum": b2n(b, 65, 71),
        "windspeed": round_str(b2n(b, 72, 79) * 0.295, 1),
        "winddir": winddirraw * 22.5,
        "winddirtxt": WINDDIRTXTAR[winddirraw],
        "channel": b2n(b, 50, 51) + 1,
        "bat": "ok" if substr(b, 85, 1) == "0" else "low",
        "count": b2n(b, 96, 103),
        "dcf": (
            f"{b2n(b, 17, 23) + 2000}-{b2n(b, 24, 27):02d}-{b2n(b, 28, 32):02d} "
            f"{b2n(b, 33, 37):02d}:{b2n(b, 38, 43):02d}:{b2n(b, 44, 49):02d} "
            + ("CET" if substr(b, 86, 1) == "0" else "CEST")
        ),
        "dcfStatus": "ok" if substr(b, 16, 1) == "1" else "off",
    }


# -- SD_WS_Parse ------------------------------------------------------------------

_NO_RANGE_CHECK = ("106", "113", "122")  # BBQ thermometers


def _defined(value: Any) -> bool:
    return value is not None


@dataclass
class _State:
    text: str = ""
    parts: list[str] = field(default_factory=list)

    def add(self, text: str) -> None:
        if self.text:
            self.text += " "
        self.text += text


# Perl: SD_WS_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage] | None:
    protocol, _, raw_data = msg.dmsg.partition("#")
    protocol = re.sub(r"^[WP](\d+)x?", r"\1", protocol)
    decoder = DECODERS.get(protocol)
    if decoder is None:
        return None
    r = Raw(raw_data, _bits(raw_data), msg.dmsg)
    values = decoder.decode(r)
    if values is None:
        return []
    raw_data = r.raw
    v = values.get
    temp, hum = v("temp"), v("hum")
    model = decoder.model
    if model in ("SD_WS_33_T", "SD_WS_58_T") and num(hum) != 0:
        model += "H"

    longids = str(ctx.io_attr("longids", "0"))
    channel = v("channel")
    sensor_id = pstr(v("id"))
    if uses_longid(longids, model):
        device_code = f"{model}_{sensor_id}" + (pstr(channel) if _defined(channel) else "")  # old form of longid
        if ctx.get(device_code) is None:
            device_code = f"{model}_{sensor_id}" + (f"_{pstr(channel)}" if _defined(channel) else "")
    else:
        device_code = model + (f"_{pstr(channel)}" if _defined(channel) else "")

    state = _State()
    if protocol == "125" and _defined(v("dcf")):
        device_code = "SD_WS_125_DCF"
        state.text = f"{substr(raw_data, 2, 2)}: {v('dcf')}"

    record = ctx.record(device_code, MODULE)
    if record.ignored:
        return []
    if _defined(temp) and (num(temp) < -30 or num(temp) > 70) and protocol not in _NO_RANGE_CHECK:
        return []
    if _defined(hum) and num(hum) > 100:
        return []

    now = ctx.clock()
    if protocol not in _NO_RANGE_CHECK:  # sanity checks
        age = abs(record.reading_age("temperature", 0, now))
        old_temp = record.reading("temperature")
        if old_temp is not None and _defined(temp):
            maxdeviation = num(record.attr("max-deviation-temp", 1))
            diff = float(f"{abs(num(temp) - num(old_temp)):.1f}")
            if diff > float(f"{age / 60 + maxdeviation + 0.05:.1f}"):
                return []
        age = abs(record.reading_age("humidity", 0, now))
        old_hum = record.reading("humidity")
        if old_hum is not None and _defined(hum):
            maxdeviation = num(record.attr("max-deviation-hum", 1))
            diff = float(f"{abs(num(hum) - num(old_hum)):.1f}")
            if diff > float(f"{age / 60 + maxdeviation + 0.5:1.0f}"):
                return []

    record.internals["lastReceive"] = now
    record.internals["lastMSG"] = raw_data
    record.internals["bitMSG"] = r.bits

    if _defined(temp):
        state.text += f"T: {pstr(temp)}"
    for key, label in (("temp2", "T2"), ("temp3", "T3"), ("temp4", "T4")):
        if _defined(v(key)):
            state.add(f"{label}: {pstr(v(key))}")
    if _defined(hum) and 0 < num(hum) < 100:
        state.text += f" H: {pstr(hum)}"
    for key, label in (
        ("windspeed", "W"),
        ("rain_total", "R"),
        ("rain", "R"),
        ("identified", "I"),
        ("distance", "D"),
        ("brightness", "B"),
        ("pm_2_5", "PM2.5"),
        ("pm_10", "PM10"),
    ):
        if _defined(v(key)):
            state.add(f"{label}: {pstr(v(key))}")

    bat, sendmode = v("bat"), v("sendmode")
    trend_temp = trend_hum = None
    winddir, winddirtxt = v("winddir"), v("winddirtxt")
    model_attr = str(record.attr("model", 0))
    if protocol == "33":
        bits = r.bits
        if model_attr == "S522":
            bat = None
            trend_temp = TRENDS[b2n(bits, 36, 37)]
        elif model_attr in ("E0001PA", "TX-EZ6"):
            bat = "ok" if substr(bits, 35, 1) == "0" else "low"
            sendmode = "manual" if substr(bits, 34, 1) == "1" else "auto"
            if model_attr == "TX-EZ6":
                trend_temp = TRENDS[b2n(bits, 10, 11)]
                trend_hum = TRENDS[b2n(bits, 36, 37)]
    if protocol == "85" and model_attr != "TFA_30.3251.10":
        winddir = winddirtxt = None
    model_stat = v("modelStat")
    if str(record.attr("model", "0")) == "0" and model_stat is None:
        model_stat = model

    def filled(value: Any) -> bool:
        return value is not None and pstr(value) != ""

    unchecked = protocol in _NO_RANGE_CHECK
    update = ReadingsUpdate(record, now)
    update.bulk("state", state.text)
    if _defined(temp) and (-60 < num(temp) < 70 or unchecked):
        update.bulk("temperature", temp)
    for key, reading, allowed in (
        ("temp2", "temperature2", ("113", "122")),
        ("temp3", "temperature3", ("122",)),
        ("temp4", "temperature4", ("122",)),
    ):
        if _defined(v(key)) and (-60 < num(v(key)) < 70 or protocol in allowed):
            update.bulk(reading, v(key))
    if _defined(hum) and 0 < num(hum) < 100:
        update.bulk("humidity", hum)
    update.bulk("windSpeed", v("windspeed"))
    update.bulk("windDirectionDegree", winddir)
    update.bulk("windDirectionText", winddirtxt)
    update.bulk("windGust", v("windgust"))
    if filled(bat):
        update.bulk("batteryState", bat)
    update.bulk("batteryVoltage", v("batVoltage"))
    update.bulk("batteryPercent", v("batteryPercent"))
    update.bulk_if_changed("batteryChanged", v("batChange"))
    if filled(channel):
        update.bulk("channel", channel)
    if filled(v("trend")):
        update.bulk("trend", v("trend"))
    if filled(trend_temp):
        update.bulk("temperatureTrend", trend_temp)
    if filled(trend_hum):
        update.bulk("humidityTrend", trend_hum)
    if filled(sendmode):
        update.bulk("sendmode", sendmode)
    update.bulk_if_changed("type", decoder.sensortype)
    update.bulk_if_changed("model", model_stat)
    for key, reading in (
        ("beep", "beep"),
        ("adc", "adc"),
        ("rain", "rain"),
        ("rawRainCounter", "rawRainCounter"),
        ("rain_total", "rain_total"),
        ("sendCounter", "sendCounter"),
        ("distance", "distance"),
        ("count", "count"),
        ("identified", "identified"),
        ("uv", "uv"),
        ("brightness", "brightness"),
    ):
        update.bulk(reading, v(key))
    update.bulk_if_changed("transmitter", v("transmitter"))
    update.bulk("dcf", v("dcf"))
    update.bulk_if_changed("dcfStatus", v("dcfStatus"))
    update.bulk("pm_2_5", v("pm_2_5"))
    update.bulk("pm_10", v("pm_10"))
    return [device_message(msg, record, model, update.values)]


AUTOCREATE = {
    r"BresserTemeo.*": "2:180",
    r"SD_WS_WH2.*": "2:120",
    r"SD_WS37_TH.*": "2:180",
    r"SD_WS50_SM.*": "2:180",
    r"SD_WS71_T.*": "2:180",
    r"SD_WS_106_T.*": "5:60",
    r"SD_WS_27_TH_.*": "3:180",
    r"SD_WS_33_TH_.*": "2:180",
    r"SD_WS_33_T_.*": "2:180",
    r"SD_WS_38_T_.*": "3:180",
    r"SD_WS_48_T.*": "3:180",
    r"SD_WS_51_TH.*": "3:180",
    r"SD_WS_53_TH.*": "3:180",
    r"SD_WS_54_R.*": "3:180",
    r"SD_WS_58_TH.*": "2:90",
    r"SD_WS_58_T_.*": "2:90",
    r"SD_WS_84_TH_.*": "2:120",
    r"SD_WS_85_THW_.*": "4:120",
    r"SD_WS_89_TH.*": "3:180",
    r"SD_WS_94_T.*": "3:180",
    r"SD_WS_107_H.*": "2:300",
    r"SD_WS_108.*": "5:120",
    r"SD_WS_110_TR.*": "3:180",
    r"SD_WS_111_TL.*": "3:600",
    r"SD_WS_113_T.*": "10:180",
    r"SD_WS_115.*": "5:120",
    r"SD_WS_116.*": "2:180",
    r"SD_WS_117.*": "5:120",
    r"SD_WS_120.*": "2:180",
    r"SD_WS_122_T.*": "10:180",
    r"SD_WS_123_T.*": "2:180",
    r"SD_WS_125_TH.*": "2:300",
    r"SD_WS_126_R.*": "2:180",
    r"SD_WS_129.*": "3:180",
    r"SD_WS_131.*": "2:180",
    r"SD_WS_135_T.*": "3:180",
    r"SD_WS_136_THW_.*": "3:180",
}

register(MODULE, parse, match=r"^W\d+x{0,1}#.*", autocreate=AUTOCREATE)
