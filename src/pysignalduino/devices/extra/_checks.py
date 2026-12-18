"""The ``own`` MN method of protocols_extra.json: check a packet before it is dispatched.

Every MN message is tried with every MN protocol (FHEM's Parse_MN does the
same), so a packet of one profile must not become a message of another. The
check runs the decoder of the client module on a scratch context: only
packets that decode to a device are dispatched.
"""

from __future__ import annotations

import importlib

from ...parser import DecodedMessage
from .._context import DeviceContext

# protocol id -> module of this package that decodes it
DECODER_MODULES = {"1000": "ecowitt", "1001": "bresser", "1002": "bresser", "1003": "lacrosse_tx31u",
                   "1004": "tfa", "1005": "tfa", "1014": "energy", "1015": "energy", "1016": "energy",
                   "1017": "fsk868", "1018": "fsk868", "1019": "fsk868", "1020": "tpms", "1021": "hekatron",
                   "1022": "homematic_sd", "1023": "max",
                   **dict.fromkeys(("1008", "1009", "1010", "1011", "1012", "1013"), "ook")}  # fmt: skip

# Ecowitt families FHEM decodes (SD_WS) with their FHEM protocol and packet length (PKTLEN of FHEM's rfmode)
SD_WS_FAMILIES = {"51": ("107", 14), "57": ("116", 9), "30": ("125", 11), "37": ("125", 11), "52": ("125", 11),
                  "40": ("126", 9)}  # fmt: skip


def check(pid: str, raw_data: str) -> str | None:
    preamble = f"X{pid}#"
    if pid == "1000":
        family = raw_data[:2].upper()
        if family in SD_WS_FAMILIES:
            fhem_id, size = SD_WS_FAMILIES[family]
            if len(raw_data) <= 38:
                return None  # FHEM's own rfmode: FHEM's protocol has it already
            return f"W{fhem_id}#{raw_data[: size * 2]}"
    dmsg = preamble + raw_data
    return dmsg if decodes(pid, dmsg) else None


def decodes(pid: str, dmsg: str) -> bool:
    """True if the client module of the protocol decodes the message to a device (scratch context)."""
    module = DECODER_MODULES.get(pid)
    if module is None:
        return False
    decoder = importlib.import_module(f"{__package__}.{module}").parse
    try:
        found = decoder(DecodedMessage(pid, dmsg, "", "MN"), DeviceContext())
    except (IndexError, ValueError):
        return False
    return bool(found)
