"""CC1101 helpers; expected values from RFFHEM t/FHEM/00_SIGNALduino/02_*_Check*Response.t."""

from __future__ import annotations

import pytest

from pysignalduino import cc1101


def test_ccconf_ook() -> None:
    conf = cc1101.parse_ccconf("C0Dn11=10B07157C43023B900070018146C070091")
    assert conf.text == "Freq: 433.920 MHz, Bandwidth: 325 kHz, rAmpl: 42 dB, sens: 8 dB, DataRate: 5.60 kBaud"
    assert conf.text_ext == "Modulation: ASK/OOK"
    assert conf.frequency == 433.92
    assert conf.deviation is None


def test_ccconf_fsk() -> None:
    conf = cc1101.parse_ccconf("C0Dn11=10AA568AF80222F851070018166C434091")
    assert conf.text == "Freq: 433.300 MHz, Bandwidth: 203 kHz, rAmpl: 33 dB, sens: 8 dB, DataRate: 49.99 kBaud"
    assert conf.text_ext == "Modulation: 2-FSK, Syncmod: 16/16 sync word bits detected, Deviation: 57.13 kHz"


def test_ccconf_invalid() -> None:
    with pytest.raises(cc1101.CC1101Error, match="Only hexadecimal"):
        cc1101.parse_ccconf("C0Dn11=216%E857C43023B900070018146C040091")


def test_patable() -> None:
    assert cc1101.parse_patable("C3E = 00 84 00 00 00 00 00 00", 433.92) == (
        "C3E = 00 84 00 00 00 00 00 00 => 5_dBm",
        "5_dBm",
    )
    assert cc1101.parse_patable("C3E = 00 67 00 00 00 00 00 00", 868.3)[1] == "-5_dBm"
    assert cc1101.parse_patable("C3E = 00 84 00 00 00 00 00 00", 868.3) == ("C3E = 00 84 00 00 00 00 00 00", None)


def test_set_freq() -> None:
    commands, real = cc1101.set_freq(433.92)
    assert commands[:3] == ["W0F10", "W10b0", "W1171"]
    assert real == "433.920"
    assert commands[3:] == ["WS36", "WS3A", "WS34"]


def test_set_rampl_and_sens() -> None:
    assert cc1101.set_rampl(42)[0] == "W1D07"
    assert cc1101.set_rampl(25)[0] == "W1D00"
    assert cc1101.set_sens(8)[0] == "W1F91"
    with pytest.raises(cc1101.CC1101Error):
        cc1101.set_sens(20)


def test_bwidth() -> None:
    assert cc1101.calc_bwidth_reg("57", 325) == ("57", 325)
    assert cc1101.calc_bwidth_reg("57", 58) == ("f7", 58)


def test_registers() -> None:
    assert cc1101.set_registers(["0D21"])[0] == "W0F21"
    with pytest.raises(cc1101.CC1101Error, match="unknown register"):
        cc1101.set_registers(["4F00"])


def test_ccreg_status() -> None:
    assert "Chip CC1101" in cc1101.parse_ccreg("C31 = 14")
