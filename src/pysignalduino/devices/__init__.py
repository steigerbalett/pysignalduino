"""Device modules: dmsg -> device and its values.

FHEM hands every dmsg to a client module (SD_WS, CUL_TCM97001, OREGON, ...),
chosen by the ``clientmodule`` of the protocol. Each ported client module
registers a decoder here with :func:`register`. A decoder returns one
:class:`DeviceMessage` per device it found in the dmsg, or nothing when the
module drops the message (bad checksum, value out of range, ...).

FHEM modules keep state in the device: readings of the last message (for the
``max-deviation-*`` checks, counters, rain totals), attributes (``model``,
``offset-temp``, ...) and internals. Here that state lives in a
:class:`DeviceContext` that the caller owns and keeps between messages.

Where FHEM answers ``UNDEFINED ...`` for a device it does not know yet and
autocreate then defines it, the decoders define the device in the context at
once and decode the message, as FHEM does on the message after autocreate.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..parser import DecodedMessage
from ._context import DeviceContext, DeviceRecord, Reading, pstr

__all__ = [
    "DeviceContext",
    "DeviceMessage",
    "DeviceRecord",
    "Reading",
    "Value",
    "autocreate_threshold",
    "client_module",
    "decode",
    "define_params",
    "modules",
    "pstr",
    "register",
    "run_timers",
]


@dataclass(frozen=True)
class Value:
    """One reading. ``name`` follows the FHEM reading (temperature, humidity, batteryState, state, ...)."""

    name: str
    value: Any
    unit: str | None = None


@dataclass(frozen=True)
class DeviceMessage:
    """What a client module made of one dmsg.

    ``device_id`` is FHEM's DEF of the device (for example ``SD_WS_33_T_1``),
    so devices of an FHEM installation can be taken over one to one.
    """

    device_id: str
    module: str
    model: str
    protocol_id: str
    values: tuple[Value, ...] = field(default_factory=tuple)
    dmsg: str = ""
    rssi: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {value.name: value.value for value in self.values}


# A decoder returns its devices, [] when it drops the message, or None for
# FHEM's "NEXT" (let the next client module try).
Decoder = Callable[[DecodedMessage, DeviceContext], list[DeviceMessage] | None]

# Perl: SD_Clients $clientlist (the order FHEM's Dispatch tries the modules)
CLIENT_ORDER = (
    "CUL_EM", "CUL_FHTTK", "CUL_TCM97001", "CUL_TX", "CUL_WS", "Dooya", "FHT", "FLAMINGO", "FS10", "FS20",
    "Fernotron", "Hideki", "IT", "KOPP_FC", "LaCrosse", "OREGON", "PCA301", "RFXX10REC", "Revolt", "SD_AS",
    "SD_Rojaflex", "SD_BELL", "SD_GT", "SD_Keeloq", "SD_RSL", "SD_UT", "SD_WS07", "SD_WS09", "SD_WS",
    "SD_WS_Maverick", "SOMFY", "Siro", "SIGNALduino_un",
)  # fmt: skip

# Perl: SD_Matchlist, the Match of the client modules that are not ported yet
MATCHLIST = {
    "IT": r"^i......",
    "CUL_TCM97001": r"^s[A-Fa-f0-9]+",
    "SD_RSL": r"^P1#[A-Fa-f0-9]{8}",
    "CUL_TX": r"^TX..........",
    "SD_AS": r"^P2#[A-Fa-f0-9]{7,8}",
    "OREGON": r"^(3[8-9A-F]|[4-6][0-9A-F]|7[0-8]).*",
    "Hideki": r"^P12#75[A-F0-9]+",
    "CUL_FHTTK": r"^T[A-F0-9]{8}",
    "SD_WS07": r"^P7#[A-Fa-f0-9]{6}[AFaf][A-Fa-f0-9]{2,3}",
    "SD_WS09": r"^P9#F[A-Fa-f0-9]+",
    "SD_WS": r"^W\d+x{0,1}#.*",
    "RFXX10REC": r"^(20|29)[A-Fa-f0-9]+",
    "Dooya": r"^P16#[A-Fa-f0-9]+",
    "SOMFY": r"^Ys[0-9A-F]+",
    "SD_WS_Maverick": r"^P47#[A-Fa-f0-9]+",
    "SD_UT": r"^P(?:14|20|24|26|29|30|34|46|56|68|69|76|78|81|83|86|90|91|91.1|92|93|95|97|99|104|105|114|118"
    r"|121|127|128)#.*",
    "FLAMINGO": r"^P13\.?1?#[A-Fa-f0-9]+",
    "CUL_WS": r"^K[A-Fa-f0-9]{5,}",
    "Revolt": r"^r[A-Fa-f0-9]{22}",
    "FS10": r"^P61#[A-F0-9]+",
    "Siro": r"^P72#[A-Fa-f0-9]+",
    "FHT": r"^81..(04|09|0d)..(0909a001|83098301|c409c401)..",
    "FS20": r"^81..(04|0c)..0101a001",
    "CUL_EM": r"^E0.................",
    "Fernotron": r"^P82#.*",
    "SD_BELL": r"^P(?:15|32|41|42|57|79|96|98|112)#.*",
    "SD_Keeloq": r"^P(?:87|88)#.*",
    "SD_GT": r"^P49#[A-Fa-f0-9]+",
    "LaCrosse": r"^(\S+\s+9 |OK\sWS\s)",
    "KOPP_FC": r"^kr\w{18,}",
    "PCA301": r"^\S+\s+24",
    "SD_Rojaflex": r"^P109#[A-Fa-f0-9]+",
    "SIGNALduino_un": r"^[u]\d+#.*",
}
_MATCHLIST = {name: re.compile(regex, re.S) for name, regex in MATCHLIST.items()}


@dataclass(frozen=True)
class _Module:
    decoder: Decoder
    match: re.Pattern[str] | None
    autocreate: tuple[tuple[re.Pattern[str], int, int], ...]
    params: tuple[str, ...] = ()


_MODULES: dict[str, _Module] = {}
_DEFAULT_CONTEXT = DeviceContext()

# The ported client modules (every non-private module of this package) are
# imported on first use of the registry.
_loaded = False


def _load_builtin() -> None:
    global _loaded  # noqa: PLW0603
    if _loaded:
        return
    _loaded = True
    for info in pkgutil.iter_modules(__path__):
        if not info.name.startswith("_"):
            importlib.import_module(f"{__name__}.{info.name}")


def register(
    module: str,
    decoder: Decoder,
    *,
    match: str | None = None,
    autocreate: dict[str, str] | None = None,
    params: tuple[str, ...] = (),
) -> None:
    """Register the decoder of a client module (name as in FHEM, e.g. ``SD_WS``).

    ``match`` is the module's FHEM ``Match`` regex: messages that do not match
    are not handed to the decoder. ``autocreate`` maps device id patterns to
    FHEM's ``autocreateThreshold`` (``"count:seconds"``). ``params`` names the
    words of the FHEM ``define`` after the code (CUL_TX: ``corr minsecs``);
    here they are device attributes of those names.
    """
    thresholds = []
    for pattern, threshold in (autocreate or {}).items():
        count, _, seconds = threshold.partition(":")
        thresholds.append((re.compile(pattern), int(count), int(seconds or 60)))
    _MODULES[module] = _Module(decoder, re.compile(match, re.S) if match else None, tuple(thresholds), tuple(params))


def unregister(module: str) -> None:
    _MODULES.pop(module, None)


def modules() -> list[str]:
    """Client modules that have a decoder."""
    _load_builtin()
    return sorted(_MODULES)


def _order() -> list[str]:
    """CLIENT_ORDER, then own modules that FHEM does not have (protocols_extra.json)."""
    return [*CLIENT_ORDER, *(name for name in _MODULES if name not in CLIENT_ORDER)]


def client_module(dmsg: str) -> str | None:
    """The client module FHEM would hand the dmsg to: the first one in CLIENT_ORDER whose Match fits."""
    _load_builtin()
    for name in _order():
        entry = _MODULES.get(name)
        pattern = entry.match if entry is not None else _MATCHLIST.get(name)
        if pattern is not None and pattern.search(dmsg):
            return name
    return None


# Perl: fhem.pl Dispatch (the part that picks the client module)
def decode(msg: DecodedMessage, context: DeviceContext | None = None) -> list[DeviceMessage]:
    """The devices in a message; empty if its client module is not ported or drops it."""
    _load_builtin()
    ctx = context if context is not None else _DEFAULT_CONTEXT
    for name in _order():
        entry = _MODULES.get(name)
        pattern = entry.match if entry is not None else _MATCHLIST.get(name)
        if pattern is None or not pattern.search(msg.dmsg):
            continue
        if entry is None:
            return []  # FHEM would use a client module that is not ported yet
        found = entry.decoder(msg, ctx)
        if found is None:
            continue  # "NEXT"
        return found
    return []


def define_params(module: str) -> tuple[str, ...]:
    """Attribute names of the extra words of the module's FHEM ``define`` (empty if none)."""
    _load_builtin()
    entry = _MODULES.get(module)
    return entry.params if entry is not None else ()


def autocreate_threshold(module: str, device_id: str) -> tuple[int, int]:
    """FHEM's autocreateThreshold for a new device: (messages, within seconds); (1, 0) if none."""
    _load_builtin()
    entry = _MODULES.get(module)
    if entry is not None:
        for pattern, count, seconds in entry.autocreate:
            if pattern.fullmatch(device_id) or pattern.match(device_id):
                return count, seconds
    return 1, 0


def device_message(
    msg: DecodedMessage, record: DeviceRecord, model: str, values: list[tuple[str, Any]]
) -> DeviceMessage:
    """Build the result of a decoder from the readings it updated."""
    return DeviceMessage(
        record.device_id,
        record.module,
        model,
        msg.protocol_id,
        tuple(Value(name, value) for name, value in values),
        msg.dmsg,
        msg.rssi,
    )


def run_timers(context: DeviceContext | None = None) -> list[DeviceMessage]:
    """Run the module timers that are due (for example a Maverick probe going inactive)."""
    ctx = context if context is not None else _DEFAULT_CONTEXT
    return [
        DeviceMessage(record.device_id, record.module, record.module, "", tuple(Value(n, v) for n, v in values))
        for record, values in ctx.due_timers()
        if values
    ]
