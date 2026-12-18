#!/usr/bin/env python3
"""Copy the golden test data of FHEM SIGNALduino into tests/golden/.

Sources (both GPL-3.0, like this library):

* RFFHEM ``t/FHEM/<module>/testData.json``: the data FHEM's own test
  ``08_DeviceData_rmsg.t`` runs. All of it must pass.
* SIGNALduino_TOOL ``FHEM/lib/SD_Device_ProtocolList.json``: the big device
  list. Some entries are older than the protocol definitions; the test lists
  those as known differences.

The commit of each source is written to ``tests/golden/sources.json``, so a
later sync can tell what changed.

Usage::

    python tools/import_testdata.py --rffhem ../RFFHEM --sdtool ../SIGNALduino_TOOL
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "tests" / "golden"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _source(repo: Path, url: str) -> dict[str, str]:
    return {
        "repository": url,
        "commit": _git(repo, "rev-parse", "HEAD"),
        "date": _git(repo, "log", "-1", "--format=%cs"),
        "license": "GPL-3.0",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rffhem", type=Path, required=True, help="checkout of RFD-FHEM/RFFHEM")
    parser.add_argument("--sdtool", type=Path, required=True, help="checkout of RFD-FHEM/SIGNALduino_TOOL")
    args = parser.parse_args()

    target = GOLDEN / "rffhem"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    files = sorted((args.rffhem / "t" / "FHEM").glob("*/testData.json"))
    for src in files:
        json.loads(src.read_text(encoding="utf-8"))  # must parse
        shutil.copyfile(src, target / f"{src.parent.name}.json")

    plist = args.sdtool / "FHEM" / "lib" / "SD_Device_ProtocolList.json"
    json.loads(plist.read_text(encoding="utf-8"))
    shutil.copyfile(plist, GOLDEN / "SD_Device_ProtocolList.json")

    sources = {
        "rffhem": _source(args.rffhem, "https://github.com/RFD-FHEM/RFFHEM")
        | {"files": [f.parent.name for f in files]},
        "sdtool": _source(args.sdtool, "https://github.com/RFD-FHEM/SIGNALduino_TOOL"),
    }
    (GOLDEN / "sources.json").write_text(json.dumps(sources, indent=2) + "\n", encoding="utf-8")
    print(f"{len(files)} testData files + SD_Device_ProtocolList.json copied to {GOLDEN}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
