"""Behaviour of the device modules beyond single golden messages: state across messages, timers, quirks."""

from __future__ import annotations

from pysignalduino import devices
from pysignalduino.devices import DeviceContext, lacrosse
from pysignalduino.parser import DecodedMessage


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _msg(pid: str, dmsg: str) -> DecodedMessage:
    return DecodedMessage(pid, dmsg, "", "MS", -70.0, None, None)


def _values(found: list[devices.DeviceMessage]) -> dict[str, object]:
    assert len(found) == 1
    return {v.name: v.value for v in found[0].values}


def test_first_message_defines_device_with_model() -> None:
    ctx = DeviceContext()
    found = devices.decode(_msg("0", "s4F038300"), ctx)
    assert [d.device_id for d in found] == ["CUL_TCM97001_79"]
    record = ctx.devices["CUL_TCM97001_79"]
    assert record.module == "CUL_TCM97001"
    assert record.attributes["model"]


def test_maverick_inactivity_timer() -> None:
    clock = Clock()
    ctx = DeviceContext(clock=clock)
    devices.decode(_msg("47", "P47#59959A695996A65A9566"), ctx)
    assert devices.run_timers(ctx) == []
    clock.now += 361
    fired = devices.run_timers(ctx)
    assert fired
    record = ctx.devices["SD_WS_Maverick"]
    assert "inactive" in {record.reading("Sensor-1-food_state"), record.reading("Sensor-2-bbq_state")}
    assert devices.run_timers(ctx) == []


def test_autocreate_threshold_and_define_params() -> None:
    assert devices.autocreate_threshold("SD_WS07", "SD_WS07_TH_1") == (2, 180)
    assert devices.autocreate_threshold("LaCrosse", "2A") == (2, 120)
    assert devices.autocreate_threshold("Revolt", "49e7") == (1, 0)
    assert devices.define_params("CUL_WS") == ("corr1", "corr2", "corr3", "corr4")
    assert devices.define_params("CUL_TX") == ("corr", "minsecs")
    assert devices.define_params("SD_WS") == ()


def test_cul_tx_combines_temperature_and_humidity() -> None:
    ctx = DeviceContext()
    devices.decode(_msg("66", "TXA08473273C"), ctx)  # id 66, T 23.2
    record = ctx.devices["66"]
    record.attributes["corr"] = "-1"
    values = _values(devices.decode(_msg("66", "TXAE8473373C"), ctx))
    assert values["humidity"] == "73.3"
    assert values["state"] == "T: 23.2 H: 73.3"
    values = _values(devices.decode(_msg("66", "TXA08473273C"), ctx))
    assert values["temperature"] == "22.2"


def test_cul_tx_drops_bad_repeat_and_minsecs() -> None:
    clock = Clock()
    ctx = DeviceContext(clock=clock)
    assert devices.decode(_msg("66", "TXA08473283C"), ctx) == []  # repeated digits differ
    ctx.define("66", "CUL_TX", {"minsecs": "300"})
    assert devices.decode(_msg("66", "TXA08473273C"), ctx)
    clock.now += 10
    assert devices.decode(_msg("66", "TXA08473273C"), ctx) == []


def test_revolt_invalid_message_updates_nothing() -> None:
    ctx = DeviceContext()
    found = devices.decode(_msg("45", "r49E74E00443204F4500E04"), ctx)  # voltage 0x4e = 78 < 80
    assert found[0].values == ()
    assert "voltage" not in ctx.devices["49e7"].readings


def test_revolt_energy_adjust() -> None:
    ctx = DeviceContext()
    ctx.define("49e7", "Revolt", {"EnergyAdjustValue": "10"})
    values = _values(devices.decode(_msg("45", "r49E7E800443204F4500E04"), ctx))
    assert devices.pstr(values["energy"]) == "25.88"


def test_cul_em_counter_wraparound() -> None:
    ctx = DeviceContext()
    devices.decode(_msg("80", "E01015B880803008305"), ctx)
    record = ctx.devices["1"]
    record.readings["total_cnt"] = devices.Reading(65100, 0)
    values = _values(devices.decode(_msg("80", "E01015C880803008305"), ctx))
    assert values["basis"] == 65536
    assert devices.pstr(values["total"]) == devices.pstr((65536 + 2184) * 12 / 1800)


def test_cul_ws_temperature_jump_is_skipped_once() -> None:
    ctx = DeviceContext()
    devices.decode(_msg("60", "K01900146"), ctx)  # T 19.0
    assert devices.decode(_msg("60", "K01900546"), ctx) == []  # T 59.0: jump > 15
    record = ctx.devices["1"]
    assert record.reading("temperature") == "19.0"
    assert record.reading("strangetemp") == "59.0"
    # FHEM compares with strangetemp while it exists, so one more message is skipped
    assert devices.decode(_msg("60", "K01910146"), ctx) == []
    assert devices.decode(_msg("60", "K01910146"), ctx)  # 19.1 is fine again
    assert "strangetemp" not in record.readings


def test_lacrosse_gateway_ws_message() -> None:
    ctx = DeviceContext()
    # OK WS 60 1 4 193 52 2 88 4 101 15 20 255 255 0: TX22 id 60, T 21.7 H 52, rain, wind
    found = devices.decode(_msg("", "OK WS 60 1 4 193 52 2 88 4 101 15 20 255 255 0"), ctx)
    values = _values(found)
    assert found[0].device_id == "3C"
    assert found[0].model == "TX22"
    assert devices.pstr(values["temperature"]) == "21.7"
    assert devices.pstr(values["humidity"]) == "52"
    assert values["rain"] == 300.0
    assert devices.pstr(values["windDirectionDegree"]) == "112.5"
    assert values["windDirectionText"] == "ESE"
    assert devices.pstr(values["windSpeed"]) == "386"
    assert "windGust" not in values
    assert values["error"] == "0"


def test_lacrosse_filter_threshold_and_channel() -> None:
    ctx = DeviceContext()
    devices.decode(_msg("100", "OK 9 42 129 4 212 44"), ctx)
    # 10 degrees jump: filtered, previous values move on
    assert _values(devices.decode(_msg("100", "OK 9 42 1 5 100 44"), ctx)) == {}
    assert devices.pstr(ctx.devices["2A"].reading("temperature")) == "23.6"
    # channel 2 of the same sensor gets its own readings and no state
    values = _values(devices.decode(_msg("100", "OK 9 42 2 4 225 125"), ctx))
    assert devices.pstr(values["temperature2"]) == "24.9"
    assert "state" not in values


def test_lacrosse_replace_battery() -> None:
    clock = Clock()
    ctx = DeviceContext(clock=clock)
    devices.decode(_msg("100", "OK 9 42 1 4 212 44"), ctx)
    lacrosse.replace_battery(ctx, "2A", 60)
    devices.decode(_msg("100", "OK 9 43 1 4 212 44"), ctx)  # no new-battery flag: a device of its own
    assert "2B" in ctx.devices
    assert devices.decode(_msg("100", "OK 9 44 129 4 212 44"), ctx) == []  # new battery: takes over 2A
    assert "2A" not in ctx.devices
    assert ctx.devices["2C"].internals.get("replaceBattery") is None


def test_lacrosse_debug_never_written() -> None:
    """FHEM's "if ($typeNumber = 5 && ...)" assigns, so the later debug check (typeNumber > 1) never passes."""
    ctx = DeviceContext()
    parts = ["OK", "WS", "60", "5", "4", "193", "52", *["255"] * 8, "0", *["255"] * 11, "12", "33", "1", "2", "3"]
    values = _values(devices.decode(_msg("", " ".join(parts)), ctx))
    assert devices.pstr(values["version"]) == "1.2"
    assert devices.pstr(values["voltage"]) == "3.3"
    assert "debug" not in values
