"""Unit tests for the protocol methods.

Values come from RFFHEM ``t/FHEM/Devices/SIGNALduino/SD_Protocols/*.t``.
"""

from __future__ import annotations

import re

import pytest

from pysignalduino import sd_protocols as sdp
from pysignalduino.protocols import Protocols, bin_str2hex_str


@pytest.fixture
def protocols() -> Protocols:
    return Protocols(
        {
            "9990": {"id": "9990", "length_min": "2", "length_max": "8", "clockabs": 400},
            "5012": {"id": "5012", "length_min": 71, "length_max": 128},
        }
    )


@pytest.mark.parametrize(
    ("bits", "expected"),
    [
        ("1111", "F"),
        ("1010", "A"),
        ("101011111010", "AFA"),
        ("11", "3"),
        ("0000", "0"),
        ("00000000", "00"),
        ("0x00000000", None),
        ("00000002", None),
        ("11110000" * 24, "F0" * 24),
    ],
)
def test_bin_str2hex_str(bits: str, expected: str | None) -> None:
    assert bin_str2hex_str(bits) == expected


@pytest.mark.parametrize(("number", "expected"), [(32, "001000001"), (204, "110011000")])
def test_dec2binppari(number: int, expected: str) -> None:
    assert sdp.dec2binppari(number) == expected


@pytest.mark.parametrize(("bits", "expected"), [("1001", "010"), ("110010", "10100")])
def test_mc2dmc(bits: str, expected: str) -> None:
    assert sdp.mc2dmc(bits) == expected


def test_length_in_range(protocols: Protocols) -> None:
    for length in range(2, 9):
        assert protocols.length_in_range("9990", length) == (1, "")
    assert protocols.length_in_range("9990", 0) == (0, "message is to short")
    assert protocols.length_in_range("9990", 9) == (0, "message is to long")
    assert protocols.length_in_range("556565", 5) == (0, "protocol does not exists")


def test_conv_lacrosse(protocols: Protocols) -> None:
    assert sdp.conv_lacrosse(protocols, "9AA6362CC8AAAA000012F8F4") == "OK 9 42 129 4 212 44"
    assert sdp.conv_lacrosse(protocols, "9A05922F8180046818480800") == "OK 9 40 1 4 168 47"
    for bad in ("9BA6362CC8AAAA000012F8F4", "9B05922F8180046818480800"):
        result = sdp.conv_lacrosse(protocols, bad)
        assert isinstance(result, tuple)
        assert "!= checksum" in result[1]
    short = sdp.conv_lacrosse(protocols, "0105A")
    assert isinstance(short, tuple)
    assert re.search(r"at least \d* chars", short[1])
    with pytest.raises(ValueError, match="010503B7PA1041AAAAAAAAPF is not valid HEX"):
        sdp.conv_lacrosse(protocols, "010503B7PA1041AAAAAAAAPF")


def test_conv_pca301(protocols: Protocols) -> None:
    assert (
        sdp.conv_pca301(protocols, "010503B7A101AAAAAAAA7492AA9885E53246E91113F897A4F80D30C8DE602BDF")
        == "OK 24 1 5 3 183 161 1 170 170 170 170 7492"
    )
    assert (
        sdp.conv_pca301(protocols, "0405019E8700AAAAAAAA0F13AA16ACC0540AAA49C814473A2774D208AC0B0167")
        == "OK 24 4 5 1 158 135 0 170 170 170 170 0F13"
    )
    for bad, text in (
        ("010503B7A101AAAAAAAA74000A9885E53246E91113F897A4F80D30C8DE602BDF", "!= checksum"),
        ("010503B7A101AAAAAAAA", "at least"),
        ("010503B7PA1041AAAAAAAAPF", "!= checksum"),
    ):
        result = sdp.conv_pca301(protocols, bad)
        assert isinstance(result, tuple)
        assert text in result[1]


def test_conv_bresser_5in1(protocols: Protocols) -> None:
    good = "E7527FF78FF7EFF8FDD7BBCAFF18AD80087008100702284435000002"
    assert sdp.conv_bresser_5in1(protocols, good) == "AD8008700810070228443500"
    for bad, text in (
        ("E7527FF78FF7EFF7FDD7BBCAFF18AD80087008100702284435000002", "inverted data at pos"),
        ("E8837FFF1FFFEFEAFF6989FF07177C8000E000101500967600F80001", " != checksum"),
        ("E7527FF78FF7EFF8FDD7BBCAFF18AD800870081007022844350", "to short"),
    ):
        result = sdp.conv_bresser_5in1(protocols, bad)
        assert isinstance(result, tuple)
        assert text in result[1]


def test_conv_bresser_6in1(protocols: Protocols) -> None:
    good = "3BF120B00C1618FF77FF0458152293FFF06B0000"
    assert sdp.conv_bresser_6in1(protocols, good) == good
    for bad, text in (
        ("3AF120B00C1618FF77FF0458152293FFF06B0000", " != checksum"),
        ("FD0620A00C1618FF77FF0458152293FFF06B0000", " != 255"),
        ("E7527FF78FF7EFF8FDD7", "to short"),
    ):
        result = sdp.conv_bresser_6in1(protocols, bad)
        assert isinstance(result, tuple)
        assert text in result[1]


def test_mc_bit2_hideki(protocols: Protocols) -> None:
    bits = "101010001100001000110011101101010011101000111110000010100000011110000011"
    assert sdp.mc_bit2_hideki(protocols, "x", bits, "5012", len(bits)) == (1, "75EF46351DBE3F3E")
    bits = "010001100001000110011101101010011101000111110000010100000011110000011"
    assert sdp.mc_bit2_hideki(protocols, "x", bits, "5012", len(bits)) == (-1, None)
    bits = "10101000110000100011001110110101001110100011111000001"
    assert sdp.mc_bit2_hideki(protocols, "x", bits, "5012", len(bits)) == (-1, " message is to short")
    bits = "10101000111001001111010001011010111011011111010000001010111110010111010110010101011101100110"
    assert sdp.mc_bit2_hideki(protocols, "x", bits, "5012", len(bits)) == (1, "7536BA8A82BFC151AB6401")


def test_crc_matches_digest_crc() -> None:
    # CRC-16/XMODEM of "123456789" (catalogue value) and CRC-8 poly 0x31 of LaCrosse
    assert sdp.crc(b"123456789", 16, 0x1021) == 0x31C3
    assert sdp.crc(bytes.fromhex("9AA6362C"), 8, 0x31) == 0xC8


def test_extra_protocols_need_high_ids() -> None:
    protocols = Protocols()
    with pytest.raises(ValueError, match="from 1000 up"):
        protocols.merge({"999": {"id": "999", "name": "x"}})
    protocols.merge({"1999": {"id": "1999", "name": "own", "clockabs": 400, "sync": [1, -10]}})
    assert protocols.protocol_exists("1999")
