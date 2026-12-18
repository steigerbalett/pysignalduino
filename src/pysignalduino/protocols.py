"""Protocol table of the SIGNALduino.

Port of the object part of ``lib/FHEM/Devices/SIGNALduino/SD_Protocols.pm``
(RFFHEM): loading, property access, defaults and length checks. The protocol
methods (mcBit2*, postDemo_*, Conv*) are in :mod:`pysignalduino.sd_protocols`.

The table itself is ``protocols.json``. It is generated from RFFHEM's
``SD_Protocols/Data.pm`` by ``tools/export_data_pm.py`` and never edited by
hand. Protocols of this project that FHEM does not have are in
``protocols_extra.json`` with ids from 1000 up, so they never clash with
upstream ids.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from importlib import resources
from pathlib import Path
from typing import Any

from ._perl import num

ProtocolDict = dict[str, Any]
LogCallback = Callable[[str, int], None]

PROTOCOLS_FILE = "protocols.json"
EXTRA_PROTOCOLS_FILE = "protocols_extra.json"
EXTRA_MIN_ID = 1000


def load_protocol_file(path: Path | None = None) -> dict[str, Any]:
    """Read a protocols.json file, by default the one shipped with the package."""
    if path is None:
        text = resources.files(__package__).joinpath(PROTOCOLS_FILE).read_text(encoding="utf-8")
    else:
        text = path.read_text(encoding="utf-8")
    data: dict[str, Any] = json.loads(text)
    return data


class Protocols:
    """The protocol hash with the accessors of SD_Protocols.pm."""

    # Perl: SD_Protocols::new
    def __init__(
        self,
        protocols: dict[str, ProtocolDict] | None = None,
        *,
        version: str = "undef",
        source: dict[str, str] | None = None,
    ) -> None:
        extra: dict[str, ProtocolDict] = {}
        if protocols is None:
            data = load_protocol_file()
            protocols = data["protocols"]
            version = data.get("version", "undef")
            source = data.get("source")
            extra_text = resources.files(__package__).joinpath(EXTRA_PROTOCOLS_FILE).read_text(encoding="utf-8")
            extra = json.loads(extra_text)["protocols"]
        # A copy, because set_defaults writes into the hash.
        self._protocols: dict[str, ProtocolDict] = {pid: dict(proto) for pid, proto in protocols.items()}
        self._version = version
        self.source: dict[str, str] = source or {}
        self._log_callback: LogCallback | None = None
        if extra:
            self.merge(extra)
        self.set_defaults()

    @classmethod
    def from_file(cls, path: Path) -> Protocols:
        """Load a protocols.json file."""
        data = load_protocol_file(path)
        return cls(data["protocols"], version=data.get("version", "undef"), source=data.get("source"))

    def merge(self, protocols: dict[str, ProtocolDict]) -> None:
        """Add protocols of their own, for example protocols_extra.json."""
        for pid, proto in protocols.items():
            if pid in self._protocols:
                raise ValueError(f"protocol id {pid} exists already")
            if float(pid) < EXTRA_MIN_ID:
                raise ValueError(f"protocol id {pid}: own protocols need ids from {EXTRA_MIN_ID} up")
            self._protocols[pid] = dict(proto)
        self.set_defaults()

    # Perl: SD_Protocols::protocolExists
    def protocol_exists(self, pid: str) -> bool:
        return pid in self._protocols

    # Perl: SD_Protocols::getProtocolList
    def get_protocol_list(self) -> dict[str, ProtocolDict]:
        return self._protocols

    # Perl: SD_Protocols::getKeys
    def get_keys(self, filter_key: str | None = None) -> list[str]:
        if filter_key is not None:
            return [pid for pid, proto in self._protocols.items() if filter_key in proto]
        return list(self._protocols)

    # Perl: SD_Protocols::checkProperty
    def check_property(self, pid: str, name: str, default: Any = None) -> Any:
        """Value of a property, or ``default`` if it is missing or undef."""
        value = self._protocols.get(pid, {}).get(name)
        return default if value is None else value

    # Perl: SD_Protocols::getProperty
    def get_property(self, pid: str, name: str) -> Any:
        """Value of a property without a default (None if missing)."""
        return self._protocols.get(pid, {}).get(name)

    # Perl: SD_Protocols::getProtocolVersion
    def get_protocol_version(self) -> str:
        return self._version

    # Perl: SD_Protocols::setDefaults
    def set_defaults(self) -> None:
        """Add the common defaults to the protocol list.

        Manchester protocols without method use MCRAW. Protocols without
        sync but with clockabs (MU) get length_min 8 if it is missing.
        """
        for proto in self._protocols.values():
            fmt = proto.get("format")
            if fmt is not None and (fmt == "manchester" or "FSK" in str(fmt)):
                if proto.get("method") is None and fmt == "manchester":
                    proto["method"] = "MCRAW"
            elif "sync" in proto:
                pass
            elif "clockabs" in proto:
                if proto.get("length_min") is None:
                    proto["length_min"] = 8

    # Perl: SD_Protocols::LengthInRange
    def length_in_range(self, pid: str, message_length: int) -> tuple[int, str]:
        """(1, "") if the length fits length_min/length_max, else (0, reason)."""
        if not self.protocol_exists(pid):
            return 0, "protocol does not exists"
        if message_length < num(self.check_property(pid, "length_min", -1)):
            return 0, "message is to short"
        length_max = self.get_property(pid, "length_max")
        if length_max is not None and message_length > num(length_max):
            return 0, "message is to long"
        return 1, ""

    # Perl: SD_Protocols::registerLogCallback
    def register_log_callback(self, callback: LogCallback) -> None:
        self._log_callback = callback

    # Perl: SD_Protocols::_logging
    def _logging(self, message: str, level: int = 3) -> None:
        if self._log_callback is not None:
            self._log_callback(message, level)

    def ids(self) -> Iterable[str]:
        return self._protocols.keys()


# Perl: SD_Protocols::binStr2hexStr
def bin_str2hex_str(bits: str) -> str | None:
    """Convert a string of 0 and 1 into upper case hex, right aligned.

    Like the Perl version the string is cut into nibbles from the right, so
    "101" becomes "5" and "10101" becomes "15". Returns None for invalid input.
    """
    if not bits or any(char not in "01" for char in bits):
        return None
    width = 4
    index = len(bits) - width
    out = ""
    while True:
        cut = width
        if index < 0:
            cut += index
            index = 0
        out = format(int(bits[index : index + cut], 2), "X") + out
        index -= width
        if not index > -width:
            break
    return out
