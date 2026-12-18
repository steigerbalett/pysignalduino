"""Port of FHEM/14_SD_WS_Maverick.pm: Maverick ET-733 / ET-732 barbecue thermometer (protocol 47)."""

from __future__ import annotations

from typing import Any

from .._perl import num
from ..parser import DecodedMessage
from . import DeviceMessage, device_message, register
from ._context import DeviceContext, DeviceRecord, Reading, ReadingsUpdate, pstr

MODULE = "SD_WS_Maverick"
_TR = str.maketrans("569A", "0123")


def _temperature(text: str) -> tuple[Any, str]:
    if text == "55555":
        return "", "disconnected"
    digits = text.translate(_TR)
    temp: float = -532
    for i, c in enumerate(digits):
        temp += num(c) * 4 ** (4 - i)
    if temp <= 0 or temp > 300:
        return "", "unknown"
    return temp, "connected"


# Perl: SD_WS_Maverick_UpdateState
def update_state(record: DeviceRecord) -> str:
    state_food = pstr(record.reading("Sensor-1-food_state"))
    temp_food = pstr(record.reading("temp-food"))
    state_bbq = pstr(record.reading("Sensor-2-bbq_state"))
    temp_bbq = pstr(record.reading("temp-bbq"))
    if state_food != "connected" and state_food == state_bbq:
        return state_food
    state = "Food: " + (temp_food if state_food == "connected" else state_food)
    return state + " BBQ: " + (temp_bbq if state_bbq == "connected" else state_bbq)


def _set_inactive(reading: str) -> Any:
    # Perl: SD_WS_Maverick_SetSensor1Inactive / SD_WS_Maverick_SetSensor2Inactive
    def func(record: DeviceRecord, now: float) -> list[tuple[str, Any]]:
        record.readings[reading] = Reading("inactive", now)
        state = update_state(record)
        record.readings["state"] = Reading(state, now)
        return [(reading, "inactive"), ("state", state)]

    return func


# Perl: SD_WS_Maverick_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    raw_data = msg.dmsg.split("#")[1]
    message_type = raw_data[0:2]
    temp_str1 = raw_data[2:7]
    temp_str2 = raw_data[7:12]
    checksum_str = raw_data[12:]
    if message_type in ("55", "59"):
        message_type = "normal"
    elif message_type in ("66", "6A"):
        message_type = "sync"
    else:
        return []
    temp_food, sensor_1_state = _temperature(temp_str1)
    temp_bbq, sensor_2_state = _temperature(temp_str2)

    record = ctx.record(MODULE, MODULE)
    now = ctx.clock()
    if record.attr("event-min-interval") is None:
        minsecs = num(ctx.io_attr("minsecs", 0))
        last = record.internals.get("lastReceive")
        if last and now - last < minsecs:
            return []
    record.internals["lastReceive"] = now
    record.internals["lastMSG"] = raw_data

    inactivityinterval = int(num(record.attr("inactivityinterval", 360)))
    if sensor_1_state != "unknown":
        ctx.add_timer(record, "SetSensor1Inactive", now + inactivityinterval, _set_inactive("Sensor-1-food_state"))
    if sensor_2_state != "unknown":
        ctx.add_timer(record, "SetSensor2Inactive", now + inactivityinterval, _set_inactive("Sensor-2-bbq_state"))

    update = ReadingsUpdate(record, now)
    update.bulk("checksum", checksum_str.translate(_TR))
    if temp_food != "":
        update.bulk("temp-food", temp_food)
    if temp_bbq != "":
        update.bulk("temp-bbq", temp_bbq)
    update.bulk("messageType", message_type)
    update.bulk("Sensor-1-food_state", sensor_1_state)
    update.bulk("Sensor-2-bbq_state", sensor_2_state)
    update.bulk("state", update_state(record))
    return [device_message(msg, record, MODULE, update.values)]


register(MODULE, parse, match=r"^P47#[A-Fa-f0-9]+", autocreate={r"SD_WS_Maverick.*": "2:180"})
