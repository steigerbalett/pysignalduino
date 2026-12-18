"""pysignalduino: Python port of the FHEM SIGNALduino module (RFFHEM).

Talk to a SIGNALduino (433/868 MHz receiver with CC1101) over TCP or USB,
decode its raw messages into the dmsg format of FHEM and send commands.
"""

from __future__ import annotations

from .device import (
    CommandTimeoutError,
    DeviceInfo,
    DeviceState,
    NotInitializedError,
    Signalduino,
    SignalduinoError,
    Transport,
)
from .message import Dispatcher, DispatchResult
from .parser import DecodedMessage, SignalduinoParser
from .protocols import Protocols
from .send import SendError, build_send_msg

__version__ = "0.1.0a1"

__all__ = [
    "CommandTimeoutError",
    "DecodedMessage",
    "DeviceInfo",
    "DeviceState",
    "DispatchResult",
    "Dispatcher",
    "NotInitializedError",
    "Protocols",
    "SendError",
    "Signalduino",
    "SignalduinoError",
    "SignalduinoParser",
    "Transport",
    "__version__",
    "build_send_msg",
]
