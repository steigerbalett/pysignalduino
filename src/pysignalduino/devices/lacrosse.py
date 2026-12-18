"""Port of FHEM/36_LaCrosse.pm (fhem-mirror): LaCrosse IT+ sensors (``OK 9``) and LaCrosseGateway (``OK WS``).

FHEM only creates a LaCrosse device while ``LaCrossePairForSec`` runs on the IO
device; this port defines it on the first message like the other modules.
``replace_battery`` is FHEM's ``set <device> replaceBatteryForSec``.
"""

from __future__ import annotations

import math
from typing import Any

from .._perl import num, true
from ..parser import DecodedMessage
from . import DeviceMessage, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate, pstr

MODULE = "LaCrosse"
_TYPE_NAMES = {1: "TX22", 2: "NodeSensor", 3: "WS1080", 4: "LaCrosseGateway", 5: "UniversalSensor"}
_WIND_TEXT = (
    (11.2, "N"),
    (33.7, "NNE"),
    (56.2, "NE"),
    (78.7, "ENE"),
    (101.2, "E"),
    (123.7, "ESE"),
    (146.2, "SE"),
    (168.7, "SSE"),
    (191.2, "S"),
    (213.7, "SSW"),
    (236.2, "SW"),
    (258.7, "WSW"),
    (281.2, "W"),
    (303.7, "WNW"),
    (326.2, "NW"),
    (348.7, "NNW"),
)


# Perl: LaCrosse_CalcDewpoint
def calc_dewpoint(temp: float, hum: float) -> float:
    a, b = (7.5, 237.3) if temp >= 0 else (7.6, 240.7)
    sdd = 6.1078 * 10 ** ((a * temp) / (b + temp))
    dd = hum / 100 * sdd
    v = math.log(dd / 6.1078) / math.log(10)
    return (b * v) / (a - v)


# Perl: LaCrosse_Set replaceBatteryForSec / LaCrosse_RemoveReplaceBattery
def replace_battery(ctx: DeviceContext, device_id: str, seconds: int, *, ignore_battery: bool = False) -> None:
    """The next unknown sensor (with its new-battery flag, or any if ``ignore_battery``) takes over ``device_id``."""
    for record in ctx.devices.values():
        if record.module == MODULE:
            record.internals.pop("replaceBattery", None)
    record = ctx.devices[device_id]
    record.internals["replaceBattery"] = 2 if ignore_battery else 1

    def _remove(rec: DeviceRecord, _now: float) -> list[tuple[str, Any]]:
        rec.internals.pop("replaceBattery", None)
        return []

    ctx.add_timer(record, "replaceBattery", ctx.clock() + seconds, _remove)


def _int(text: str) -> int:
    return int(num(text))


def _resolution(value: float, resolution: float) -> float:
    return int(value * 10 / resolution + (-0.5 if value < 0 else 0.5)) * resolution / 10


# Perl: LaCrosse_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    text = msg.dmsg
    temperature: float = 0xFFFF
    humidity: float = 0xFF
    wind_direction: float = 0xFFFF
    wind_speed: float = 0xFFFF
    wind_gust: float = 0xFFFF
    rain: float = 0xFFFF
    pressure: float = 0xFFFF
    gas1 = gas2 = lux = debug = 0xFFFFFF
    version: float = 0xFF
    voltage: float = 0xFF
    error = 0

    if text.startswith("OK 9"):
        # OK 9 ID XXX XXX XXX XXX: sensor id, type (+128 NewBatteryFlag),
        # temp*10+1000 MSB, LSB, humidity incl. WeakBatteryFlag
        b = [_int(x) for x in text[5:].split()]
        if len(b) != 5:
            return []
        addr = f"{b[0]:02X}"
        battery_new = (b[1] & 0x80) >> 7
        battery_low = (b[4] & 0x80) >> 7
        type_number = 0
        type_name = "T(H)"
        sensor_type = (b[1] & 0x70) >> 4
        channel: int | str = b[1] & 0x0F
        temperature = (b[2] * 256 + b[3] - 1000) / 10
        humidity = b[4] & 0x7F
    elif text.startswith("OK WS"):
        b = [_int(x) for x in text[5:].split()]
        if len(b) < 14:
            return []
        addr = f"{b[0]:02X}"
        type_number = b[1]
        type_name = _TYPE_NAMES.get(type_number, "unknown")
        battery_new = b[13] & 0x01
        battery_low = b[13] & 0x04
        error = b[13] & 0x02
        sensor_type = 0
        channel = 1

        rh = ctx.get(addr)  # buffered values only live on a defined device
        buffers = rh.internals if rh is not None else {}
        if b[2] != 0xFF:
            temperature = (b[2] * 256 + b[3] - 1000) / 10
            buffers["bufferedT"] = temperature
        elif buffers.get("bufferedT") is not None:
            temperature = buffers["bufferedT"]
        if b[4] != 0xFF:
            humidity = b[4]
            buffers["bufferedH"] = humidity
        elif buffers.get("bufferedH") is not None:
            humidity = buffers["bufferedH"]

        if b[5] != 0xFF:
            rain = (b[5] * 256 + b[6]) * 0.5
        if b[7] != 0xFF:
            wind_direction = (b[7] * 256 + b[8]) / 10
        if b[9] != 0xFF:
            wind_speed = (b[9] * 256 + b[10]) / 10
        if b[11] != 0xFF:
            wind_gust = (b[11] * 256 + b[12]) / 10
        if len(b) > 15 and not (b[14] == 0xFF and b[15] == 0xFF):
            pressure = b[14] * 256 + b[15]
            if pressure > 5000:
                pressure /= 10.0
        if len(b) > 18 and not (b[16] == 0xFF and b[17] == 0xFF and b[18] == 0xFF):
            gas1 = b[16] * 65536 + b[17] * 256 + b[18]
        if len(b) > 21 and not (b[19] == 0xFF and b[20] == 0xFF and b[21] == 0xFF):
            gas2 = b[19] * 65536 + b[20] * 256 + b[21]
        if len(b) > 24 and not (b[22] == 0xFF and b[23] == 0xFF and b[24] == 0xFF):
            lux = b[22] * 65536 + b[23] * 256 + b[24]
        if type_number == 5:
            if len(b) > 25 and b[25] != 0xFF:
                version = b[25] / 10
            if len(b) > 26 and b[26] != 0xFF:
                voltage = b[26] / 10
            if len(b) > 29 and b[27] != 0xFF:
                debug = b[27] * 65536 + b[28] * 256 + b[29]
    else:
        return []  # unknown code

    rhash = ctx.get(addr)
    if rhash is not None and rhash.ignored:
        return []
    if rhash is None:
        for record in sorted(ctx.devices.values(), key=lambda r: r.device_id):
            if record.module != MODULE or not record.internals.get("replaceBattery"):
                continue
            if battery_new or record.internals["replaceBattery"] == 2:
                # Changing device from its old address to addr
                ctx.devices.pop(record.device_id, None)
                for key in [key for key in ctx.timers if key[0] == record.device_id]:
                    del ctx.timers[key]
                record.device_id = addr
                ctx.devices[addr] = record
                record.internals.pop("replaceBattery", None)  # Perl: LaCrosse_RemoveReplaceBattery
                return []
        rhash = ctx.record(addr, MODULE)
        if rhash.ignored:
            return []

    now = ctx.clock()
    rhash.internals["battery_new"] = battery_new
    rhash.internals["LaCrosse_lastRcv"] = now
    rhash.internals["sensorType"] = f"{type_number}={type_name}"
    if sensor_type != 0x00:
        return [device_message(msg, rhash, type_name, [])]

    if channel == 1:
        channel = ""
    i = rhash.internals
    filter_threshold = num(rhash.attr("filterThreshold", 10))
    do_average = true(rhash.attr("doAverage", 0))

    # Correction
    temperature += num(rhash.attr("corr1", 0))
    humidity += num(rhash.attr("corr2", 0))
    previous_t, previous_h = temperature, humidity

    update = ReadingsUpdate(rhash, now)
    prev_t, prev_h = i.get(f"previousT{channel}"), i.get(f"previousH{channel}")
    if prev_t is None or (
        abs(num(prev_h) - humidity) <= filter_threshold and abs(prev_t - temperature) <= filter_threshold
    ):
        # remove unwanted Battery2 readings
        rhash.readings.pop("battery2", None)

        # Calculate average
        if do_average and prev_t is not None and temperature != 0xFFFF:
            temperature = (prev_t * 3 + temperature) / 4
        if do_average and prev_h is not None and humidity != 0xFF:
            humidity = (prev_h * 3 + humidity) / 4

        dewpoint: float | None = None
        if true(rhash.attr("doDewpoint", 0)) and humidity and humidity <= 99 and temperature != 0xFFFF:
            dewpoint = calc_dewpoint(temperature, humidity)

        # Handle resolution
        resolution = num(rhash.attr("resolution", 1))
        if temperature != 0xFFFF:
            temperature = _resolution(temperature, resolution)
        if humidity != 0xFF:
            humidity = _resolution(humidity, resolution)
        if dewpoint:
            dewpoint = _resolution(dewpoint, resolution)

        if type_number > 0:
            update.bulk("error", "1" if error else "0")
        update.bulk("battery", "low" if battery_low else "ok")
        if temperature != 0xFFFF:
            update.bulk(f"temperature{channel}", temperature)
        if humidity and humidity <= 100:
            update.bulk(f"humidity{channel}", humidity)
        if dewpoint:
            update.bulk(f"dewpoint{channel}", dewpoint)

        if not channel:
            state = f"T: {pstr(temperature)}"
            if humidity and humidity <= 99:
                state += f" H: {pstr(humidity)}"
            if dewpoint:
                state += f" D: {pstr(dewpoint)}"
            if pstr(rhash.reading("state", "")) != state:
                update.bulk("state", state)
    else:
        i["bufferedT"] = None
        i["bufferedH"] = None

    i[f"previousT{channel}"] = int(previous_t * 10 + 0.5) / 10
    i[f"previousH{channel}"] = int(previous_h * 10 + 0.5) / 10

    if type_number > 0 and wind_speed != 0xFFFF:
        update.bulk("windSpeed", wind_speed)
    if type_number > 0 and wind_gust != 0xFFFF:
        update.bulk("windGust", wind_gust)
    if type_number > 0 and rain != 0xFFFF:
        prev_r = i.get("previousR")
        if prev_r is None or abs(prev_r - rain) <= filter_threshold:
            update.bulk("rain", rain)
        i["previousR"] = rain
    if type_number > 0 and wind_direction != 0xFFFF:
        update.bulk("windDirectionDegree", wind_direction)
        text_dir = "---"
        if wind_direction >= 0:
            text_dir = next((name for limit, name in _WIND_TEXT if wind_direction <= limit), "---")
        update.bulk("windDirectionText", text_dir)
    if type_number > 1 and pressure != 0xFFFF:
        update.bulk("pressure", pressure)
    if type_number > 1 and gas1 != 0xFFFFFF:
        update.bulk("gas1", gas1)
    if type_number > 1 and gas2 != 0xFFFFFF:
        update.bulk("gas2", gas2)
    if type_number in (4, 5) and lux != 0xFFFFFF:
        update.bulk("lux", lux)
    if type_number == 5 and version != 0xFF:
        update.bulk("version", version)
    # FHEM: "if ($typeNumber = 5 && ...)" assigns, so voltage is written for every
    # type and the debug check below never passes (typeNumber is then 1 or "").
    type_number = 1 if voltage != 0xFF else 0
    if voltage != 0xFF:
        update.bulk("voltage", voltage)
    if type_number > 1 and debug != 0xFFFFFF:
        update.bulk("debug", debug)

    return [device_message(msg, rhash, type_name, update.values)]


register(
    MODULE,
    parse,
    match=r"^(\S+\s+9 |OK\sWS\s)",
    autocreate={r".*": "2:120"},  # FHEM: "LaCrosse.*" on the device name
    params=("corr1", "corr2"),
)
