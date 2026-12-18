"""Phase 4 modules: what the golden data does not cover (groups, learning, timers, send rules)."""

from __future__ import annotations

from typing import Any

import pytest

from pysignalduino import devices
from pysignalduino.device import Signalduino, SignalduinoError
from pysignalduino.devices import DeviceContext, DeviceError, Write, fs20, it, sd_bell, sd_ut
from pysignalduino.parser import DecodedMessage


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def _msg(dmsg: str) -> DecodedMessage:
    pid = dmsg.split("#", 1)[0][1:] if dmsg.startswith("P") else ""
    return DecodedMessage(pid, dmsg, "", "MS", -70.0, None, None)


def _state(ctx: DeviceContext, device_id: str) -> Any:
    record = ctx.get(device_id)
    assert record is not None, device_id
    return record.reading("state")


# --- IT ---------------------------------------------------------------------------


def test_it_v1_autocreate_needs_on_button() -> None:
    ctx = DeviceContext()
    assert devices.decode(_msg("i455414"), ctx) == []  # off button: FHEM asks for the on button
    assert ctx.get("IT_F0FFFFF00F") is None
    found = devices.decode(_msg("i455515"), ctx)
    assert [d.device_id for d in found] == ["IT_F0FFFFFF0F"]
    assert ctx.devices["IT_F0FFFFFF0F"].internals["DEF"] == "F0FFFFFF0F FF F0"  # FF: on code of this remote


def test_it_same_code_updates_all_devices() -> None:
    ctx = DeviceContext()
    devices.define(ctx, "IT", "F0FFFFFF0F 0F F0")
    other = ctx.define("IT_lamp2", "IT")
    other.internals.update(ctx.devices["IT_F0FFFFFF0F"].internals)
    result = devices.set_device(ctx, "IT_F0FFFFFF0F", "on")
    assert result.writes == (Write("sendMsg", "P3#isF0FFFFFF0F0F#R6"),)
    assert [m.device_id for m in result.others] == ["IT_lamp2"]
    assert _state(ctx, "IT_lamp2") == "on"
    found = devices.decode(_msg("i455514"), ctx)  # off
    assert {d.device_id for d in found} == {"IT_F0FFFFFF0F", "IT_lamp2"}


def test_it_v3_dimmer() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "IT", "01011011101110110000000000 0 0001")
    record.attributes["model"] = "itdimmer"
    assert "dim" in devices.set_commands(ctx, record.device_id)
    result = devices.set_device(ctx, record.device_id, "dim", "50")
    assert result.writes[0].msg == "P17#01011011101110110000000000" + "0D0001" + "0111#R6"
    assert record.reading("state") == "dim50%"
    assert record.reading("dim") == "50"
    devices.set_device(ctx, record.device_id, "off")
    devices.set_device(ctx, record.device_id, "on")
    assert record.reading("dim") == "50"  # back to the last dim value


def test_it_user_codes_and_attributes() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "IT", "1527x69e49 0010 0000")
    record.attributes["userV1setCodes"] = "DOWN:0100 UP:0010 STOP:1000"
    devices.decode(_msg("i69E498"), ctx)
    assert record.reading("state") == "STOP"
    assert devices.set_commands(ctx, record.device_id) == ["off", "on", "DOWN", "UP", "STOP"]
    with pytest.raises(DeviceError, match="setcode"):
        it.check_user_codes("bad:12345")
    record.attributes["dummy"] = "1"
    with pytest.raises(DeviceError, match="Dummydevice"):
        devices.set_device(ctx, record.device_id, "on")


def test_it_he800_dimmer_roundtrip() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "IT", "HE800 8848 1")
    record.attributes["model"] = "itdimmer"
    result = devices.set_device(ctx, record.device_id, "dim", "50")
    bits = result.writes[0].msg.split("#")[1]
    receiver = DeviceContext()
    devices.define(receiver, "IT", "HE800 8848 1")
    devices.decode(_msg("ih" + f"{int(bits, 2):07X}"), receiver)
    assert receiver.devices["IT_HE800_8848_1"].reading("state") == "dim50%"


def test_it_define_errors_and_rotary() -> None:
    ctx = DeviceContext()
    with pytest.raises(DeviceError):
        devices.define(ctx, "IT", "F0FF")
    with pytest.raises(DeviceError, match="26 digits"):
        devices.define(ctx, "IT", "0101101110111011000000000X 0 0001")
    record = devices.define(ctx, "IT", "A1")  # IT rotary switches
    assert record.internals["XMIT"] == "000000000f"
    assert record.internals["XMITon"] == "ff"


# --- FS20 -------------------------------------------------------------------------


def test_fs20_timed_command_and_follow_timer() -> None:
    clock = Clock()
    ctx = DeviceContext(clock=clock)
    record = devices.define(ctx, "FS20", "bf25 01")
    record.attributes["follow-on-for-timer"] = "1"
    result = devices.set_device(ctx, record.device_id, "on-for-timer", "60")
    assert result.writes == (Write("04", "010101bf250139" + "4f"),)  # 0x19|0x20, 2**4*15*0.25 = 60
    assert record.reading("state") == "on-for-timer 60"
    clock.now += 61
    assert [(m.device_id, m.values[0].value) for m in devices.run_timers(ctx)] == [("FS20_bf2501", "off")]
    found = devices.decode(_msg("810b04f70101a001BF2501003945"), ctx)  # received with 2**4*5*0.25 = 20 s
    assert found[0].values[0].value == "on-for-timer 20"


def test_fs20_group_address_and_models() -> None:
    ctx = DeviceContext()
    lamp = devices.define(ctx, "FS20", "7777 00 fg f1 gm ff")  # FHEM checks fg in lower case
    devices.decode(_msg("810b04f70101a0017777F10011"), ctx)
    assert lamp.reading("state") == "on"
    lamp.attributes["model"] = "fs20s4"
    assert devices.set_commands(ctx, lamp.device_id) == []
    lamp.attributes["model"] = "fs20st"
    assert "dim" not in devices.set_commands(ctx, lamp.device_id)
    assert fs20.four2hex("24242424", 4) == "7777"
    assert fs20.hex2four("77") == "2424"


# --- SD_GT ------------------------------------------------------------------------


def test_sd_gt_learns_then_switches() -> None:
    ctx = DeviceContext()
    codes = ["C9AFAC", "C22B9C", "CDD41C", "C3802C", "CA627C", "C6B54C"]
    for code in codes:
        devices.decode(_msg(f"P49#{code}"), ctx)
    learn = ctx.devices["SD_GT_LEARN"]
    assert learn.reading("Version") in (1, 2)
    system = learn.reading("SystemCode")
    devices.decode(_msg("P49#C9AFAC"), ctx)  # first device of the system code
    button = next(r for r in ctx.devices.values() if r.device_id.startswith(f"SD_GT_{system}_"))
    assert button.reading("state") in ("on", "off")
    command = str(button.reading("state"))
    result = devices.set_device(ctx, button.device_id, command)
    assert [w.msg for w in result.writes] == ["P49#0xC9AFAC#R5", "P49.1#0xC9AFAC#R5"]
    assert button.reading("SendCode") == "C9AFAC"


# --- SD_BELL ----------------------------------------------------------------------


def test_sd_bell_double_code() -> None:
    clock = Clock()
    ctx = DeviceContext(clock=clock)
    assert devices.decode(_msg("P41#F813D593"), ctx) == []  # first code starts the 15 s window
    clock.now += 1
    assert devices.decode(_msg("P41#F813D593"), ctx) == []  # pointer doubleCode defined
    clock.now += 1
    found = devices.decode(_msg("P41#219D85D3"), ctx)
    assert [d.device_id for d in found] == ["SD_BELL_F813D593_219D85D3"]
    clock.now += 100
    found = devices.decode(_msg("P41#F813D593"), ctx)  # known now, also after 15 s
    assert found[0].values[0].value == "ring"


def test_sd_bell_grothe_alarm_send() -> None:
    ctx = DeviceContext()
    devices.decode(_msg("P96#47104762003F"), ctx)
    record = ctx.devices["SD_BELL_104762"]
    assert record.attr("model") == "Grothe_Mistral_SE_03"
    result = devices.set_device(ctx, record.device_id, "Alarm")
    assert result.writes[0] == Write("raw", "SC;;R=5;SR;R=1;P0=1500;P1=-215;D=01;SM;R=1;C=215;D=4790476280" + "3F;")
    with pytest.raises(DeviceError):
        sd_bell.check_model(record, "AVANTEK")


# --- FS10, SD_RSL -----------------------------------------------------------------


def test_fs10_dim_messages() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "FS10", "2_13")
    record.attributes["model"] = "FS10_DI"
    result = devices.set_device(ctx, record.device_id, "dimup", "3")
    assert len(result.writes) == 2  # first message once, the second 3 times
    assert result.writes[0].msg.endswith("P" * 16 + "#R1")
    assert result.writes[1].msg.endswith("PPPPPP#R3")
    with pytest.raises(DeviceError, match="1-10"):
        devices.set_device(ctx, record.device_id, "dimup", "11")


def test_sd_rsl_all_button() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "SD_RSL", "74A400_ALL")
    assert record.internals["OnCode"] == "93"
    result = devices.set_device(ctx, record.device_id, "off")
    assert result.writes == (Write("sendMsg", "P1#0xA374A400#R6"),)
    assert devices.decode(_msg("P1#4374A400"), ctx) == []  # does not begin with bin 10


# --- receive only -----------------------------------------------------------------


def test_flamingo_never_sends() -> None:
    clock = Clock()
    ctx = DeviceContext(clock=clock)
    devices.decode(_msg("P13#32E44F"), ctx)
    record = ctx.devices["FLAMINGO_32E44F"]
    assert not devices.can_send("FLAMINGO")
    assert devices.set_commands(ctx, record.device_id) == []  # model unknown
    record.attributes["model"] = "FA21RF"
    assert devices.set_commands(ctx, record.device_id) == ["Counterreset"]
    with pytest.raises(DeviceError, match="nothing is ever sent"):
        devices.set_device(ctx, record.device_id, "Testalarm")
    devices.decode(_msg("P13#32E44F"), ctx)
    assert record.reading("alarmcounter") == 1  # still in alarm: not counted again
    clock.now += 16
    devices.run_timers(ctx)
    assert record.reading("state") == "no Alarm"
    result = devices.set_device(ctx, record.device_id, "Counterreset")
    assert result.writes == ()
    assert record.reading("alarmcounter") == 0


def test_pca301_power() -> None:
    ctx = DeviceContext()
    found = devices.decode(_msg("OK 24 4 4 1 158 135 1 0 230 1 44 1234"), ctx)
    values = {v.name: v.value for v in found[0].values}
    assert values == {"power": 23.0, "consumption": 3.0, "state": "on"}
    assert not devices.can_send("PCA301")
    found = devices.decode(_msg("OK 24 4 4 1 158 135 1 0 230 1 44"), ctx)
    assert found[0].values == ()  # nothing changed
    assert devices.decode(_msg("OK 24 4 4 1 158 135 1 170 170 170 170"), ctx) == []  # display unit


def test_rfxx10rec_x10_lighting() -> None:
    ctx = DeviceContext()
    found = devices.decode(_msg("20609F00FF"), ctx)  # A1 on
    assert found[0].device_id == "RFXX10REC_A1"
    assert {v.name: v.value for v in found[0].values} == {"Unknown": "on", "state": "on"}
    found = devices.decode(_msg("20609F20DF"), ctx)
    assert found[0].values[0].value == "off"


# --- SD_UT unknown model ----------------------------------------------------------


def test_sd_ut_select_model() -> None:
    ctx = DeviceContext()
    assert [d.device_id for d in devices.decode(_msg("P34#FFF8C"), ctx)] == [sd_ut.UNKNOWN]
    with pytest.raises(DeviceError, match="not supported"):
        sd_ut.select_model(ctx, sd_ut.UNKNOWN, "no_such_model")
    with pytest.raises(DeviceError, match="Allowed models are: BeSmart_S4"):
        sd_ut.select_model(ctx, sd_ut.UNKNOWN, "AC114_01B")
    new = sd_ut.select_model(ctx, sd_ut.UNKNOWN, "QUIGG_DMV")
    assert new.device_id == "QUIGG_DMV_FFF"
    assert [d.device_id for d in devices.decode(_msg("P34#FFF8C"), ctx)] == ["QUIGG_DMV_FFF"]
    assert devices.set_commands(ctx, new.device_id)


# --- Signalduino.write ------------------------------------------------------------


def test_signalduino_write_dispatch() -> None:
    calls: list[tuple[str, str]] = []
    sd = Signalduino.__new__(Signalduino)
    sd.send_raw = lambda m: calls.append(("raw", m))  # type: ignore[method-assign]
    sd.send_msg = lambda m: calls.append(("sendMsg", m)) or m  # type: ignore[method-assign,func-returns-value]
    sd.write("raw", "SR;R=1;")
    sd.write("sendMsg", "P3#is0F#R6")
    sd.write("04", "0101011234001100")
    assert calls[0] == ("raw", "SR;R=1;")
    assert calls[1] == ("sendMsg", "P3#is0F#R6")
    assert calls[2][0] == "sendMsg"
    assert calls[2][1].startswith("P74#")
    with pytest.raises(SignalduinoError):
        sd.write("k", "x")
