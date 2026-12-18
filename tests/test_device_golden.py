"""Golden tests for the client modules: dmsg -> readings, as FHEM gives them.

Same rules as RFFHEM's ``Test2::SIGNALduino::RDmsg::checkDmsgParseFn``: the
device of ``internals.DEF`` is defined fresh for each test, the test's
``setreadings`` and ``attributes`` are applied, then the dmsg is parsed.
``returns.ParseFn == ""`` means the module must drop the message; else every
expected reading must have the expected text. The device list of
SIGNALduino_TOOL has the attributes on the item, not on a test.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pysignalduino import devices
from pysignalduino.devices import DeviceContext, pstr
from pysignalduino.parser import DecodedMessage

GOLDEN = Path(__file__).parent / "golden"
NOW = 1_800_000_000.0

# Cases where the recorded readings are not what the current FHEM module gives.
KNOWN_DIFFERENT: dict[tuple[str, str, str], str] = {
    ("SD_Device_ProtocolList", "64", "W64#FE97615C94381C"): "stale dmsg, RFFHEM testData has ...381E",
    ("SD_Device_ProtocolList", "125", "W125#300292373CDA116C000200"): "type text of an older SD_WS version",
    ("SD_Device_ProtocolList", "125", "W125#300282623704516C000200"): "type text of an older SD_WS version",
    ("SD_Device_ProtocolList", "0.5", "s6AB20000"): "the CUL_TCM97001_Unknown collector device is not ported",
    **{
        ("SD_Device_ProtocolList", "3", dmsg): "needs attribute userV1setCodes (the comment says so), not in the item"
        for dmsg in ("i69E492", "i69E498", "i69E494")
    },
    ("SD_Device_ProtocolList", "62", "i415703"): "needs attribute userV1setCodes on:01 (the comment says so)",
    **{
        ("SD_Device_ProtocolList", pid, dmsg): "Siro is an own implementation (98_Siro.pm has no license), own readings"
        for pid, dmsg in (("72", "P72#5B41708154"), ("72.1", "P72#5B4170811E"))
    },
    **{
        ("SD_Device_ProtocolList", "88", dmsg): "older SD_Keeloq: user_modus/user_info also for enjoy_motors_HS"
        for dmsg in ("P88#31EB8B8A008B48058", "P88#54F58AA3008B48038", "P88#CBDA84D2008B48018")
    },
}


def _tests(path: Path) -> list[Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    sets = data["protocols"] if isinstance(data, dict) else data
    ported = set(devices.modules())
    cases = []
    for set_no, test_set in enumerate(sets):
        module = test_set.get("module")
        if module not in ported:
            continue
        pid = str(test_set["id"])
        for n, item in enumerate(test_set.get("data", [])):
            if "dmsg" not in item or not item.get("internals", {}).get("DEF"):
                continue
            tests = item.get("tests") or [{"comment": "list", "attributes": item.get("attributes", {})}]
            for t_no, test in enumerate(tests):
                marks = []
                reason = KNOWN_DIFFERENT.get((path.stem, pid, item["dmsg"]))
                if reason:
                    marks.append(pytest.mark.xfail(reason=reason, strict=True))
                cases.append(
                    pytest.param(
                        module, pid, item, test, id=f"{path.stem}-{module}-{pid}-{set_no}.{n}.{t_no}", marks=marks
                    )
                )
    return cases


CASES = [c for f in sorted((GOLDEN / "rffhem").glob("*.json")) for c in _tests(f)] + _tests(
    GOLDEN / "SD_Device_ProtocolList.json"
)


@pytest.mark.parametrize(("module", "pid", "item", "test"), CASES)
def test_parse(module: str, pid: str, item: dict[str, Any], test: dict[str, Any]) -> None:
    internals = {**item.get("internals", {}), **test.get("internals", {})}
    readings = {**item.get("readings", {}), **test.get("readings", {})}
    expect_drop = test.get("returns", {}).get("ParseFn") == ""

    ctx = DeviceContext(clock=lambda: NOW)
    record = devices.define(ctx, module, internals["DEF"])
    record.attributes.update(test.get("attributes", {}))
    device_id = record.device_id
    for name, value in test.get("setreadings", {}).items():
        record.readings[name] = devices.Reading(value, NOW)

    msg = DecodedMessage(pid, item["dmsg"], item.get("rmsg", ""), "MS", -70.0, None, module)
    assert devices.client_module(item["dmsg"]) == module
    found = devices.decode(msg, ctx)

    if expect_drop:
        assert all(d.device_id != device_id for d in found)
        return
    assert device_id in [d.device_id for d in found], found
    got = {name: pstr(r.value) for name, r in ctx.devices[device_id].readings.items()}
    expected = {name: str(value) for name, value in readings.items()}
    assert {k: got.get(k) for k in expected} == expected
