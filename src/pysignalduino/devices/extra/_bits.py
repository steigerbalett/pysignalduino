"""Bit tools for the own decoders, as rtl_433 has them (src/bitbuffer.c, src/bit_util.c).

rtl_433 (GPL-2.0-or-later) works on demodulated bit rows. Here the rows are
the bytes the CC1101 put into its FIFO after the sync word (``MN;D=...``), or
the bits of a SlowRF message. The functions keep rtl_433's conventions, so a
decoder can be compared with its C original line by line.
"""

from __future__ import annotations

from collections.abc import Sequence


class Bits:
    """A row of bits (rtl_433: one row of a bitbuffer_t)."""

    __slots__ = ("bits",)

    def __init__(self, bits: Sequence[int] = ()) -> None:
        self.bits = list(bits)

    @classmethod
    def from_hex(cls, text: str, length: int | None = None) -> Bits:
        bits = [int(b) for b in bin(int(text, 16))[2:].zfill(len(text) * 4)] if text else []
        return cls(bits[:length] if length is not None else bits)

    @classmethod
    def from_bytes(cls, data: bytes | Sequence[int]) -> Bits:
        return cls([(byte >> (7 - i)) & 1 for byte in data for i in range(8)])

    def __len__(self) -> int:
        return len(self.bits)

    def __getitem__(self, pos: int) -> int:
        return self.bits[pos]

    # rtl_433: bitbuffer_search (returns len(self) if not found)
    def search(self, pattern: bytes | Sequence[int], nbits: int, start: int = 0) -> int:
        want = Bits.from_bytes(pattern).bits[:nbits]
        for pos in range(start, len(self.bits) - nbits + 1):
            if self.bits[pos : pos + nbits] == want:
                return pos
        return len(self.bits)

    # rtl_433: bitbuffer_extract_bytes (missing bits are 0)
    def extract_bytes(self, start: int, nbits: int) -> bytearray:
        out = bytearray((nbits + 7) // 8)
        for i in range(nbits):
            pos = start + i
            if 0 <= pos < len(self.bits) and self.bits[pos]:
                out[i // 8] |= 0x80 >> (i % 8)
        return out

    def invert(self) -> Bits:
        return Bits([1 - b for b in self.bits])

    # rtl_433: bitbuffer_manchester_decode (01 -> 1, 10 -> 0; stops at a missing transition)
    def manchester(self, start: int = 0, maximum: int = 0) -> Bits:
        out: list[int] = []
        end = len(self.bits)
        if maximum and end > start + maximum * 2:
            end = start + maximum * 2
        pos = start
        while pos < end and pos + 1 < len(self.bits):
            bit1, bit2 = self.bits[pos], self.bits[pos + 1]
            pos += 2
            if bit1 == bit2:
                break
            out.append(bit2)
        return Bits(out)

    # rtl_433: bitbuffer_differential_manchester_decode
    def differential_manchester(self, start: int = 0) -> tuple[Bits, int]:
        bits = self.bits
        length = len(bits)

        def at(i: int) -> int:
            return bits[i] if 0 <= i < length else 0

        out: list[int] = []
        pos = start
        bit2 = 0
        while pos < length:
            bit1 = at(pos)
            bit2 = at(pos + 1)
            bit3 = at(pos + 2)
            pos += 2
            if bit1 != bit2:
                if bit2 != bit3:
                    out.append(0)
                else:
                    bit2 = bit1
                    pos -= 1
                    break
            else:
                bit2 = 1 - bit1
                pos -= 2
                break
        while pos < length:
            bit1 = at(pos)
            pos += 1
            if bit1 == bit2:
                break
            bit2 = at(pos)
            pos += 1
            out.append(1 if bit1 == bit2 else 0)
        return Bits(out), pos

    def to_bytes(self) -> bytearray:
        return self.extract_bytes(0, len(self.bits))


def reverse8(byte: int) -> int:
    return int(f"{byte:08b}"[::-1], 2)


def reflect_bytes(data: bytearray) -> bytearray:
    return bytearray(reverse8(b) for b in data)


def crc8(data: Sequence[int], poly: int, init: int) -> int:
    rem = init
    for byte in data:
        rem ^= byte
        for _ in range(8):
            rem = ((rem << 1) ^ poly) & 0xFF if rem & 0x80 else (rem << 1) & 0xFF
    return rem


def crc8le(data: Sequence[int], poly: int, init: int) -> int:
    rem = reverse8(init)
    poly = reverse8(poly)
    for byte in data:
        rem ^= byte
        for _ in range(8):
            rem = (rem >> 1) ^ poly if rem & 1 else rem >> 1
    return rem


def crc16(data: Sequence[int], poly: int, init: int) -> int:
    rem = init
    for byte in data:
        rem ^= byte << 8
        for _ in range(8):
            rem = ((rem << 1) ^ poly) & 0xFFFF if rem & 0x8000 else (rem << 1) & 0xFFFF
    return rem


def add_bytes(data: Sequence[int]) -> int:
    return sum(data)


def xor_bytes(data: Sequence[int]) -> int:
    result = 0
    for byte in data:
        result ^= byte
    return result


def parity_bytes(data: Sequence[int]) -> int:
    return sum(bin(b).count("1") for b in data) & 1


# rtl_433: lfsr_digest8_reflect
def lfsr_digest8_reflect(data: Sequence[int], gen: int, key: int) -> int:
    total = 0
    for byte in reversed(data):
        for i in range(8):
            if (byte >> i) & 1:
                total ^= key
            key = ((key << 1) ^ gen) & 0xFF if key & 0x80 else (key << 1) & 0xFF
    return total


# rtl_433: ibm_whitening (CC1101 PN9 data whitening)
def ibm_whitening(data: bytearray) -> bytearray:
    out = bytearray(data)
    key_msb, key_lsb = 0x01, 0xFF
    for i in range(len(out)):
        out[i] ^= key_lsb
        for _ in range(8):
            previous = key_msb
            key_msb = (key_lsb & 0x01) ^ ((key_lsb >> 5) & 0x01)
            key_lsb = ((key_lsb >> 1) & 0xFF) | ((previous << 7) & 0x80)
    return out


def payload(dmsg: str) -> bytearray | None:
    """The bytes after ``X<id>#`` (None if not hex)."""
    _, _, data = dmsg.partition("#")
    try:
        return bytearray.fromhex(data)
    except ValueError:
        return None


def hex_bits(dmsg: str) -> Bits | None:
    _, _, data = dmsg.partition("#")
    try:
        return Bits.from_hex(data)
    except ValueError:
        return None
