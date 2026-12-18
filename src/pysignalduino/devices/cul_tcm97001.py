"""Port of FHEM/14_CUL_TCM97001.pm: TCM 97001, ABS700, GT-WT-02, Prologue, Mebus, W132/W174, ... (s messages).

The module is from the FHEM core (not RFFHEM). It decides by the length of
the message and the ``model`` attribute of a defined device; the first
message of a device defines it (FHEM's autocreate) and later messages set
the ``model`` attribute, as in FHEM.

Differences to FHEM:

- FHEM's device ``CUL_TCM97001_Unknown`` that collects undecodable messages
  is not created; such messages give no device (the integration shows them
  as undecoded messages).
- ``disableCreateUndefDevice`` (count unknown models on the Unknown device)
  is not ported for the same reason.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from .._perl import hex_, num, oct_bin, substr
from ..parser import DecodedMessage
from . import DeviceMessage, decode, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate, pstr

MODULE = "CUL_TCM97001"
PREFIX = "CUL_TCM97001_"
WINDDIR_NAME = ("N", "NE", "E", "SE", "S", "SW", "W", "NW", "N")
TRENDS = ("consistent", "falling", "rising", "unknown")


class _Undefined(Exception):
    """``goto UNDEFINED_MODEL``: the device is not defined yet."""

    def __init__(self, device_code: str) -> None:
        super().__init__(device_code)
        self.device_code = device_code


def _h(a: list[str], i: int) -> int:
    """``hex($a[$i])``; missing elements are undef (0)."""
    return hex_(a[i]) if 0 <= i < len(a) else 0


def _hs(a: list[str], *idx: int) -> int:
    """``hex($a[i].$a[j]...)``."""
    return hex_("".join(a[i] for i in idx if 0 <= i < len(a)))


def _reverse_nibbles(msg: str) -> list[int]:
    """``oct("0b" . reverse(sprintf("%04b", hex($x))))`` for every nibble."""
    return [int(format(hex_(x), "04b")[::-1], 2) for x in msg]


# Perl: checksum_W174
def checksum_w174(msg: str) -> bool:
    d = _reverse_nibbles(msg) + [0] * 9
    return (7 + sum(d[0:8])) & 15 == d[8]


# Perl: checksum_W155
def checksum_w155(msg: str) -> bool:
    d = _reverse_nibbles(msg) + [0] * 9
    return (15 - sum(d[0:8])) & 15 == d[8]


# Perl: checkCRC4
def check_crc4(msg: str) -> bool:
    if len(msg) < 9:
        return False
    crc = 0
    for x in msg[0:8]:
        crc ^= hex_(x)
    return crc == hex_(msg[8])


# Perl: isRain
def is_rain(msg: str) -> bool:
    if len(msg) < 9:
        return False
    return hex_(msg[2]) & 1 != 1


# Perl: checkCRCKW9010
def check_crc_kw9010(msg: str) -> bool:
    d = _reverse_nibbles(msg) + [0] * 9
    return sum(d[0:8]) & 15 == d[8]


# Perl: checkCRC_Mebus
def check_crc_mebus(msg: str) -> bool:
    a = list(msg)
    return (sum(_h(a, i) for i in range(1, 7)) - 1) & 15 == _h(a, 0)


# Perl: checkCRC_GTWT02
def check_crc_gtwt02(msg: str) -> bool:
    a = list(msg)
    crc = sum(_h(a, i) for i in range(7)) + (_h(a, 7) & 0xE)
    return crc % 64 == (_hs(a, 7, 8, 9) & 0x1F8) >> 3


# Perl: checkCRC_Type1
def check_crc_type1(msg: str) -> bool:
    a = list(msg)
    return sum(_h(a, i) for i in range(8)) == (_hs(a, 7, 8, 9) & 0x1F8) >> 3


# Perl: checkCRC_sduinoID33
def check_crc_sduino_id33(bit_data: str) -> bool:
    crc = 0
    for i in range(34):
        crc = crc >> 1 if num(substr(bit_data, i, 1)) == (crc & 1) else (crc >> 1) ^ 12
    crc ^= oct_bin(substr(bit_data, 34, 4)[::-1])
    return crc == oct_bin(substr(bit_data, 38, 4)[::-1])


# Perl: checkRain
def check_rain(record: DeviceRecord, rain: float, now: float) -> bool:
    age = abs(record.reading_age("state", 0, now))
    old_rain = record.reading("rain")
    if old_rain is not None:
        diff_rain = float(f"{abs(rain - num(old_rain)):.1f}")
        max_diff_rain = num(record.attr("max-diff-rain", 0))
        if max_diff_rain:
            max_diff_rain = float(f"{max_diff_rain + age / 60 + 0.05:.1f}")
            if diff_rain > max_diff_rain:
                return False
    return True


# Perl: checkValues
def check_values(temp: Any, humidity: Any = None) -> bool:
    if temp is None:
        return False
    if num(temp) > 60 or num(temp) < -30:
        return False
    return not (humidity is not None and (num(humidity) < 0 or num(humidity) > 100))


def _bits(msg: str) -> str:
    return "".join(format(hex_(c), "04b") for c in msg)


@dataclass
class _Result:
    model: str = "Unknown"
    temp: Any = None
    humidity: Any = None
    channel: Any = None
    batbit: Any = None
    mode: Any = None
    trend: Any = None
    wind_speed: float = 0
    wind_direction: int = 0
    wind_direction_degree: float = 0
    wind_direction_text: str = "N"
    wind_guest: float = 0
    rain: float = 0
    rainticks: Any = None
    rain_mm: Any = None
    hashumidity: bool = False
    hasbatcheck: bool = False
    hastrend: bool = False
    haschannel: bool = False
    hasmode: bool = False
    haswindspeed: bool = False
    haswind: bool = False
    hasrain: bool = False
    package_ok: bool = False


class _Parser:
    """The state of one CUL_TCM97001_Parse call."""

    def __init__(self, ctx: DeviceContext, msg: str) -> None:
        self.ctx = ctx
        self.msg = msg
        self.a = list(msg)
        longids = str(ctx.io_attr("longids", "1"))
        self.longids = longids
        self.enable_long_ids = "CUL_TCM97001_ShortIDs" not in longids
        self.r = _Result()
        self.record: DeviceRecord | None = None  # $name: the device whose attributes and readings are read
        self.def_rec: DeviceRecord | None = None  # $def
        self.device_code = ""

    def defptr(self, code: Any) -> DeviceRecord | None:
        return self.ctx.get(str(code))

    def model_attr(self) -> str:
        return str(self.record.attr("model", "Unknown")) if self.record else "Unknown"

    def long_id(self, model: str, *, numeric: bool = False) -> bool:
        longids = self.longids
        not_zero = num(longids) != 0 if numeric else longids != "0"
        return self.enable_long_ids or (not_zero and (longids in ("1", "ALL") or f",{model}," in f",{longids},"))

    def take(self, code: Any) -> DeviceRecord:
        """``$def = defptr{$deviceCode}; goto UNDEFINED_MODEL unless $def``."""
        self.device_code = str(code)
        record = self.defptr(code)
        if record is None:
            raise _Undefined(self.device_code)
        self.record = self.def_rec = record
        return record

    def lookup(self, record: DeviceRecord | None) -> None:
        """``$def = ...; if ($def) { $name = $def->{NAME} }``."""
        self.def_rec = record
        if record is not None:
            self.record = record

    def new_or_old(self, id_value: int, model: str, short: str) -> str:
        """``if (!defined defptr{$id}) {long or short} else {$id}``."""
        if self.defptr(id_value) is None:
            return f"{PREFIX}{id_value}" if self.long_id(model) else short
        return str(id_value)

    def new_naming(self, id_value: int, model: str, channel: Any, *, numeric: bool = False) -> None:
        """``if ($deviceCode ne $idType1) { short code unless long ids }``."""
        if self.device_code != str(id_value) and not self.long_id(model, numeric=numeric):
            self.device_code = f"{PREFIX}{model}_{pstr(channel)}"

    # -- message lengths -------------------------------------------------------

    def len8(self) -> None:
        a, r = self.a, self.r
        tcm97id = _hs(a, 0, 1)
        self.lookup(self.defptr(tcm97id))
        readed_model = self.model_attr()
        if readed_model in ("Unknown", "ABS700"):
            temp: float = (_hs(a, 2, 3) & 0x7F) + _h(a, 5) / 10
            if _h(a, 2) & 0x8 == 0x8:
                temp = -temp
            # FHEM's max-deviation-temp check here reads the readings of the IO device, so it never applies
            r.temp = temp
            if check_values(temp):
                r.model = "ABS700"
                r.batbit = (_h(a, 4) & 0x8) != 0x8
                r.mode = (_h(a, 4) & 0x4) >> 2
                if self.defptr(tcm97id) is None:
                    code = f"{PREFIX}{tcm97id}" if self.long_id(r.model) else f"{PREFIX}{r.model}"
                else:
                    code = str(tcm97id)
                self.take(code)
                r.hasbatcheck = r.package_ok = r.hasmode = True
                readed_model = r.model
        if readed_model in ("Unknown", "TCM97..."):
            temp_i = (_hs(a, 3, 4, 5) >> 2) & 0xFFFF
            if _h(a, 2) & 0x3 == 0x3:
                temp_i = -((~temp_i & 0x03FF) + 1)
            temp = temp_i / 10
            r.temp = temp
            if check_values(temp):
                r.model = "TCM97..."
                batbit = _h(a, 2) & 0x4
                r.batbit = ~batbit & 0x1
                r.mode = _h(a, 5) & 0x1
                if self.defptr(tcm97id) is None:
                    code = f"{PREFIX}{tcm97id}" if self.long_id(r.model) else f"{PREFIX}{r.model}"
                else:
                    code = str(tcm97id)
                self.take(code)
                r.package_ok = r.hasbatcheck = r.hasmode = True

    def len10(self) -> None:
        a, r, msg = self.a, self.r, self.msg
        id_type2 = _hs(a, 1, 2)
        self.device_code = str(id_type2)
        record = self.defptr(id_type2)
        if record is None:
            self.device_code = f"{PREFIX}{id_type2}"
            record = self.defptr(self.device_code)
        self.lookup(record)
        readed_model = self.model_attr()
        if check_crc_mebus(msg) and readed_model in ("Unknown", "Mebus"):
            temp_i = _hs(a, 3, 4, 5) & 0x3FF
            if _h(a, 3) & 0xC == 0xC:
                temp_i = -((~temp_i & 0x03FF) + 1)
            temp = temp_i / 10
            if check_values(temp):
                r.temp = temp
                r.batbit = (_h(a, 6) & 0x2) >> 1
                r.mode = _h(a, 6) & 0x1
                r.channel = (_h(a, 6) & 0xC) >> 2
                r.model = "Mebus"
                self.take(self.new_or_old(id_type2, r.model, f"{PREFIX}{r.model}_{r.channel}"))
                r.package_ok = r.hasmode = r.hasbatcheck = r.haschannel = True
                readed_model = r.model
            else:
                r.temp = temp
        if not r.package_ok:
            id_type1 = _hs(a, 0, 1)
            self.device_code = str(id_type1)
            record = self.defptr(id_type1)
            if record is None:
                self.device_code = f"{PREFIX}{id_type1}"
                record = self.defptr(self.device_code)
            self.lookup(record)
            readed_model = self.model_attr()
            if readed_model in ("AURIOL", "Auriol_Z31743B", "Unknown"):
                check_z31743b = True
                if readed_model == "Auriol_Z31743B":
                    xbin = _bits(msg)
                    checksum = 0
                    for x in range(31):
                        checksum ^= int(num(substr(xbin, x, 1)))
                    if str(checksum) != substr(xbin, 31, 1):
                        check_z31743b = False
                    if check_z31743b and _h(a, 2) & 7 != 0:
                        check_z31743b = False
                temp_i = _hs(a, 3, 4, 5) & 0x7FF
                if _h(a, 3) & 0x8 == 0x8:
                    temp_i = -((~temp_i & 0x07FF) + 1)
                temp = temp_i / 10
                r.temp = temp
                if check_values(temp) and check_z31743b:
                    r.batbit = (_h(a, 2) & 0x8) >> 3
                    r.mode = (_h(a, 2) & 0x4) >> 2
                    r.channel = 0
                    r.trend = _h(a, 7) & 0x3
                    r.model = "AURIOL" if readed_model == "Unknown" else readed_model
                    if self.device_code != str(id_type1):
                        self.device_code = (
                            f"{PREFIX}{id_type1}" if self.long_id(r.model) else f"{PREFIX}{r.model}_{r.channel}"
                        )
                    self.take(self.device_code)
                    r.hasbatcheck = True
                    if r.model == "AURIOL":
                        r.hastrend = r.hasmode = True
                    r.package_ok = True

    def len12(self) -> list[DeviceMessage] | None:
        a, r, msg = self.a, self.r, self.msg
        bit_data = _bits(msg)
        id_type1 = _hs(a, 0, 1)
        self.device_code = str(id_type1)
        record = self.defptr(id_type1)
        if record is None:
            a0 = _h(a, 0)
            if a0 in (5, 9):  # Prologue or NC_WS
                self.device_code = f"{PREFIX}{a0}_{_hs(a, 1, 2)}"
                record = self.defptr(self.device_code)
                if record is None:
                    self.device_code = f"{PREFIX}{id_type1}"
                    record = self.defptr(self.device_code)
            else:
                self.device_code = f"{PREFIX}{id_type1}"
                record = self.defptr(self.device_code)
        self.lookup(record)
        readed_model = self.model_attr()

        if readed_model == "Eurochron":  # SIGNALduino: the sync time is always 4000
            if self.defptr(id_type1) is None:
                # FHEM hands the message on to SD_WS07
                return decode(DecodedMessage("7", "P7#" + msg[: len(msg) - 2], "", "MS"), self.ctx)
            self.lookup(self.defptr(id_type1))
            temp_i = _hs(a, 3, 4, 5) & 0x7FF
            if _h(a, 3) & 0x8 == 0x8:
                temp_i = -((~temp_i & 0x07FF) + 1)
            temp = temp_i / 10
            humidity = _hs(a, 7, 8) & 0x7F
            r.temp, r.humidity = temp, humidity
            if check_values(temp, humidity):
                r.batbit = (_h(a, 2) & 0x8) >> 3
                r.mode = (_h(a, 2) & 0x4) >> 2
                r.channel = (_h(a, 2) & 0x3) + 1
                r.model = "Eurochron"
                self.new_naming(id_type1, r.model, r.channel)
                self.take(self.device_code)
                if humidity >= 20:
                    r.hashumidity = True
                r.hasbatcheck = r.haschannel = r.package_ok = r.hasmode = True
                readed_model = r.model

        if checksum_w174(msg) and readed_model in ("Unknown", "W174"):
            rev_hex = self._reverse_hex(msg)
            if (hex_(rev_hex[2]) >> 1) == 3 and hex_(rev_hex[3]) == 0x03:
                batbit = int(num(rev_hex[2])) & 0b0001  # Perl uses the digit as a number here
                r.batbit = ~batbit & 0x1
                r.hasbatcheck = True
                rainticks = hex_(rev_hex[4]) + hex_(rev_hex[5]) * 16 + hex_(rev_hex[6]) * 256 + hex_(rev_hex[7]) * 4096
                r.rain = rainticks * 0.25
                r.model = "W174"
                r.hasrain = True
                if self.def_rec is not None:
                    record = self.take(self.device_code)
                    if not check_rain(record, r.rain, self.ctx.clock()):
                        return []
                else:
                    raise _Undefined(self.device_code)
                readed_model = r.model
                r.package_ok = True

        if checksum_w155(msg) and readed_model in ("Unknown", "TCM21....", "W044", "W132"):
            rev = [hex_(c) for c in self._reverse_hex(msg).upper()]
            amsg = [hex_(c) for c in msg]
            msgt = substr(bit_data, 9, 2)
            r.channel = oct_bin(substr(bit_data, 4, 2))
            r.haschannel = True
            r.batbit = 0 if num(substr(bit_data, 8, 1)) else 1
            r.hasbatcheck = True
            if msgt != "11":
                r.mode = substr(bit_data, 11, 1)
                r.hasmode = True
                raw_temp = rev[3] + rev[4] * 16 + rev[5] * 256
                r.temp = -((~raw_temp & 0x03FF) + 1) / 10 if rev[5] > 3 else raw_temp / 10
                r.humidity = f"{rev[7]}{rev[6]}"
                r.hashumidity = True
                r.model = "W044" if readed_model == "Unknown" else readed_model
                r.package_ok = True
            else:
                if _h(a, 3) == 0x8 and _h(a, 4) == 0x0 and _h(a, 5) == 0x0:  # wind speed
                    r.wind_speed = (rev[6] + rev[7] * 16) * 0.2
                    r.haswindspeed = True
                    r.model = "W132"
                if amsg[3] in (0xE, 0xF):  # wind gust
                    r.wind_guest = (rev[6] + rev[7] * 16) * 0.2
                    degree: float = (_h(a, 3) & 0x1) + (rev[4] * 2 + rev[5] * 32)
                    if num(self.record.attr("windDirectionInverse", 0) if self.record else 0):
                        degree = 360 - degree
                    r.wind_direction_degree = degree
                    r.wind_direction = int(degree / 45)
                    r.wind_direction_text = (
                        WINDDIR_NAME[r.wind_direction] if -9 <= r.wind_direction < len(WINDDIR_NAME) else ""
                    )
                    r.haswind = True
                    r.model = "W132"
                if amsg[3] == 0xC:  # rain
                    r.rain = (amsg[4] + amsg[5] + amsg[6] + amsg[7]) * 0.25
                    r.hasrain = True
                    r.model = "W174"
            if (
                check_values(r.temp, r.humidity)
                or r.haswindspeed
                or r.haswind
                or r.hasrain
                or r.haschannel
                or r.hasbatcheck
            ):
                self.take(self.new_or_old(id_type1, r.model, f"{PREFIX}{r.model}_{pstr(r.channel)}"))
                r.hasbatcheck = r.package_ok = True
                readed_model = r.model

        crc_gtwt02, crc_type1 = check_crc_gtwt02(msg), check_crc_type1(msg)
        if (crc_gtwt02 and readed_model in ("GT_WT_02", "Type1", "Unknown")) or (
            crc_type1 and readed_model in ("Type1", "GT_WT_02", "Unknown")
        ):
            temp_i = _hs(a, 3, 4, 5) & 0x3FF
            if _h(a, 3) & 0xC == 0xC:
                temp_i = -((~temp_i & 0x03FF) + 1)
            temp = temp_i / 10
            humidity = min(max((_hs(a, 6, 7) & 0x0FE) >> 1, 20), 100)
            r.temp, r.humidity = temp, humidity
            if check_values(temp, humidity):
                r.channel = (_h(a, 2) & 0x3) + 1
                r.batbit = (_h(a, 2) & 0x8) != 0x8
                r.mode = (_h(a, 2) & 0x4) >> 2
                r.model = "GT_WT_02" if crc_gtwt02 else "Type1"
                self.new_naming(id_type1, r.model, r.channel)
                self.take(self.device_code)
                r.hashumidity = r.hasbatcheck = r.haschannel = r.hasmode = r.package_ok = True
                readed_model = r.model

        if readed_model == "Prologue" or (_h(a, 0) == 0x9 and readed_model == "Unknown"):
            temp_i = _hs(a, 4, 5, 6) & 0x3FFF
            if _h(a, 4) & 0xC == 0xC:
                temp_i = -((~temp_i & 0x03FF) + 1)
            temp = temp_i / 10
            if not (_h(a, 7) == 0xC and _h(a, 8) == 0xC):
                r.humidity = _hs(a, 7, 8)
            humidity = r.humidity  # Perl keeps the humidity of an earlier branch
            r.temp = temp
            if check_values(temp, humidity):
                r.channel = (_h(a, 3) & 0x3) + 1
                r.batbit = ~((_h(a, 3) & 0x8) >> 3) & 0x1
                r.mode = (_h(a, 3) & 0x4) >> 2
                r.model = "Prologue"
                self.new_naming(id_type1, r.model, r.channel)
                self.take(self.device_code)
                if humidity is not None and num(humidity) >= 20:
                    r.hashumidity = True
                r.hasbatcheck = r.hasmode = r.package_ok = r.haschannel = True
                readed_model = r.model

        if readed_model == "NC_WS" or (_h(a, 0) == 0x5 and readed_model == "Unknown"):
            temp_i = _hs(a, 4, 5, 6) & 0x7FFF
            if _h(a, 4) & 0x8 == 0x8:
                temp_i = -((~temp_i & 0x07FF) + 1)
            temp = temp_i / 10
            humidity = _hs(a, 7, 8) & 0x7F
            r.temp, r.humidity = temp, humidity
            if check_values(temp, humidity):
                r.model = "NC_WS"
                r.channel = (_h(a, 3) & 0x3) + 1
                r.batbit = (_h(a, 3) & 0x8) >> 3
                r.mode = (_h(a, 3) & 0x4) >> 2
                self.new_naming(id_type1, r.model, r.channel)
                self.take(self.device_code)
                r.hashumidity = r.hasbatcheck = r.hasmode = r.package_ok = r.haschannel = True
                readed_model = r.model

        if readed_model == "Rubicson" or (_h(a, 2) == 0x8 and readed_model == "Unknown"):
            temp_i = _hs(a, 3, 4, 5) & 0x3FF
            if _h(a, 3) & 0xC == 0xC:
                temp_i = -((~temp_i & 0x03FF) + 1)
            temp = temp_i / 10
            r.temp = temp
            if check_values(temp):
                r.model = "Rubicson"
                r.channel = 0
                self.new_naming(id_type1, r.model, r.channel)
                self.take(self.device_code)
                r.package_ok = True
                readed_model = r.model

        if check_crc4(msg) and is_rain(msg) and readed_model in ("PFR_130", "Unknown"):
            temp_i = _hs(a, 3, 4, 5) & 0x7FF
            if _h(a, 3) & 0x8 == 0x8:
                temp_i = -((~temp_i & 0x07FF) + 1)
            temp = temp_i / 10
            r.temp = temp
            r.rainticks = _hs(a, 2, 6, 7) & 0x3FF
            r.rain_mm = r.rainticks / 25 * 0.5
            if check_values(temp):
                r.batbit = ~((_h(a, 2) & 0x8) >> 3) & 0x1
                r.mode = (_h(a, 2) & 0x4) >> 2
                r.trend = _h(a, 7) & 0x3
                r.model = "PFR_130"
                self.take(self.new_or_old(id_type1, r.model, f"{PREFIX}{r.model}"))
                r.hasbatcheck = True
                r.hastrend = False
                r.package_ok = r.hasmode = True
                readed_model = r.model

        if check_crc_kw9010(msg) and readed_model in ("Unknown", "KW9010", "KW9015"):
            rev = [hex_(c) for c in self._reverse_hex(msg)]
            raw_temp = rev[3] + rev[4] * 16 + rev[5] * 256
            temp = -((~raw_temp & 0x03FF) + 1) / 10 if rev[5] > 3 else raw_temp / 10
            rain_hum = rev[7] * 16 + rev[6]
            if readed_model == "Unknown":
                ret_check = check_values(temp)
            elif readed_model == "KW9010":
                r.humidity = rain_hum - 156
                ret_check = check_values(temp, r.humidity)
                if ret_check:
                    r.hashumidity = True
            else:
                ret_check = check_values(temp)
                if ret_check:
                    r.hasrain = True
                    r.rain = rain_hum * 0.45
            r.temp = temp
            if ret_check:
                r.batbit = ~((_h(a, 2) & 0x8) >> 3) & 0x1
                r.channel = (_h(a, 1) & 0xC) >> 2
                r.mode = _h(a, 2) & 0x1
                trend = (_h(a, 2) & 0x6) >> 1
                r.trend = trend ^ 3 if trend in (1, 2) else trend
                if readed_model == "Unknown":
                    r.model = "KW9010" if r.channel > 0 else "KW9015"
                else:
                    r.model = readed_model
                self.new_naming(id_type1, r.model, r.channel)
                record = self.take(self.device_code)
                if not check_rain(record, r.rain, self.ctx.clock()):
                    return []
                r.package_ok = r.hasbatcheck = r.hastrend = True
                if r.channel > 0:
                    r.haschannel = True
                r.hasmode = True
                readed_model = r.model

        if readed_model == "Auriol_IAN" or (
            _h(a, 7) < 10 and _h(a, 8) < 10 and 1 <= _h(a, 9) <= 3 and readed_model == "Unknown"
        ):
            temp_s = f"{(_hs(a, 4, 5, 6) - 1220) * 5 / 90.0:.1f}"
            humidity = int(num(a[7]) * 10 + num(a[8])) if _h(a, 7) < 10 and _h(a, 8) < 10 else 101
            r.temp, r.humidity = temp_s, humidity
            if check_values(temp_s, humidity):
                r.batbit = ~((_h(a, 3) & 0x4) >> 2) & 0x1
                r.mode = (_h(a, 3) & 0x8) >> 3
                r.trend = _h(a, 3) & 0x3
                r.channel = _h(a, 9) & 0x3
                r.model = "Auriol_IAN"
                self.new_naming(id_type1, r.model, r.channel, numeric=True)
                self.take(self.device_code)
                r.hashumidity = r.hasbatcheck = r.haschannel = r.hasmode = r.hastrend = r.package_ok = True
                readed_model = r.model

        if readed_model == "Mebus7312" or (_h(a, 6) == 0xF and readed_model == "Unknown"):
            temp_f: float = _hs(a, 3, 4, 5)
            if temp_f >= 3840:
                temp_f -= 4096
            temp_f /= 10
            humidity = _hs(a, 7, 8)
            r.temp, r.humidity = temp_f, humidity
            if check_values(temp_f, humidity):
                r.channel = (_h(a, 2) & 0x3) + 1
                r.batbit = (_h(a, 2) & 0x8) >> 3
                r.model = "Mebus7312"
                self.take(self.new_or_old(id_type1, r.model, f"{PREFIX}{r.model}_{r.channel}"))
                if humidity > 0:
                    r.hashumidity = True
                r.hasbatcheck = r.haschannel = r.package_ok = True
                readed_model = r.model

        if readed_model in ("AURIOL", "Unknown"):
            temp_i = _hs(a, 3, 4, 5) & 0x7FF
            if _h(a, 3) & 0x8 == 0x8:
                temp_i = -((~temp_i & 0x07FF) + 1)
            temp = temp_i / 10
            r.temp = temp
            if check_values(temp):
                r.batbit = (_h(a, 2) & 0x8) >> 3
                r.mode = (_h(a, 2) & 0x4) >> 2
                r.channel = 0
                r.trend = _h(a, 7) & 0x3
                r.model = "AURIOL"
                self.take(self.new_or_old(id_type1, r.model, f"{PREFIX}{r.model}_{r.channel}"))
                r.hasbatcheck = r.hastrend = r.package_ok = r.hasmode = True
                readed_model = r.model

        if readed_model in ("TCM218943", "Unknown"):
            temp_i = _hs(a, 6, 7, 8) & 0x3FF
            temp_i = ~temp_i & 0x03FF
            if (~_h(a, 6)) & 0xC == 0xC:
                temp_i = -((~temp_i & 0x03FF) + 1)
            temp = temp_i / 10
            humidity = ~_hs(a, 4, 5) & 0xFF
            r.temp, r.humidity = temp, humidity
            if check_values(temp, humidity):
                r.batbit = (_h(a, 2) & 0x8) >> 3
                r.mode = ~(_h(a, 2) & 0x1) & 0x1
                r.channel = 0
                r.model = "TCM218943"
                self.new_naming(id_type1, r.model, r.channel, numeric=True)
                self.take(self.device_code)
                if humidity >= 20:
                    r.hashumidity = True
                r.hasbatcheck = True
                r.haschannel = False
                r.hasmode = r.package_ok = True
        return None

    def len14(self) -> None:
        a, r = self.a, self.r
        bit_data = _bits(self.msg)
        id_type1 = _hs(a, 0, 1)
        self.device_code = f"{PREFIX}{id_type1}"
        self.lookup(self.defptr(self.device_code))
        readed_model = self.model_attr()
        if check_crc_sduino_id33(bit_data) and readed_model in ("Unknown", "NX7674"):
            r.temp = (
                (oct_bin(substr(bit_data, 22, 4) + substr(bit_data, 18, 4) + substr(bit_data, 14, 4)) - 1220) * 5 / 90.0
            )
            r.batbit = 1 if substr(bit_data, 35, 1) == "0" else 0
            r.channel = 1 if substr(bit_data, 2, 1) == "0" else 2
            trend = oct_bin(substr(bit_data, 36, 2))
            r.trend = trend ^ 3 if trend in (1, 2) else trend
            r.model = "NX7674"
            if not self.long_id(r.model):
                self.device_code = f"{PREFIX}{r.model}_{r.channel}"
            self.take(self.device_code)
            r.hasbatcheck = r.haschannel = r.hastrend = r.package_ok = True

    @staticmethod
    def _reverse_hex(msg: str) -> str:
        """The nibbles with their bits reversed, as hex text."""
        return "".join(format(n, "x") for n in _reverse_nibbles(msg))


def _update(msg: DecodedMessage, p: _Parser, now: float) -> list[DeviceMessage]:
    r = p.r
    record = p.record
    assert record is not None
    record.internals["lastT"] = now
    update = ReadingsUpdate(record, now)
    state = ""
    val = None
    if r.temp is not None:
        val = f"{num(r.temp):2.1f}"
        state = f"T: {val}"
    if r.model == "PFR_130":
        local = time.localtime(now)
        last_day = num(record.reading("lastDay", local.tm_mday))
        last_hour = num(record.reading("lastHour", local.tm_hour))
        rain_sum_day = num(record.reading("RainD", 0))
        rain_sum_hour = num(record.reading("RainH", 0))
        state = f"T: {val}"
        if local.tm_mday == last_day:
            rain_sum_day += r.rain_mm
        else:
            rain_sum_day = r.rain_mm
            last_day = local.tm_mday
        if local.tm_hour == last_hour:
            rain_sum_hour += r.rain_mm
        else:
            rain_sum_hour = r.rain_mm
            last_hour = local.tm_hour
        update.bulk("lastDay", last_day)
        update.bulk("lastHour", last_hour)
        update.bulk("RainD", rain_sum_day)
        update.bulk("RainH", rain_sum_hour)
        state = (
            f"{state} RainH: {pstr(rain_sum_hour)} RainD: {pstr(rain_sum_day)} "
            f"R: {pstr(r.rainticks)} Rmm: {pstr(r.rain_mm)}"
        )
    if r.hasrain:
        rain_old = num(record.reading("rain", 0))
        update.bulk("israining", "yes" if r.rain != rain_old else "no")
        update.bulk("rain", r.rain)
        if state:
            state += " "
        state += f"R: {pstr(r.rain)}"
    if r.haswind:
        update.bulk("windGust", r.wind_guest)
        update.bulk("windDirection", r.wind_direction)
        update.bulk("windDirectionDegree", r.wind_direction_degree)
        update.bulk("windDirectionText", r.wind_direction_text)
        state = f"Wg: {pstr(r.wind_guest)}  Wd: {r.wind_direction_text} "
    if r.haswindspeed:
        update.bulk("windSpeed", r.wind_speed)
        state = f"Ws: {pstr(r.wind_speed)} "
    if r.hashumidity:
        state += f" H: {pstr(r.humidity)}"
    if r.hastrend:
        trend = TRENDS[int(num(r.trend))]
        if pstr(record.reading("trend", "undef")) != trend:
            update.bulk("trend", trend)
    if r.hasbatcheck:
        batbit = r.batbit
        if num(record.attr("negation-batt", 0)):
            batbit = 0 if num(batbit) else 1
        bat = "ok" if pstr(batbit) == "1" else "low"
        if bat != pstr(record.reading("battery", "unknown")):
            update.bulk("battery", bat)
            update.bulk("batteryState", bat)
    if r.hasmode:
        mode_val = pstr(record.reading("mode", "unknown"))
        if num(r.mode):
            if mode_val != "forced":
                update.bulk("mode", "forced")
        elif mode_val != "normal":
            update.bulk("mode", "normal")
    if r.haschannel and pstr(record.reading("channel", "")) != pstr(r.channel):
        update.bulk("channel", r.channel)
    if val is not None:
        update.bulk("temperature", val)
    if r.hashumidity:
        update.bulk("humidity", r.humidity)
    update.bulk("state", state)
    record.attributes["model"] = r.model
    return [device_message(msg, record, r.model, update.values)]


def _parse_once(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    text = msg.dmsg[1:]
    p = _Parser(ctx, text)
    id3 = _hs(p.a, 0, 1)
    p.lookup(p.defptr(id3) or p.defptr(f"{PREFIX}{id3}"))
    if len(text) == 12 and p.model_attr() == "Auriol_Z31743B":
        text = text[:10]
        p.msg = text
    length = len(text)
    if length == 8:
        p.len8()
    elif length == 10:
        p.len10()
    elif length == 12:
        forwarded = p.len12()
        if forwarded is not None:
            return forwarded
    elif length == 14:
        p.len14()
    if p.record is not None and p.record.ignored:
        return []
    if p.r.package_ok and p.def_rec is not None:
        p.record = p.def_rec
        return _update(msg, p, ctx.clock())
    return []


# Perl: CUL_TCM97001_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    try:
        return _parse_once(msg, ctx)
    except _Undefined as undefined:
        # FHEM: "UNDEFINED <model>_<id> CUL_TCM97001 <code>", autocreate defines the device
        ctx.define(undefined.device_code, MODULE)
    try:
        return _parse_once(msg, ctx)
    except _Undefined:
        return []


register(
    MODULE,
    parse,
    match=r"^s.....",
    autocreate={
        r"CUL_TCM97001_Unknown.*": "2:10",
        r"CUL_TCM97001.*": "2:180",
    },
)
