"""Protocol methods of the SIGNALduino.

Port of the functions in ``lib/FHEM/Devices/SIGNALduino/SD_Protocols.pm``
(RFFHEM). Each function names its Perl original. The behaviour, including
odd corners, follows the Perl code, because the golden tests compare the
results with FHEM.

Three kinds of methods exist, named by the key that refers to them in the
protocol table:

* ``method`` of manchester (MC) protocols: ``(protocols, name, bit_data, pid,
  mcbitnum) -> (rcode, hex | None)``. rcode -1 means "no match".
* ``postDemodulation`` of MS and MU protocols: ``(protocols, name, bits) ->
  (rcode, bits | None)``. rcode 0 means "drop the message".
* ``method`` of xFSK (MN) protocols: ``(protocols, hex) -> str`` on success or
  ``(1, message)`` on error.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from ._perl import aslice, binstr, hex_, index, join, num, oct_bin, substr
from .protocols import bin_str2hex_str

if TYPE_CHECKING:
    from .protocols import Protocols

McResult = tuple[int, str | None]
PostDemoResult = tuple[int, list[str] | None]
MnResult = str | tuple[int, str]

McMethod = Callable[["Protocols", str, str, str, int], McResult]
PostDemoMethod = Callable[["Protocols", str, list[str]], PostDemoResult]
MnMethod = Callable[["Protocols", str], MnResult]


def _bin2hex(bits: str) -> str:
    """binStr2hexStr as the callers use it: undef becomes an empty string."""
    return bin_str2hex_str(bits) or ""


def _invert(bits: str) -> str:
    """Perl ``tr/01/10/``."""
    return bits.translate(str.maketrans("01", "10"))


# ---------------------------------------------------------------------------
# CRC helpers (Perl uses Digest::CRC)
# ---------------------------------------------------------------------------


def crc(data: bytes, width: int, poly: int, init: int = 0, xorout: int = 0) -> int:
    """Non reflected CRC as Digest::CRC computes it with refin=refout=0."""
    top = 1 << (width - 1)
    mask = (1 << width) - 1
    value = init
    for byte in data:
        value ^= byte << (width - 8)
        for _ in range(8):
            value = ((value << 1) ^ poly) if value & top else (value << 1)
            value &= mask
    return value ^ xorout


def _pack_hex(text: str) -> bytes:
    """Perl ``pack 'H*', $text``: pairs of hex digits, a lone last digit is the high nibble."""
    if len(text) % 2:
        text += "0"
    return bytes(hex_(text[i : i + 2]) for i in range(0, len(text), 2))


# ---------------------------------------------------------------------------
# Manchester (MC) methods
# ---------------------------------------------------------------------------


# Perl: SD_Protocols::mc2dmc
def mc2dmc(bit_data: str) -> str:
    """Remodulate a manchester bit string to differential manchester."""
    bit_data = bit_data.replace("1", "lh")
    bit_data = bit_data.replace("0", "hl")
    out = []
    for i in range(1, len(bit_data) - 1, 2):
        out.append("0" if bit_data[i] == bit_data[i + 1] else "1")
    return "".join(out)


# Perl: SD_Protocols::mcBit2Funkbus
def mc_bit2_funkbus(protocols: Protocols, name: str, bit_data: str, pid: str, mcbitnum: int) -> McResult:
    if mcbitnum < num(protocols.check_property(pid, "length_min", -1)):
        return -1, " message is to short"
    length_max = protocols.get_property(pid, "length_max")
    if length_max is not None and mcbitnum > num(length_max):
        return -1, " message is to long"

    protocols._logging(f"lib/mcBitFunkbus, {name} Funkbus: raw={bit_data}", 5)
    bit_data = bit_data.replace("1", "lh").replace("0", "hl")
    s_bitmsg = mc2dmc(bit_data)

    if num(pid) == 119:
        pos = index(s_bitmsg, "01100")
        if 0 <= pos < 5:
            s_bitmsg = "001" + substr(s_bitmsg, pos)
            if len(s_bitmsg) < 48:
                return -1, "wrong bits at begin"
        else:
            return -1, "wrong bits at begin"
    else:
        s_bitmsg = "0" + s_bitmsg

    xor = 0
    chk = 0
    parity = 0
    hexstr = ""
    for i in range(6):
        data = oct_bin(substr(s_bitmsg, i * 8, 8))
        hexstr += f"{data:02X}"
        if i < 5:
            xor ^= data
        else:
            chk = data & 0x0F
            xor ^= data & 0xE0
            data &= 0xF0
        while data:
            parity ^= data & 1
            data >>= 1
    if parity == 1:
        return -1, "parity error"

    xor_nibble = ((xor & 0xF0) >> 4) ^ (xor & 0x0F)
    result = 0
    if xor_nibble & 0x8:
        result ^= 0xC
    if xor_nibble & 0x4:
        result ^= 0x2
    if xor_nibble & 0x2:
        result ^= 0x8
    if xor_nibble & 0x1:
        result ^= 0x3
    if result != chk:
        return -1, "checksum error"
    protocols._logging(
        f"lib/mcBitFunkbus, {name} Funkbus: len={len(s_bitmsg)} bit49={substr(s_bitmsg, 48, 1)} "
        f"parity={parity} res={result} chk={chk} msg={s_bitmsg} hex={hexstr}",
        4,
    )
    return 1, hexstr


# Perl: SD_Protocols::MCRAW
def mcraw(protocols: Protocols, name: str, bit_data: str, pid: str, mcbitnum: int) -> McResult:
    """Default method of manchester protocols: check length_max, return hex."""
    if mcbitnum > num(protocols.check_property(pid, "length_max", 0)):
        return -1, " message is to long"
    return 1, bin_str2hex_str(bit_data)


# Perl: SD_Protocols::mcBit2Sainlogic
def mc_bit2_sainlogic(protocols: Protocols, name: str, bit_data: str, pid: str, mcbitnum: int) -> McResult:
    protocols._logging(f"{name}: lib/mcBit2Sainlogic, protocol {pid}, lenght {mcbitnum}", 5)
    if mcbitnum > num(protocols.check_property(pid, "length_max", 0)):
        return -1, " message is to long"
    if mcbitnum < 128:
        start = index(bit_data, "010100")
        if start < 0 or start > 10:
            protocols._logging(f"{name}: lib/mcBit2Sainlogic, protocol {pid}, start 010100 not found", 4)
            return -1, f"{name}: lib/mcBit2Sainlogic, start 010100 not found"
        while start < 10:
            bit_data = "1" + bit_data
            start = index(bit_data, "010100")
        bit_data = substr(bit_data, 0, 128)
        mcbitnum = len(bit_data)
    if mcbitnum < num(protocols.check_property(pid, "length_min", 0)):
        return -1, " message is to short"
    return 1, bin_str2hex_str(bit_data)


# Perl: SD_Protocols::dec2binppari
def dec2binppari(number: int) -> str:
    """8 bit binary string of ``number`` with the even parity bit appended."""
    nbin = binstr(number, 8)
    parity = 0
    for char in nbin:
        parity ^= int(char)
    return f"{nbin}{parity}"


# Perl: SD_Protocols::mcBit2AS
def mc_bit2_as(protocols: Protocols, name: str, bit_data: str, pid: str, mcbitnum: int) -> McResult:
    if index(bit_data, "1100", 16) >= 0:
        message_start = index(bit_data, "1100", 16)
        protocols._logging("lib/mcBit2AS, AS protocol detected", 5)
        message_end = index(bit_data, "1100", message_start + 16)
        if message_end == -1:
            message_end = len(bit_data)
        message_length = message_end - message_start
        if message_length < num(protocols.check_property(pid, "length_min", -1)):
            return -1, " message is to short"
        length_max = protocols.get_property(pid, "length_max")
        if length_max is not None and message_length > num(length_max):
            return -1, " message is to long"
        msgbits = substr(bit_data, message_start)
        ashex = _bin2hex(msgbits)
        protocols._logging(
            f"{name}: AS, protocol converted to hex: ({ashex}) with length ({message_length}) bits \n", 5
        )
        return 1, ashex
    return -1, None


# Perl: SD_Protocols::mcBit2Grothe
def mc_bit2_grothe(protocols: Protocols, name: str, bit_data: str, pid: str, mcbitnum: int) -> McResult:
    bit_data = substr(bit_data, 0, mcbitnum)
    preamble = "01000111"
    pos = index(bit_data, preamble)
    if pos < 0 or pos > 5:
        protocols._logging(f"lib/mcBit2Grothe, protocol id {pid}, start pattern ({preamble}) not found", 3)
        return -1, f"Start pattern ({preamble}) not found"
    if pos == 1:
        bit_data = bit_data.removeprefix("0")
    bit_length = len(bit_data)
    rcode, rtxt = protocols.length_in_range(pid, bit_length)
    if not rcode:
        protocols._logging(f"lib/mcBit2Grothe, protocol id {pid}, {rtxt}", 3)
        return -1, rtxt
    hexstr = _bin2hex(bit_data)
    protocols._logging("lib/mcBit2Grothe, protocol id $id detected, $bitData ($bitLength", 4)
    return 1, hexstr


# Perl: SD_Protocols::mcBit2Hideki
def mc_bit2_hideki(protocols: Protocols, name: str, bit_data: str, pid: str, mcbitnum: int) -> McResult:
    if mcbitnum == 89:
        bit0 = int(substr(bit_data, 0, 1) or "0") ^ 1
        bit_data = f"{bit0}{bit_data}"
        protocols._logging(f"lib/mcBit2Hideki, L={mcbitnum} add bit {bit0} at begin {bit_data}", 5)

    message_start = index(bit_data, "10101110")
    invert = 0
    message_start_invert = index(bit_data, "01010001")
    if message_start < 0 or (message_start_invert != -1 and message_start > 0 and message_start_invert < message_start):
        bit_data = _invert(bit_data)
        message_start = index(bit_data, "10101110")
        invert = 1

    if message_start >= 0:
        protocols._logging(f"lib/mcBit2Hideki, Hideki protocol (invert={invert}) detected", 5)
        message_end = index(bit_data, "10101110", message_start + 71)
        if message_end == -1:
            message_end = len(bit_data)
        message_length = message_end - message_start
        if message_length < num(protocols.check_property(pid, "length_min", -1)):
            return -1, " message is to short"
        length_max = protocols.get_property(pid, "length_max")
        if length_max is not None and message_length > num(length_max):
            return -1, " message is to long"

        hidekihex = ""
        for idx in range(message_start, message_end, 9):
            byte = substr(bit_data, idx, 8)[::-1]
            hidekihex += f"{oct_bin(byte):02X}"
        protocols._logging(
            f"lib/mcBit2Hideki, protocol converted to hex: {hidekihex} with {message_length} bits, "
            f"messagestart {message_start}",
            4,
        )
        return 1, hidekihex
    protocols._logging("lib/mcBit2Hideki, start pattern (10101110) not found", 4)
    return -1, None


# Perl: SD_Protocols::mcBit2Maverick
def mc_bit2_maverick(protocols: Protocols, name: str, bit_data: str, pid: str, mcbitnum: int) -> McResult:
    match = re.search(r"(101010101001100110010101)", bit_data)
    if match:
        header_pos = match.end(1)
        protocols._logging(f"lib/mcBit2Maverick, protocol detected: header_pos = {header_pos}", 4)
        return 1, _bin2hex(substr(bit_data, header_pos, 26 * 4))
    return -1, None


# Perl: SD_Protocols::mcBit2OSV1
def mc_bit2_osv1(protocols: Protocols, name: str, bit_data: str, pid: str, mcbitnum: int) -> McResult:
    if mcbitnum < num(protocols.check_property(pid, "length_min", -1)):
        return -1, " message is to short"
    length_max = protocols.get_property(pid, "length_max")
    if length_max is not None and mcbitnum > num(length_max):
        return -1, " message is to long"

    if num(substr(bit_data, 20, 1)) != 0:
        bit_data = _invert(bit_data)
    calcsum = oct_bin(substr(bit_data, 0, 8)[::-1])
    calcsum += oct_bin(substr(bit_data, 8, 8)[::-1])
    calcsum += oct_bin(substr(bit_data, 16, 8)[::-1])
    calcsum = (calcsum & 0xFF) + (calcsum >> 8)
    checksum = oct_bin(substr(bit_data, 24, 8)[::-1])
    if calcsum != checksum:
        return -1, f"OSV1 - ERROR checksum not equal: {calcsum} != {checksum}"

    protocols._logging(f"lib/mcBit2OSV1, input data: {bit_data}", 4)
    new_bits = "00001010"  # Byte 0:   Id1 = 0x0A
    new_bits += "01001101"  # Byte 1:   Id2 = 0x4D
    channel = substr(bit_data, 6, 2)  # Byte 2 h: Channel
    if channel == "00":
        new_bits += "0001"
    elif channel == "10":
        new_bits += "0010"
    elif channel == "01":
        new_bits += "0011"
    else:
        return -1, f"{name}: OSV1 - ERROR channel not valid: {channel}"
    new_bits += "0000"  # Byte 2 l: ????
    new_bits += "0000"  # Byte 3 h: address
    new_bits += substr(bit_data, 0, 4)[::-1]  # Byte 3 l: address (Rolling Code)
    new_bits += substr(bit_data, 8, 4)[::-1]  # Byte 4 h: T 0,1
    new_bits += "0" + substr(bit_data, 23, 1) + "00"  # Byte 4 l: Bit 2 - Batterie 0=ok, 1=low
    new_bits += substr(bit_data, 16, 4)[::-1]  # Byte 5 h: T 10
    new_bits += substr(bit_data, 12, 4)[::-1]  # Byte 5 l: T 1
    new_bits += "0000"  # Byte 6 h: immer 0000
    new_bits += substr(bit_data, 21, 1) + "000"  # Byte 6 l: Bit 3 - Temperatur 0=pos | 1=neg
    new_bits += "00000000"  # Byte 7: immer 0000 0000
    checksum = 0
    for i in range(0, 64, 4):
        checksum += oct_bin(substr(new_bits, i, 4))
    checksum = (checksum - 0xA) & 0xFF
    new_bits += binstr(checksum, 8)  # Byte 8:   new Checksum
    new_bits += "00000000"  # Byte 9:   immer 0000 0000
    osv1hex = "50" + _bin2hex(new_bits)
    protocols._logging(f"lib/mcBit2OSV1, protocol id {pid} translated to RFXSensor format", 4)
    protocols._logging(f"lib/mcBit2OSV1, converted to hex: {osv1hex}", 4)
    return 1, osv1hex


_OSV2_START = re.compile(r"^.?(01){12,17}.?10011001", re.S)
_OSV2_END = re.compile(r"^.{44,}(01){16,17}.?10011001")
_OSV3_START = re.compile(r"1{12,24}(0101)")
_OSV3_SECOND = re.compile(r".+?(1{24})0101", re.S)


# Perl: SD_Protocols::mcBit2OSV2o3
def mc_bit2_osv2o3(protocols: Protocols, name: str, bit_data: str, pid: str, mcbitnum: int) -> McResult:
    match = _OSV2_START.search(bit_data)
    if match:
        preamble_pos = match.end(1)
        protocols._logging(f"lib/mcBit2OSV2, mesprotocol detected: preamble_pos = {preamble_pos}", 4)
        if preamble_pos < 24:
            return -1, " sync not found"
        end_match = _OSV2_END.search(bit_data)
        message_end = end_match.start(1) if end_match else None
        if message_end is None or message_end < preamble_pos:
            message_end = len(bit_data)
        else:
            message_end += 16
            protocols._logging(
                f"lib/mcBit2OSV2, message end pattern found at pos {message_end}  lengthBitData={len(bit_data)}", 4
            )
        message_length = (message_end - preamble_pos) / 2
        if message_length < num(protocols.check_property(pid, "length_min", -1)):
            return -1, " message is to short"
        length_max = protocols.get_property(pid, "length_max")
        if length_max is not None and message_length > num(length_max):
            return -1, " message is to long"

        osv2hex = ""
        for idx in range(preamble_pos, message_end, 16):
            if message_end - idx < 8:
                break
            osv2byte = substr(bit_data, idx, 16)
            rvosv2byte = ""
            for p in range(0, len(osv2byte), 2):
                rvosv2byte = osv2byte[p] + rvosv2byte
            rvosv2byte = _invert(rvosv2byte)
            if len(rvosv2byte) == 8:
                osv2hex += f"{oct_bin(rvosv2byte):02X}"
            else:
                osv2hex += f"{oct_bin(rvosv2byte):X}"
        osv2len = len(osv2hex) * 4
        osv2hex = f"{osv2len:02X}{osv2hex}"
        protocols._logging(f"lib/mcBit2OSV2, protocol converted to hex: ({osv2hex}) with length {osv2len} bits", 4)
        return 1, osv2hex

    match = _OSV3_START.search(bit_data)
    if match:
        preamble_pos = match.start(1)
        msg_start = preamble_pos + 4
        # Perl continues the search with \G after the first match.
        second = _OSV3_SECOND.match(bit_data, match.end())
        if second:
            message_end = second.start(1)
            protocols._logging(
                "lib/mcBit2OSV2, protocol OSV3 with two messages detected: length of second message = "
                f"{mcbitnum - message_end - 28}",
                4,
            )
        else:
            message_end = mcbitnum
        message_length = message_end - msg_start
        protocols._logging(
            f"lib/mcBit2OSV2, protocol OSV3 detected: msg_start = {msg_start}, message_length = {message_length}", 4
        )
        if message_length < num(protocols.check_property(pid, "length_min", -1)):
            return -1, f" message with length ({message_length}) is to short"

        osv3hex = ""
        for idx in range(msg_start, message_end, 4):
            if len(bit_data) - idx < 4:
                break
            nibble = substr(bit_data, idx, 4)
            osv3hex += f"{oct_bin(nibble[::-1]):X}"
        protocols._logging(f"lib/mcBit2OSV2, protocol OSV3 = {osv3hex}", 4)

        korr = 10
        if substr(osv3hex, 1, 1) != "A":
            n1 = substr(osv3hex, 1, 1)
            korr = hex_(substr(osv3hex, 3, 1))
            osv3hex = _replace(osv3hex, 1, "A")
            osv3hex = _replace(osv3hex, 3, n1)
        ins_korr = f"{korr:X}"
        if substr(osv3hex, -2, 2) == "00":
            osv3hex = osv3hex[: len(osv3hex) - 2]
        osv3len = len(osv3hex)
        osv3hex += "0"
        turn0 = substr(osv3hex, 5, osv3len - 4)
        turn = ""
        for idx in range(0, osv3len - 5, 2):
            turn += substr(turn0, idx + 1, 1) + substr(turn0, idx, 1)
        osv3hex = substr(osv3hex, 0, 5) + ins_korr + turn
        osv3hex = substr(osv3hex, 0, osv3len + 1)
        osv3hex = f"{len(osv3hex) * 4:02X}{osv3hex}"
        protocols._logging(
            f"lib/mcBit2OSV2, protocol OSV3 converted to hex: ({osv3hex}) with length ({(len(osv3hex) - 2) * 4}) bits",
            4,
        )
        return 1, osv3hex
    return -1, None


def _replace(text: str, position: int, char: str) -> str:
    """Perl 4 argument ``substr($text, $position, 1, $char)``."""
    if position >= len(text):
        return text + char
    return text[:position] + char + text[position + 1 :]


# Perl: SD_Protocols::mcBit2OSPIR
def mc_bit2_ospir(protocols: Protocols, name: str, bit_data: str, pid: str, mcbitnum: int) -> McResult:
    match = re.search(r"(1{14}|0{14})", bit_data)
    if match:
        protocols._logging(f"lib/mcBit2OSPIR, protocol detected: header_pos = {match.end(1)}", 4)
        return 1, _bin2hex(bit_data)
    return -1, None


# Perl: SD_Protocols::mcBit2SomfyRTS
def mc_bit2_somfy_rts(protocols: Protocols, name: str, bit_data: str, pid: str, mcbitnum: int) -> McResult:
    protocols._logging(f"lib/mcBit2SomfyRTS, bitdata: {bit_data} ({mcbitnum})", 4)
    if mcbitnum == 57:
        bit_data = substr(bit_data, 1, 56)
        protocols._logging(f"lib/mcBit2SomfyRTS, bitdata: {bit_data}, truncated to length: {len(bit_data)}", 4)
    return 1, _bin2hex(bit_data)


# Perl: SD_Protocols::mcBit2TFA
def mc_bit2_tfa(protocols: Protocols, name: str, bit_data: str, pid: str, mcbitnum: int) -> McResult:
    match = re.search(r"(1{9}101)", bit_data)
    if not match:
        return -1, None
    preamble_pos = match.end(1)
    protocols._logging(f"lib/mcBit2TFA, 30.3208.0 preamble_pos = {preamble_pos}", 4)
    if preamble_pos <= 0:
        return -1, " sync not found"
    messages: list[str] = []
    i = 1
    retmsg = ""
    while True:
        message_end = index(bit_data, "1111111111101", preamble_pos)
        if message_end < preamble_pos:
            message_end = mcbitnum
        message_length = message_end - preamble_pos
        part_str = substr(bit_data, preamble_pos, message_length)
        protocols._logging(
            f"lib/mcBit2TFA, message start({i})={preamble_pos} end={message_end} with length={message_length}", 4
        )
        rcode, rtxt = protocols.length_in_range(pid, message_length)
        if rcode:
            messages.append(_bin2hex(part_str))
        else:
            retmsg = ", " + rtxt
        preamble_pos = index(bit_data, "1101", message_end) + 4
        i += 1
        if not message_end < mcbitnum:
            break
        if i > 1000:  # Perl has no guard here; never reached by real data
            return -1, f"loop error, please report this data {bit_data}"

    seen: dict[str, int] = {}
    duplicates: list[str] = []
    for message in messages:
        seen[message] = seen.get(message, 0) + 1
        if seen[message] == 2:
            duplicates.append(message)
    if i == 10:
        return i, "loop error, please report this data $bitData"
    if duplicates:
        protocols._logging(f'lib/mcBit2TFA, repeated hex {duplicates[0]} found {seen[duplicates[0]]} times"', 4)
        return 1, duplicates[0]
    return -1, f" no duplicate found{retmsg}"


# ---------------------------------------------------------------------------
# postDemodulation methods (MS and MU)
# ---------------------------------------------------------------------------


# Perl: SD_Protocols::postDemo_EM
def post_demo_em(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    msg = "".join(bit_msg)
    msg_start = index(msg, "0000000001")
    msg = substr(msg, msg_start + 10)
    new_msg = ""
    crcbyte = ""
    msgcrc = 0
    msg_length = len(msg)
    if msg_start > 0 and msg_length == 89:
        for count in range(msg_length + 1):
            if count % 9 != 0:
                continue
            crcbyte = substr(msg, count, 8)
            if count < len(msg) - 10:
                new_msg += join(aslice(bit_msg, msg_start + 10 + count, msg_start + 17 + count)[::-1])
                msgcrc ^= oct_bin(crcbyte)
        if msgcrc == oct_bin(crcbyte):
            return 1, list(new_msg)
        protocols._logging("lib/postDemo_EM, protocol - CRC ERROR", 3)
        return 0, None
    protocols._logging(f"lib/postDemo_EM, protocol - Start not found or length msg ({msg_length}) not correct", 3)
    return 0, None


# Perl: SD_Protocols::postDemo_Revolt
def post_demo_revolt(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    protolength = len(bit_msg)
    checksum = oct_bin(join(aslice(bit_msg, 88, 95)))
    protocols._logging(f"lib/postDemo_Revolt, length={protolength}", 5)
    total = 0
    for b in range(0, 88, 8):
        total += oct_bin(join(aslice(bit_msg, b, b + 7)))
    total &= 0xFF
    if total != checksum:
        dmsg = _bin2hex(join(aslice(bit_msg, 0, 95)))
        protocols._logging(f"lib/postDemo_Revolt, ERROR checksum mismatch, {total} != {checksum} in msg {dmsg}", 3)
        return 0, None
    return 1, bit_msg[:88]


def _first_one(bit_msg: list[str]) -> int:
    """Index of the first bit with value 1 (Perl ``== 1``), or len if none."""
    for position, bit in enumerate(bit_msg):
        if num(bit) == 1:
            return position
    return len(bit_msg)


def _bits_value(bits: list[str | None]) -> int:
    return oct_bin(join(bits))


# Perl: SD_Protocols::postDemo_FS20
def post_demo_fs20(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    bit_msg = list(bit_msg)
    protolength = len(bit_msg)
    total = 6
    datastart = _first_one(bit_msg)
    if datastart == protolength:
        protocols._logging("lib/postDemo_FS20, ERROR message all bits are zeros", 3)
        return 0, None
    del bit_msg[: datastart + 1]
    protolength = len(bit_msg)
    protocols._logging(f"lib/postDemo_FS20, pos={datastart} length={protolength}", 5)
    if protolength in (46, 55):
        bit_msg.pop()
        protolength -= 1
    if protolength in (45, 54):
        for b in range(0, protolength - 9, 9):
            total += _bits_value(aslice(bit_msg, b, b + 7))
        checksum = _bits_value(aslice(bit_msg, protolength - 9, protolength - 2))
        if ((total + 6) & 0xFF) == checksum:
            protocols._logging("lib/postDemo_FS20, FS20, Detection aborted, checksum matches FHT code", 5)
            return 0, None
        if (total & 0xFF) == checksum:
            for b in range(protolength):
                if b % 9 != 0:
                    continue
                parity = 0
                for i in range(b, b + 9):
                    parity += int(num(bit_msg[i])) if i < len(bit_msg) else 0
                if parity % 2 != 0:
                    protocols._logging("lib/postDemo_FS20, FS20, ERROR - Parity not even", 3)
                    return 0, None
            for b in range(protolength - 1, 0, -9):
                del bit_msg[b]
            if protolength == 45:
                del bit_msg[32:40]
                bit_msg[24:24] = ["0"] * 8
            else:
                del bit_msg[40:48]
            protocols._logging(
                f"lib/postDemo_FS20, remote control post demodulation {_bin2hex(''.join(bit_msg))} "
                f"length {protolength}",
                4,
            )
            return 1, bit_msg
        protocols._logging("lib/postDemo_FS20, ERROR - wrong checksum", 4)
    else:
        protocols._logging(f"lib/postDemo_FS20, ERROR - wrong length={protolength} (must be 45 or 54)", 5)
    return 0, None


# Perl: SD_Protocols::postDemo_FHT80
def post_demo_fht80(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    bit_msg = list(bit_msg)
    protolength = len(bit_msg)
    total = 12
    datastart = _first_one(bit_msg)
    if datastart == protolength:
        protocols._logging("lib/postDemo_FHT80, ERROR message all bit are zeros", 3)
        return 0, None
    del bit_msg[: datastart + 1]
    protolength = len(bit_msg)
    protocols._logging(f"lib/postDemo_FHT80, pos={datastart} length={protolength}", 5)
    if protolength == 55:
        bit_msg.pop()
        protolength -= 1
    if protolength == 54:
        for b in range(0, 45, 9):
            total += _bits_value(aslice(bit_msg, b, b + 7))
        checksum = _bits_value(aslice(bit_msg, 45, 52))
        if ((total - 6) & 0xFF) == checksum:
            protocols._logging("lib/postDemo_FHT80, Detection aborted, checksum matches FS20 code", 5)
            return 0, None
        if (total & 0xFF) == checksum:
            for b in range(0, 54, 9):
                parity = sum(num(bit_msg[i]) for i in range(b, b + 9))
                if parity % 2 != 0:
                    protocols._logging("lib/postDemo_FHT80, ERROR - Parity not even", 3)
                    return 0, None
            for b in range(53, 0, -9):
                del bit_msg[b]
            if num(bit_msg[26]) != 1:
                protocols._logging("lib/postDemo_FHT80, ERROR - byte 3 bit 5 not 1", 3)
                return 0, None
            del bit_msg[40:48]
            bit_msg[24:24] = ["0"] * 8
            protocols._logging(f"lib/postDemo_FHT80, roomthermostat post demodulation {_bin2hex(''.join(bit_msg))}", 4)
            return 1, bit_msg
        protocols._logging("lib/postDemo_FHT80, ERROR - wrong checksum", 4)
    else:
        protocols._logging(f"lib/postDemo_FHT80, ERROR - wrong length={protolength} (must be 54)", 5)
    return 0, None


# Perl: SD_Protocols::postDemo_FHT80TF
def post_demo_fht80tf(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    bit_msg = list(bit_msg)
    protolength = len(bit_msg)
    total = 12
    if protolength < 46:
        protocols._logging("lib/postDemo_FHT80TF, ERROR lenght of message < 46", 4)
        return 0, None
    datastart = _first_one(bit_msg)
    if datastart == protolength:
        protocols._logging("lib/postDemo_FHT80TF, ERROR message all bit are zeros", 3)
        return 0, None
    del bit_msg[: datastart + 1]
    protolength = len(bit_msg)
    if protolength == 45:
        for b in range(0, 36, 9):
            total += _bits_value(aslice(bit_msg, b, b + 7))
        checksum = _bits_value(aslice(bit_msg, 36, 43))
        if (total & 0xFF) == checksum:
            for b in range(0, 45, 9):
                parity = sum(num(bit_msg[i]) for i in range(b, b + 9))
                if parity % 2 != 0:
                    protocols._logging("lib/postDemo_FHT80TF, ERROR Parity not even", 4)
                    return 0, None
            for b in range(44, 0, -9):
                del bit_msg[b]
            if num(bit_msg[26]) != 0:
                protocols._logging("lib/postDemo_FHT80TF, ERROR - byte 3 bit 5 not 0", 3)
                return 0, None
            del bit_msg[32:40]
            protocols._logging(
                f"lib/postDemo_FHT80TF, door/window switch post demodulation {_bin2hex(''.join(bit_msg))}", 4
            )
            return 1, bit_msg
    return 0, None


_WS2000_LENGTHS = (35, 50, 35, 50, 70, 40, 40, 85)
_WS2000_SENSORS = (
    "Thermo",
    "Thermo/Hygro",
    "Rain",
    "Wind",
    "Thermo/Hygro/Baro",
    "Brightness",
    "Pyrano",
    "Kombi",
)


# Perl: SD_Protocols::postDemo_WS2000
def post_demo_ws2000(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    protolength = len(bit_msg)
    new_bits: list[str | None] = [""]
    index_ = 0
    dataindex = 0
    check = 0
    total = 5
    adr = 0

    datastart = _first_one(bit_msg)
    if datastart == protolength:
        protocols._logging("lib/postDemo_WS2000, ERROR message all bit are zeros", 4)
        return 0, None
    datalength = protolength - datastart
    datalength1 = datalength - (datalength % 5)
    protocols._logging(
        f"lib/postDemo_WS2000, protolength: {protolength}, datastart: {datastart}, datalength {datalength}", 5
    )
    typ = _bits_value(aslice(bit_msg, datastart + 1, datastart + 4)[::-1])
    if typ > 7:
        protocols._logging(f"lib/postDemo_WS2000, Sensortyp {typ} - ERROR typ to big (0-7)", 5)
        return 0, None
    if typ == 1 and datalength in (45, 46):
        datalength1 += 5
    if _WS2000_LENGTHS[typ] != datalength1:
        protocols._logging(
            f"lib/postDemo_WS2000, Sensortyp {typ} - ERROR lenght of message {datalength1} ({_WS2000_LENGTHS[typ]})", 4
        )
        return 0, None
    if datastart > 10:
        protocols._logging(f"lib/postDemo_WS2000, ERROR preamble > 10 ({datastart})", 4)
        return 0, None
    while True:
        position = index_ + datastart
        if position >= len(bit_msg) or num(bit_msg[position]) != 1:
            protocols._logging(f"lib/postDemo_WS2000, Sensortyp {typ} - ERROR checking bit {index_}", 4)
            return 0, None
        dataindex = index_ + datastart + 1
        rest = protolength - dataindex
        if rest < 4:
            protocols._logging(f"lib/postDemo_WS2000, Sensortyp {typ} - ERROR rest of message < 4 ({rest})", 4)
            return 0, None
        data = _bits_value(aslice(bit_msg, dataindex, dataindex + 3)[::-1])
        if index_ == 5:
            adr = data & 0x07
        if datalength in (45, 46):
            if index_ <= datalength - 5:
                check ^= data
        elif index_ <= datalength - 10:
            check ^= data
            total += data
        index_ += 5
        if index_ >= datalength - 1:
            break
    if check != 0:
        protocols._logging(f"lib/postDemo_WS2000, Sensortyp {typ} Adr {adr} - ERROR check XOR", 4)
        return 0, None
    if datalength < 45 or datalength > 46:
        data = _bits_value(aslice(bit_msg, dataindex, dataindex + 3)[::-1])
        if data != (total & 0x0F):
            protocols._logging(f"lib/postDemo_WS2000, Sensortyp {typ} Adr {adr} - ERROR sum", 4)
            return 0, None
    protocols._logging(f"lib/postDemo_WS2000, Sensortyp {typ} Adr {adr} - {_WS2000_SENSORS[typ]}", 4)
    ds = datastart + 1

    def put(first: int, src_first: int) -> None:
        values = aslice(bit_msg, src_first, src_first + 3)[::-1]
        while len(new_bits) < first + 4:
            new_bits.append(None)
        new_bits[first : first + 4] = values

    put(4, ds)  # [2]  Sensortyp
    put(0, ds + 5)  # [1]  Sensoradresse
    put(12, ds + 10)  # [4]
    put(8, ds + 15)  # [3]
    if typ in (0, 2):
        put(16, ds + 20)  # [5]
    else:
        put(20, ds + 20)  # [6]
        put(16, ds + 25)  # [5]
        if typ in (1, 3, 4, 7):
            put(28, ds + 30)  # [8]
            put(24, ds + 35)  # [7]
            if typ == 4:
                put(36, ds + 40)  # [10] P    1
                put(32, ds + 45)  # [9]  P   10
                put(44, ds + 50)  # [12] P  100
                put(40, ds + 55)  # [11] P Null
    # Perl keeps undef elements in the array; they count for the padding.
    return 1, ["" if bit is None else bit for bit in new_bits]


# Perl: SD_Protocols::postDemo_WS7035
def post_demo_ws7035(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    msg = "".join(bit_msg)
    parity = 0
    total = 0
    protocols._logging(f"lib/postDemo_WS7035, {msg}", 4)
    if substr(msg, 0, 8) != "10100000":
        protocols._logging("lib/postDemo_WS7035, ERROR - Ident not 1010 0000", 3)
        return 0, None
    for i in range(15, 28):
        parity += int(num(substr(msg, i, 1)))
    if parity % 2 != 0:
        protocols._logging("lib/postDemo_WS7035, ERROR - Parity not even", 3)
        return 0, None
    for i in range(0, 39, 4):
        total += oct_bin(substr(msg, i, 4))
    total &= 0x0F
    if total != oct_bin(substr(msg, 40, 4)):
        protocols._logging("lib/postDemo_WS7035, ERROR - wrong checksum", 3)
        return 0, None
    msg = msg[:27] + msg[31:]  # delete nibble 8
    return 1, list(msg)


# Perl: SD_Protocols::postDemo_WS7053
def post_demo_ws7053(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    msg = "".join(bit_msg)
    parity = 0
    protocols._logging(f"lib/postDemo_WS7053, MSG = {msg}", 4)
    msg_start = index(msg, "10100000")
    if msg_start > 0:
        msg = substr(msg, msg_start) + "0"
        protocols._logging(f"lib/postDemo_WS7053, cut {msg_start} char(s) at begin", 5)
    if msg_start < 0:
        protocols._logging("lib/postDemo_WS7053, ERROR - Ident 10100000 not found", 3)
        return 0, None
    if len(msg) < 32:
        protocols._logging(f"lib/postDemo_WS7053, ERROR - msg too short, length {len(msg)}", 3)
        return 0, None
    for i in range(15, 28):
        parity += int(num(substr(msg, i, 1)))
    if parity % 2 != 0:
        protocols._logging(f"lib/postDemo_WS7053, ERROR - Parity not even{len(msg)}", 3)
        return 0, None
    new_msg = substr(msg, 0, 28) + substr(msg, 16, 8) + substr(msg, 28, 4)
    return 1, list(new_msg)


# Perl: SD_Protocols::postDemo_lengtnPrefix
def post_demo_lengtn_prefix(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    msg = "".join(bit_msg)
    msg = binstr(len(msg), 8) + msg
    return 1, list(msg)


# Perl: SD_Protocols::Convbit2Arctec
def conv_bit2_arctec(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    """Convert 0 -> 01, 1 -> 10 to be compatible with the IT module."""
    msg = "".join(bit_msg)
    msg = "".join({"0": "01", "1": "10"}.get(char, char) for char in msg)
    return 1, list(msg)


# Perl: SD_Protocols::Convbit2itv1
def conv_bit2_itv1(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    """Convert 0F -> 01 (F) to be compatible with the CUL."""
    msg = "".join(bit_msg).replace("0F", "01")
    if "F" not in msg:
        return 1, list(msg)
    return 0, None


# Perl: SD_Protocols::ConvHE800
def conv_he800(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    """Pad to 40 bits."""
    return 1, list(bit_msg) + ["0"] * max(0, 40 - len(bit_msg))


# Perl: SD_Protocols::ConvHE_EU
def conv_he_eu(protocols: Protocols, name: str, bit_msg: list[str]) -> PostDemoResult:
    """Pad to 72 bits."""
    return 1, list(bit_msg) + ["0"] * max(0, 72 - len(bit_msg))


# Perl: SD_Protocols::ConvITV1_tristateToBit
def conv_itv1_tristate_to_bit(msg: str) -> str:
    """Convert 0 -> 00, 1 -> 11, F -> 01, D -> 10 to be compatible with the IT module."""
    return msg.replace("0", "00").replace("1", "11").replace("F", "01").replace("D", "10")


# Perl: SD_Protocols::PreparingSend_FS20_FHT
def preparing_send_fs20_fht(pid: int, total: int, msg: str) -> str | None:
    """Build the sendMsg string for FS20 (74) and FHT (73)."""
    if pid > 74 or pid < 73:
        return None
    newmsg = f"P{pid}#0000000000001"  # 12 bit preamble, 1 bit
    for i in range(0, len(msg), 2):
        temp = hex_(substr(msg, i, 2))
        total += temp
        newmsg += dec2binppari(temp)
    newmsg += dec2binppari(total & 0xFF)  # Checksum
    repeats = pid - 71  # FS20(74)=3, FHT(73)=2
    return f"{newmsg}0P#R{repeats}"  # EOT, Pause, Repeats


# ---------------------------------------------------------------------------
# xFSK (MN) methods
# ---------------------------------------------------------------------------


# Perl: SD_Protocols::ConvBresser_5in1
def conv_bresser_5in1(protocols: Protocols, hex_data: str) -> MnResult:
    if len(hex_data) < 52:
        return 1, "ConvBresser_5in1, hexData is to short"
    bitadd = 0
    bitsum_ref = 0
    for i in range(13):
        d2 = hex_(substr(hex_data, (i + 13) * 2, 2))
        if (hex_(substr(hex_data, i * 2, 2)) ^ d2) != 255:
            return 1, f"ConvBresser_5in1, inverted data at pos {i}"
        if i == 0:
            bitsum_ref = d2
        else:
            bitadd += bin(d2).count("1")
    if bitadd != bitsum_ref:
        return 1, f"ConvBresser_5in1, checksumCalc:{bitadd} != checksum:{bitsum_ref} "
    return substr(hex_data, 28, 24)


# Perl: SD_Protocols::ConvBresser_6in1
def conv_bresser_6in1(protocols: Protocols, hex_data: str) -> MnResult:
    if len(hex_data) < 36:
        return 1, "ConvBresser_6in1, hexData is to short"
    crc_value = substr(hex_data, 0, 4)
    calc_crc = f"{crc(_pack_hex(substr(hex_data, 4, 30)), 16, 0x1021):04X}"
    protocols._logging(f"ConvBresser_6in1, calcCRC16 = 0x{calc_crc}, CRC16 = 0x{crc_value}", 5)
    if calc_crc != crc_value:
        return 1, f"ConvBresser_6in1, checksumCalc:0x{calc_crc} != checksum:0x{crc_value}"
    total = 0
    for i in range(2, 18):
        total += hex_(substr(hex_data, i * 2, 2))
    total &= 0xFF
    protocols._logging(f"ConvBresser_6in1, sum = {total}", 5)
    if total != 255:
        return 1, f"ConvBresser_6in1, sum {total} != 255"
    return hex_data


def _xor_a(hex_data: str) -> str:
    return "".join(f"{hex_(char) ^ 0xA:X}" for char in hex_data)


# Perl: SD_Protocols::ConvBresser_7in1
def conv_bresser_7in1(protocols: Protocols, hex_data: str) -> MnResult:
    if len(hex_data) < 46:
        return 1, "ConvBresser_7in1, hexData is to short"
    if substr(hex_data, 42, 2) == "00":
        return 1, "ConvBresser_7in1, byte 21 is 0x00"
    xored = _xor_a(hex_data)
    protocols._logging(f"ConvBresser_7in1, msg={hex_data}", 5)
    protocols._logging(f"ConvBresser_7in1, xor={xored}", 5)
    checksum = lfsr_digest16(21, 0x8810, 0xBA95, substr(xored, 4, 42))
    if isinstance(checksum, tuple):
        return checksum
    checksumcalc = f"{checksum ^ hex_(substr(xored, 0, 4)):04X}"
    protocols._logging(f"ConvBresser_7in1, checksumCalc:0x{checksumcalc}, must be 0x6DF1", 5)
    if checksumcalc != "6DF1":
        return 1, f"ConvBresser_7in1, checksumCalc:0x{checksumcalc} != checksum:0x6DF1"
    return xored


# Perl: SD_Protocols::ConvBresser_lightning
def conv_bresser_lightning(protocols: Protocols, hex_data: str) -> MnResult:
    if len(hex_data) < 20:
        return 1, "ConvBresser_lightning, hexData is to short"
    xored = _xor_a(hex_data)
    protocols._logging(f"ConvBresser_lightning, msg={hex_data}", 5)
    protocols._logging(f"ConvBresser_lightning, xor={xored}", 5)
    checksum = lfsr_digest16(8, 0x8810, 0xABF9, substr(xored, 4, 16))
    if isinstance(checksum, tuple):
        return checksum
    checksumcalc = f"{checksum ^ hex_(substr(xored, 0, 4)):04X}"
    protocols._logging(f"ConvBresser_lightning, checksumCalc:0x{checksumcalc}, must be 0x899E", 5)
    if checksumcalc != "899E":
        return 1, f"ConvBresser_lightning, checksumCalc:0x{checksumcalc} != checksum:0x899E"
    return substr(xored, 0, 20)


# Perl: SD_Protocols::LFSR_digest16
def lfsr_digest16(count: int, gen: int, key: int, raw_data: str) -> int | tuple[int, str]:
    """16 bit LFSR digest over ``count`` bytes of ``raw_data`` (hex)."""
    if len(raw_data) < count * 2:
        return 1, "LFSR_digest16, rawData is to short"
    lfsr = 0
    for k in range(count):
        data = hex_(substr(raw_data, k * 2, 2))
        for i in range(7, -1, -1):
            if (data >> i) & 0x01:
                lfsr ^= key
            key = (key >> 1) ^ gen if key & 0x01 else key >> 1
    return lfsr


# Perl: SD_Protocols::ConvPCA301
def conv_pca301(protocols: Protocols, hex_data: str) -> MnResult:
    if len(hex_data) < 24:
        return 1, "ConvPCA301, Usage: Input #1, $hexData needs to be at least 24 chars long"
    checksum = substr(hex_data, 20, 4)
    calc_crc = f"{crc(_pack_hex(substr(hex_data, 0, 20)), 16, 0x8005):04X}"
    if calc_crc != checksum:
        return 1, f"ConvPCA301, checksumCalc:{calc_crc} != checksum:{checksum}"
    channel = hex_(substr(hex_data, 0, 2))
    command = hex_(substr(hex_data, 2, 2))
    addr1 = hex_(substr(hex_data, 4, 2))
    addr2 = hex_(substr(hex_data, 6, 2))
    addr3 = hex_(substr(hex_data, 8, 2))
    plugstate = substr(hex_data, 11, 1)
    power1 = hex_(substr(hex_data, 12, 2))
    power2 = hex_(substr(hex_data, 14, 2))
    consumption1 = hex_(substr(hex_data, 16, 2))
    consumption2 = hex_(substr(hex_data, 18, 2))
    return (
        f"OK 24 {channel} {command} {addr1} {addr2} {addr3} {plugstate} {power1} {power2} "
        f"{consumption1} {consumption2} {checksum}"
    )


# Perl: SD_Protocols::ConvKoppFreeControl
def conv_kopp_free_control(protocols: Protocols, hex_data: str) -> MnResult:
    if len(hex_data) < 4:
        return 1, "ConvKoppFreeControl, Usage: Input #1, $hexData needs to be at least 4 chars long"
    anz = hex_(substr(hex_data, 0, 2)) + 1
    if len(hex_data) < anz * 2:
        return 1, "ConvKoppFreeControl, hexData is to short"
    blkck = 0xAA
    for i in range(anz):
        blkck ^= hex_(substr(hex_data, i * 2, 2))
    checksum = hex_(substr(hex_data, anz * 2, 2))
    if blkck != checksum:
        return 1, f"ConvKoppFreeControl, checksumCalc:{blkck} != checksum:{checksum}"
    return "kr" + substr(hex_data, 0, anz * 2)


def _perl_number(value: float) -> str:
    """Perl's default number formatting (%.15g)."""
    text = f"{value:.15g}"
    return "0" if text == "-0" else text


# Perl: SD_Protocols::ConvLaCrosse
def conv_lacrosse(protocols: Protocols, hex_data: str) -> MnResult:
    if not re.fullmatch(r"[0-9a-fA-F]+", hex_data):
        raise ValueError(f"ConvLaCrosse, Usage: Input #1, {hex_data} is not valid HEX")
    if len(hex_data) < 8:
        return 1, "ConvLaCrosse, Usage: Input #1, $hexData needs to be at least 8 chars long"
    calc_crc = crc(_pack_hex(substr(hex_data, 0, 8)), 8, 0x31)
    checksum = hex_(substr(hex_data, 8, 2))
    if calc_crc != checksum:
        return 1, f"ConvLaCrosse, checksumCalc:{calc_crc} != checksum:{checksum}"

    byte0 = hex_(substr(hex_data, 0, 2))
    byte1 = hex_(substr(hex_data, 2, 2))
    byte2 = hex_(substr(hex_data, 4, 2))
    addr = ((byte0 & 0x0F) << 2) | ((byte1 & 0xC0) >> 6)
    temperature = (((byte1 & 0x0F) * 100) + (((byte2 & 0xF0) >> 4) * 10) + (byte2 & 0x0F)) / 10 - 40
    if temperature >= 60 or temperature <= -40:
        return 1, f"ConvLaCrosse, temp:{_perl_number(temperature)} (out of Range)"

    humidity = hex_(substr(hex_data, 6, 2))
    bat_inserted = (byte1 & 0x20) << 2
    sensor_type = 1
    if humidity & 0x7F == 125:
        sensor_type = 2
    # Perl's & converts the float to an integer by truncation.
    temp_word = int(temperature * 10 + 1000) & 0xFFFF
    t1 = (temp_word >> 8) & 0xFF
    t2 = temp_word & 0xFF
    sens_type_bat = sensor_type | bat_inserted
    return f"OK 9 {addr} {sens_type_bat} {t1} {t2} {humidity}"


# Perl: SD_Protocols::PreparingSend_KOPP_FC
def preparing_send_kopp_fc(blkctr_internal: str, keycode: str, trans_code1: str, trans_code2: str) -> str:
    """Build the SN send command for Kopp Free Control."""
    dmsg = "07" + trans_code1 + blkctr_internal + keycode + "CC0F" + trans_code2
    blkck = 0xAA
    for i in range(8):
        blkck ^= hex_(substr(dmsg, i * 2, 2))
    dmsg += f"{blkck:02x}" + "000000000000;"
    return "SN;R=13;N=4;D=" + dmsg


# ---------------------------------------------------------------------------
# Lookup by the names used in protocols.json
# ---------------------------------------------------------------------------

MC_METHODS: dict[str, McMethod] = {
    "MCRAW": mcraw,
    "mcBit2AS": mc_bit2_as,
    "mcBit2Funkbus": mc_bit2_funkbus,
    "mcBit2Grothe": mc_bit2_grothe,
    "mcBit2Hideki": mc_bit2_hideki,
    "mcBit2Maverick": mc_bit2_maverick,
    "mcBit2OSPIR": mc_bit2_ospir,
    "mcBit2OSV1": mc_bit2_osv1,
    "mcBit2OSV2o3": mc_bit2_osv2o3,
    "mcBit2Sainlogic": mc_bit2_sainlogic,
    "mcBit2SomfyRTS": mc_bit2_somfy_rts,
    "mcBit2TFA": mc_bit2_tfa,
}

POST_DEMODULATION_METHODS: dict[str, PostDemoMethod] = {
    "Convbit2Arctec": conv_bit2_arctec,
    "Convbit2itv1": conv_bit2_itv1,
    "ConvHE800": conv_he800,
    "ConvHE_EU": conv_he_eu,
    "postDemo_EM": post_demo_em,
    "postDemo_FHT80": post_demo_fht80,
    "postDemo_FHT80TF": post_demo_fht80tf,
    "postDemo_FS20": post_demo_fs20,
    "postDemo_Revolt": post_demo_revolt,
    "postDemo_WS2000": post_demo_ws2000,
    "postDemo_WS7035": post_demo_ws7035,
    "postDemo_WS7053": post_demo_ws7053,
    "postDemo_lengtnPrefix": post_demo_lengtn_prefix,
}

MN_METHODS: dict[str, MnMethod] = {
    "ConvBresser_5in1": conv_bresser_5in1,
    "ConvBresser_6in1": conv_bresser_6in1,
    "ConvBresser_7in1": conv_bresser_7in1,
    "ConvBresser_lightning": conv_bresser_lightning,
    "ConvKoppFreeControl": conv_kopp_free_control,
    "ConvLaCrosse": conv_lacrosse,
    "ConvPCA301": conv_pca301,
}
