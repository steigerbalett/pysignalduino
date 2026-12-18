"""Port of FHEM/41_OREGON.pm: Oregon Scientific v2 / v3 sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .._perl import num
from ..parser import DecodedMessage
from ..sd_protocols import _pack_hex
from . import DeviceMessage, device_message, register
from ._context import DeviceContext, ReadingsUpdate, pstr

MODULE = "OREGON"
WINDDIR_NAME = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")
UV_STR = ("low", "low", "low", "medium", "medium", "medium", "high", "high", "very high", "very high", "very high")

Bytes = list[int]
Result = list[dict[str, Any]]


def hi(b: int) -> int:
    return (b & 0xF0) >> 4


def lo(b: int) -> int:
    return b & 0xF


def nibble_sum(count: int, b: Bytes) -> int:
    return sum(hi(b[i]) + lo(b[i]) for i in range(count))


def _bcd(b: int) -> float | int:
    """``sprintf("%02x", $b)`` used as a number: "1a" counts as 1."""
    return num(f"{b:02x}")


# -- checksums ----------------------------------------------------------------


def checksum1(b: Bytes) -> bool:
    return (nibble_sum(6, b) + lo(b[6]) - 0xA) & 0xFF == hi(b[6]) + (lo(b[7]) << 4)


def checksum2(b: Bytes) -> bool:
    return (nibble_sum(8, b) - 0xA) & 0xFF == b[8]


def checksum3(b: Bytes) -> bool:
    return b[11] == (nibble_sum(11, b) - 0xA) & 0xFF


def checksum4(b: Bytes) -> bool:
    return b[9] == (nibble_sum(9, b) - 0xA) & 0xFF


def checksum5(b: Bytes) -> bool:
    return b[10] == (nibble_sum(10, b) - 0xA) & 0xFF


def checksum6plus(b: Bytes) -> bool:
    return ((nibble_sum(8, b) + (b[8] & 0x0F)) - 0xA) & 0xFF == hi(b[8]) + (lo(b[9]) << 4)


def checksum7(b: Bytes) -> bool:
    return b[7] == (nibble_sum(7, b) - 0xA) & 0xFF


def checksum8(b: Bytes) -> bool:
    return (nibble_sum(9, b) + lo(b[9]) - 0xA) & 0xFF == hi(b[9]) + (lo(b[10]) << 4)


def checksum9(b: Bytes) -> bool:
    return (nibble_sum(6, b) - 0xA) & 0xFF == hi(b[6]) + (lo(b[7]) << 4)


# -- values -------------------------------------------------------------------


def temperature(b: Bytes, res: Result) -> None:
    sign = -1 if b[6] & 0x8 else 1
    res.append({"type": "temp", "current": sign * (hi(b[5]) * 10 + lo(b[5]) + hi(b[4]) / 10)})


def humidity(b: Bytes, res: Result) -> None:
    res.append({"type": "humidity", "current": lo(b[7]) * 10 + hi(b[6])})


def pressure(b: Bytes, res: Result, forecast_nibble: int, offset: int = 795) -> None:
    forecast = {0xC: "sunny", 0x6: "partly", 0x2: "cloudy", 0x3: "rain"}.get(forecast_nibble, "unknown")
    res.append({"type": "pressure", "current": b[8] + offset, "forecast": forecast})


def simple_battery(b: Bytes, res: Result) -> None:
    battery = "low" if b[4] & 0x4 else "ok"
    res.append({"type": "battery", "current": battery})
    res.append({"type": "batteryState", "current": battery})


def percentage_battery(b: Bytes, res: Result) -> None:
    level = 100 - 10 * lo(b[4])
    state = "ok" if level > 50 else "low"
    res.append({"type": "battery", "current": f"{state} {level}%"})
    res.append({"type": "batteryPercent", "current": level})
    res.append({"type": "batteryState", "current": state})


def uv_string(uv: int) -> str:
    return UV_STR[uv] if 0 <= uv < len(UV_STR) else "dangerous"


def uv(b: Bytes, res: Result) -> None:
    value = lo(b[5]) * 10 + hi(b[4])
    res.append({"type": "uv", "current": value, "risk": uv_string(value)})


def uv2(b: Bytes, res: Result) -> None:
    value = hi(b[4])
    res.append({"type": "uv", "current": value, "risk": uv_string(value)})


# Perl: OREGON_use_longid
def use_longid(longids: str, dev_type: str) -> bool:
    if longids in ("", "NONE", "0"):
        return False
    if longids in ("1", "ALL"):
        return True
    return f",{dev_type}," in f",{longids},"


def dev_str(dev_type: str, longids: str, b: Bytes) -> str:
    name = dev_type
    if use_longid(longids, dev_type):
        name += f"_{b[3]:02x}"
    if hi(b[2]) > 0:
        name += f"_{hi(b[2])}"
    return name


# -- methods ------------------------------------------------------------------


def m_uv138(b: Bytes, res: Result) -> None:
    uv(b, res)
    simple_battery(b, res)


def m_uvn800(b: Bytes, res: Result) -> None:
    uv2(b, res)
    percentage_battery(b, res)


def _wind(b: Bytes, res: Result, direction: float, dirname: str) -> None:
    speed = lo(b[7]) * 10 + _bcd(b[6]) / 10
    avspeed = _bcd(b[8]) + hi(b[7]) / 10
    res.append({"type": "speed", "current": speed, "average": avspeed})
    res.append({"type": "direction", "current": direction, "string": dirname})
    percentage_battery(b, res)


def m_wgr918_anemometer(b: Bytes, res: Result) -> None:
    direction = _bcd(b[5]) * 10 + hi(b[4])
    i = int(direction / 22.5)
    _wind(b, res, direction, WINDDIR_NAME[i] if 0 <= i < len(WINDDIR_NAME) else "")


def m_wtgr800_anemometer(b: Bytes, res: Result) -> None:
    direction = hi(b[4]) % 16
    _wind(b, res, direction * 22.5, WINDDIR_NAME[direction])


def m_alt_temphydro(b: Bytes, res: Result) -> None:
    temperature(b, res)
    humidity(b, res)
    percentage_battery(b, res)


def m_alt_temphydrobaro(b: Bytes, res: Result) -> None:
    temperature(b, res)
    humidity(b, res)
    pressure(b, res, hi(b[9]), 856)
    percentage_battery(b, res)


def m_rtgr328n_datetime(b: Bytes, res: Result) -> None:
    """Date and time of the RTGR328N: FHEM decodes them but sets no reading."""


def m_common_temp(b: Bytes, res: Result) -> None:
    temperature(b, res)
    simple_battery(b, res)


def m_common_temphydro(b: Bytes, res: Result) -> None:
    temperature(b, res)
    humidity(b, res)
    simple_battery(b, res)


def m_common_temphydrobaro(b: Bytes, res: Result) -> None:
    temperature(b, res)
    humidity(b, res)
    pressure(b, res, lo(b[9]))
    simple_battery(b, res)


def m_common_rain(b: Bytes, res: Result) -> None:
    res.append({"type": "rain", "current": _bcd(b[5]) * 10 + hi(b[4])})
    res.append({"type": "train", "current": lo(b[8]) * 1000 + _bcd(b[7]) * 10 + hi(b[6])})
    res.append({"type": "flip", "current": lo(b[6])})
    simple_battery(b, res)


def m_rain_pcr800(b: Bytes, res: Result) -> None:
    rain = (lo(b[6]) * 10 + _bcd(b[5]) / 10 + hi(b[4]) / 100) * 25.4
    train = (lo(b[9]) * 100 + _bcd(b[8]) + _bcd(b[7]) / 100 + hi(b[6]) / 1000) * 25.4
    res.append({"type": "rain", "current": rain})
    res.append({"type": "train", "current": train})
    simple_battery(b, res)


@dataclass(frozen=True)
class SensorType:
    part: str
    checksum: Callable[[Bytes], bool]
    method: Callable[[Bytes, Result], None]


def _key(sensor_type: int, bits: int) -> int:
    return (sensor_type << 8) + bits


# Perl: %types
TYPES: dict[int, SensorType] = {
    _key(0xFA28, 80): SensorType("THGR810", checksum2, m_common_temphydro),
    _key(0xFAB8, 80): SensorType("WTGR800_T", checksum2, m_alt_temphydro),
    _key(0x1A99, 88): SensorType("WTGR800_A", checksum4, m_wtgr800_anemometer),
    _key(0x1A89, 88): SensorType("WGR800", checksum4, m_wtgr800_anemometer),
    _key(0xDA78, 72): SensorType("UVN800", checksum7, m_uvn800),
    _key(0xEA7C, 120): SensorType("UV138", checksum1, m_uv138),
    _key(0xEA4C, 80): SensorType("THWR288A", checksum1, m_common_temp),
    _key(0xEA4C, 64): SensorType("THN132N", checksum1, m_common_temp),
    _key(0x9AEC, 104): SensorType("RTGR328N", checksum3, m_rtgr328n_datetime),
    _key(0x9AEA, 104): SensorType("RTGR328N", checksum3, m_rtgr328n_datetime),
    _key(0x1A2D, 80): SensorType("THGR228N", checksum2, m_common_temphydro),
    _key(0x1A3D, 80): SensorType("THGR918", checksum2, m_common_temphydro),
    _key(0x5A5D, 88): SensorType("BTHR918", checksum5, m_common_temphydrobaro),
    _key(0x5A6D, 88): SensorType("BTHR918N", checksum5, m_alt_temphydrobaro),
    _key(0x3A0D, 80): SensorType("WGR918", checksum4, m_wgr918_anemometer),
    _key(0x2A1D, 80): SensorType("RGR918", checksum6plus, m_common_rain),
    _key(0x0A4D, 80): SensorType("THR128", checksum2, m_common_temp),
    _key(0xCA2C, 80): SensorType("THGR328N", checksum2, m_common_temphydro),
    _key(0xCA2C, 120): SensorType("THGR328N", checksum2, m_common_temphydro),
    _key(0x0ACC, 80): SensorType("RTGR328N", checksum2, m_common_temphydro),
    _key(0x2A19, 92): SensorType("PCR800", checksum8, m_rain_pcr800),
    _key(0xCA48, 68): SensorType("THWR800", checksum9, m_common_temp),
    _key(0x0ADC, 64): SensorType("RTHN318", checksum1, m_common_temp),  # masked to ?adc due to rolling code
}


def _lookup(sensor_type: int, bits: int) -> SensorType | None:
    key = _key(sensor_type, bits)
    return TYPES.get(key) or TYPES.get(key & 0xFFFFF)


# Perl: OREGON_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    longids = str(ctx.io_attr("longids", "1"))
    bin_msg = _pack_hex(msg.dmsg)
    if len(bin_msg) < 3:
        return []
    data = list(bin_msg[1:])
    bits = bin_msg[0]
    sensor_type = (data[0] << 8) + data[1]
    rec = None
    for _ in range(3):
        rec = _lookup(sensor_type, bits)
        if rec:
            break
        bits -= 4
    if rec is None:
        return []
    padded = data + [0] * 16  # Perl: elements past the end are undef (0)
    if not rec.checksum(padded):
        return []
    res: Result = []
    rec.method(padded, res)
    device_name = dev_str(rec.part, longids, padded)

    record = ctx.record(device_name, MODULE)
    if record.ignored:
        return []
    now = ctx.clock()
    update = ReadingsUpdate(record, now)
    val = ""
    for i in res:
        kind, current = i["type"], i["current"]
        if kind == "temp":
            val += f"T: {pstr(current)} "
            update.bulk("temperature", current)
        elif kind == "humidity":
            val += f"H: {pstr(current)} "
            update.bulk("humidity", current)
        elif kind == "battery":
            val += f"BAT: {str(current).split()[0]} "
            update.bulk("battery", current)
        elif kind in ("batteryPercent", "batteryState"):
            update.bulk(kind, current)
        elif kind == "pressure":
            val += f"P: {pstr(current)}  "
            update.bulk("pressure", current)
            update.bulk("forecast", i["forecast"])
        elif kind == "speed":
            val += f"W: {pstr(current)} "
            val += f"WA: {pstr(i['average'])} "
            update.bulk("wind_speed", current)
            update.bulk("wind_avspeed", i["average"])
        elif kind == "direction":
            val += f"WD: {pstr(current)}  "
            val += f"WDN: {i['string']}  "
            update.bulk("wind_dir", f"{pstr(current)} {i['string']}")
        elif kind == "rain":
            val += f"RR: {pstr(current)} "
            update.bulk("rain_rate", current)
        elif kind == "train":
            val += f"TR: {pstr(current)}  "
            update.bulk("rain_total", current)
        elif kind == "flip":
            update.bulk("rain_flip", current)
        elif kind == "uv":
            val += f"UV: {pstr(current)}  "
            val += f"UVR: {i['risk']}  "
            update.bulk("uv_val", current)
            update.bulk("uv_risk", i["risk"])
    if val:
        update.bulk("state", val.strip())
    return [device_message(msg, record, rec.part, update.values)]


register(MODULE, parse, match=r"^(3[8-9A-F]|[4-6][0-9A-F]|7[0-8]).*")
