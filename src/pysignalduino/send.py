"""Build send commands for the firmware.

Port of ``SIGNALduino_Set_sendMsg``, ``SIGNALduino_Write`` (FS20/FHT/Kopp
conversion) and ``SIGNALduino_XmitLimitCheck`` of ``00_SIGNALduino.pm``.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from ._perl import num, round_str, substr
from .protocols import Protocols
from .sd_protocols import conv_itv1_tristate_to_bit, preparing_send_fs20_fht, preparing_send_kopp_fc

# Perl: %bitconv in Set_sendMsg
_BITCONV = {"1": "one", "0": "zero", "D": "float", "F": "float", "P": "pause", "U": "universal"}
_PATTERN_ITEMS = ("preSync", "sync", "start", "one", "zero", "float", "pause", "end", "universal")

DEFAULT_IT_CLOCK = 250
XMIT_LIMIT_PER_HOUR = 163


class SendError(ValueError):
    """A send request the protocol list cannot serve."""


def _perl_int(value: float) -> int:
    """Perl int(): truncation toward zero."""
    return int(value)


def _format_number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.15g}"


# Perl: SIGNALduino_Set_sendMsg
def build_send_msg(
    protocols: Protocols,
    message: str,
    *,
    cc1101_available: bool = False,
    it_clock: int = DEFAULT_IT_CLOCK,
) -> str:
    """Turn ``P<id>#<data>[#R<repeats>][#C<clock>][#F<freq>][#L<len>]`` into a firmware command.

    The data is bits, or hex with a ``0x`` prefix. Returns ``SR;...``,
    ``SM;...``, ``SC;...`` or ``SN;...``.
    """
    protocol: str | None = None
    data = ""
    data_is_hex = False
    repeats: str | None = None
    clock: str | None = None
    frequency: str | None = None
    for n, part in enumerate(message.split("#")):
        first = part[:1]
        if n == 0:
            protocol = part[1:]
        elif n == 1:
            data = part
            if part[:2] == "0x":
                data_is_hex = True
                data = data[2:]
        elif first == "R":
            repeats = part[1:]
        elif first == "C":
            clock = part[1:]
        elif first == "F" and cc1101_available:
            frequency = part[1:]
        # L (data length) is parsed by FHEM but not used
    if protocol is None or not protocols.protocol_exists(protocol):
        raise SendError(f"sendmsg, unknown protocol: {protocol}")
    repeats_value = repeats if repeats is not None else "1"

    freq_part = ""
    if cc1101_available:
        if frequency is None:
            frequency = str(protocols.check_property(protocol, "frequency", ""))
        if len(frequency) > 0:
            freq_part = f"F={frequency};"

    fmt = protocols.get_property(protocol, "format")
    if fmt == "manchester":
        # Perl adds the clockrange to a given clock (C...) and halves the sum
        clock_sum = num(clock) if clock is not None else 0
        for value in protocols.get_property(protocol, "clockrange") or []:
            clock_sum += num(value)
        clock_text = round_str(clock_sum / 2, 0)
        intro = str(protocols.check_property(protocol, "msgIntro", ""))
        outro = str(protocols.check_property(protocol, "msgOutro", ""))
        if intro != "" or outro != "":
            intro = f"SC;R={repeats_value};" + intro
            repeats_value = "0"
        rep = f"R={repeats_value};" if num(repeats_value) > 0 else ""
        return f"{intro}SM;{rep}C={clock_text};D={data};{outro}{freq_part}"

    if protocols.get_property(protocol, "register") is not None and protocols.get_property(protocol, "rfmode"):
        rep = f"R={repeats_value};" if num(repeats_value) > 0 else ""
        return f"SN;{rep}D={data};"

    if protocol == "3" or data[:2] == "is":
        if data[:2] == "is":
            data = data[2:]
        data = conv_itv1_tristate_to_bit(data)

    if clock is None:
        clockabs = protocols.check_property(protocol, "clockabs", 0)
        clock_value = num(protocols.get_property(protocol, "clockabs")) if num(clockabs) > 1 else it_clock
    else:
        clock_value = num(clock)

    if data_is_hex:
        data = "".join(f"{int(c, 16):04b}" for c in data if c in "0123456789abcdefABCDEF")

    pattern_index: dict[float, int] = {}
    pattern = ""
    signal: dict[str, str] = {}
    for item in _PATTERN_ITEMS:
        values = protocols.get_property(protocol, item)
        if values is None:
            continue
        for p in values:
            p_num = num(p)
            if p_num not in pattern_index:
                pattern_index[p_num] = len(pattern_index)
                pattern += f"P{pattern_index[p_num]}={_perl_int(p_num * clock_value)};"
            signal[item] = signal.get(item, "") + str(pattern_index[p_num])

    signal_data = "D=" + signal.get("preSync", "") + signal.get("sync", "") + signal.get("start", "")
    for bit in data:
        name = _BITCONV.get(bit)
        if name is not None:
            signal_data += signal.get(name, "")
    signal_data += signal.get("end", "")
    return f"SR;R={repeats_value};{pattern}{signal_data};{freq_part}"


# Perl: SIGNALduino_Write, function "04" (FS20 / FHT from 10_FS20 / 11_FHT)
def fs20_fht_to_send_msg(msg: str) -> str | None:
    """Convert a CUL style FS20 (``010101...``) or FHT (``020183...``) message to a sendMsg string."""
    if substr(msg, 0, 6) == "010101":
        return preparing_send_fs20_fht(74, 6, substr(msg, 6))
    if substr(msg, 0, 6) == "020183":
        return preparing_send_fs20_fht(73, 12, substr(msg, 6, 4) + substr(msg, 10))
    return None


# Perl: SIGNALduino_Write, function "k" (KOPP_FC)
def kopp_fc_command(msg: str, blkctr: int) -> str:
    """Kopp Free Control send command; ``blkctr`` is the block counter of the device (count up after sending)."""
    keycode = substr(msg, 1, 2)
    trans_code1 = substr(msg, 3, 4)
    trans_code2 = substr(msg, 7, 2)
    return preparing_send_kopp_fc(f"{blkctr & 0xFF:02x}", keycode, trans_code1, trans_code2)


class XmitLimit:
    """Count of transmissions in the last hour (Perl: SIGNALduino_XmitLimitCheck).

    FHEM logs and raises an event above 163 sends per hour but still sends.
    """

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self.times: list[int] = []
        self.exceeded = False

    @property
    def count_last_hour(self) -> int:
        return len(self.times)

    def check(self, command: str) -> bool:
        """Record a command. Returns True if the limit is exceeded."""
        if not (command.startswith("is") or command[:2] in ("SR", "SC", "SM")):
            return False
        now = int(self._clock())
        if not self.times:
            self.times = [now]
            return False
        recent = [t for t in self.times if t > now - 3600]
        self.exceeded = len(recent) > XMIT_LIMIT_PER_HOUR
        if not self.exceeded:
            recent.append(now)
        self.times = recent
        return self.exceeded
