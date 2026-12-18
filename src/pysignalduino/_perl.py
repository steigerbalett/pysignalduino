"""Helpers that reproduce Perl behaviour the ported code relies on.

The decoders are line by line ports of Perl code. Perl converts between
strings and numbers on the fly, ``oct("0b...")`` and ``hex()`` ignore
invalid trailing characters, and array slices past the end yield ``undef``.
These helpers keep those semantics in one place, so the ported functions can
stay close to the Perl source.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_NUMERIC_PREFIX = re.compile(r"\s*([-+]?(?:\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?))")


def num(value: object) -> float | int:
    """Return the numeric value Perl would use for ``value``.

    ``undef`` (None) is 0, numbers stay as they are, strings use their
    leading numeric part ("24" -> 24, "1.5x" -> 1.5, "abc" -> 0).
    """
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int | float):
        return value
    match = _NUMERIC_PREFIX.match(str(value))
    if not match:
        return 0
    literal = match.group(1)
    if any(char in literal for char in ".eE"):
        return float(literal)
    return int(literal)


def oct_bin(bits: str) -> int:
    """Perl ``oct("0b$bits")``: binary digits up to the first other character."""
    value = 0
    for char in bits:
        if char == "_":
            continue
        if char not in "01":
            break
        value = (value << 1) | (char == "1")
    return value


def hex_(text: str) -> int:
    """Perl ``hex($text)``: hex digits up to the first other character."""
    text = text.removeprefix("0x").removeprefix("0X")
    value = 0
    for char in text:
        if char == "_":
            continue
        digit = int(char, 16) if char in "0123456789abcdefABCDEF" else -1
        if digit < 0:
            break
        value = value * 16 + digit
    return value


def round_str(number: float, decimals: int) -> str:
    """FHEM::Core::Utils::Math::round: ``sprintf("%.${decimals}f", $number)``."""
    return f"{number:.{decimals}f}"


def round_num(number: float, decimals: int) -> float:
    """Numeric value of :func:`round_str`, as Perl uses it in comparisons."""
    return float(round_str(number, decimals))


def substr(text: str, offset: int, length: int | None = None) -> str:
    """Perl ``substr`` for reading, including negative offsets and lengths."""
    size = len(text)
    if offset < 0:
        offset = max(size + offset, 0)
    if offset > size:
        return ""
    if length is None:
        return text[offset:]
    if length < 0:
        end = size + length
        return text[offset:end] if end > offset else ""
    return text[offset : offset + length]


def index(text: str, needle: str, position: int = 0) -> int:
    """Perl ``index``; a negative position counts as 0."""
    return text.find(needle, max(position, 0))


def aslice(values: Sequence[str], first: int, last: int) -> list[str | None]:
    """Perl array slice ``@a[$first .. $last]``; missing elements are undef."""
    return [values[i] if 0 <= i < len(values) else None for i in range(first, last + 1)]


def join(values: Sequence[str | int | None]) -> str:
    """Perl ``join('', ...)`` where undef elements become empty strings."""
    return "".join("" if value is None else str(value) for value in values)


def binstr(number: int, width: int) -> str:
    """``sprintf("%0${width}b", $number)``."""
    return format(number, f"0{width}b")


def true(value: object) -> bool:
    """Perl truth: undef, 0, "" and "0" are false; "0.0" and "00" are true."""
    if value is None:
        return False
    if isinstance(value, str):
        return value not in ("", "0")
    return bool(value)


def oct_(text: str) -> int:
    """Perl ``oct``: ``0b..`` binary, ``0x..`` hex, ``0o``/else octal; stops at the first bad digit (0 if none)."""
    text = text.strip().replace("_", "")
    lower = text.lower()
    if lower.startswith(("0b", "b")):
        digits, base = lower.split("b", 1)[1], 2
    elif lower.startswith(("0x", "x")):
        digits, base = lower.split("x", 1)[1], 16
    else:
        digits, base = lower.removeprefix("0o"), 8
    valid = "0123456789abcdef"[:base]
    end = 0
    while end < len(digits) and digits[end] in valid:
        end += 1
    return int(digits[:end], base) if end else 0


def bin_str(hex_text: str) -> str:
    """``unpack("B*", pack("H*", $hex))``: every hex digit as 4 bits."""
    return "".join(format(int(c, 16), "04b") for c in hex_text)
