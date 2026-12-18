"""Phase 7: take over devices from FHEM (fhem.cfg + statefile)."""

from __future__ import annotations

from pathlib import Path

from pysignalduino import cli
from pysignalduino.fhem_import import parse_cfg, parse_statefile, read_fhem

CFG = r"""
attr global statefile ./log/fhem.save
define sduino SIGNALduino 192.168.1.50:23
attr sduino whitelist_IDs 0,3,43
define WZ_Rollo SOMFY 8AE785 A0 0010
attr WZ_Rollo room Wohnzimmer,Rollos
attr WZ_Rollo alias Rollladen Wohnzimmer
attr WZ_Rollo drive-down-time-to-100 20
attr WZ_Rollo IODev sduino
attr WZ_Rollo devStateIcon open:fts_shutter_10 closed:fts_shutter_100
define Steckdose IT F0FFFFFF0F 0F F0
attr Steckdose room Kueche
define Aussen SD_WS07 SD_WS07_TH_1
attr Aussen room Garten
define Thermo FHT 1740
define Kaputt IT F0
define Wohnzimmer_Notify notify WZ_Rollo:.* {\
  Log 1, "moved";;\
}
define Doppelt IT F0FFFFFF0F 0F F0
define Unbekannt SD_UT_Something XYZ
define RolloSchlafen SD_Keeloq FA6000
attr RolloSchlafen MasterLSB 0x12345678
"""

STATE = """#Wed Dec 18 10:00:00 2026
setstate WZ_Rollo closed
setstate WZ_Rollo 2026-12-17 21:00:00 enc_key A7
setstate WZ_Rollo 2026-12-17 21:00:00 rolling_code 01A3
setstate WZ_Rollo 2026-12-17 21:00:00 state closed
setstate Aussen 2026-12-18 09:59:00 temperature 3.4
setstate RolloSchlafen 2026-12-17 20:00:00 counter_send 517
"""


def test_parse_cfg_joins_lines_and_splits_commands() -> None:
    found = parse_cfg(CFG)
    assert found["Wohnzimmer_Notify"].module == "notify"
    assert found["WZ_Rollo"].attributes["room"] == "Wohnzimmer,Rollos"
    assert found["sduino"].attributes["whitelist_IDs"] == "0,3,43"


def test_parse_statefile() -> None:
    readings = parse_statefile(STATE)
    assert readings["WZ_Rollo"]["rolling_code"][0] == "01A3"
    assert "WZ_Rollo" in readings and len(readings["WZ_Rollo"]) == 3  # setstate <name> <STATE> is skipped


def test_read_fhem() -> None:
    result = read_fhem(CFG, STATE)
    by_name = {d.name: d for d in result.devices}
    somfy = by_name["WZ_Rollo"]
    assert somfy.device_id == "SOMFY_8AE785"
    assert somfy.definition == "8AE785 A0 0010"
    assert somfy.room == "Wohnzimmer"
    assert somfy.alias == "Rollladen Wohnzimmer"
    assert somfy.io_device == "sduino"
    assert somfy.attributes == {"drive-down-time-to-100": "20"}
    assert somfy.readings["rolling_code"][0] == "01A3"
    assert somfy.model == "somfyshutter"
    assert by_name["Steckdose"].device_id == "IT_F0FFFFFF0F"
    assert by_name["Aussen"].device_id == "SD_WS07_TH_1"
    assert by_name["Thermo"].device_id == "FHT_1740"
    assert by_name["RolloSchlafen"].readings["counter_send"][0] == "517"
    assert by_name["RolloSchlafen"].attributes["MasterLSB"] == "0x12345678"
    assert [r.name for r in result.radios] == ["sduino"]
    assert "Doppelt" not in by_name
    assert any("Doppelt" in e and "Steckdose" in e for e in result.errors)
    assert any(e.startswith("Kaputt") for e in result.errors)
    assert "Wohnzimmer_Notify" not in by_name


def test_cli(tmp_path: Path, capsys: object) -> None:
    cfg = tmp_path / "fhem.cfg"
    cfg.write_text(CFG, encoding="utf-8")
    state = tmp_path / "fhem.save"
    state.write_text(STATE, encoding="utf-8")
    assert cli.main(["fhem-import", str(cfg), str(state)]) == 0
