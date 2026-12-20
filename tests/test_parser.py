"""Unit tests for the parser helpers.

PatternExists cases come from RFFHEM ``t/FHEM/00_SIGNALduino/01_SIGNALduino_PatternExists.t``.
"""

from __future__ import annotations

import signal
import time

import pytest

from pysignalduino._perl import num, round_num
from pysignalduino.parser import (
    SignalduinoParser,
    calc_rssi,
    decode_compressed,
    pattern_exists,
    split_message,
)

MSG_A = (
    "MU;P0=7944;P1=-724;P2=742;P3=241;P4=-495;P5=483;P6=-248;D=012121213434343456563434345634343456345656563434345656"
    "34343434343434345634345634345634343434343434343434345634565634345656345634343456563421212121343434345656343434563434"
    "345634565656343434565634343434343434345634345634345634343434343434343434345634565634;CP=3;R=47;"
)
MSG_B = "MU;P0=740;P1=-2076;P2=381;P3=-4022;P4=-604;P5=152;P6=-1280;P7=-8692;D=012123232321245621212121232123232427212323212123232326;CP=2;R=228;"
MSG_C = (
    "MU;P0=-2076;P1=479;P2=-963;P3=-492;P4=-22652;D=0121312121312121213131312131313131212131313131312121212131313121"
    "2131313131313131313121313121313131313131313131312131212121313121412131212121212131213121213121212131313121313131312"
    "121313131313121212121313131212131313131313131313121313121313131313131313131;CP=1;R=26;O;"
)
MSG_D = "MU;P0=-9524;P1=364;P2=-414;P3=669;P4=-755;P5=-16076;CP=1;R=83;D=0123412341234123412341412341414141412351234123412341234123414123414141414123;e;w=0;"


def _patterns(rmsg: str, clockabs: float) -> tuple[dict[str, float], str]:
    parts = split_message(rmsg)
    return {k: round_num(num(v) / clockabs, 1) for k, v in parts["pattern"].items()}, parts["rawData"]


SEARCH = [1, -2, 1, -1, 1, -2, 1, -2, 1, -2, 1, -2, 1, -2]


@pytest.mark.parametrize(
    ("rmsg", "clockabs", "search", "expected"),
    [
        (MSG_A, 480, SEARCH, -1),
        (MSG_B, 480, SEARCH, -1),
        (MSG_C, 480, SEARCH, "12131212121212"),
        (MSG_A, 250, [3, -3, 3, -3, 3, -3], "212121"),
        (MSG_A, 250, [2, -1], "56"),
        (MSG_A, 250, [1, -2], "34"),
        (MSG_D, 350, [-44, 1], "51"),
        (MSG_D, 350, [-2, 1], "41"),
        (MSG_D, 350, [-1, 2], "23"),
    ],
)
def test_pattern_exists(rmsg: str, clockabs: float, search: list[float], expected: str | int) -> None:
    patterns, raw = _patterns(rmsg, clockabs)
    assert pattern_exists(search, patterns, raw) == expected


def test_split_message() -> None:
    parts = split_message("MS;P1=-372;P2=1098;P3=376;P4=-1096;P5=-6712;D=3521213434;CP=3;SP=5;R=73;m2;")
    assert parts["messagetype"] == "MS"
    assert parts["pattern"] == {"1": "-372", "2": "1098", "3": "376", "4": "-1096", "5": "-6712"}
    assert parts["rawData"] == "3521213434"
    assert parts["clockidx"] == "3"
    assert parts["syncidx"] == "5"
    assert parts["rssi"] == "73"


@pytest.mark.parametrize(("raw", "expected"), [(73, -37.5), (200, -102.0), (0, -74.0)])
def test_calc_rssi(raw: int, expected: float) -> None:
    assert calc_rssi(raw) == expected


def test_decode_compressed_passthrough() -> None:
    assert decode_compressed("\x02MS;P0=1;D=01;\x03") == "\x02MS;P0=1;D=01;\x03"


def _pulse(index: int, value: int) -> str:
    low, high = abs(value) % 256, abs(value) // 256
    head = 0x80 | index | (0x20 if value < 0 else 0) | (0x10 if low & 0x80 else 0)
    return chr(head) + chr(low & 127) + chr(high)


def test_decode_compressed() -> None:
    # Each data byte holds two digits (high nibble, low 3 bits); the first byte
    # has bit 7 set, so a leading 8 is dropped. "d" marks an odd digit count.
    data = "d" + chr(0x80 | 0x00) + chr(0x11) + chr(0x00)
    framed = f"\x02Ms;{_pulse(0, -1000)};{_pulse(1, 500)};{data};C1;S0;R2A;\x03"
    assert decode_compressed(framed) == "\x02MS;P0=-1000;P1=500;D=0110;CP=1;SP=0;R=42;\x03"


def test_parse_ignores_text() -> None:
    parser = SignalduinoParser()
    assert parser.parse("V 3.5.4 SIGNALduino cc1101") is None
    assert parser.parse_raw("MS;broken;") == []


def test_blacklist_removes_id() -> None:
    parser = SignalduinoParser(blacklist="0,0.1")
    assert "0" not in parser.id_lists.ms
    assert "0.1" not in parser.id_lists.ms
    assert "3" in parser.id_lists.ms


def test_whitelist_only() -> None:
    parser = SignalduinoParser(whitelist="7,47")
    assert parser.id_lists.ms == ["7"]
    assert parser.id_lists.mc == ["47"]
    assert parser.id_lists.mu == []


# Receiver noise of alternating pulses (HA froze, 2026-12): one and zero of a protocol (one [1,-2] and
# zero [2,-2] of id 8) both find "01". Perl's regex engine merges the equal branches of (?:01|01);
# Python's re backtracks over them in 2^n steps when a run of n pairs is shorter than length_min.
NOISE_MU = [
    "MU;P0=801;P1=-751;D=" + "01" * 40 + "1" + "01" * 40 + ";CP=0;R=20;",
    "MU;P0=940;P1=-940;P2=-32001;D=" + "01" * 42 + "2" + "01" * 42 + ";CP=0;R=20;",
    "MU;P0=400;P1=-400;P2=-32001;D=" + "01" * 49 + "2" + "01" * 49 + ";CP=0;R=20;",
]


def _too_slow(*_args: object) -> None:
    raise TimeoutError("the parser hangs")


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs SIGALRM")
@pytest.mark.parametrize("rmsg", NOISE_MU)
def test_alternating_noise_does_not_hang(rmsg: str) -> None:
    parser = SignalduinoParser()
    previous = signal.signal(signal.SIGALRM, _too_slow)
    signal.setitimer(signal.ITIMER_REAL, 3)
    try:
        start = time.perf_counter()
        parser.parse_raw(rmsg)
        spent = time.perf_counter() - start
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    assert spent < 1
