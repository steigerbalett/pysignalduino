#!/usr/bin/env python3
"""Export the data tables of FHEM client modules to JSON (no Perl needed).

Some modules keep their device list in one hash literal, e.g. ``%models`` of
14_SD_UT.pm. Like ``export_data_pm.py`` this parses the literal instead of
running Perl and writes ``src/pysignalduino/devices/data/<module>.json``,
so an upstream change of the table is taken over by running this again.

Usage::

    python tools/export_module_data.py /path/to/RFFHEM [--fhem /path/to/fhem-mirror]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from export_data_pm import PerlSyntaxError, _Tokenizer, git_commit

OUTPUT = Path(__file__).resolve().parent.parent / "src/pysignalduino/devices/data"

# output name -> (file in the checkout, hash variable)
TABLES: dict[str, tuple[str, str]] = {
    "sd_ut_models": ("FHEM/14_SD_UT.pm", "models"),
}
# the same from fhem-mirror (--fhem): output name -> (file, [hash variables])
FHEM_TABLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "wmbus_tables": (
        "fhem/FHEM/WMBus.pm",
        (
            "TimeSpec", "VIFInfo", "VIFInfo_FD", "VIFInfo_FB", "VIFInfo_other", "VIFInfo_ESY", "VIFInfo_ESY2",
            "VIFInfo_KAM", "VIFInfo_KAM2", "validDeviceTypes", "validStates", "encryptionModes", "functionFieldTypes",
        ),
    ),
}  # fmt: skip


def parse_hash(text: str, variable: str) -> dict[str, Any]:
    start = re.search(rf"(?:my|our)\s+%{variable}\s*=\s*", text)
    if not start:
        raise PerlSyntaxError(f"%{variable} not found")
    tokenizer = _Tokenizer(text)
    tokenizer.pos = start.end()
    return tokenizer.hash("(", ")")


def export(repo: Path, name: str) -> dict[str, Any]:
    path, variable = TABLES[name]
    text = (repo / path).read_text(encoding="utf-8", errors="replace")
    commit, date = git_commit(repo)
    return {
        "source": {"file": path, "variable": variable, "commit": commit, "date": date},
        "data": parse_hash(text, variable),
    }


def export_fhem(repo: Path, name: str) -> dict[str, Any]:
    path, variables = FHEM_TABLES[name]
    file = repo / path
    if file.exists():
        text = file.read_text(encoding="utf-8", errors="replace")
    else:  # a --no-checkout clone (CI): read the file from HEAD
        blob = subprocess.run(["git", "-C", str(repo), "show", f"HEAD:{path}"], capture_output=True, check=True)
        text = blob.stdout.decode("utf-8", errors="replace")
    commit, date = git_commit(repo)
    return {
        "source": {"file": path, "variables": list(variables), "commit": commit, "date": date},
        "data": {variable: parse_hash(text, variable) for variable in variables},
    }


def _write(name: str, data: dict[str, Any]) -> None:
    out = OUTPUT / f"{name}.json"
    out.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{out.relative_to(OUTPUT.parent.parent.parent.parent)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("repo", type=Path, nargs="?", help="RFFHEM checkout")
    parser.add_argument("--fhem", type=Path, help="fhem-mirror checkout (WMBus.pm tables)")
    args = parser.parse_args(argv)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if args.repo:
        for name in TABLES:
            _write(name, export(args.repo, name))
    if args.fhem:
        for name in FHEM_TABLES:
            _write(name, export_fhem(args.fhem, name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
