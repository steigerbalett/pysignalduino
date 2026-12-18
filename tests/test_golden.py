"""Golden tests: raw firmware messages must give the dmsg that FHEM gives.

Same rules as FHEM's ``t/FHEM/00_SIGNALduino/08_DeviceData_rmsg.t``: the
protocol id under test is the only whitelisted id, ``maxMuMsgRepeat`` is 99,
the expected dmsg must be among the dispatched messages, and where
``dispatch_repeats`` is given the number of dispatches must be repeats + 1.
The device list of SIGNALduino_TOOL was recorded with different
``maxMuMsgRepeat`` settings, so only its dmsg is checked, not the repeats.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pysignalduino.parser import SignalduinoParser
from pysignalduino.protocols import Protocols

GOLDEN = Path(__file__).parent / "golden"

# Entries of SD_Device_ProtocolList.json that are older than the protocol
# definitions in Data.pm. RFFHEM's own testData has the current values.
KNOWN_STALE = {
    # LTECH: preamble is u31# now, the list still has the old P31# with inverted bits
    ("31", "P31#202272FF7FFFFF0080040028FA"): "list has old P31# preamble",
    ("31", "P31#202272FF7FFFFF00000400C4F6"): "list has old P31# preamble",
    ("31", "P31#202272FF7F0000FF80FF002AAF"): "list has old P31# preamble",
    # WH2: RFFHEM 14_SD_WS testData expects ...381E for this message
    ("64", "W64#FE97615C94381C"): "RFFHEM testData expects W64#FE97615C94381E",
    # MS messages listed under the MU ids, they belong to 127.1 / 128.1
    ("127", "P127#3603AA50"): "MS message belongs to id 127.1",
    ("128", "P128#8A7FF7"): "MS message belongs to id 128.1",
}

_PROTOCOLS = Protocols()


def _cases(path: Path) -> list[Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    sets = data["protocols"] if isinstance(data, dict) else data
    cases = []
    for set_no, test_set in enumerate(sets):
        pid = str(test_set["id"])
        if not _PROTOCOLS.protocol_exists(pid):
            continue
        for n, item in enumerate(test_set.get("data", [])):
            if not item.get("rmsg") or "dmsg" not in item:
                continue
            marks = []
            reason = KNOWN_STALE.get((pid, item["dmsg"])) if path.name == "SD_Device_ProtocolList.json" else None
            if reason:
                marks.append(pytest.mark.xfail(reason=reason, strict=True))
            cases.append(pytest.param(pid, item, id=f"{path.stem}-{set_no}-{pid}-{n}", marks=marks))
    return cases


RFFHEM_CASES = [c for f in sorted((GOLDEN / "rffhem").glob("*.json")) for c in _cases(f)]
LIST_CASES = _cases(GOLDEN / "SD_Device_ProtocolList.json")

_PARSERS: dict[str, SignalduinoParser] = {}


def _check(pid: str, item: dict[str, Any], *, check_repeats: bool) -> None:
    parser = _PARSERS.get(pid)
    if parser is None:
        parser = _PARSERS[pid] = SignalduinoParser(_PROTOCOLS, whitelist=pid, max_mu_msg_repeat=99)
    result = parser.parse_raw(item["rmsg"])
    dmsgs = [r.dmsg for r in result]
    assert item["dmsg"] in dmsgs
    assert all(r.protocol_id == pid for r in result)
    if check_repeats and item.get("dispatch_repeats") is not None:
        assert len(result) - 1 == int(item["dispatch_repeats"])


def test_case_counts() -> None:
    assert len(RFFHEM_CASES) >= 280
    assert len(LIST_CASES) >= 340


@pytest.mark.parametrize(("pid", "item"), RFFHEM_CASES)
def test_rffhem_testdata(pid: str, item: dict[str, Any]) -> None:
    _check(pid, item, check_repeats=True)


@pytest.mark.parametrize(("pid", "item"), LIST_CASES)
def test_protocol_list(pid: str, item: dict[str, Any]) -> None:
    _check(pid, item, check_repeats=False)
