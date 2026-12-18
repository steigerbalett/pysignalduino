"""Fernotron shutters, plugs, remotes and sun sensors (434 MHz, P82): own implementation.

FHEM's 10_Fernotron.pm (github.com/zwiebert/tronferno-fhem) has no license,
so this module is written anew from the protocol, as the GPL-3.0 project
tronferno-mcu of the same author describes it, and keeps the devices and
readings of the FHEM module:

* A message is 5 bytes and a checksum: the 3 byte ID of the sender (10xxxx
  remote, 20xxxx sun sensor, 80xxxx central unit, 90xxxx receiver code), the
  key-press counter with the member, the group with the command. Each byte
  goes on air as two 10 bit words (the byte and 2 parity bits), LSB first; the
  SIGNALduino separates the words with ``F``.
* ``Fernotron_Scan`` (``define ... Fernotron scan``) gets every message no
  input device takes, state ``<kind>:<id>[-<g>-<m>]:<command>``.
* An input device (``a=10abcd input``) gets the command as state (sun
  sensor: on/off).
* An output device (``a=ID [g=N] [m=N]``) sends up, down, stop, set,
  sun-down, sun-up, sun-inst and ``position`` (0 down, 50 sun-down, 99 stop,
  else up). The state is the position FHEM assumes: up 100, down 0,
  sun-down 50.
"""

from __future__ import annotations

import re
from typing import Any

from .._perl import num
from ..parser import DecodedMessage
from . import Cover, DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "Fernotron"

CMD_STOP, CMD_UP, CMD_DOWN, CMD_SUN_DOWN, CMD_SUN_UP, CMD_SUN_INST, CMD_SET = 3, 4, 5, 6, 7, 8, 13
COMMANDS = {
    "up": CMD_UP,
    "down": CMD_DOWN,
    "stop": CMD_STOP,
    "set": CMD_SET,
    "sun-down": CMD_SUN_DOWN,
    "sun-up": CMD_SUN_UP,
    "sun-inst": CMD_SUN_INST,
}
CMD_NAMES = {v: k for k, v in COMMANDS.items()}
KINDS = {0x10: "plain", 0x20: "sun", 0x80: "central", 0x90: "receiver"}
MEMB_BROADCAST, MEMB_SUN, MEMB_SINGLE, MEMB_RECEIVER, MEMB_M1, MEMB_M7 = 0, 1, 2, 7, 8, 14
CMD2POS = {"up": 100, "down": 0, "sun-down": 50}
SCAN = "Fernotron_Scan"


def _parity_even(value: int) -> bool:
    return bin(value).count("1") % 2 == 0


def word_parity(byte: int, pos: int) -> int:
    """The 2 parity bits of a byte in word 0 or 1 of its pair."""
    even = _parity_even(byte)
    if pos & 1:
        return 3 if even else 1
    return 0 if even else 2


def word_from_byte(byte: int, pos: int) -> int:
    return byte | (word_parity(byte, pos) << 8)


def bits_from_word(word: int) -> str:
    return "".join("1" if (word >> i) & 1 else "0" for i in range(10))


def checksum(data: list[int]) -> int:
    return sum(data) & 0xFF


def bytes_from_dmsg(data: str) -> list[int]:
    """The bytes of a received message (checksum last, if complete); a byte needs one valid word of its pair."""
    words = [w for w in re.split("[FD]", data) if w != ""]
    result: list[int] = []
    for i in range(0, len(words) - 1, 2):
        pair = [words[i], words[i + 1]]
        byte = None
        for pos, text in enumerate(pair):
            if len(text) != 10 or not re.fullmatch("[01]{10}", text):
                continue
            word = int(text[::-1], 2)
            if (word >> 8) == word_parity(word & 0xFF, pos):
                byte = word & 0xFF
                break
        if byte is None:
            break
        result.append(byte)
    return result


def _valid(fsb: list[int]) -> bool:
    if len(fsb) >= 6:
        return checksum(fsb[:5]) == fsb[5]
    memb = fsb[3] & 0x0F
    kind = KINDS.get(fsb[0])
    if kind == "central":
        return memb == MEMB_BROADCAST or MEMB_M1 <= memb <= MEMB_M7
    return {"sun": MEMB_SUN, "plain": MEMB_SINGLE, "receiver": MEMB_RECEIVER}.get(kind or "") == memb


def _group_member(fsb: list[int]) -> tuple[int, int]:
    memb = fsb[3] & 0x0F
    return (fsb[4] >> 4) & 0x0F, memb - 7 if memb > 0 else 0


def _input_key(fsb: list[int]) -> str:
    key = f"{fsb[0]:02x}{fsb[1]:02x}{fsb[2]:02x}"
    if KINDS.get(fsb[0]) == "central":
        g, m = _group_member(fsb)
        key += f"-{g}-{m}"
    return key


def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    """``a=ID [g=N] [m=N] [scan] [input[=plain|sun|central]]``."""
    ad, g, m = 0, 0, 0
    scan = False
    input_type: str | None = None
    for word in words:
        key, _, value = word.partition("=")
        if key == "a":
            ad = int(value, 16)
        elif key in ("g", "m"):
            n = int(num(value))
            if not 0 <= n <= 7:
                raise DeviceError(f"out of range value {n} for {key}. expected: 0..7")
            g, m = (n, m) if key == "g" else (g, n)
        elif key == "scan":
            scan = True
        elif key == "input":
            input_type = value or ""
        else:
            raise DeviceError(f"unknown argument {word} in define")
    if scan:
        record = ctx.define(SCAN, MODULE)
        record.internals.update(DEF="scan", inputType="scan")
        return record
    if ad == 0:
        raise DeviceError("missing argument a")
    a_hex = f"{ad:06x}"
    if input_type is not None:
        kind = input_type or KINDS.get(ad >> 16)
        if kind not in ("sun", "plain", "central"):
            raise DeviceError(f"invalid input type: {input_type} in define. Choose one of: sun, plain, central")
        key = a_hex + (f"-{g}-{m}" if kind == "central" else "")
        name = f"Fernotron_{kind}_{a_hex}" + (f"_{g}_{m}" if kind == "central" else "")
        record = ctx.define(name, MODULE)
        record.internals.update(inputType=kind, inputKey=key, fernotron_type=kind)
    else:
        name = f"Fernotron_{a_hex}" + (f"_{g}_{m}" if KINDS.get(ad >> 16) == "central" else "")
        record = ctx.define(name, MODULE)
    record.internals.update(DEF=" ".join(words), ferid_a=ad, ferid_g=g, ferid_m=m)
    return record


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    data = msg.dmsg.split("#", 1)[1]
    fsb = bytes_from_dmsg(data)
    if len(fsb) < 5 or not _valid(fsb):
        return []
    key = _input_key(fsb)
    record = next(
        (d for d in ctx.devices.values() if d.module == MODULE and d.internals.get("inputKey") == key), None
    ) or ctx.get(SCAN)
    if record is None:  # FHEM: UNDEFINED Fernotron_Scan Fernotron scan -> autocreate
        record = define(ctx, ["scan"])
    if record.ignored:
        return []
    record.internals.update(
        received_ByteCount=str(len(fsb)),
        received_ID=f"a={fsb[0]:02x}{fsb[1]:02x}{fsb[2]:02x}",
        received_Bytes=", ".join(f"0x{b:02x}" for b in fsb[:5]),
    )
    cmd = CMD_NAMES.get(fsb[4] & 0x0F, "")
    input_type = record.internals.get("inputType")
    state: Any
    if input_type == "scan":
        kind = KINDS.get(fsb[0])
        if kind is None:
            return []
        g, m = _group_member(fsb)
        state = f"{kind}:{fsb[0]:02x}{fsb[1]:02x}{fsb[2]:02x}" + (f"-{g}-{m}" if kind == "central" else "") + f":{cmd}"
        record.internals["received_HR"] = state.replace(":", " ")
    elif input_type == "sun":
        state = {"sun-down": "on", "sun-up": "off"}.get(cmd)
    else:
        state = cmd
    if state is None:
        return []
    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("state", state)
    return [device_message(msg, record, str(input_type or MODULE), update.values)]


def _toggle(ctx: DeviceContext, dev_id: int, central: bool) -> int:
    counters = ctx.module_data.setdefault(MODULE, {})
    tgl = int(counters.get(str(dev_id), 0xF))
    result = (tgl + 1) & 0xFF
    if result < tgl:
        result += 1
    result = 1 if result > 15 else result
    counters[str(dev_id)] = result
    return result


def message_bytes(ctx: DeviceContext, record: DeviceRecord, cmd: str) -> list[int]:
    ad, g, m = int(record.internals["ferid_a"]), int(record.internals["ferid_g"]), int(record.internals["ferid_m"])
    kind = KINDS.get(ad >> 16)
    if kind == "central":
        memb = MEMB_BROADCAST if m == 0 else MEMB_M1 + m - 1
    else:
        memb = {"receiver": MEMB_RECEIVER, "sun": MEMB_SUN, "plain": MEMB_SINGLE}.get(kind or "", MEMB_BROADCAST)
    tgl = _toggle(ctx, ad, kind == "central")
    return [(ad >> 16) & 0xFF, (ad >> 8) & 0xFF, ad & 0xFF, (tgl << 4) | memb, (g << 4) | COMMANDS[cmd]]


def send_msg(fsb: list[int], repeats: int) -> str:
    data = "".join(
        f"D{bits_from_word(word_from_byte(b, 0))}D{bits_from_word(word_from_byte(b, 1))}" for b in [*fsb, checksum(fsb)]
    )
    return f"P82#DPPPPPPP{data}#R{repeats + 1}"


def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    input_type = record.internals.get("inputType")
    update = ReadingsUpdate(record, ctx.clock())
    if input_type is not None:  # input devices: only the state
        allowed = {"sun": ("on", "off"), "plain": ("up", "down", "stop"), "central": ("up", "down", "stop")}
        if cmd in allowed.get(str(input_type), ()):
            update.bulk("state", cmd)
        return SetResult((), device_message(_SET_MSG, record, MODULE, update.values))
    repeats = int(num(record.attr("repeats", "1")))
    if cmd == "position":
        if not args:
            raise DeviceError(f'"set {record.device_id} {cmd}" needs one argument')
        send = {"0": "down", "50": "sun-down", "99": "stop"}.get(args[0], "up")
        return SetResult(
            (Write("sendMsg", send_msg(message_bytes(ctx, record, send), repeats)),),
            device_message(_SET_MSG, record, MODULE, []),
        )
    if cmd not in COMMANDS:
        raise DeviceError(f"unknown argument {cmd} choose one of {' '.join([*COMMANDS, 'position'])}")
    write = Write("sendMsg", send_msg(message_bytes(ctx, record, cmd), repeats))
    if cmd in CMD2POS:
        update.bulk("state", CMD2POS[cmd])
    return SetResult((write,), device_message(_SET_MSG, record, MODULE, update.values))


def commands(record: DeviceRecord) -> list[str]:
    input_type = record.internals.get("inputType")
    if input_type is not None:
        return []
    return [*COMMANDS, "position"]


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


def _closed(record: DeviceRecord) -> int | None:
    state = record.reading("state")
    if state is None or not re.fullmatch(r"\d+", str(state)):
        return None
    return 100 - int(num(state))


def _position(record: DeviceRecord, percent: int) -> list[str] | None:
    open_ = 100 - percent
    if open_ in (0, 50, 100):
        return ["position", str(open_)]
    return None


register(
    MODULE,
    parse,
    match=r"^P82#.+",
    define=define,
    set_=set_,
    commands=commands,
    cover=Cover("up", "down", "stop", _closed, _position, applies=lambda r: r.internals.get("inputType") is None),
)
