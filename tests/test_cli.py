from __future__ import annotations

import pytest

from pysignalduino.cli import main


def test_decode(capsys: pytest.CaptureFixture[str]) -> None:
    rmsg = "MS;P2=463;P3=-1957;P5=-3906;P6=-9157;D=26232523252525232323232323252323232323232325252523252325252323252325232525;CP=2;SP=6;R=75;"
    assert main(["decode", "--whitelist", "0.3", rmsg]) == 0
    assert "s5C080EB2B000" in capsys.readouterr().out


def test_decode_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["decode", "MS;P0=100;P1=-200;P2=300;D=0101010101;CP=0;SP=1;"]) == 1
    assert "no protocol" in capsys.readouterr().out
