"""Message parser of the SIGNALduino.

Port of the receive path of ``FHEM/00_SIGNALduino.pm`` (RFFHEM):
``SIGNALduino_Parse`` with ``Parse_MS``, ``Parse_MU``, ``Parse_MC`` and
``Parse_MN``, the pattern search (``PatternExists``), the filter functions,
``IdList`` and ``SIGNALduino_callsub`` from ``SD_Utils.pm``.

The parser turns one raw message of the firmware (``MS;P0=...;D=...;``) into
zero or more :class:`DecodedMessage`. Each has the protocol id and the
``dmsg`` that FHEM hands to its client modules, for example ``W33#...``.

Where the Perl code has bugs that change the result, the port keeps them and
says so in a comment, because the goal is the same dmsg as FHEM.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ._perl import index, num, round_num, round_str
from .protocols import Protocols, bin_str2hex_str
from .sd_protocols import MC_METHODS, MN_METHODS, POST_DEMODULATION_METHODS

_LOGGER = logging.getLogger(__name__)

# FHEM verbose levels to logging levels. Level 5 is below DEBUG on purpose,
# it is very chatty and only shows if a handler asks for level 5.
_LEVELS = {0: logging.CRITICAL, 1: logging.ERROR, 2: logging.WARNING, 3: logging.INFO, 4: logging.DEBUG, 5: 5}

# Perl: %symbol_map in 00_SIGNALduino.pm
SYMBOL_MAP = {"one": "1", "zero": "0", "sync": "", "float": "F", "start": ""}

DEFAULT_MAX_MU_MSG_REPEAT = 4

_MS_FORMAT = re.compile(
    r"^MS;(?:P[0-7]=-?\d+;){3,8}D=[0-7]+;(?:[CS]P=[0-7];){2}((?:R=\d+;)|(?:O;)?|(?:m=?[0-9];)|(?:[sbeECA=0-9]+;))*$"
)
_MU_FORMAT = re.compile(
    r"^(?=.*D=\d+)(?:MU;(?:P[0-7]=-?[0-9]{1,5};){2,8}"
    r"((?:D=\d{2,};)|(?:CP=\d;)|(?:R=\d+;)?|(?:O;)?|(?:e;)?|(?:p;)?|(?:w=\d;)?)*)$"
)
_MC_FORMAT = re.compile(r"^M[cC];LL=-\d+;LH=\d+;SL=-\d+;SH=\d+;D=[0-9A-F]+;C=\d+;L=\d+;(?:R=\d+;)?$")
_MN_FORMAT = re.compile(r"^MN;D=Y?[0-9A-F]+;(?:R=[0-9]+;)?(?:A=-?[0-9]{1,3};)?$")
_FRAMED = re.compile(r"^\x02(M.;.*;)\x03", re.S)

_DIGITS = re.compile(r"[0-9]+")
_HEXDIGITS = re.compile(r"[0-9A-Fa-f]+")


@dataclass(frozen=True)
class DecodedMessage:
    """One message for a client module, as FHEM's SD_Message::Dispatch gets it."""

    protocol_id: str
    dmsg: str
    rmsg: str
    message_type: str
    rssi: float | None = None
    freqafc: str | None = None
    clientmodule: str | None = None


@dataclass
class IdLists:
    """The protocol ids per message type, see :meth:`SignalduinoParser.id_list`."""

    ms: list[str] = field(default_factory=list)
    mu: list[str] = field(default_factory=list)
    mc: list[str] = field(default_factory=list)
    mn: list[str] = field(default_factory=list)
    ids_no_dispatch: set[str] = field(default_factory=set)
    clients: list[str] = field(default_factory=list)


# Perl: SD_Utils::_limit_to_number
def _limit_to_number(value: str | None) -> str | None:
    if value is None or not _DIGITS.fullmatch(value):
        return None
    return value


# Perl: SD_Utils::_limit_to_hex
def _limit_to_hex(value: str | None) -> str | None:
    if value is None or not _HEXDIGITS.fullmatch(value):
        return None
    return value


def _perl_true(value: Any) -> bool:
    """Perl truth: undef, "", "0" and 0 are false."""
    return value not in (None, "", "0", 0, 0.0)


def _perl_str(value: Any) -> str:
    """String of a Perl scalar as used in string context."""
    if value is None:
        return ""
    if isinstance(value, float):
        text = f"{value:.15g}"
        return "0" if text == "-0" else text
    return str(value)


# Perl: SIGNALduino_splitMsg
def split_msg(text: str, delimiter: str = ";") -> list[str]:
    """Perl split: trailing empty fields are removed."""
    parts = re.split(delimiter, text)
    while parts and parts[-1] == "":
        parts.pop()
    return parts


# Perl: SIGNALduino_inTol
def in_tol(value: float, target: float, tolerance: float) -> bool:
    """``abs(value - target) <= tolerance``."""
    return abs(value - target) <= tolerance


# Perl: SIGNALduino_calcRSSI
def calc_rssi(rssi: int | str) -> float:
    """RSSI register value of the CC1101 to dBm."""
    value = num(rssi)
    return (value - 256) / 2 - 74 if value >= 128 else value / 2 - 74


def rssi_str(rssi: float) -> str:
    """The RSSI as FHEM prints it (-77, -77.5)."""
    return _perl_str(rssi)


# Perl: SIGNALduino_Split_Message
def split_message(rmsg: str) -> dict[str, Any]:
    """Split a raw message into its parts (pattern, rawData, clockidx, ...)."""
    result: dict[str, Any] = {}
    pattern: dict[str, str] = {}
    for part in split_msg(rmsg, ";"):
        if re.match(r"M.", part, re.S):
            result["messagetype"] = part
        elif re.match(r"P\d=-?\d{2,}", part) or re.match(r"[SL][LH]=-?\d{2,}", part):
            stripped = re.sub(r"^P\d", "", re.sub(r"^P+", "", part))
            fields = stripped.split("=")
            pattern[fields[0]] = fields[1] if len(fields) > 1 else ""
        elif re.search(r"D=\d+", part) or re.match(r"D=Y?[A-F0-9]+", part):
            result["rawData"] = part.replace("D=", "", 1)
        elif match := re.fullmatch(r"SP=([0-9])", part):
            result["syncidx"] = match.group(1)
        elif match := re.fullmatch(r"CP=([0-9])", part):
            result["clockidx"] = match.group(1)
        elif re.match(r"L=\d", part):
            fields = part.split("=")
            result["mcbitnum"] = fields[1] if len(fields) > 1 else None
        elif re.match(r"C=\d+", part):
            result["clockabs"] = part.replace("C=", "", 1)
        elif re.match(r"R=\d+", part):
            result["rssi"] = part.replace("R=", "", 1)
        elif match := re.search(r"A=(-?[0-9]{0,3})", part):
            result["freqest"] = match.group(1)
    result["pattern"] = pattern
    return result


# Perl: SIGNALduino_Read (decoding of the compressed format)
def decode_compressed(rmsg: str) -> str:
    """Expand a compressed message (``\\x02Ms;...;\\x03``) of the firmware.

    Messages of the firmware with data reduction (``CER``) start with Ms, Mu
    or Mo and carry pulse lengths and data as bytes with bit 7 set. Other
    messages are returned unchanged.
    """
    if not re.match(r"^\x02(M(s|u|o);.*;)\x03", rmsg, re.S):
        return rmsg
    body = rmsg[1:]
    part = ""
    for msg_part in split_msg(body, ";"):
        if msg_part == "":
            continue
        m0 = msg_part[0]
        mnr0 = ord(m0)
        m1 = msg_part[1:]
        if m0 == "M":
            part += "M" + m1.upper() + ";"
        elif mnr0 > 127:
            part += f"P{mnr0 & 7}="
            if len(m1) == 2:
                low = ord(m1[0]) & 127
                high = ord(m1[1]) & 127
                if mnr0 & 0b00100000:
                    part += "-"
                if mnr0 & 0b00010000:
                    low += 128
                part += str(high * 256 + low)
            part += ";"
        elif m0 in "Dd" and len(m1) > 0:
            part_d = "".join(f"{ord(char) >> 4}{ord(char) & 7}" for char in m1)
            if m0 == "d":
                part_d = part_d[:-1]
            part_d = re.sub(r"^8", "", part_d)
            part += "D=" + part_d + ";"
        elif m0 in "CS" and len(m1) == 1:
            part += f"{m0}P={m1};"
        elif m0 in "om":
            part += f"{m0}{m1};"
        elif re.fullmatch(r"[0-9A-Z]{1,2}", m1):
            part += f"{m0}={int(m1, 16)};"
        elif re.match(r"[0-9a-zA-Z]", m0):
            part += m0
            if m1 != "":
                part += "=" + m1
            part += ";"
    return "\x02" + part + "\x03"


def _cartesian_product(lists: Sequence[Sequence[str]]) -> list[list[str]]:
    """Cartesian product in the order of the Perl ``reduce`` in PatternExists.

    The first list varies fastest, the order decides which variant is found
    first.
    """
    result: list[list[str]] = [[]]
    for items in lists:
        result = [[*prefix, item] for item in items for prefix in result]
    return result


# Perl: SIGNALduino_PatternExists
def pattern_exists(search: Sequence[float], pattern_list: dict[str, float], data: str) -> str | int:
    """Find the pattern indexes for a list of pulse factors.

    Returns the string of pattern indexes (for example "13") that occurs in
    ``data``, or -1.
    """
    indexer: list[float] = []
    sumlist: list[list[str]] = []
    plist: dict[float, Any] = {}
    for searchpattern in search:
        if searchpattern in plist:
            continue
        absval = abs(searchpattern)
        tol = abs((searchpattern * 0.18 if absval > 16 else searchpattern * 0.3) if absval > 3 else 1)
        gaps = {key: abs(value - searchpattern) for key, value in pattern_list.items()}
        gaps = {key: gap for key, gap in gaps.items() if gap <= tol}
        if not gaps:
            return -1
        # Perl sorts the keys of a hash; for equal gaps the order of the
        # pattern list (P0, P1, ...) is used here to stay deterministic.
        closest = sorted(gaps, key=lambda key: gaps[key])
        plist[searchpattern] = 1
        indexer.append(searchpattern)
        sumlist.append(closest)

    for combination in _cartesian_product(sumlist):
        if len(set(combination)) != len(combination):
            continue
        for position, searchpattern in enumerate(indexer):
            plist[searchpattern] = combination[position]
        search_pattern = "".join(str(plist[value]) for value in search)
        if search_pattern in data:
            return search_pattern
    return -1


# Perl: SIGNALduino_FillPatternLookupTable
def fill_pattern_lookup_table(
    symbol: Sequence[float],
    representation: str,
    pattern_list: dict[str, float],
    raw_data: str,
    pattern_lookup: dict[str, str],
    end_pattern_lookup: dict[str, str],
) -> tuple[int, str]:
    """Add the pattern string of ``symbol`` to the lookup tables."""
    pstr = pattern_exists(symbol, pattern_list, raw_data)
    if isinstance(pstr, str):
        pattern_lookup[pstr] = representation
        shortened = pstr[:-1]
        end_pattern_lookup.setdefault(shortened, representation)
        return 1, pstr
    return 0, ""


FilterFunc = Callable[["SignalduinoParser", str, str, dict[str, Any]], tuple[int | None, str, dict[str, Any]]]


# Perl: SIGNALduino_filterMC
def filter_mc(
    parser: SignalduinoParser, pid: str, raw_data: str, pattern_raw: dict[str, Any]
) -> tuple[None, str, dict[str, Any]]:
    """Decode MU data via manchester encoding (Warema)."""
    protocols = parser.protocols
    ht = 0
    hasbit: int | None = None
    value = 1
    bit_data: list[str] = []
    clockabs: Any = None
    for pulse in raw_data:
        if pattern_raw.get(pulse) is None:
            continue
        clockabs = num(protocols.get_property(pid, "clockabs"))
        length = abs(num(pattern_raw[pulse]))
        if in_tol(clockabs, length, clockabs * 0.5):
            hasbit = ht
            ht ^= 1
        elif in_tol(clockabs * 2, length, clockabs * 0.5) or in_tol(
            num(protocols.get_property(pid, "syncabs")) + 2 * clockabs, length, clockabs * 0.5
        ):
            hasbit = 1
            ht = 1
        else:
            ht = 0
            hasbit = 0
        if hasbit and value:
            bit_data.append("1" if num(pattern_raw[pulse]) > 0 else "0")
    return None, "".join(bit_data), {"0": 0, "1": clockabs}


def _compress_pattern(
    raw_data: str, pattern_raw: dict[str, Any], factor: float, use_abs: bool
) -> tuple[int, str, dict[str, Any]]:
    """Common part of filterSign and compPattern."""
    patterns = {key: (abs(num(value)) if use_abs else num(value)) for key, value in pattern_raw.items()}
    buckets: dict[str, float] = {}
    count = 0
    # Perl walks the keys of a hash (random order); sorted keys are used here.
    for key in sorted(patterns):
        intol = False
        for b_key in buckets:
            if in_tol(patterns[key], buckets[b_key], buckets[b_key] * factor):
                count += 1
                raw_data = raw_data.translate(str.maketrans(key, b_key))
                buckets[b_key] = (buckets[b_key] + patterns[key]) / 2
                del patterns[key]
                intol = True
                break
        if not intol:
            buckets[key] = abs(patterns[key]) if use_abs else patterns[key]
    return count, raw_data, patterns


# Perl: SIGNALduino_filterSign
def filter_sign(
    parser: SignalduinoParser, pid: str, raw_data: str, pattern_raw: dict[str, Any]
) -> tuple[int, str, dict[str, Any]]:
    """Remove the sign from the pattern and merge similar pulses."""
    return _compress_pattern(raw_data, pattern_raw, 0.25, True)


# Perl: SIGNALduino_compPattern
def comp_pattern(
    parser: SignalduinoParser, pid: str, raw_data: str, pattern_raw: dict[str, Any]
) -> tuple[int, str, dict[str, Any]]:
    """Merge similar pulses, keeping the sign."""
    return _compress_pattern(raw_data, pattern_raw, 0.4, False)


FILTER_FUNCTIONS: dict[str, FilterFunc] = {
    "SIGNALduino_filterMC": filter_mc,
    "SIGNALduino_filterSign": filter_sign,
    "SIGNALduino_compPattern": comp_pattern,
}


class SignalduinoParser:
    """Turns raw messages of a SIGNALduino into dmsg for the client modules.

    ``whitelist`` and ``blacklist`` are comma separated protocol ids like the
    FHEM attributes whitelist_IDs and blacklist_IDs. ``development`` is the
    FHEM attribute development; it only has an effect with
    ``development_version=True``, as in FHEM where release versions ignore it.
    """

    def __init__(
        self,
        protocols: Protocols | None = None,
        *,
        name: str = "sduino",
        whitelist: str = "",
        blacklist: str = "",
        development: str = "0",
        development_version: bool = False,
        max_mu_msg_repeat: int = DEFAULT_MAX_MU_MSG_REPEAT,
        logger: logging.Logger | None = None,
    ) -> None:
        self.protocols = protocols if protocols is not None else Protocols()
        self.name = name
        self.whitelist = whitelist
        self.blacklist = blacklist
        self.development = development
        self.development_version = development_version
        self.max_mu_msg_repeat = max_mu_msg_repeat
        self._logger = logger or _LOGGER
        self.unknown_messages: list[str] = []
        self.id_lists = IdLists()
        self.id_list()

    # -- logging ---------------------------------------------------------

    def _log(self, level: int, message: str) -> None:
        self._logger.log(_LEVELS.get(level, logging.DEBUG), message)

    def _enabled(self, level: int) -> bool:
        return self._logger.isEnabledFor(_LEVELS.get(level, logging.DEBUG))

    # -- id lists --------------------------------------------------------

    # Perl: SIGNALduino_getAttrDevelopment
    def get_attr_development(self) -> tuple[str, int]:
        develop = self.development
        dev_flag = 0
        if self.development_version:
            if develop == "1" or (develop[:1] == "y" and not re.match(r"^y\d", develop)):
                dev_flag = 1
        else:
            develop = "0"
        return develop, dev_flag

    # Perl: SIGNALduino_IdList
    def id_list(self) -> IdLists:
        """Sort the protocols into the MS, MU, MC and MN lists.

        Whitelisted ids are always used. Without whitelist all ids except the
        blacklisted ones and those under development (developId m, y, p).
        """
        protocols = self.protocols
        lists = IdLists()
        develop, dev_flag = self.get_attr_development()
        whitelist_active = not (self.whitelist == "" or self.whitelist.startswith("#"))
        whitelist_ids = set(self.whitelist.split(",")) if whitelist_active else set()
        blacklist_ids = set(self.blacklist.split(",")) if not whitelist_active and self.blacklist else set()
        dev_modul_ids: list[str] = []

        for pid in protocols.get_keys():
            if whitelist_active:
                if pid not in whitelist_ids:
                    continue
            else:
                if pid in blacklist_ids:
                    continue
                develop_id = protocols.get_property(pid, "developId")
                if develop_id is not None:
                    if develop_id == "m":
                        if not re.search(f"m{re.escape(pid)}", develop):
                            dev_modul_ids.append(pid)
                            if dev_flag == 0:
                                continue
                    elif develop_id == "p":
                        self._log(5, f"{self.name}: IdList, ID={pid} skipped (developId=p)")
                        continue
                    elif dev_flag == 0 and develop_id == "y" and not re.search(f"y{re.escape(pid)}", develop):
                        continue

            clientmodule = protocols.get_property(pid, "clientmodule")
            if clientmodule and clientmodule not in lists.clients:
                lists.clients.append(clientmodule)
            if protocols.get_property(pid, "format") == "manchester":
                lists.mc.append(pid)
            elif protocols.get_property(pid, "modulation") is not None:
                lists.mn.append(pid)
            elif protocols.get_property(pid, "sync") is not None:
                lists.ms.append(pid)
            elif protocols.get_property(pid, "clockabs") is not None:
                lists.mu.append(pid)

        for ids in (lists.ms, lists.mu, lists.mc, lists.mn):
            ids.sort(key=float)
        if dev_modul_ids:
            lists.ids_no_dispatch = set(dev_modul_ids)
        self._log(3, f"{self.name}: IdList, MS {' '.join(lists.ms)}")
        self._log(3, f"{self.name}: IdList, MU {' '.join(lists.mu)}")
        self._log(3, f"{self.name}: IdList, MC {' '.join(lists.mc)}")
        self._log(3, f"{self.name}: IdList, MN {' '.join(lists.mn)}")
        self.id_lists = lists
        return lists

    def set_filter(
        self, *, whitelist: str | None = None, blacklist: str | None = None, development: str | None = None
    ) -> None:
        """Change whitelist, blacklist or development and rebuild the id lists."""
        if whitelist is not None:
            self.whitelist = whitelist
        if blacklist is not None:
            self.blacklist = blacklist
        if development is not None:
            self.development = development
        self.id_list()

    # -- helpers ---------------------------------------------------------

    # Perl: SD_Utils::SIGNALduino_callsub
    def callsub(self, funcname: str, method: str | None, bits: list[str]) -> tuple[int, list[str] | None]:
        if method is None:
            return 1, bits
        func = POST_DEMODULATION_METHODS.get(method)
        if func is None:
            self._log(5, f"{self.name}: callsub, Error: Unknown method {funcname} pease report at github")
            return 0, None
        if self._enabled(5):
            self._log(5, f"{self.name}: callsub, applying {funcname}, value before: {' '.join(bits)}")
        try:
            rcode, values = func(self.protocols, self.name, bits)
        except (IndexError, ValueError) as err:  # Perl would only warn here
            self._log(4, f"{self.name}: callsub, {funcname} failed: {err}")
            return 0, None
        return rcode, values

    # Perl: SIGNALduino_moduleMatch
    def module_match(self, pid: str, dmsg: str) -> int:
        """1 if dmsg matches modulematch, -1 if the id must not be dispatched, else 0."""
        regex = self.protocols.check_property(pid, "modulematch")
        if regex is None or re.search(regex, dmsg):
            if pid in self.id_lists.ids_no_dispatch:
                self._log(
                    3,
                    f"{self.name}: moduleMatch, ID={pid} skipped dispatch (developId=m). "
                    f"To use, please add {pid} to the attr whitelist_IDs",
                )
                return -1
            return 1
        return 0

    def _decoded(
        self, pid: str, dmsg: str, rmsg: str, mtype: str, rssi: float | None, freqafc: str | None = None
    ) -> DecodedMessage:
        return DecodedMessage(
            protocol_id=pid,
            dmsg=dmsg,
            rmsg=rmsg,
            message_type=mtype,
            rssi=rssi,
            freqafc=freqafc,
            clientmodule=self.protocols.get_property(pid, "clientmodule"),
        )

    def _rssi(self, parts: dict[str, Any], kind: str) -> tuple[bool, float | None]:
        if parts.get("rssi") is None:
            return True, None
        value = _limit_to_number(parts["rssi"])
        if value is None:
            self._log(3, f"{self.name}: Parse_{kind}, faulty rssi R=: {parts['rssi']}")
            return False, None
        return True, calc_rssi(value)

    # -- MS --------------------------------------------------------------

    # Perl: SIGNALduino_Parse_MS
    def parse_ms(self, rmsg: str) -> list[DecodedMessage]:
        """Parse a synced message (MS)."""
        if not _MS_FORMAT.match(rmsg):
            self._log(3, f"{self.name}: Parse_MS, faulty msg: {rmsg}")
            return []
        parts = split_message(rmsg)
        clockidx = _limit_to_number(parts.get("clockidx"))
        syncidx = _limit_to_number(parts.get("syncidx"))
        raw_data = _limit_to_number(parts.get("rawData"))
        if clockidx is None or syncidx is None or raw_data is None:
            self._log(3, f"{self.name}: Parse_MS, faulty clock, sync or rawData: {rmsg}")
            return []
        ok, rssi = self._rssi(parts, "MS")
        if not ok:
            return []

        protocols = self.protocols
        clockabs = num(parts["pattern"].get(clockidx))
        if clockabs == 0:
            return []
        pattern_list = {key: round_num(num(value) / clockabs, 1) for key, value in parts["pattern"].items()}
        signal_length = len(raw_data)
        decoded: list[DecodedMessage] = []
        trace = self._enabled(5)

        for pid in self.id_lists.ms:
            proto_clock = num(protocols.check_property(pid, "clockabs", 0))
            if proto_clock > 0 and not in_tol(proto_clock, clockabs, clockabs * 0.30):
                continue

            lookup: dict[str, str] = {}
            end_lookup: dict[str, str] = {}
            signal_width = len(protocols.get_property(pid, "one") or [])
            message_start = 0
            found = True
            for key in ("sync", "one", "zero", "float"):
                symbol = protocols.get_property(pid, key)
                if symbol is None:
                    continue
                ok_fill, return_text = fill_pattern_lookup_table(
                    symbol, SYMBOL_MAP[key], pattern_list, raw_data, lookup, end_lookup
                )
                if not ok_fill and key != "float":
                    found = False
                    break
                if key == "sync":
                    message_start = index(raw_data, return_text) + len(return_text)
                    bit_length = (signal_length - message_start) / signal_width if signal_width else 0
                    if num(protocols.check_property(pid, "length_min", -1)) > bit_length:
                        found = False
                        break
                    end_lookup = {}
            if not found or not lookup:
                continue

            self._log(
                4, f"{self.name}: Parse_MS, Matched MS protocol id {pid} -> {protocols.get_property(pid, 'name')}"
            )
            bit_msg: list[str] = []
            reconstruct = protocols.get_property(pid, "reconstructBit") is not None
            position = message_start
            while position < len(raw_data):
                sig_str = raw_data[position : position + signal_width]
                if sig_str in lookup:
                    if lookup[sig_str] != "":
                        bit_msg.append(lookup[sig_str])
                elif reconstruct:
                    if len(sig_str) == signal_width:
                        sig_str = sig_str[:-1]
                    if sig_str in end_lookup:
                        bit_msg.append(end_lookup[sig_str])
                        self._log(4, f"{self.name}: Parse_MS, last part pair={sig_str} reconstructed")
                    break
                else:
                    if trace:
                        self._log(
                            5,
                            f"{self.name}: Parse_MS, Found wrong signalpattern {sig_str}, catched {len(bit_msg)} bits",
                        )
                    break
                position += signal_width

            rcode, _ = protocols.length_in_range(pid, len(bit_msg))
            if not rcode:
                continue
            padwith = int(num(protocols.check_property(pid, "paddingbits", 4)))
            while padwith > 0 and len(bit_msg) % padwith > 0:
                bit_msg.append("0")

            rcode, values = self.callsub("postDemodulation", protocols.check_property(pid, "postDemodulation"), bit_msg)
            if rcode < 1 or values is None:
                continue
            bit_msg = values

            dmsg = bin_str2hex_str("".join(bit_msg)) or ""
            dmsg = (
                f"{_perl_str(protocols.check_property(pid, 'preamble', ''))}{dmsg}"
                f"{_perl_str(protocols.check_property(pid, 'postamble', ''))}"
            )
            if self.module_match(pid, dmsg) == 1 and own_check_ok(protocols, pid, dmsg):
                self._log(
                    4, f"{self.name}: Parse_MS, Decoded matched MS protocol id {pid} dmsg {dmsg} length {len(bit_msg)}"
                )
                decoded.append(self._decoded(pid, dmsg, rmsg, "MS", rssi))
        return decoded

    # -- MU --------------------------------------------------------------

    # Perl: SIGNALduino_Parse_MU
    def _parse_mu_pcm(
        self, pid: str, clockabs: float, raw_data: str, pattern: dict[str, Any], rmsg: str, rssi: float | None
    ) -> list[DecodedMessage]:
        """Not in FHEM: an MU message as PCM chips of ``clockabs`` (1 = pulse, 0 = pause).

        For own protocols whose bits are not pulse pairs, e.g. differential
        Manchester (Kidde): every pulse becomes round(duration / clockabs)
        chips, the decoder of the client module does the rest. The dmsg is
        the preamble and the chips as hex (padded with 0 to a nibble).
        """
        protocols = self.protocols
        chips: list[str] = []
        for char in raw_data:
            duration = num(pattern.get(char, 0))
            count = round(abs(duration) / clockabs)
            if count == 0 or count > 16:  # a gap: the message ends here
                if len(chips) >= num(protocols.check_property(pid, "length_min", 0)):
                    break
                chips = []
                continue
            chips.extend(("1" if duration > 0 else "0") * count)
        length_min = num(protocols.check_property(pid, "length_min", 1))
        length_max = num(protocols.check_property(pid, "length_max", 100000))
        if not length_min <= len(chips) <= length_max:
            return []
        bits = "".join(chips)
        bits += "0" * (-len(bits) % 4)
        hex_data = f"{int(bits, 2):0{len(bits) // 4}X}"
        dmsg = f"{_perl_str(protocols.check_property(pid, 'preamble', ''))}{hex_data}"
        if not own_check_ok(protocols, pid, dmsg):
            return []
        self._log(
            4, f"{self.name}: Parse_MU, Decoded matched MU protocol id {pid} dmsg {dmsg} length {len(chips)} (pcm)"
        )
        return [self._decoded(pid, dmsg, rmsg, "MU", rssi, None)]

    def parse_mu(self, rmsg: str) -> list[DecodedMessage]:
        """Parse an unsynced message (MU)."""
        if not _MU_FORMAT.match(rmsg):
            self._log(3, f"{self.name}: Parse_MU, faulty msg: {rmsg}")
            return []
        parts = split_message(rmsg)
        clockidx = _limit_to_number(parts.get("clockidx"))
        raw_data_msg = _limit_to_number(parts.get("rawData"))
        if clockidx is None or raw_data_msg is None:
            self._log(3, f"{self.name}: Parse_MU, faulty clock or rawData: {rmsg}")
            return []
        ok, rssi = self._rssi(parts, "MU")
        if not ok:
            return []

        protocols = self.protocols
        pattern_raw: dict[str, Any] = dict(parts["pattern"])
        decoded: list[DecodedMessage] = []
        trace = self._enabled(5)

        for pid in self.id_lists.mu:
            clockabs = num(protocols.get_property(pid, "clockabs"))
            if clockabs == 0:
                continue
            if protocols.get_property(pid, "format") == "pcm":  # own protocols only (protocols_extra.json)
                decoded.extend(self._parse_mu_pcm(pid, clockabs, raw_data_msg, pattern_raw, rmsg, rssi))
                continue
            raw_data = raw_data_msg
            filterfunc = protocols.get_property(pid, "filterfunc")
            if filterfunc is not None:
                func = FILTER_FUNCTIONS.get(filterfunc)
                if func is None:
                    self._log(5, f"{self.name}: Parse_MU, Error: Unknown filtermethod={filterfunc}")
                    continue
                _, raw_data, pattern_tmp = func(self, pid, raw_data, pattern_raw)
                pattern_list = {key: round_num(num(value) / clockabs, 1) for key, value in pattern_tmp.items()}
            else:
                pattern_list = {key: round_num(num(value) / clockabs, 1) for key, value in pattern_raw.items()}

            start_str = ""
            start = protocols.get_property(pid, "start")
            if isinstance(start, list):
                found_start = pattern_exists(start, pattern_list, raw_data)
                if not isinstance(found_start, str):
                    continue
                start_str = found_start
                message_start = index(raw_data, start_str)
                if message_start == -1:
                    continue
                raw_data = raw_data[message_start:]

            lookup: dict[str, str] = {}
            end_lookup: dict[str, str] = {}
            branches: list[str] = []
            found = True
            for key in ("one", "zero", "float"):
                symbol = protocols.get_property(pid, key)
                if symbol is None:
                    continue
                ok_fill, return_text = fill_pattern_lookup_table(
                    symbol, SYMBOL_MAP[key], pattern_list, raw_data, lookup, end_lookup
                )
                if not ok_fill and key != "float":
                    found = False
                    break
                # One pulse can fit two symbols (one [1,-2] and zero [2,-2] both find "01" in
                # P0=940;P1=-940). Perl builds (?:01|01) and its regex engine merges equal
                # branches; Python's re would try both for every pair, 2^n steps for a run of
                # n pairs that is shorter than length_min: an alternating noise burst blocked
                # the event loop for hours. The same pairs match without the duplicate branch.
                if return_text and return_text not in branches:
                    branches.append(return_text)
            if not found:
                continue
            signal_regex = "(?:" + "|".join(branches) + ")"

            self._log(4, f"{self.name}: Parse_MU, Fingerprint for MU protocol id {pid} matches, trying to demodulate")
            signal_width = len(protocols.get_property(pid, "one") or [])
            length_min = protocols.get_property(pid, "length_min")
            length_max = protocols.check_property(pid, "length_max", "")
            signal_regex += "{" + _perl_str(length_min) + ",}"
            reconstruct = protocols.get_property(pid, "reconstructBit") is not None
            if reconstruct:
                signal_regex += "(?:" + "|".join(end_lookup) + ")?"
            regex = re.compile(f"(?:{start_str})({signal_regex})")

            nr_dispatch = 0
            for match in regex.finditer(raw_data):
                part = match.group(1)
                pairs = [part[i : i + signal_width] for i in range(0, len(part), signal_width)] if signal_width else []
                if _perl_true(length_max) and len(pairs) > num(length_max):
                    if trace:
                        self._log(5, f"{self.name}: Parse_MU, skip demodulation (length {len(pairs)} is to long)")
                    continue
                bit_msg: list[str] = []
                for sig_str in pairs:
                    if sig_str in lookup:
                        bit_msg.append(lookup[sig_str])
                    elif reconstruct and sig_str in end_lookup:
                        bit_msg.append(end_lookup[sig_str])

                rcode, values = self.callsub(
                    "postDemodulation", protocols.check_property(pid, "postDemodulation"), bit_msg
                )
                if rcode < 1 or values is None:
                    continue
                bit_msg = values
                dispatch_bin = num(protocols.check_property(pid, "dispatchBin", 0))
                padwith = int(num(protocols.check_property(pid, "paddingbits", 4)))
                while padwith > 0 and len(bit_msg) % padwith > 0:
                    bit_msg.append("0")
                dmsg = "".join(bit_msg)
                bit_length = len(bit_msg)
                if dispatch_bin == 0:
                    dmsg = bin_str2hex_str(dmsg) or ""
                if _perl_true(protocols.check_property(pid, "remove_zero", 0)):
                    dmsg = re.sub(r"^0+", "", dmsg)
                dmsg = (
                    f"{_perl_str(protocols.check_property(pid, 'preamble', ''))}{dmsg}"
                    f"{_perl_str(protocols.check_property(pid, 'postamble', ''))}"
                )
                if self.module_match(pid, dmsg) == 1 and own_check_ok(protocols, pid, dmsg):
                    nr_dispatch += 1
                    self._log(
                        4,
                        f"{self.name}: Parse_MU, Decoded matched MU protocol id {pid} dmsg {dmsg} "
                        f"length {bit_length} dispatch({nr_dispatch}/{self.max_mu_msg_repeat})",
                    )
                    decoded.append(self._decoded(pid, dmsg, rmsg, "MU", rssi))
                    if nr_dispatch == self.max_mu_msg_repeat:
                        break
        return decoded

    # -- MC --------------------------------------------------------------

    # Perl: SIGNALduino_Parse_MC
    def parse_mc(self, rmsg: str) -> list[DecodedMessage]:
        """Parse a manchester message (MC)."""
        if not _MC_FORMAT.match(rmsg):
            self._log(3, f"{self.name}: Parse_MC, faulty msg: {rmsg}")
            return []
        parts = split_message(rmsg)
        clock_str = _limit_to_number(parts.get("clockabs"))
        mcbitnum_str = _limit_to_number(parts.get("mcbitnum"))
        raw_data = _limit_to_hex(parts.get("rawData"))
        if clock_str is None or mcbitnum_str is None or raw_data is None:
            self._log(3, f"{self.name}: Parse_MC, faulty clock, mcbitnum or rawData: {rmsg}")
            return []
        ok, rssi = self._rssi(parts, "MC")
        if not ok:
            return []
        clock = int(clock_str)
        mcbitnum = int(mcbitnum_str)
        messagetype = parts.get("messagetype", "")
        protocols = self.protocols

        hlen = len(raw_data)
        raw_inverted = raw_data.translate(str.maketrans("0123456789ABCDEF", "FEDCBA9876543210"))
        decoded: list[DecodedMessage] = []

        for pid in self.id_lists.mc:
            clockrange = protocols.get_property(pid, "clockrange") or [0, 0]
            if not (
                clock > num(clockrange[0])
                and clock < num(clockrange[1])
                and hlen * 4 >= num(protocols.get_property(pid, "length_min"))
            ):
                continue
            polarity_invert = 1 if protocols.check_property(pid, "polarity", "") == "invert" else 0
            # Perl: "substr $hash->{version},0,6 eq 'V 3.2.'" passes the result
            # of the comparison as length, so only the message type counts.
            if messagetype == "Mc":
                polarity_invert ^= 1
            source = raw_inverted if polarity_invert == 1 else raw_data
            bit_data = "".join(format(int(char, 16), "04b") for char in source)

            method_name = protocols.get_property(pid, "method")
            method = MC_METHODS.get(method_name) if isinstance(method_name, str) else None
            if method is None:
                self._log(5, f"{self.name}: Parse_MC, Error: Unknown function={method_name}")
                continue
            mcbitnum = min(mcbitnum, len(bit_data))
            try:
                rcode, res = method(protocols, self.name, bit_data, pid, mcbitnum)
            except (IndexError, ValueError) as err:
                self._log(4, f"{self.name}: Parse_MC, method {method_name} failed: {err}")
                continue
            if rcode == -1:
                self._log(5, f"{self.name}: Parse_MC, protocol does not match return from method: ({res})")
                continue
            dmsg = f"{_perl_str(protocols.check_property(pid, 'preamble', ''))}{res or ''}"
            modulematch = protocols.check_property(pid, "modulematch")
            if modulematch is not None and not re.search(modulematch, dmsg):
                continue
            if str(protocols.check_property(pid, "developId", " "))[:1] == "m":
                develop = self.development.lower()
                if not re.search(f"m{re.escape(pid)}", develop):
                    self._log(3, f"{self.name}: Parse_MC, ID=m{pid} skipped dispatch (developId=m)")
                    continue
            decoded.append(self._decoded(pid, dmsg, rmsg, "MC", rssi))
        return decoded

    # -- MN --------------------------------------------------------------

    # Perl: SIGNALduino_Parse_MN
    def parse_mn(self, rmsg: str) -> list[DecodedMessage]:
        """Parse a message of an xFSK mode (MN)."""
        if not _MN_FORMAT.match(rmsg):
            self._log(3, f"{self.name}: Parse_MN, faulty msg: {rmsg}")
            return []
        parts = split_message(rmsg)
        # Perl: "(substr $msg_parts{rawData},0,1 eq q[Y])" passes the comparison
        # as length, the condition is never true and a leading Y stays.
        raw_data: str = parts.get("rawData", "")
        ok, rssi = self._rssi(parts, "MN")
        if not ok:
            return []
        freqafc: str | None = None
        if "freqest" in parts:
            freqafc = round_str(26000000 / 16384 * num(parts["freqest"]) / 1000, 0)

        protocols = self.protocols
        decoded: list[DecodedMessage] = []
        for pid in self.id_lists.mn:
            if protocols.get_property(pid, "rfmode") is None:
                self._log(5, f"{self.name}: Parse_MN, Error! id {pid} has no rfmode")
                continue
            rcode, rtxt = protocols.length_in_range(pid, len(raw_data))
            if not rcode:
                self._log(4, f"{self.name}: Parse_MN, Error! id {pid} msg={raw_data}, {rtxt}")
                continue
            match = protocols.check_property(pid, "regexMatch")
            if match is not None:
                regex = match["regex"] if isinstance(match, dict) else str(match)
                if not re.search(regex, raw_data, re.X):
                    continue
            method_name = protocols.get_property(pid, "method")
            result: str
            if method_name == "own":  # own protocols only (protocols_extra.json)
                own = own_mn_check(pid, protocols, raw_data)
                if own is None:
                    continue
                result = own
            elif method_name is not None:
                method = MN_METHODS.get(method_name)
                if method is None:
                    self._log(4, f"{self.name}: Parse_MN, Error! unknown method {method_name}")
                    continue
                try:
                    returned = method(protocols, raw_data)
                except (IndexError, ValueError) as err:
                    self._log(4, f"{self.name}: Parse_MN, Error! method {err}")
                    continue
                if isinstance(returned, tuple):
                    level = 1 if re.search(r"missing\smodule", returned[1]) else 4
                    self._log(level, f"{self.name}: Parse_MN, Error! method {returned[1]}")
                    continue
                result = returned
            else:
                result = raw_data
            if method_name == "own":
                dmsg = result  # the check gives the whole dmsg
            else:
                dmsg = f"{_perl_str(protocols.check_property(pid, 'preamble', ''))}{result}"
            self._log(5, f"{self.name}: Parse_MN, Decoded matched MN Protocol id {pid} dmsg={dmsg}")
            decoded.append(self._decoded(pid, dmsg, rmsg, "MN", rssi, freqafc))
        return decoded

    # -- entry point -----------------------------------------------------

    # Perl: SIGNALduino_Parse
    def parse(self, rmsg: str) -> list[DecodedMessage] | None:
        """Parse one framed message (``\\x02MS;...;\\x03``).

        Returns None if the text is no data message (for example the answer
        to a command), else the list of decoded messages, which may be empty.
        """
        rmsg = decode_compressed(rmsg)
        match = _FRAMED.match(rmsg)
        if not match:
            return None
        rmsg = match.group(1)
        mtype = rmsg[:2].upper()
        lists = self.id_lists
        if lists.ms and mtype == "MS":
            result = self.parse_ms(rmsg)
        elif lists.mu and mtype == "MU":
            result = self.parse_mu(rmsg)
        elif lists.mc and mtype == "MC":
            result = self.parse_mc(rmsg)
        elif lists.mn and mtype == "MN":
            result = self.parse_mn(rmsg)
        else:
            return []
        if not result:
            self.unknown_messages.append(rmsg)
            del self.unknown_messages[:-25]
        return result

    def parse_raw(self, rmsg: str) -> list[DecodedMessage]:
        """Parse a message without the \\x02 and \\x03 framing (tests, logs)."""
        result = self.parse(f"\x02{rmsg.strip()}\x03")
        return result or []


def ids_sorted(ids: Iterable[str]) -> list[str]:
    """Protocol ids in numeric order, as FHEM sorts them."""
    return sorted(ids, key=float)


def own_mn_check(pid: str, protocols: Protocols, raw_data: str) -> str | None:
    """Not in FHEM: the method ``own`` of protocols_extra.json.

    Every MN message is tried with every MN protocol, so an own protocol
    checks its packet (CRC, family code) with the decoder of its client
    module before it is dispatched. Returns the dmsg (with the preamble),
    None to skip. Ecowitt_868 hands the families FHEM knows on to SD_WS as W<id>#.
    """
    from .devices.extra import _checks  # noqa: PLC0415 (late: the device modules import this module)

    return _checks.check(pid, raw_data)


def own_check_ok(protocols: Protocols, pid: str, dmsg: str) -> bool:
    """Not in FHEM: MS/MU protocols of protocols_extra.json with method ``own``
    dispatch only messages that their client module decodes (see own_mn_check)."""
    if protocols.get_property(pid, "method") != "own":
        return True
    from .devices.extra import _checks  # noqa: PLC0415

    return _checks.decodes(pid, dmsg)
