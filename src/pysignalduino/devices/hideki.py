"""Port of FHEM/14_Hideki.pm: Hideki / Bresser / TFA / Hama sensors (protocol 12)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .._perl import num
from ..parser import DecodedMessage
from . import DeviceMessage, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate, pstr
from .sd_ws07 import uses_longid

MODULE = "Hideki"

COMFORT_LEVEL = {
    0: "Hum. OK. Temp. uncomfortable (>24.9 or <20)",
    1: "Wet. More than 69% RHWet. More than 69% RH",
    2: "Dry. Less than 40% RH",
    3: "Temp. and Hum. comfortable",
}
WINDDIR_NAME = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")


# Perl: getTemperature
def get_temperature(d: list[int]) -> float:
    temp = 100 * (d[5] & 0x0F) + 10 * (d[4] >> 4) + (d[4] & 0x0F)
    if not d[5] & 0x80:
        temp = -temp
    return temp / 10


# Perl: getChannel
def get_channel(d: list[int]) -> int:
    channel = d[1] >> 5
    if channel >= 5:
        channel -= 1
    return channel


# Perl: getHumidity
def get_humidity(d: list[int]) -> int:
    return 10 * (d[6] >> 4) + (d[6] & 0x0F)


# Perl: getBattery
def get_battery(d: list[int]) -> str:
    return "ok" if d[2] >> 6 == 3 else "low"


# Perl: getCount
def get_count(d: list[int]) -> int:
    return d[3] >> 6


# Perl: getComfort
def get_comfort(d: list[int]) -> str | int:
    value = d[7] >> 2 & 0x03
    return COMFORT_LEVEL.get(value, value)


# Perl: getRain
def get_rain(d: list[int]) -> float:
    return (d[4] + d[5] * 0xFF) * 0.7


# Perl: getWindchill
def get_windchill(d: list[int]) -> float:
    windchill = 100 * (d[7] & 0x0F) + 10 * (d[6] >> 4) + (d[6] & 0x0F)
    if not d[7] & 0x80:
        windchill = -windchill
    return windchill / 10


# Perl: getWindspeed
def get_windspeed(d: list[int]) -> str:
    return f"{(d[9] & 0x0F) * 100 + (d[8] >> 4) * 10 + (d[8] & 0x0F):.2f}"


# Perl: getWindgust
def get_windgust(d: list[int]) -> str:
    return f"{(d[10] >> 4) * 100 + (d[10] & 0x0F) * 10 + (d[9] >> 4):.2f}"


# Perl: getWinddir
def get_winddir(d: list[int]) -> int:
    wd = (0, 15, 13, 14, 9, 10, 12, 11, 1, 2, 4, 3, 8, 7, 5, 6)
    return wd[d[11] >> 4]


def get_winddirtext(d: list[int]) -> str:
    return WINDDIR_NAME[get_winddir(d)]


def get_winddirdeg(d: list[int]) -> float:
    return get_winddir(d) * 22.5


Values = dict[str, Any]
Getter = Callable[[list[int]], Any]


# Perl: correctWindValues
def correct_wind_values(values: Values, record: DeviceRecord) -> None:
    wind_speed_corr = num(record.attr("windSpeedCorr", 1))
    wind_dir_corr = int(num(record.attr("windDirCorr", 0)))
    if wind_speed_corr > 0:
        values["windSpeed"] = f"{num(values['windSpeed']) * wind_speed_corr:.2f}"
        values["windGust"] = f"{num(values['windGust']) * wind_speed_corr:.2f}"
    if wind_dir_corr > 0:
        values["windDirection"] = (values["windDirection"] + wind_dir_corr) & 15
        values["windDirectionText"] = WINDDIR_NAME[values["windDirection"]]
        values["windDirectionDegree"] = values["windDirection"] * 22.5


def _ts(v: Values) -> str:
    return pstr(v.get("temperature"))


# Perl: %allSensorTypes (getters, then the _eval steps in sorted key order)
SENSOR_TYPES: dict[int, tuple[dict[str, Getter], list[str]]] = {
    30: (
        {
            "temperature": get_temperature,
            "channel": get_channel,
            "battery": get_battery,
            "humidity": get_humidity,
            "comfort_level": get_comfort,
            "package_number": get_count,
        },
        ["batteryState", "state"],
    ),
    31: (
        {"temperature": get_temperature, "channel": get_channel, "battery": get_battery, "package_number": get_count},
        ["batteryState", "state"],
    ),
    14: (
        {"rain": get_rain, "channel": get_channel, "battery": get_battery, "package_number": get_count},
        ["batteryState", "state"],
    ),
    12: (
        {
            "temperature": get_temperature,
            "channel": get_channel,
            "battery": get_battery,
            "package_number": get_count,
            "windChill": get_windchill,
            "windDirection": get_winddir,
            "windDirectionDegree": get_winddirdeg,
            "windDirectionText": get_winddirtext,
            "windGust": get_windgust,
            "windSpeed": get_windspeed,
        },
        ["_corrWindSpeed", "batteryState", "state"],
    ),
    13: (
        {"temperature": get_temperature, "channel": get_channel, "battery": get_battery, "package_number": get_count},
        ["batteryState", "state"],
    ),
}


def _state(sensor_type: int, v: Values) -> str:
    if sensor_type == 30:
        return f"T: {_ts(v)} H: {pstr(v.get('humidity'))}"
    if sensor_type == 14:
        return f"R: {pstr(v.get('rain'))}"
    if sensor_type == 12:
        return (
            f"T: {_ts(v)}  Ws: {pstr(v.get('windSpeed'))}  Wg: {pstr(v.get('windGust'))}"
            f"  Wd: {pstr(v.get('windDirectionText'))}"
        )
    return f"T: {_ts(v)}"


# Perl: Hideki_SecondCheck
def second_check(b: int) -> int:
    if b & 0x80 == 0x80:
        b ^= 0x95
    c = b ^ (b >> 1)
    if b & 1 == 1:
        c ^= 0x5F
    if c & 1 == 1:
        b ^= 0x5F
    return b ^ (c >> 1)


# Perl: decryptAndCheck
def decrypt_and_check(raw_data: str) -> tuple[bool, list[int]]:
    data = [int(raw_data[i : i + 2], 16) for i in range(0, len(raw_data) - 1, 2)]
    if len(data) < 3:
        return False, data
    count = ((data[2] ^ (data[2] << 1)) >> 1) & 0x1F
    if len(data) <= count + 2:
        return False, data
    if data[0] != 0x75:
        return False, data
    cs1 = cs2 = 0
    for i in range(1, count + 2):
        cs1 ^= data[i]
        cs2 = second_check(data[i] ^ cs2)
        data[i] ^= (data[i] << 1) & 0xFF
    count += 2
    if cs1 != 0 or count >= len(data) or cs2 != data[count]:
        return False, data
    return True, data


# Perl: Hideki_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    raw_data = msg.dmsg.split("#")[1]
    ok, decoded = decrypt_and_check(raw_data)
    if not ok or not decoded:
        return []
    decoded_string = "".join(f"{b:02x}" for b in decoded)
    sensor_type = decoded[3] & 0x1F
    rid = decoded_string[2:4]
    model = f"Hideki_{sensor_type}"
    getters, evals = SENSOR_TYPES.get(sensor_type, ({}, []))
    values: Values = {key: getter(decoded) for key, getter in getters.items()}

    channel = pstr(values.get("channel"))
    longids = str(ctx.io_attr("longids", "0"))
    device_code = f"{model}_{rid}.{channel}" if uses_longid(longids, model) else f"{model}_{channel}"
    record = ctx.record(device_code, MODULE)
    if record.ignored:
        return []
    now = ctx.clock()
    if record.attr("event-min-interval") is None:
        minsecs = num(ctx.io_attr("minsecs", 0))
        last = record.internals.get("lastReceive")
        if last and now - last < minsecs:
            return []
    record.internals["lastReceive"] = now
    record.internals["lastMSG"] = decoded_string

    for key in evals:
        if key == "_corrWindSpeed":
            correct_wind_values(values, record)
        elif key == "batteryState":
            values["batteryState"] = values["battery"]
        elif key == "state":
            values["state"] = _state(sensor_type, values)

    update = ReadingsUpdate(record, now)
    for key, value in values.items():
        update.bulk(key, value)
    return [device_message(msg, record, model, update.values)]


register(MODULE, parse, match=r"^P12#75[A-F0-9]{14,30}", autocreate={r"Hideki.*": "2:180"})
