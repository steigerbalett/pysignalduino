"""sendMsg; expected commands from RFFHEM t/FHEM/00_SIGNALduino/01_SIGNALduino_Set_sendMsg.t."""

from __future__ import annotations

import pytest

from pysignalduino.protocols import Protocols
from pysignalduino.send import SendError, XmitLimit, build_send_msg, fs20_fht_to_send_msg

PROTOCOLS = Protocols()


@pytest.mark.parametrize(
    ("message", "cc1101", "expected"),
    [
        ("P0#0101#R3#C500", False, "SR;R=3;P0=500;P1=-8000;P2=-3500;P3=-1500;D=0103020302;"),
        ("P17#0101#R3#C500", False, "SR;R=3;P0=500;P1=-5000;P2=-2500;P3=-500;P4=-20000;D=01030202030302020304;"),
        ("P29#0xF7E#R4", False, "SR;R=4;P0=-8225;P1=235;P2=-470;P3=-235;P4=470;D=01212121213421212121212134;"),
        (
            "P43#0101#R3#C500",
            True,
            "SC;R=3;SR;P0=-2560;P1=2560;P3=-640;D=10101010101010113;SM;C=895;D=0101;F=10AB85550A;",
        ),
        (
            "P43#0101#R3#C500#F10AB855530",
            False,
            "SC;R=3;SR;P0=-2560;P1=2560;P3=-640;D=10101010101010113;SM;C=895;D=0101;",
        ),
        (
            "P43#0101#R3#C500#F10AB855530",
            True,
            "SC;R=3;SR;P0=-2560;P1=2560;P3=-640;D=10101010101010113;SM;C=895;D=0101;F=10AB855530;",
        ),
        (
            "P3#is11111F0FF0F0#R6#F10b025",
            True,
            "SR;R=6;P0=250;P1=-7750;P2=750;P3=-250;P4=-750;D=01232323232323232323230423040404230423040404230404;F=10b025;",
        ),
        ("P112#08C114844#R1", True, "SN;R=1;D=08C114844;"),
    ],
)
def test_build_send_msg(message: str, cc1101: bool, expected: str) -> None:
    assert build_send_msg(PROTOCOLS, message, cc1101_available=cc1101) == expected


def test_unknown_protocol() -> None:
    with pytest.raises(SendError):
        build_send_msg(PROTOCOLS, "P109990#0101#R3#C500")


def test_fs20() -> None:
    msg = fs20_fht_to_send_msg("0101011234001100")
    assert msg is not None
    assert msg.startswith("P74#0000000000001")
    assert msg.endswith("0P#R3")


def test_xmit_limit() -> None:
    now = [1000.0]
    limit = XmitLimit(clock=lambda: now[0])
    assert not limit.check("WS34")
    for _ in range(164):
        assert not limit.check("SR;R=1;P0=1;D=0;")
    assert limit.check("SR;R=1;P0=1;D=0;")
    now[0] += 3601
    assert not limit.check("SR;R=1;P0=1;D=0;")
