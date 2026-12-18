"""Port of FHEM/14_SD_WS09.pm: WH1080 / WH3080 / CTW600 weather stations (protocol 9)."""

from __future__ import annotations

import math
from typing import Any

from .._perl import index, num, round_str, substr
from ..parser import DecodedMessage
from ..sd_protocols import _pack_hex, crc
from . import DeviceMessage, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate, pstr
from .sd_ws07 import uses_longid

MODULE = "SD_WS09"
WINDDIR_NAME = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")
UOWIND_UNIT = {"m/s": 1.0, "km/h": 3.6, "ft/s": 3.28, "bft": -1.0, "mph": 2.24, "knot": 1.94}
UOWIND_INDEX = {"m/s": 0, "km/h": 1, "ft/s": 2, "mph": 3, "knot": 4, "bft": 5}
MIN_L1 = 70
MIN_L2 = 60


def _bits(raw: str) -> str:
    return "".join(format(b, "08b") for b in _pack_hex(raw))[: len(raw) * 4]


# Perl: SD_WS09_bin2dec (returns the number as text)
def bin2dec(bits: str) -> str:
    return str(int(bits[-32:], 2)) if bits else "0"


# Perl: SD_WS09_BCD2bin
def bcd2bin(bits: str) -> str:
    return format(int(bits[-32:], 2) if bits else 0, "x")


# Perl: SD_WS09_SHIFT
def shift(raw_data: str) -> str:
    bits = "1" + _bits(raw_data)
    bits = bits[:-1]
    hlen = len(bits) // 4
    return "".join(format(int(bits[i : i + 4], 2), "X") for i in range(0, hlen * 4, 4))


# Perl: SD_WS09_CRCCHECK
def crc_check(raw_data: str) -> int:
    return crc(_pack_hex(substr(raw_data, 2, len(raw_data) - 2)), 8, 0x31)


def _dirname(i: int) -> str:
    """``$winddir_name[$i]``: negative indexes count from the end, past the end is undef."""
    if -len(WINDDIR_NAME) <= i < len(WINDDIR_NAME):
        return WINDDIR_NAME[i]
    return ""


# Perl: SD_WS09_WindDirAverage
def wind_dir_average(record: DeviceRecord, ws: float, wd: float, now: float) -> int | float | None:
    avtime = num(record.attr("WindDirAverageTime", 600))
    decay = num(record.attr("WindDirAverageDecay", 0))
    minspeed = num(record.attr("WindDirAverageMinSpeed", 0))
    wind_direction_old = wd
    decay = min(max(decay, 0), 1)
    wd = math.radians(wd)
    ctime = int(now)
    new = (ws, wd, ctime)
    if str(record.attr("WindDirAverageTime", 600)) == "-1":
        record.internals.pop("history", None)
    history: list[tuple[float, float, int]] | None = record.internals.get("history")
    if not history:
        history = record.internals["history"] = [new]
    else:
        stime = history[0][2]
        ltime = history[-1][2]
        if ctime - ltime > 10:
            if len(history) < 25 and ctime - stime < avtime:
                history.append(new)
            else:
                history.pop(0)
                history.append(new)
        else:
            return wind_direction_old

    anz = sanz = 0
    sum_sin = sum_cos = sum_speed = 0.0
    for entry in list(history):
        ws_i, wd_i, time_i = entry
        age = ctime - time_i
        if age > avtime:
            history.remove(entry)
            continue
        weight = decay ** (age / avtime) if avtime else 1.0
        if age < avtime / 10:
            sum_speed += ws_i * weight
            sanz += 1
        sum_sin += math.sin(wd_i) * ws_i * weight
        sum_cos += math.cos(wd_i) * ws_i * weight
        anz += 1
    average = int(math.degrees(math.atan2(sum_sin, sum_cos)) + 360) % 360
    if anz == 0 or sanz == 0:
        return None
    if sum_speed / sanz < minspeed:
        return None
    return average


# Perl: SD_WS09_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage] | None:
    raw_data = msg.dmsg.split("#")[1]
    hlen = len(raw_data)
    bit_data = _bits(raw_data)
    model = "undef"
    rain: Any = 0
    temp: Any = 0
    hum: Any = 1
    bat: Any = 0
    wind_direction = 1
    wind_direction_text = "N"
    wind_direction_degree: Any = 0
    wind_speed: Any = 0
    windguest: Any = 0
    rid: Any = None
    fo_uvo: Any = None
    fo_lux: Any = None
    whid = ""

    if hlen < 20:  # WH3080 UV/Solar
        syncpos = index(bit_data, "1111110111")
        if 0 <= syncpos < 3:
            model = "WH1080"
            if syncpos < 2:
                raw_data = shift(raw_data)
            if syncpos == 0:
                raw_data = shift(raw_data)
        else:
            return []
    else:
        syncpos = index(bit_data, "11111110")
        if syncpos == -1 or len(bit_data) - syncpos < MIN_L2:
            return None

    crcwh1080 = num(ctx.io_attr("WS09_CRCAUS", 0))
    raw_data_merk = raw_data

    def crc_ok(rr2: int) -> bool:
        return rr2 == 0 or (rr2 == 49 and crcwh1080 == 2)

    rr2 = crc_check(raw_data)
    if model == "WH1080":
        if rr2 != 0:
            return []
    elif crc_ok(rr2):
        model = "WH1080"
    else:
        raw_data = shift(raw_data)
        if crc_ok(crc_check(raw_data)):
            model = "WH1080"
        else:
            raw_data = shift(raw_data)
            if crc_ok(crc_check(raw_data)):
                model = "WH1080"
            else:
                raw_data = raw_data_merk

    bit_data = _bits(raw_data)

    if model == "WH1080":
        sensdata = substr(bit_data, 8)
        whid = substr(sensdata, 0, 4)
        if whid == "1010":
            rid = bin2dec(substr(sensdata, 4, 8))
            bat = "ok" if int(bin2dec(substr(sensdata, 64, 4))) == 0 else "low"
            temp = (int(bin2dec(substr(sensdata, 12, 12))) - 400) / 10
            hum = bin2dec(substr(sensdata, 24, 8))
            wind_direction = int(bin2dec(substr(sensdata, 68, 4)))
            wind_direction_text = _dirname(wind_direction)
            wind_direction_degree = wind_direction * 360 / 16
            wind_speed = round_str(int(bin2dec(substr(sensdata, 32, 8))) * 34 / 100, 1)
            windguest = round_str(int(bin2dec(substr(sensdata, 40, 8))) * 34 / 100, 1)
            rain = int(bin2dec(substr(sensdata, 52, 12))) * 0.3
        elif whid == "1011":
            return []  # DCF-77 time message: FHEM returns the IO name, no device
        elif whid == "0111":
            rid = bin2dec(substr(sensdata, 4, 8))
            fo_uvo = bin2dec(substr(sensdata, 12, 4))
            fo_lux = int(bin2dec(substr(sensdata, 24, 24))) / 10
        else:
            return None
    else:
        syncpos = index(bit_data, "11111110")
        wh = substr(bit_data, 0, 8)
        if wh == "11111110" and len(bit_data) > MIN_L1:
            sensdata = substr(bit_data, syncpos + 8)
            model = "CTW600"
            whid = "0000"
            bat = bin2dec(substr(sensdata, 0, 3))
            rid = bin2dec(substr(sensdata, 4, 6))
            temp = (int(bin2dec(substr(sensdata, 12, 10))) - 400) / 10
            hum = bin2dec(substr(sensdata, 22, 8))
            wind_direction = int(bin2dec(substr(sensdata, 66, 4)))
            wind_direction_text = _dirname(wind_direction)
            wind_direction_degree = wind_direction * 360 / 16
            wind_speed = round_str(int(bin2dec(substr(sensdata, 30, 16))) / 240, 1)
            windguest = round_str(int(bin2dec(substr(sensdata, 40, 8))) * 34 / 100, 1)
            rain = round_str(int(bin2dec(substr(sensdata, 46, 16))) * 0.3, 1)
        else:
            return None

    if num(hum) > 100 or num(hum) < 0:
        return None
    if num(temp) > 60 or num(temp) < -40:
        return None

    longids = str(ctx.io_attr("longids", "0"))
    device_code = f"{model}_{rid}" if uses_longid(longids, model) else model
    record = ctx.record(device_code, MODULE)
    now = ctx.clock()
    if record.attr("event-min-interval") is None:
        minsecs = num(ctx.io_attr("minsecs", 0))
        last = record.internals.get("lastReceive")
        if last and now - last < minsecs:
            return None

    windkorr = int(num(record.attr("windKorrektur", 0)))
    if windkorr != 0:
        wind_direction += windkorr
        wind_direction_text = _dirname(wind_direction)

    ws, wg = num(wind_speed), num(windguest)
    windstat = [f" Ws:{pstr(wind_speed)}  Wg:{pstr(windguest)} m/s"]
    converted: dict[str, tuple[str, str]] = {}
    for unit, label, key in (
        ("km/h", "km/h", "kmh"),
        ("ft/s", "ft/s", "fts"),
        ("mph", "mph", "mph"),
        ("knot", "kn", "kn"),
    ):
        factor = UOWIND_UNIT[unit]
        g, s = round_str(wg * factor, 1), round_str(ws * factor, 1)
        converted[key] = (g, s)
        windstat.append(f" Ws:{s}  Wg:{g} {label}")
    g_bft = round_str(math.sqrt(9 + 6 * wg) - 3, 0)
    s_bft = round_str(math.sqrt(9 + 6 * ws) - 3, 0)
    windstat.append(f" Ws:{s_bft}  Wg:{g_bft} bft")

    last_rain = record.reading("rain", 0)
    rain_offset = num(record.reading(".rainOffset", 0))
    if num(rain) < num(last_rain):
        rain_offset += num(last_rain)
    rain_total = num(rain) + rain_offset

    average = wind_dir_average(record, ws, num(wind_direction_degree), now)

    record.internals["lastReceive"] = now
    record.internals["lastMSG"] = raw_data
    update = ReadingsUpdate(record, now)
    if whid != "0111":
        windex = UOWIND_INDEX.get(str(record.attr("Unit_of_Wind", 0)), 0)
        state = (
            f"T: {pstr(temp)} "
            + (f" H: {pstr(hum)} " if num(hum) > 0 else " ")
            + windstat[windex]
            + f" Wd: {wind_direction_text} "
            + f" R: {pstr(rain)}"
        )
        if pstr(rid) != "":
            update.bulk("id", rid)
        update.bulk("state", state)
        update.bulk("temperature", temp)
        if pstr(hum) != "" and num(hum) != 0:
            update.bulk("humidity", hum)
        update.bulk("battery", bat)
        update.bulk("batteryState", bat)
        update.bulk("rain", rain)
        update.bulk(".rainOffset", rain_offset)
        update.bulk("rain_total", rain_total)
        update.bulk("windGust", windguest)
        update.bulk("windSpeed", wind_speed)
        for key, (g, s) in converted.items():
            update.bulk(f"windGust_{key}", g)
            update.bulk(f"windSpeed_{key}", s)
        update.bulk("windDirectionAverage", average)
        update.bulk("windDirection", wind_direction)
        update.bulk("windDirectionDegree", wind_direction_degree)
        update.bulk("windDirectionText", wind_direction_text)
    if whid == "0111" and model == "WH1080":
        if pstr(rid) != "":
            update.bulk("id", rid)
        update.bulk("state", f"UV: {pstr(fo_uvo)} Lux: {pstr(fo_lux)} ")
        update.bulk("UV", fo_uvo)
        update.bulk("Lux", fo_lux)
    return [device_message(msg, record, model, update.values)]


register(MODULE, parse, match=r"^P9#F[A-Fa-f0-9]+", autocreate={r"SD_WS09.*": "2:180"})
