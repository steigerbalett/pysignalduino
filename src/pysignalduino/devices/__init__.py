"""Device modules: dmsg -> device and its values.

FHEM hands every dmsg to a client module (SD_WS, SD_UT, OREGON, ...), chosen
by the ``clientmodule`` of the protocol. Each ported client module registers a
decoder here with :func:`register`. A decoder returns one
:class:`DeviceMessage` per device it found in the dmsg.

The modules are ported from Phase 3 of the port plan on; until a module is
ported its messages come back from :func:`decode` as an empty list, like
FHEM's SIGNALduino_un placeholder.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..parser import DecodedMessage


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


Decoder = Callable[[DecodedMessage], list[DeviceMessage]]

_DECODERS: dict[str, Decoder] = {}


def register(module: str, decoder: Decoder) -> None:
    """Register the decoder of a client module (name as in FHEM, e.g. ``SD_WS``)."""
    _DECODERS[module] = decoder


def modules() -> list[str]:
    """Client modules that have a decoder."""
    return sorted(_DECODERS)


def decode(msg: DecodedMessage) -> list[DeviceMessage]:
    """The devices in a message; empty if its client module is not ported yet."""
    decoder = _DECODERS.get(msg.clientmodule or "")
    if decoder is None:
        return []
    return decoder(msg)
