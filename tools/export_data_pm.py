#!/usr/bin/env python3
"""Export the SIGNALduino protocol table from RFFHEM to JSON.

Reads ``lib/FHEM/Devices/SIGNALduino/SD_Protocols/Data.pm`` of an RFFHEM
checkout and writes ``src/pysignalduino/protocols.json``.

The Perl file is a single hash literal. It is parsed here with a small
tokenizer instead of running Perl, so the export works without a Perl
installation and never executes code from the checkout.

Conversions:

* ``\\&FHEM::Devices::SIGNALduino::SD_Protocols::ConvLaCrosse`` becomes the
  string ``"ConvLaCrosse"`` (the Perl function name, see sd_protocols.py).
* ``qr/^9/`` becomes ``{"regex": "^9", "flags": ""}``.
* Numbers stay numbers, quoted values stay strings, exactly as in Perl.
* Example messages from the comments in front of each protocol are kept
  under ``"_examples"`` so that later tests can use them.

Usage::

    python tools/export_data_pm.py /path/to/RFFHEM [--output FILE]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

DATA_PM = Path("lib/FHEM/Devices/SIGNALduino/SD_Protocols/Data.pm")
DEFAULT_OUTPUT = Path(__file__).resolve().parent.parent / "src/pysignalduino/protocols.json"
CODE_PREFIX = "FHEM::Devices::SIGNALduino::SD_Protocols::"


class PerlSyntaxError(ValueError):
    """Raised when the Perl literal can not be parsed."""


class _Tokenizer:
    """Tokenizer for the subset of Perl used in Data.pm."""

    _number = re.compile(r"-?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?")
    _radix = re.compile(r"(-?)0([xXbB])([0-9a-fA-F_]+)")  # 0x1F, 0b0101 (WMBus.pm)
    _bareword = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
    _coderef = re.compile(r"\\&([A-Za-z_][A-Za-z0-9_:]*)")

    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    def error(self, message: str) -> PerlSyntaxError:
        line = self.text.count("\n", 0, self.pos) + 1
        return PerlSyntaxError(f"line {line}: {message}")

    def skip_space(self) -> None:
        text = self.text
        while self.pos < len(text):
            char = text[self.pos]
            if char.isspace():
                self.pos += 1
            elif char == "#":
                end = text.find("\n", self.pos)
                self.pos = len(text) if end == -1 else end + 1
            else:
                break

    def peek(self) -> str:
        self.skip_space()
        return self.text[self.pos : self.pos + 2]

    def expect(self, token: str) -> None:
        self.skip_space()
        if not self.text.startswith(token, self.pos):
            raise self.error(f"expected {token!r}, got {self.text[self.pos : self.pos + 20]!r}")
        self.pos += len(token)

    def accept(self, token: str) -> bool:
        self.skip_space()
        if self.text.startswith(token, self.pos):
            self.pos += len(token)
            return True
        return False

    def string(self) -> str:
        quote = self.text[self.pos]
        self.pos += 1
        out: list[str] = []
        while True:
            if self.pos >= len(self.text):
                raise self.error("unterminated string")
            char = self.text[self.pos]
            if char == "\\" and self.pos + 1 < len(self.text):
                nxt = self.text[self.pos + 1]
                if quote == "'":
                    # In single quotes only \\ and \' are escapes.
                    out.append(nxt if nxt in "\\'" else "\\" + nxt)
                else:
                    out.append({"n": "\n", "t": "\t", "\\": "\\", '"': '"', "$": "$", "@": "@"}.get(nxt, "\\" + nxt))
                self.pos += 2
                continue
            if char == quote:
                self.pos += 1
                return "".join(out)
            if quote == '"' and char in "$@":
                raise self.error("interpolation in double quoted string is not supported")
            out.append(char)
            self.pos += 1

    def regex(self) -> dict[str, str]:
        # qr/.../flags, the delimiter is the character after qr
        self.pos += 2
        delim = self.text[self.pos]
        closing = {"(": ")", "{": "}", "[": "]", "<": ">"}.get(delim, delim)
        self.pos += 1
        start = self.pos
        while True:
            if self.pos >= len(self.text):
                raise self.error("unterminated regex")
            char = self.text[self.pos]
            if char == "\\":
                self.pos += 2
                continue
            if char == closing:
                break
            self.pos += 1
        pattern = self.text[start : self.pos]
        self.pos += 1
        flags_match = re.compile(r"[msixpn]*").match(self.text, self.pos)
        flags = flags_match.group(0) if flags_match else ""
        self.pos += len(flags)
        return {"regex": pattern, "flags": flags}

    def value(self) -> Any:
        self.skip_space()
        text = self.text
        char = text[self.pos]
        if char in "'\"":
            return self.string()
        if char == "[":
            self.pos += 1
            items: list[Any] = []
            while not self.accept("]"):
                items.append(self.value())
                if not self.accept(","):
                    self.expect("]")
                    break
            return items
        if char == "{":
            return self.hash("{", "}")
        if text.startswith("qr", self.pos) and not text[self.pos + 2].isalnum():
            return self.regex()
        match = self._coderef.match(text, self.pos)
        if match:
            self.pos = match.end()
            name = match.group(1)
            return name.removeprefix(CODE_PREFIX)
        match = self._radix.match(text, self.pos)
        if match:
            self.pos = match.end()
            return self._radix_value(match)
        match = self._number.match(text, self.pos)
        if match:
            self.pos = match.end()
            literal = match.group(0)
            return float(literal) if any(c in literal for c in ".eE") else int(literal)
        match = self._bareword.match(text, self.pos)
        if match and match.group(0) == "undef":
            self.pos = match.end()
            return None
        raise self.error(f"unexpected value {text[self.pos : self.pos + 30]!r}")

    @staticmethod
    def _radix_value(match: re.Match[str]) -> int:
        base = 16 if match.group(2) in "xX" else 2
        value = int(match.group(3).replace("_", ""), base)
        return -value if match.group(1) else value

    def key(self) -> str:
        self.skip_space()
        char = self.text[self.pos]
        if char in "'\"":
            return self.string()
        match = self._radix.match(self.text, self.pos) or re.compile(r"\d+\b").match(self.text, self.pos)
        if match:  # a number as key: Perl keeps its decimal text
            self.pos = match.end()
            return str(self._radix_value(match) if match.re is self._radix else int(match.group(0)))
        match = self._bareword.match(self.text, self.pos)
        if not match:
            raise self.error(f"expected hash key, got {self.text[self.pos : self.pos + 20]!r}")
        self.pos = match.end()
        return match.group(0)

    def hash(self, opening: str, closing: str) -> dict[str, Any]:
        self.expect(opening)
        result: dict[str, Any] = {}
        while not self.accept(closing):
            key = self.key()
            self.expect("=>")
            value = self.value()
            if key in result and result[key] != value:
                raise self.error(f"duplicate key {key!r} with different values")
            result[key] = value  # as in Perl, a repeated key keeps the last value
            if not self.accept(","):
                self.expect(closing)
                break
        return result


def parse_data_pm(text: str) -> tuple[str, dict[str, dict[str, Any]]]:
    """Return the protocol version and the protocol hash of Data.pm."""
    version_match = re.search(r"our\s+\$VERSION\s*=\s*'([^']+)'", text)
    if not version_match:
        raise PerlSyntaxError("VERSION not found")
    start = re.search(r"our\s+%protocols\s*=\s*", text)
    if not start:
        raise PerlSyntaxError("%protocols not found")
    tokenizer = _Tokenizer(text)
    tokenizer.pos = start.end()
    protocols = tokenizer.hash("(", ")")
    tokenizer.expect(";")
    for pid, proto in protocols.items():
        if not isinstance(proto, dict):
            raise PerlSyntaxError(f"protocol {pid} is not a hash")
    return version_match.group(1), protocols


_MSG_IN_COMMENT = re.compile(r"(M[SUCcN];[^\s#]*;)")
_ID_LINE = re.compile(r'^\s*"(\d+(?:\.\d+)?)"\s*=>')


def collect_examples(text: str) -> dict[str, list[dict[str, str]]]:
    """Collect raw messages from the comments of each protocol block."""
    examples: dict[str, list[dict[str, str]]] = {}
    current: str | None = None
    body = text[text.index("our %protocols") :]
    for line in body.splitlines():
        id_match = _ID_LINE.match(line)
        if id_match:
            current = id_match.group(1)
        if current is None or "#" not in line:
            continue
        comment = line[line.index("#") + 1 :].strip()
        for msg in _MSG_IN_COMMENT.findall(comment):
            note = comment.split(msg)[0].strip(" |:-")
            examples.setdefault(current, []).append({"rmsg": msg, "comment": note})
    return examples


def git_commit(repo: Path) -> tuple[str, str]:
    """Return commit hash and commit date of the checkout, or unknown."""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "log", "-1", "--format=%H %cs"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.split()
        return out[0], out[1]
    except (OSError, subprocess.CalledProcessError, IndexError):
        return "unknown", "unknown"


def export(repo: Path) -> dict[str, Any]:
    text = (repo / DATA_PM).read_text(encoding="utf-8", errors="surrogateescape")
    version, protocols = parse_data_pm(text)
    examples = collect_examples(text)
    for pid, items in examples.items():
        if pid in protocols:
            protocols[pid]["_examples"] = items
    commit, date = git_commit(repo)
    return {
        "source": {
            "repository": "https://github.com/RFD-FHEM/RFFHEM",
            "file": str(DATA_PM),
            "commit": commit,
            "date": date,
            "license": "GPL-3.0",
        },
        "version": version,
        "protocols": dict(sorted(protocols.items(), key=lambda item: float(item[0]))),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("rffhem", type=Path, help="path of an RFFHEM checkout")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true", help="fail if the output file would change")
    args = parser.parse_args(argv)

    data = export(args.rffhem)
    rendered = json.dumps(data, indent=1, ensure_ascii=False, sort_keys=False) + "\n"
    if args.check:
        current = args.output.read_text(encoding="utf-8") if args.output.exists() else ""
        if current != rendered:
            print(f"{args.output} is not up to date", file=sys.stderr)
            return 1
        return 0
    args.output.write_text(rendered, encoding="utf-8")
    print(f"{len(data['protocols'])} protocols from {data['source']['commit'][:7]} written to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
