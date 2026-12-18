"""Compare this library with FHEM: decode the raw messages of an FHEM log again.

While FHEM still runs (``attr <sduino> verbose 4``), its log holds every raw
message (``Read, msg READredu: MS;...`` or ``Read, msg: MC;...``) followed by
what FHEM decoded from it::

    2026.12.18 10:00:00 4: sduino: Read, msg READredu: MS;P1=502;P2=-9212;...
    2026.12.18 10:00:00 4: sduino: Parse_MS, Decoded matched MS protocol id 0 dmsg s5C080EB2B000 length 36 RSSI = -54
    2026.12.18 10:00:01 4: sduino: Parse_MC, Found manchester protocol id 10 clock 427 RSSI = -60 -> OSV2o3

:func:`compare_fhem_log` decodes each raw message with :class:`SignalduinoParser`
and compares the result with FHEM's: protocol id and dmsg for MS, MU and MN,
the protocol id for MC (FHEM logs no dmsg for MC at verbose 4).

Perl: the log lines of ``SIGNALduino_Read``, ``SIGNALduino_Parse_MS``,
``SIGNALduino_Parse_MU``, ``SIGNALduino_Parse_MC`` and ``SIGNALduino_Parse_MN``
in 00_SIGNALduino.pm.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from .parser import SignalduinoParser
from .protocols import Protocols

_PREFIX = r"^(?:\S+ \S+ \d: )?(?P<io>[^:\s]+): "
_READ = re.compile(_PREFIX + r"Read, msg(?: READredu)?: (?P<rmsg>M[SUCNsuco];.*)$")
_DECODED = re.compile(
    _PREFIX + r"Parse_M[SUN], Decoded matched M[SUN] [Pp]rotocol id (?P<id>[\d.]+) dmsg[ =](?P<dmsg>\S+)"
)
_MC = re.compile(_PREFIX + r"Parse_MC, Found manchester protocol id (?P<id>[\d.]+) ")


@dataclass
class Difference:
    line: int  # line of the raw message in the log
    rmsg: str
    fhem: list[str]  # "id dmsg" (MC: "id")
    ours: list[str]


@dataclass
class Comparison:
    messages: int = 0  # raw messages in the log
    same: int = 0
    differences: list[Difference] = field(default_factory=list)


@dataclass
class _Pending:
    line: int
    rmsg: str
    fhem: list[str] = field(default_factory=list)


def compare_fhem_log(lines: Iterable[str], parser: SignalduinoParser | None = None) -> Comparison:
    """Decode the raw messages of an FHEM log and compare them with what FHEM decoded."""
    parser = parser or SignalduinoParser(Protocols())
    result = Comparison()
    pending: dict[str, _Pending] = {}  # per IO device: the last raw message

    def finish(item: _Pending) -> None:
        result.messages += 1
        manchester = item.rmsg[:2].upper() == "MC"
        ours = [
            msg.protocol_id if manchester else f"{msg.protocol_id} {msg.dmsg}" for msg in parser.parse_raw(item.rmsg)
        ]
        # MU messages may decode the same protocol more than once (maxMuMsgRepeat): compare the sets
        if sorted(set(ours)) == sorted(set(item.fhem)):
            result.same += 1
        else:
            result.differences.append(Difference(item.line, item.rmsg, item.fhem, ours))

    for number, raw in enumerate(lines, 1):
        text = raw.rstrip("\r\n")
        if match := _READ.match(text):
            io = match["io"]
            if io in pending:
                finish(pending.pop(io))
            pending[io] = _Pending(number, match["rmsg"].strip())
        elif match := _DECODED.match(text):
            if (item := pending.get(match["io"])) is not None:
                item.fhem.append(f"{match['id']} {match['dmsg']}")
        elif (match := _MC.match(text)) and (item := pending.get(match["io"])) is not None:
            item.fhem.append(match["id"])
    for item in pending.values():
        finish(item)
    return result
