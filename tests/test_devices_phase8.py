"""Phase 8: own protocols (protocols_extra.json, ids 1000-1023) and their client modules.

The packets are the examples of the rtl_433 decoders where they have one,
the others are built here with the checksums of the decoders.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from pysignalduino import cc1101, devices
from pysignalduino.devices import DeviceContext
from pysignalduino.devices.extra import _checks, energy, ook
from pysignalduino.devices.extra._bits import (
    Bits,
    crc8,
    crc8le,
    crc16,
    ibm_whitening,
    lfsr_digest8_reflect,
    reverse8,
)
from pysignalduino.devices.extra.homematic_sd import descramble
from pysignalduino.parser import DecodedMessage, SignalduinoParser
from pysignalduino.protocols import Protocols

ROOT = Path(__file__).resolve().parent.parent


def _decode(ctx: DeviceContext, pid: str, data: str) -> list[devices.DeviceMessage]:
    return devices.decode(DecodedMessage(pid, f"X{pid}#{data}", "", "MN"), ctx)


def _values(found: list[devices.DeviceMessage]) -> dict[str, object]:
    assert found
    return {"device_id": found[0].device_id, **found[0].as_dict()}


def _hex(data: bytes | bytearray) -> str:
    return data.hex().upper()


def _bits_hex(bits: list[int]) -> str:
    bits = bits + [0] * (-len(bits) % 8)
    return _hex(bytes(int("".join(map(str, bits[i : i + 8])), 2) for i in range(0, len(bits), 8)))


def _byte_bits(data: bytes | bytearray) -> list[int]:
    return [int(c) for byte in data for c in f"{byte:08b}"]


def _manchester(bits: list[int]) -> list[int]:
    """rtl_433 convention: the second half of a cell is the bit."""
    return [x for bit in bits for x in (1 - bit, bit)]


# -- radio profiles --------------------------------------------------------------------------------


def test_protocols_extra_json_is_generated() -> None:
    spec = importlib.util.spec_from_file_location("build_protocols_extra", ROOT / "tools" / "build_protocols_extra.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_protocols_extra"] = module
    spec.loader.exec_module(module)
    text = (ROOT / "src" / "pysignalduino" / "protocols_extra.json").read_text(encoding="utf-8")
    assert text == module.render(), "run python tools/build_protocols_extra.py"
    ids = json.loads(text)["protocols"]
    assert sorted(ids, key=float) == [str(pid) for pid in range(1000, 1024)]


def test_profile_register_matches_fhem_wh51_868() -> None:
    register = cc1101.profile_register(
        frequency=868.35, data_rate=17257.69, deviation=34.9, bandwidth=135, sync="2DD4", pktlen=14
    )
    assert register == Protocols().get_property("107.1", "register")


def test_hekatron_profile_has_the_published_registers() -> None:
    register = {r[:2]: r[2:] for r in Protocols().get_property("1021", "register")}
    assert register["0D"] + register["0E"] + register["0F"] == "21656A"
    assert (register["10"], register["11"], register["12"], register["15"]) == ("CA", "83", "13", "35")
    assert (register["04"], register["05"], register["08"]) == ("D3", "91", "45")
    assert register["00"] == "01"  # the firmware reads the FIFO on GDO2


def test_capture_profiles_never_decode() -> None:
    parser = SignalduinoParser()
    rfmodes = {parser.protocols.get_property(pid, "rfmode") for pid in parser.id_lists.mn}
    assert {"MobileAlerts_868", "XSense_868", "Hekatron_868", "MAX_868", "BidCos_868"} <= rfmodes
    assert parser.parse_raw("MN;D=0102030405060708090A0B0C0D0E0F10;R=20;") == []
    assert parser.unknown_messages


def test_smoke_alarm_modules_never_send() -> None:
    for module in ("Hekatron", "HM_SD", "SD_OOK_Extra", "SD_FSK_Extra"):
        assert module in devices.modules()
        assert not devices.can_send(module), module


# -- 868 MHz FSK -----------------------------------------------------------------------------------


def _ws80() -> bytearray:
    b = bytearray.fromhex("800a003b0000888a5938186d1c00ffff")
    b.append(crc8(b, 0x31, 0))
    b.append(sum(b) & 0xFF)
    return b


def test_ecowitt_ws80_through_the_parser() -> None:
    parser = SignalduinoParser()
    packet = _ws80() + bytes(21)  # FIFO of 39 bytes
    found = parser.parse_raw(f"MN;D={_hex(packet)};R=30;")
    found = [d for d in found if d.protocol_id.startswith("10")]  # WMBus (133/134) tries every MN packet too
    assert [d.protocol_id for d in found] == ["1000"]
    ctx = DeviceContext()
    msg = _values(devices.decode(found[0], ctx))
    assert msg["device_id"] == "Ecowitt_WS80_0A003B"
    assert msg["temperature"] == "20.1"  # ((flags 0x8A & 3) << 8 | 0x59) - 400) / 10
    assert msg["humidity"] == 0x38
    assert msg["batteryVoltage"] == "2.72"


def test_ecowitt_hands_sd_ws_families_to_fhem_protocols() -> None:
    raw = "5100C6BF107F1FF8BBFFFFFFEE22" + "00" * 25
    assert _checks.check("1000", raw) == "W107#5100C6BF107F1FF8BBFFFFFFEE22"
    assert _checks.check("1000", raw[:28]) is None  # FHEM's own profile: protocol 107 has it


def test_ecowitt_wh45_co2() -> None:
    b = bytearray.fromhex("4500123402a63c00fa012c0230")
    b.append(crc8(b, 0x31, 0))
    b.append(sum(b) & 0xFF)
    values = _values(_decode(DeviceContext(), "1000", _hex(b)))
    assert values["device_id"] == "Ecowitt_WH45_001234"
    assert values["co2"] == 0x0230
    assert values["temperature"] == "27.8"
    assert values["humidity"] == 0x3C


def test_bresser_leakage_example_of_rtl_433() -> None:
    values = _values(_decode(DeviceContext(), "1001", "C770359704085770000000000000000003FF"))
    assert values["device_id"] == "Bresser_leakage_35970408"
    assert values["water"] == "off"


def test_bresser_garden_soil_sensor() -> None:
    b = bytearray(33)
    b[4:8] = (0x44, 0x33, 0x22, 0x11)
    b[9], b[10] = 0x09, 9
    b[11:20] = bytes((0, 0, 0, 0x00, 0x88, 42, 0x85, 0xD4, 0x02))  # 72.4 F
    crc = crc16(b[:31], 0x1021, 0xD636)
    b[31], b[32] = crc >> 8, crc & 0xFF
    values = _values(_decode(DeviceContext(), "1002", _hex(b)))
    assert values["device_id"] == "Bresser_garden_11223344"
    assert values["moisture"] == 42
    assert values["temperature"] == "22.4"


def test_lacrosse_tx31u() -> None:
    b = bytearray((0xA0 | 0x05, 0x40 | 0x02, 0x06, 0x15, 0x10 | 0x00, 0x55))  # id 22, temp 21.5 - 40 ... hum 55
    b.append(crc8(b, 0x31, 0))
    values = _values(_decode(DeviceContext(), "1003", _hex(b)))
    assert values["device_id"] == "LaCrosse_TX31U_21"
    assert values["temperature"] == "21.5"
    assert values["humidity"] == 55


def test_tfa_klimalogg_nrzs() -> None:
    p = bytearray((0x12, 0x34, 0x06, 0x15, 0x37, 0x00, 0x00, reverse8(0x6A)))
    p.append(crc8(p, 0x31, 0))
    data = [0, 0, 0, 0] + _byte_bits(b"\xb4\x2b") + _byte_bits(bytes(reverse8(x) for x in p)) + [0] * 8
    levels = [0, 0, 1, 1]  # the end of the sync word 3333
    for bit in data:
        levels.append(levels[-1] if bit else 1 - levels[-1])
    values = _values(_decode(DeviceContext(), "1004", _bits_hex(levels[4:])))
    assert values["device_id"] == "KlimaLogg_1234"
    assert values["temperature"] == "21.5"
    assert values["humidity"] == 0x37


def test_tfa_marbella() -> None:
    b = bytearray((0x01, 0x02, 0x03, 0x00, 0x29, 0x80, 0xAA))
    b.append(lfsr_digest8_reflect(b, 0x31, 0x31))
    values = _values(_decode(DeviceContext(), "1005", _hex(b)))
    assert values["device_id"] == "TFA_Marbella_010203"
    assert values["temperature"] == "26.4"


def test_sparsnas_example_of_rtl_433() -> None:
    assert energy.sparsnas_sensor_id(bytearray.fromhex("11a15f070ea2dfefe6d5fdd20547e6340ae7be61")) == 617633
    values = _values(_decode(DeviceContext(), "1015", "11a15f070ea2dfefe6d5fdd20547e6340ae7be61"))
    assert values["power"] == 1158
    assert values["sensor_id"] == 617633


def test_oil_watchman_advanced_example_of_rtl_433() -> None:
    values = _values(_decode(DeviceContext(), "1016", "0e040153b5cb9063898067010703007661"))
    assert values["device_id"] == "Watchman_05486027"
    assert values["depth"] == 103


def test_currentcost_envir() -> None:
    b = bytearray((0x01, 0x23, 0x80 | 0x01, 0x2C, 0, 0, 0, 0))  # sensor 0x123, 300 W
    bits = [1, 0, 1, 0, 1, 0, 1, *_manchester(_byte_bits(b)), 0, 0]
    data = _bits_hex([1 - x for x in bits])
    values = _values(_decode(DeviceContext(), "1014", data))
    assert values["device_id"] == "CurrentCost_291"
    assert values["power0"] == 300


def test_danfoss_example_of_rtl_433() -> None:
    values = _values(_decode(DeviceContext(), "1017", "A9A6936C4DA6A96A6B294F1972B2"))
    assert values["device_id"] == "Danfoss_CFR_111E"
    assert values["temperature"] == "22.40"
    assert values["desired-temp"] == "20.48"


def test_cavius_alarm() -> None:
    b = bytearray((0x12, 0x34, 0x56, 0x78, 0x20, 0x00))
    b.append(crc8le(b, 0x31, 0))
    b += bytes((0xAB, 0xCD, 0xEF, 0x01))
    bits = _manchester([1 - x for x in _byte_bits(b)])
    values = _values(_decode(DeviceContext(), "1018", _bits_hex(bits)))
    assert values["device_id"] == "Cavius_ABCDEF01"
    assert values["smoke"] == "alarm"


def test_elero_frame() -> None:
    frame = bytearray(30)
    frame[0] = 27  # length: total 30 bytes with the CRC
    frame[1] = 7
    frame[7:10] = (0xAA, 0xBB, 0xCC)
    frame[16] = 1
    frame[17] = 0x05
    crc = crc16(frame[:28], 0x8005, 0xFFFF)
    frame[28], frame[29] = crc >> 8, crc & 0xFF
    bits = [0] * 15 + _byte_bits(ibm_whitening(frame))
    values = _values(_decode(DeviceContext(), "1019", _bits_hex(bits)))
    assert values["device_id"] == "Elero_AABBCC_05"
    assert values["counter"] == 7


def test_tpms_renault() -> None:
    b = bytearray((0x01, 0x20, 0x46, 0x11, 0x22, 0x33, 0, 0))  # 288 * 0.75 kPa, 40 C
    b.append(crc8(b, 0x07, 0))
    bits = [1 - x for x in _manchester(_byte_bits(b))]
    values = _values(_decode(DeviceContext(), "1020", _bits_hex(bits)))
    assert values["device_id"] == "TPMS_Renault_332211"
    assert values["tirePressure"] == "216.0"
    assert values["temperature"] == 40


def _hekatron(kind: tuple[int, int], tail: bytes) -> str:
    p = bytearray(28)
    p[0] = 0x02
    p[9:13] = (0x00, 0x01, 0xE2, 0x40)  # radio module 123456
    p[18:22] = (0x0A, 0x0B, 0x0C, 0x0D)
    p[26], p[27] = kind
    p += tail
    return _hex(bytes((len(p),)) + p + b"\x30\x80")  # length byte, packet, RSSI, LQI


def test_hekatron_alarm_and_line_test() -> None:
    ctx = DeviceContext()
    alarm = _hekatron((0x00, 0x00), bytes((0x01, 0x00, 0x00, 0x00)) + (987654).to_bytes(4, "little"))
    values = _values(_decode(ctx, "1021", alarm))
    assert values["device_id"] == "Hekatron_987654"
    assert values["smoke"] == "alarm"
    assert values["line"] == "0A0B0C0D"
    clear = _hekatron((0x00, 0x00), bytes((0x00, 0x00, 0x01, 0x00)) + (987654).to_bytes(4, "little"))
    assert _values(_decode(ctx, "1021", clear))["smoke"] == "off"
    test = _values(_decode(ctx, "1021", _hekatron((0x66, 0x04), b"\x04")))
    assert test["device_id"] == "Hekatron_line_0A0B0C0D"
    assert test["lineTest"] == "line_test"


def _scramble(dec: bytearray) -> bytearray:
    dec = bytearray(dec)
    dec[-1] ^= dec[2]
    enc = bytearray(len(dec))
    enc[0] = dec[0]
    enc[1] = ~(dec[1] ^ 0x89) & 0xFF
    for i in range(2, len(dec)):
        enc[i] = ((enc[i - 1] + 0xDC) & 0xFF) ^ dec[i]
    return enc


def test_homematic_smoke_alarm_team_message() -> None:
    m = bytearray((0x0D, 0x12, 0x94, 0x41, 0x2A, 0xBC, 0xDE, 0x00, 0x00, 0x00, 0x01, 0x05, 0xC8, 0x00))
    m[0] = len(m) - 1
    enc = _scramble(m)
    assert descramble(enc) == m
    values = _values(_decode(DeviceContext(), "1022", _hex(enc + b"\x30\x80")))
    assert values["device_id"] == "HM_SD_2ABCDE"
    assert values["smoke"] == "alarm"


def test_max_thermostat_state() -> None:
    m = bytearray((0, 0x05, 0x04, 0x60, 0x12, 0x34, 0x56, 0, 0, 0, 0x00, 0x19, 0x20, 0x2A, 0x00, 0xD2))
    m[0] = len(m) - 1
    values = _values(_decode(DeviceContext(), "1023", _hex(m + b"\x30\x80")))
    assert values["device_id"] == "MAX_123456"
    assert values["valveposition"] == 0x20
    assert values["desiredTemperature"] == "21.0"
    assert values["temperature"] == "21.0"
    assert values["mode"] == "manual"


# -- SlowRF (OOK) ----------------------------------------------------------------------------------


def _symbols(bits: list[int], one: str, zero: str) -> str:
    return "".join(one if bit else zero for bit in bits)


def test_auriol_mu_through_the_parser() -> None:
    bits = _byte_bits(bytes.fromhex("1a8088f0001450"))[:52]
    rmsg = f"MU;P0=500;P1=-1000;P2=-2000;P3=-5000;D={_symbols(bits, '02', '01')}03;CP=0;R=40;"
    found = [d for d in SignalduinoParser().parse_raw(rmsg) if d.protocol_id == "1008"]
    assert found
    values = _values(devices.decode(found[0], DeviceContext()))
    assert values["device_id"] == "Auriol_4LD5661_1A"
    assert values["temperature"] == "13.6"


def test_gs558_ms_alarm_and_timer() -> None:
    bits = _byte_bits(bytes((0x8A, 0x12, 0x34)))
    rmsg = f"MS;P0=436;P1=-1308;P2=1308;P3=-436;P4=-11772;D=04{_symbols(bits, '23', '01')};CP=0;SP=4;R=40;"
    found = [d for d in SignalduinoParser().parse_raw(rmsg) if d.protocol_id == "1012"]
    assert found
    ctx = DeviceContext()
    values = _values(devices.decode(found[0], ctx))
    assert values["smoke"] == "alarm"
    assert (values["device_id"], "alarm_off") in ctx.timers


def test_kidde_pcm_heartbeat() -> None:
    house = 0x5A
    decoded = [0] * 12 + _byte_bits(bytes((reverse8(house), 0x7F, reverse8(house) ^ 0x80))) + [0] * 4
    chips: list[int] = [0, 1]
    for bit in decoded:
        first = chips[-1] if bit else 1 - chips[-1]
        chips += [first, 1 - first]
    assert ook._kidde(DecodedMessage("1013", "X1013#" + _bits_hex(chips), "", "MU"), DeviceContext(), Bits(chips))
    runs: list[tuple[int, int]] = []
    for chip in chips[1:]:
        if runs and runs[-1][0] == chip:
            runs[-1] = (chip, runs[-1][1] + 1)
        else:
            runs.append((chip, 1))
    pattern = {(1, 1): "0", (0, 1): "1", (1, 2): "2", (0, 2): "3"}
    data = "".join(pattern[run] for run in runs)
    rmsg = f"MU;P0=400;P1=-400;P2=800;P3=-800;P4=-5000;D=4{data}4;CP=0;R=40;"
    found = [d for d in SignalduinoParser().parse_raw(rmsg) if d.protocol_id == "1013"]
    assert found
    values = _values(devices.decode(found[0], DeviceContext()))
    assert values["device_id"] == "Kidde_5A"


@pytest.mark.parametrize("pid", ["1008", "1009", "1010", "1011", "1012", "1013"])
def test_ook_noise_is_not_dispatched(pid: str) -> None:
    assert not _checks.decodes(pid, f"X{pid}#" + "0" * 20)
