"""UPSTREAM.md lists every ported client module, with a file that exists."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

from pysignalduino import devices

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("upstream_status", ROOT / "tools" / "upstream_status.py")
assert _spec and _spec.loader
upstream_status = importlib.util.module_from_spec(_spec)
sys.modules["upstream_status"] = upstream_status
_spec.loader.exec_module(upstream_status)


def test_every_module_is_tracked() -> None:
    entries = [*upstream_status.read_table(), *upstream_status.read_table(name="fhem")]
    entries += upstream_status.read_table(name="keeloq")
    own = (
        (ROOT / "UPSTREAM.md")
        .read_text(encoding="utf-8")
        .split("<!-- own-table: start -->")[1]
        .split("<!-- own-table: end -->")[0]
    )
    tracked = " ".join(e.python for e in entries) + own
    for module in devices.modules():
        assert f"devices/{module.lower()}.py" in tracked or f".py ({module})" in own, module
    for path in re.findall(r"src/\S+\.(?:py|json)", own):
        assert (ROOT / path).exists(), path
    for entry in entries:
        for path in re.findall(r"src/\S+\.(?:py|json)|tests/\S+/", entry.python):
            assert (ROOT / path).exists(), path
