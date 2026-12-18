#!/usr/bin/env python3
"""Export the data tables of FHEM client modules to JSON (no Perl needed).

Some modules keep their device list in one hash literal, e.g. ``%models`` of
14_SD_UT.pm. Like ``export_data_pm.py`` this parses the literal instead of
running Perl and writes ``src/pysignalduino/devices/data/<module>.json``,
so an upstream change of the table is taken over by running this again.

Usage::

    python tools/export_module_data.py /path/to/RFFHEM
"""

from __future__ import annotations

import argparse
import json
import re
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("repo", type=Path)
    args = parser.parse_args(argv)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for name in TABLES:
        out = OUTPUT / f"{name}.json"
        out.write_text(json.dumps(export(args.repo, name), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"{out.relative_to(OUTPUT.parent.parent.parent.parent)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
