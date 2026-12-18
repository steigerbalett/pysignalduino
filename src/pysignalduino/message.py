"""Duplicate filter in front of the client modules.

Port of ``FHEM::Devices::SIGNALduino::SD_Message::Dispatch``. The firmware
sends most radio telegrams several times; FHEM hands one copy to the client
modules and drops repeats of the same dmsg within two seconds.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

from .parser import DecodedMessage
from .protocols import Protocols

_LOGGER = logging.getLogger(__name__)

# Perl compares whole seconds of time()
_REPEAT_WINDOW = 2


@dataclass(frozen=True)
class DispatchResult:
    """What FHEM does with one decoded message.

    ``message`` is set when the message goes to the client modules; its dmsg is
    the one the clients get (lowercase for protocol 74). ``event`` is set for
    messages with a ``U``/``u`` preamble, which FHEM shows as ``DMSG`` event
    of the SIGNALduino device.
    """

    message: DecodedMessage | None
    event: str | None = None


class Dispatcher:
    """State of the duplicate filter of one SIGNALduino (one radio)."""

    def __init__(
        self,
        protocols: Protocols,
        *,
        double_msg_check_ids: Iterable[str] = (),
        clock: Callable[[], float] = time.time,
        name: str = "sduino",
    ) -> None:
        self.protocols = protocols
        self.name = name
        self._clock = clock
        self.double_msg_ids: set[str] = set(double_msg_check_ids)
        self.last_dmsg = ""
        self.last_dmsg_id = ""
        self.dmsg = ""
        self.time = 0
        self.msgcnt = 0
        self.rawmsg = ""
        self.rssi: float | None = None

    # Perl: Attr doubleMsgCheck_IDs
    def set_double_msg_check_ids(self, value: str | None) -> None:
        """Ids that have to be received twice in a row before they are dispatched.

        Like the FHEM attribute: comma separated, a leading ``#`` disables it.
        """
        if not value or value.startswith("#"):
            self.double_msg_ids = set()
        else:
            self.double_msg_ids = set(value.split(","))

    def _now(self) -> int:
        return math.floor(self._clock())

    # Perl: SD_Message::Dispatch
    def dispatch(self, msg: DecodedMessage) -> DispatchResult:
        dmsg = msg.dmsg
        pid = msg.protocol_id
        dmsg_equal = True
        if dmsg == self.last_dmsg:
            _LOGGER.log(5, "%s: Dispatch, %s is equal to last DMSG", self.name, dmsg)
        else:
            if pid in self.double_msg_ids:
                # first copy of a protocol with double message check: wait for the next one
                dmsg_equal = False
            self.last_dmsg = dmsg
            self.last_dmsg_id = pid
        if not dmsg_equal:
            return DispatchResult(None)

        # RFFHEM 1ed596b moved this into SD_Message and turned the dispatchequals
        # test around ("AND ... ne 'true'"), so these protocols would never be
        # dispatched. Data.pm documents the old meaning, which FHEM releases
        # have: dispatchequals 'true' dispatches every copy.
        dispatch_equals = str(self.protocols.check_property(pid, "dispatchequals", "false")) == "true"
        now = self._now()
        if not (dispatch_equals or self.dmsg != dmsg or self.time + _REPEAT_WINDOW < now):
            _LOGGER.debug("%s: Dispatch, %s, Dropped due to short time or equal msg", self.name, dmsg)
            return DispatchResult(None)

        self.msgcnt += 1
        self.time = now
        self.dmsg = dmsg
        event = None
        if dmsg[:1].upper() == "U":
            event = f"DMSG {dmsg}"
            if dmsg.startswith("U"):
                return DispatchResult(None, event)
        self.rawmsg = msg.rmsg
        if msg.rssi is not None:
            self.rssi = msg.rssi
        if pid in ("74", "74.1"):
            msg = replace(msg, dmsg=dmsg.lower())
        _LOGGER.log(5, "%s: Dispatch, %s, %s dispatch", self.name, msg.dmsg, msg.rssi)
        return DispatchResult(msg, event)
