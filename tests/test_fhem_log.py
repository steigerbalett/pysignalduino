"""compare_fhem_log: FHEM's verbose 4 log decoded again."""

from __future__ import annotations

from pathlib import Path

from pysignalduino.cli import main
from pysignalduino.fhem_log import compare_fhem_log

MS = "MS;P1=-7949;P2=492;P3=-1978;P4=-3970;D=21232423232424242423232323232324242423232323232424;CP=2;SP=1;R=245;O;"
MC = "MC;LL=-997;LH=967;SL=-506;SH=460;D=AAAAAAAA66959A6555655AA55556A9955565A5566AA56A96;C=488;L=192;"
LOG = f"""2026.12.18 10:00:00 4: sduino: Read, msg READredu: {MS}
2026.12.18 10:00:00 4: sduino: Parse_MS, Decoded matched MS protocol id 0 dmsg s4F038300 length 32 RSSI = -51.5
2026.12.18 10:00:00 4: sduino: Parse_MS, Decoded matched MS protocol id 0.5 dmsg s4F038300 length 32 RSSI = -51.5
2026.12.18 10:00:01 4: sduino2: Read, msg: {MC}
2026.12.18 10:00:01 3: sduino: something else
2026.12.18 10:00:01 4: sduino2: Parse_MC, Found manchester protocol id 10 clock 488 -> OSV2o3
2026.12.18 10:00:02 4: sduino: Read, msg READredu: {MS}
2026.12.18 10:00:02 4: sduino: Parse_MS, Decoded matched MS protocol id 0 dmsg s4F038301 length 32 RSSI = -51.5
"""


def test_compare_fhem_log() -> None:
    result = compare_fhem_log(LOG.splitlines())
    assert result.messages == 3
    assert result.same == 2
    [diff] = result.differences
    assert diff.line == 7
    assert diff.fhem == ["0 s4F038301"]
    assert diff.ours == ["0 s4F038300", "0.5 s4F038300"]


def test_cli(tmp_path: Path, capsys: object) -> None:
    log = tmp_path / "fhem.log"
    log.write_text(LOG)
    assert main(["compare-fhem-log", str(log)]) == 1
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "3 messages, 2 the same, 1 different" in out
    assert "line 7" in out
