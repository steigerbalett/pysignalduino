"""Ecowitt / Fine Offset sensors on 868 MHz (protocol 1000, rfmode Ecowitt_868).

After rtl_433 (GPL-2.0-or-later) src/devices/fineoffset_ws80.c, fineoffset_ws90.c,
fineoffset_ws85.c, fineoffset_wh45.c, fineoffset_wh46.c, fineoffset_wh43.c,
fineoffset_wn34.c, fineoffset_wh55.c at 81c4bbb.

All of them send 2-FSK at 17.24 kBaud with the sync word 2DD4, the first byte
after it is the family code. The rfmode Ecowitt_868 reads 39 bytes (the
longest packet, WS90), so one radio hears all of them; the families FHEM
decodes (WH51, WH57, WH31, WH40) are handed on to SD_WS (method
``own``, see _checks.py).
"""

from __future__ import annotations

from ...parser import DecodedMessage
from .. import DeviceMessage, register
from .._context import DeviceContext
from ._bits import add_bytes, crc8, payload
from ._common import battery, emit, fmt

MODULE = "Ecowitt"


def _crc_sum_ok(b: bytearray, crc_len: int, sum_len: int, crc_at: int | None, sum_at: int) -> bool:
    if len(b) <= sum_at:
        return False
    crc = crc8(b[:crc_len], 0x31, 0x00)
    if (crc_at is None and crc != 0) or (crc_at is not None and crc != b[crc_at]):
        return False
    return add_bytes(b[:sum_len]) & 0xFF == b[sum_at]


def _wind(b: bytearray, flags: int, avg: int, direction: int, gust: int, values: dict[str, object]) -> None:
    wind_avg = ((flags & 0x10) << 4) | b[avg]
    wind_dir = ((flags & 0x20) << 3) | b[direction]
    wind_max = ((flags & 0x40) << 2) | b[gust]
    if wind_avg != 0x1FF:
        values["windSpeed"] = fmt(wind_avg * 0.1)
    if wind_dir != 0x1FF:
        values["windDirectionDegree"] = wind_dir
    if wind_max != 0x1FF:
        values["windGust"] = fmt(wind_max * 0.1)


def _ws80_90(b: bytearray, values: dict[str, object]) -> None:
    light_raw = (b[4] << 8) | b[5]
    battery_mv = b[6] * 20
    flags = b[7]
    temp_raw = ((flags & 0x03) << 8) | b[8]
    if temp_raw != 0x3FF:
        values["temperature"] = fmt((temp_raw - 400) * 0.1)
    if b[9] != 0xFF:
        values["humidity"] = b[9]
    _wind(b, flags, 10, 11, 12, values)
    if b[13] != 0xFF:
        values["UV"] = fmt(b[13] * 0.1)
    if light_raw != 0xFFFF:
        values["brightness"] = light_raw * 10
    values["batteryVoltage"] = fmt(battery_mv / 1000, 2)
    values["batteryPercent"] = min(100, 0 if battery_mv < 1400 else (battery_mv - 1400) // 16)


# Perl: none (rtl_433 fineoffset_*_decode)
def decode_packet(b: bytearray) -> tuple[str, str, dict[str, object]] | None:
    """(model, id, readings) of one packet (the bytes after the sync word), None if invalid."""
    if not b:
        return None
    family = b[0]
    values: dict[str, object] = {}
    if family == 0x80 and len(b) >= 18 and _crc_sum_ok(b, 17, 17, None, 17):
        _ws80_90(b, values)
        return "WS80", f"{b[1]:02X}{b[2]:02X}{b[3]:02X}", values
    if family == 0x90 and len(b) >= 32 and _crc_sum_ok(b, 31, 31, None, 31):
        _ws80_90(b, values)
        pressure = ((b[14] & 0x3F) << 8) | b[15]
        if pressure != 0x3FFF:
            values["pressure"] = fmt(pressure * 0.1)
        values["rain_total"] = fmt(((b[19] << 8) | b[20]) * 0.1)
        values["rain_start"] = (b[16] & 0x10) >> 4
        if (b[21] & 0x3F) != 0x3F:
            values["supercapVoltage"] = fmt((b[21] & 0x3F) * 0.1)
        values["firmware"] = b[29]
        return "WS90", f"{b[1]:02X}{b[2]:02X}{b[3]:02X}", values
    if family == 0x85 and len(b) >= 28 and _crc_sum_ok(b, 26, 27, 26, 27):
        battery_mv = b[4] * 20
        _wind(b, b[5], 7, 8, 9, values)
        values["rain_total"] = fmt(((b[15] << 8) | b[16]) * 0.1)
        values["rain_start"] = (b[12] & 0x10) >> 4
        values["supercapVoltage"] = fmt((b[17] & 0x3F) * 0.1)
        values["batteryVoltage"] = fmt(battery_mv / 1000, 2)
        values["batteryState"] = battery(battery_mv > 2400)
        values["firmware"] = b[25]
        return "WS85", f"{b[1]:02X}{b[2]:02X}{b[3]:02X}", values
    if family in (0x45, 0x46):
        size = 15 if family == 0x45 else 21
        if len(b) < size or not _crc_sum_ok(b, size - 2, size - 1, size - 2, size - 1):
            return None
        values["temperature"] = fmt((((b[4] & 0x7) << 8 | b[5]) - 400) * 0.1)
        values["humidity"] = b[6]
        bars = (b[7] & 0x40) >> 4 | (b[9] & 0xC0) >> 6
        values["pm_2_5"] = fmt(((b[7] & 0x3F) << 8 | b[8]) * 0.1)
        values["pm_10"] = fmt(((b[9] & 0x3F) << 8 | b[10]) * 0.1)
        values["co2"] = (b[11] << 8) | b[12]
        if family == 0x46:
            values["pm_1"] = fmt(((b[13] << 8) | b[14]) * 0.1)
            values["pm_4"] = fmt(((b[15] << 8) | b[16]) * 0.1)
        values["batteryState"] = battery(bars > 1)
        values["batteryPercent"] = min(bars * 20, 100)
        values["externalPower"] = int(bars == 6)
        return f"WH{family:02X}", f"{b[1]:02X}{b[2]:02X}{b[3]:02X}", values
    if family == 0x43 and len(b) >= 10 and _crc_sum_ok(b, 8, 9, 8, 9):
        bars = ((b[4] & 0x40) >> 4) | ((b[6] & 0xC0) >> 6)
        values["pm_2_5"] = (((b[4] & 0x3F) << 8) | b[5]) // 10
        values["pm_10"] = (((b[6] & 0x3F) << 8) | b[7]) // 10
        values["batteryState"] = battery(bars > 1)
        values["batteryPercent"] = min(bars * 20, 100)
        values["externalPower"] = int(bars == 6)
        return "WH43", f"{b[1]:02X}{b[2]:02X}{b[3]:02X}", values
    if family in (0x34, 0x38) and len(b) >= 9 and _crc_sum_ok(b, 7, 8, 7, 8):
        raw = ((b[4] & 0x0F) << 12 | b[5] << 4) & 0xFFFF
        raw = (raw - 0x10000 if raw & 0x8000 else raw) >> 4
        sub_type = (b[4] & 0xF0) >> 4
        temperature = raw * 0.1 if sub_type == 4 else raw * 0.1 - 40
        battery_mv = (b[6] & 0x7F) * 20
        values["temperature"] = fmt(temperature)
        values["batteryVoltage"] = fmt(battery_mv / 1000, 2)
        values["batteryState"] = battery(battery_mv > 1200)
        model = "WN38" if family == 0x38 else ("WN34D" if sub_type == 4 else "WN34")
        return model, f"{b[1]:02X}{b[2]:02X}{b[3]:02X}", values
    if family == 0x55 and len(b) >= 9 and crc8(b[:9], 0x31, 0x00) == 0:
        channel = (b[1] >> 4) + 1
        values["channel"] = channel
        values["alarm"] = "on" if (b[7] >> 6) & 1 else "off"
        values["sensitivity"] = (b[7] >> 7) & 1
        values["batteryPercent"] = min(b[4] * 20, 100)
        values["batteryState"] = battery(b[4] > 1)
        return "WH55", f"{(b[2] << 8) | b[3]:04X}", values
    return None


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    data = payload(msg.dmsg)
    if data is None:
        return []
    result = decode_packet(data)
    if result is None:
        return []
    model, sensor_id, values = result
    state = None
    if model == "WH55":
        state = str(values["alarm"])
    return emit(msg, ctx, MODULE, f"Ecowitt_{model}_{sensor_id}", model, values, state=state)


register(MODULE, parse, match=r"^X1000#[A-Fa-f0-9]+", autocreate={r".*": "2:180"})
