"""Phase 5: shutters and drives (SOMFY, Dooya, SD_Rojaflex, KOPP_FC, SD_Keeloq, Siro, Fernotron)."""

from __future__ import annotations

import re

import pytest

from pysignalduino import devices
from pysignalduino.devices import DeviceContext, DeviceError, sd_keeloq, somfy
from pysignalduino.parser import DecodedMessage


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def _msg(dmsg: str) -> DecodedMessage:
    pid = dmsg.split("#", 1)[0][1:] if dmsg.startswith("P") else ""
    return DecodedMessage(pid, dmsg, "", "MS", -70.0, None, None)


def _hex(bits: str) -> str:
    bits = re.sub(r"[^01]", "", bits)
    bits += "0" * (-len(bits) % 4)
    return "".join(f"{int(bits[i : i + 4], 2):X}" for i in range(0, len(bits), 4))


def _bits_dmsg(send_msg: str) -> str:
    pid, data = send_msg.split("#")[:2]
    return f"{pid}#{_hex(data)}"


def _run(ctx: DeviceContext, clock: Clock, seconds: float) -> list[devices.DeviceMessage]:
    found = []
    end = clock.now + seconds
    while (due := ctx.next_due()) is not None and due <= end:
        clock.now = due
        found += devices.run_timers(ctx)
    clock.now = end
    return found


TIMES = {
    "drive-down-time-to-100": "20",
    "drive-down-time-to-close": "25",
    "drive-up-time-to-open": "25",
    "drive-up-time-to-100": "5",
}


def test_dooya_drive_to_position_and_stop() -> None:
    clock = Clock()
    ctx = DeviceContext(clock=clock)
    found = devices.decode(_msg("P16#4805B7B132"), ctx)
    record = ctx.devices[found[0].device_id]
    assert record.reading("state") == "closed"
    record.attributes.update(TIMES)
    devices.set_device(ctx, record.device_id, "off")  # open (from Perl's numeric "closed" = 0: nothing to do)
    result = devices.set_device(ctx, record.device_id, "pos", "50")
    assert [w.msg for w in result.writes] == ["P16#0100100000000101101101111011000100110011#R10"]  # on (down)
    assert devices.cover(ctx, record.device_id) is not None
    assert devices.cover(ctx, record.device_id).moving(record) == "closing"  # type: ignore[union-attr,misc]
    _run(ctx, clock, 11)
    assert record.reading("state") == 50
    writes = devices.take_writes(ctx)
    assert [w.msg for _, w in writes] == ["P16#0100100000000101101101111011000101010101#R10"]  # stop
    assert devices.take_writes(ctx) == []
    assert devices.cover(ctx, record.device_id).closed_percent(record) == 25  # type: ignore[union-attr]


def test_dooya_set_then_receive_same_command() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "Dooya", "0100100000000101101101111011_1")
    for cmd in ("on", "off", "stop"):
        result = devices.set_device(ctx, record.device_id, cmd)
        receiver = DeviceContext()
        found = devices.decode(_msg(_bits_dmsg(result.writes[0].msg)), receiver)
        assert receiver.devices[found[0].device_id].reading("parsestate") == cmd


def test_somfy_send_increments_codes_and_decodes() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "SOMFY", "8AE785 A0 0010")
    result = devices.set_device(ctx, record.device_id, "on")
    assert record.reading("rolling_code") == "0011"
    assert record.reading("enc_key") == "A1"
    assert record.reading("state") == "closed"
    enc = result.writes[0].msg.split("#")[1]
    receiver = DeviceContext()
    found = devices.decode(DecodedMessage("43", "Ys" + enc, "", "MC"), receiver)
    assert found[0].device_id == "SOMFY_8AE785"
    assert found[0].as_dict() == {"received": "40", "parsestate": "on"}
    assert receiver.devices["SOMFY_8AE785"].reading("rolling_code") == "0011"  # autocreate takes the codes


def test_somfy_crypt_round_trip() -> None:
    dec = "A1400011857EA8"
    assert somfy.rts_crypt("d", somfy.rts_crypt("e", dec)) == dec


def test_somfy_remote_dispatches_to_raw_device() -> None:
    ctx = DeviceContext()
    shutter = devices.define(ctx, "SOMFY", "123456")
    remote = devices.decode(_msg("Ys98DBD153D631BB"), ctx)[0]
    ctx.devices[remote.device_id].attributes.update(model="somfyremote", rawDevice="123456")
    assert devices.set_commands(ctx, remote.device_id) == []
    assert devices.cover(ctx, remote.device_id) is None
    found = devices.decode(_msg("Ys98DBD153D631BB"), ctx)
    assert [d.device_id for d in found] == [remote.device_id, "SOMFY_123456"]
    assert shutter.reading("state") == "closed"


def test_somfy_switch_has_only_on_off() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "SOMFY", "123456")
    record.attributes["model"] = "somfyswitch2"
    assert "pos" not in devices.set_commands(ctx, record.device_id)
    with pytest.raises(DeviceError):
        devices.set_device(ctx, record.device_id, "go-my")
    devices.set_device(ctx, record.device_id, "on")
    assert record.reading("enc_key") == "A0"  # switches keep the key


def test_somfy_position_needs_times_and_inverse() -> None:
    clock = Clock()
    ctx = DeviceContext(clock=clock)
    record = devices.define(ctx, "SOMFY", "123456")
    with pytest.raises(DeviceError, match="drive-down-time-to-100"):
        devices.set_device(ctx, record.device_id, "pos", "50")
    record.attributes.update(TIMES)
    cover = devices.cover(ctx, record.device_id)
    assert cover is not None and cover.position is not None
    devices.set_device(ctx, record.device_id, "off")
    _run(ctx, clock, 30)
    assert cover.closed_percent(record) == 0
    devices.set_device(ctx, record.device_id, *cover.position(record, 50))  # type: ignore[misc]
    _run(ctx, clock, 30)
    assert record.reading("position") == 100
    assert cover.closed_percent(record) == 50
    assert devices.take_writes(ctx)  # the stop


def test_rojaflex_pct_sends_stop_after_drive_time() -> None:
    clock = Clock()
    ctx = DeviceContext(clock=clock)
    record = devices.define(ctx, "SD_Rojaflex", "3122FD2_9")
    record.attributes["bidirectional"] = "0"
    devices.set_device(ctx, record.device_id, "up")
    assert record.reading("cpos") == "0"
    result = devices.set_device(ctx, record.device_id, "pct", "50")
    receiver = DeviceContext()
    found = devices.decode(_msg(result.writes[0].msg), receiver)
    assert found[0].as_dict()["state"] == "down"
    _run(ctx, clock, 16)
    stop = devices.take_writes(ctx)
    assert len(stop) == 1
    assert devices.decode(_msg(stop[0][1].msg), receiver)[0].as_dict()["state"] == "stop"


def test_rojaflex_channel_0_updates_the_group() -> None:
    ctx = DeviceContext()
    one = devices.define(ctx, "SD_Rojaflex", "3122FD2_1")
    found = devices.decode(_msg("P109#083122FD208A018A85"), ctx)
    assert {d.device_id for d in found} == {"SD_Rojaflex_3122FD2_0", one.device_id}
    assert one.reading("state") == "down"


def test_kopp_fc_send_and_toggle() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "KOPP_FC", "21 FA5E 02")
    first = devices.set_device(ctx, record.device_id, "on")
    second = devices.set_device(ctx, record.device_id, "on")
    assert first.writes[0].fn == "raw"
    assert first.writes[0].msg.startswith("SN;R=13;N=4;D=07FA5E0021CC0F02")
    assert second.writes[0].msg.startswith("SN;R=13;N=4;D=07FA5E0121CC0F02")
    devices.decode(_msg("kr07FA5E1721CC0F02"), ctx)
    assert record.reading("state") == "on"
    devices.decode(_msg("kr07FA5E1721CC0F02"), ctx)
    assert record.reading("state") == "off"


def test_kopp_fc_blind_keys() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "KOPP_FC", "21 FA5E 02 22")
    record.attributes["model"] = "Blind_8080_02"
    assert devices.set_commands(ctx, record.device_id) == ["top", "bottom", "up", "down", "stop"]
    assert "D=07FA5E00A1" in devices.set_device(ctx, record.device_id, "up").writes[0].msg
    assert "D=07FA5E01A2" in devices.set_device(ctx, record.device_id, "down").writes[0].msg
    assert "D=07FA5E02F7" in devices.set_device(ctx, record.device_id, "stop").writes[0].msg


KEYS = {"KeeLoq_NLF": "0x3a5c742e", "MasterMSB": "0x12345678", "MasterLSB": "0x9abcdef0"}


def test_keeloq_cipher_round_trip() -> None:
    nlf = 0x3A5C742E
    value = sd_keeloq.encrypt(0x01020304, 0x11111111, 0x22222222, nlf)
    assert value != 0x01020304
    assert sd_keeloq.decrypt(value, 0x11111111, 0x22222222, nlf) == 0x01020304


def test_jarolift_send_then_receive_with_keys() -> None:
    ctx = DeviceContext()
    sender = devices.define(ctx, "SD_Keeloq", "FA6000")
    assert devices.set_commands(ctx, sender.device_id) == []
    sender.attributes.update(KEYS, Serial_send="AB1200", Channels="4", ChannelFixed="2")
    assert "up" in devices.set_commands(ctx, sender.device_id)
    result = devices.set_device(ctx, sender.device_id, "up")
    assert sender.reading("counter_send") == 1
    assert sender.reading("LastAction_Channel_02") == "up"
    assert devices.cover(ctx, sender.device_id) is not None
    receiver = DeviceContext()
    rx = devices.define(receiver, "SD_Keeloq", "AB1200")
    rx.attributes.update(KEYS)
    found = devices.decode(_msg(_bits_dmsg(result.writes[0].msg)), receiver)
    values = found[0].as_dict()
    assert found[0].device_id == "SD_Keeloq_AB1200"
    assert values["button"] == "up"
    assert values["channel"] == 2
    assert values["counter_receive"] == 1
    assert values["state"] == "receive up on single control"


def test_jarolift_needs_keys() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "SD_Keeloq", "FA6000")
    with pytest.raises(DeviceError, match="MasterMSB"):
        devices.set_device(ctx, record.device_id, "up", "1")
    with pytest.raises(DeviceError):
        sd_keeloq.check_attr(record, "Serial_send", "123456")


def test_enjoy_motors_repeats_received_message() -> None:
    ctx = DeviceContext()
    found = devices.decode(_msg("P88#31EB8B8A008B48058"), ctx)
    record = ctx.devices[found[0].device_id]
    record.attributes["model"] = "enjoy_motors_HS"
    devices.decode(_msg("P88#31EB8B8A008B48058"), ctx)
    result = devices.set_device(ctx, record.device_id, "down")
    assert result.writes[0].msg.startswith("P88#0x31EB8B8A")
    record.attributes["RollingCodes"] = '{ "down" => "P88#0x0123456789ABCDEF0#R1", }'
    assert devices.set_device(ctx, record.device_id, "down").writes[0].msg == "P88#0x0123456789ABCDEF0#R1"


def test_siro_send_receive_and_position() -> None:
    clock = Clock()
    ctx = DeviceContext(clock=clock)
    record = devices.define(ctx, "Siro", "84314CD1")
    result = devices.set_device(ctx, record.device_id, "off")
    assert result.writes[0].msg == "P72#1000010000110001010011001101000100010001#R10"  # forum example (R8 there)
    assert record.reading("state") == "open"
    record.attributes.update(time_to_close="20", time_to_open="20")
    devices.set_device(ctx, record.device_id, "pct", "40")
    _run(ctx, clock, 10)
    assert record.reading("pct") == 40
    assert [w.msg[-12:] for _, w in devices.take_writes(ctx)] == ["01010101#R10"]
    receiver = DeviceContext()
    found = devices.decode(_msg(_bits_dmsg(result.writes[0].msg)), receiver)
    assert found[0].device_id == "Siro_84314CD1"
    assert found[0].as_dict()["state"] == "open"


def test_fernotron_send_receive_scan_and_input() -> None:
    ctx = DeviceContext()
    out = devices.define(ctx, "Fernotron", "a=105efe")
    result = devices.set_device(ctx, out.device_id, "down")
    assert out.reading("state") == 0
    assert devices.cover(ctx, out.device_id).closed_percent(out) == 100  # type: ignore[union-attr]
    dmsg = "P82#" + result.writes[0].msg.split("#")[1].replace("DPPPPPPP", "").replace("D", "F")
    receiver = DeviceContext()
    found = devices.decode(_msg(dmsg), receiver)
    assert found[0].device_id == "Fernotron_Scan"
    assert found[0].as_dict() == {"state": "plain:105efe:down"}
    switch = devices.define(receiver, "Fernotron", "a=105efe input")
    found = devices.decode(_msg(dmsg), receiver)
    assert found[0].device_id == switch.device_id
    assert found[0].as_dict() == {"state": "down"}
    assert devices.cover(receiver, switch.device_id) is None


def test_fernotron_central_group_member() -> None:
    ctx = DeviceContext()
    out = devices.define(ctx, "Fernotron", "a=80abcd g=2 m=3")
    result = devices.set_device(ctx, out.device_id, "up")
    dmsg = "P82#" + result.writes[0].msg.split("#")[1].replace("DPPPPPPP", "").replace("D", "F")
    found = devices.decode(_msg(dmsg), DeviceContext())
    assert found[0].as_dict() == {"state": "central:80abcd-2-3:up"}


def test_check_attributes_like_fhem_attr() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "SOMFY", "123456")
    got = devices.check_attributes(ctx, record.device_id, {"drive-down-time-to-100": "20", "model": "somfyblinds"})
    assert got == {"drive-down-time-to-100": "20", "drive-down-time-to-close": "20", "model": "somfyblinds"}
    with pytest.raises(DeviceError, match="value must be"):
        devices.check_attributes(ctx, record.device_id, {"drive-up-time-to-open": "0"})
    assert record.attributes == {"model": "somfyshutter"}  # unchanged
    roja = devices.define(ctx, "SD_Rojaflex", "3122FD2_9")
    with pytest.raises(DeviceError, match="repetition"):
        devices.check_attributes(ctx, roja.device_id, {"repetition": "12"})
    fs10 = devices.define(ctx, "FS10", "1_11")
    with pytest.raises(DeviceError):
        devices.check_attributes(ctx, fs10.device_id, {"repetition": "0"})
