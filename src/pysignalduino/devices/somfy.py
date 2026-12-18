"""Port of FHEM/10_SOMFY.pm: Somfy RTS / Simu Hz shutters, blinds, switches and remotes (P43).

Only the SIGNALduino path of the module (no CUL ``Y`` commands). The
position logic (drive times) is shared with Dooya in :mod:`._drive`.

The rolling code lives in the reading ``rolling_code`` (and ``enc_key``), as
in FHEM. ``autoStoreRollingCode`` stored it in FHEM's uniqueID file; here the
readings are saved anyway, the attribute keeps a copy in the context
(``module_data["SOMFY"]``) so a higher stored code wins, as in FHEM.
"""

from __future__ import annotations

import re
from typing import Any

from .._perl import hex_
from ..parser import DecodedMessage
from . import Cover, DeviceError, DeviceMessage, SetResult, Write, device_message, register
from . import _drive as drive_mod
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "SOMFY"

CODES = {
    "10": "go-my",
    "11": "stop",
    "20": "off",
    "40": "on",
    "80": "prog",
    "90": "wind_sun_9",
    "A0": "wind_only_a",
    "B0": "blind",
    "100": "on-for-timer",
    "101": "off-for-timer",
    "XX": "z_custom",
}
C2B = {v: k for k, v in CODES.items()}
SETS = {
    "off": "noArg",
    "on": "noArg",
    "stop": "noArg",
    "prog": "noArg",
    "on-for-timer": "textField",
    "off-for-timer": "textField",
    "z_custom": "textField",
}
SETS_ADDITION = {
    "go-my": "noArg",
    "pos": "100,90,80,70,60,50,40,30,20,10,0",
    "position": "100,90,80,70,60,50,40,30,20,10,0",
    "manual": "200,100,90,80,70,60,50,40,30,20,10,0,on,off",
    "wind_sun_9": "noArg",
    "wind_only_a": "noArg",
}
SEND_COMMANDS = {"open": "off", "close": "on"}
MODELS = ("somfyblinds", "somfyshutter", "somfyremote", "somfyswitch2", "somfyswitch4")


# Perl: SOMFY_RTS_Crypt
def rts_crypt(operation: str, data: str) -> str:
    res = data[:2]
    for idx in range(1, 7):
        high = hex_(data[idx * 2 : idx * 2 + 2])
        ref = res if operation == "e" else data
        low = hex_(ref[(idx - 1) * 2 : idx * 2])
        res += f"{high ^ low:02X}"
    return res


# Perl: SOMFY_RTS_Check
def rts_check(data: str) -> str:
    checksum = 0
    for idx in range(7):
        val = hex_(data[idx * 2 : idx * 2 + 2])
        if idx == 1:
            val &= 0xF0
        checksum = checksum ^ val ^ (val >> 4)
    return f"{checksum & 0x0F:X}"


def is_switch(record: DeviceRecord) -> int:
    """Perl: SOMFY_isSwitch (2 or 4 for switches, else 0)."""
    match = re.search(r"switch(\d)$", str(record.attr("model", "")))
    return int(match.group(1)) if match else 0


def is_remote(record: DeviceRecord) -> bool:
    """Perl: SOMFY_isRemote."""
    return str(record.attr("model", "")).endswith("remote")


def _true(value: object) -> bool:
    return value not in (None, "", "0", 0)


def _disabled(record: DeviceRecord) -> bool:
    """Perl: IsDisabled (attribute disable; disabledForIntervals is not ported)."""
    return _true(record.attr("disable"))


# Perl: SOMFY_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if not words:
        raise DeviceError("wrong syntax: define <name> SOMFY address [encryption-key] [rolling-code]")
    address = words[0]
    if not re.fullmatch(r"[a-fA-F0-9]{6}", address):
        raise DeviceError("Define: wrong address format: specify a 6 digit hex value ")
    if len(words) > 1 and not re.fullmatch(r"[a-fA-F0-9]{2}", words[1]):
        raise DeviceError("Define: wrong encryption key format:specify a 2 digits hex value ")
    if len(words) == 3 and not re.fullmatch(r"[a-fA-F0-9]{4}", words[2]):
        raise DeviceError("Define: wrong rolling code format:specify a 4 digits hex value ")
    record = ctx.define(f"SOMFY_{address.upper()}", MODULE)
    record.attributes.setdefault("model", "somfyshutter")
    record.internals.update(ADDRESS=address.upper(), CODE=address.upper(), DEF=f"{address.upper()} ")
    record.internals.setdefault("move", "stop")
    if len(words) > 1:  # reading time 0 (1970), as FHEM
        update = ReadingsUpdate(record, 0)
        update.bulk("enc_key", words[1].upper())
        if len(words) == 3:
            update.bulk("rolling_code", words[2].upper())
            if _true(record.attr("autoStoreRollingCode")):
                store_roll_code(ctx, record, words[2].upper())
    return record


def _store(ctx: DeviceContext) -> dict[str, str]:
    return ctx.module_data.setdefault(MODULE, {})


# Perl: SOMFY_storeRollCode
def store_roll_code(ctx: DeviceContext, record: DeviceRecord, code: str | None) -> None:
    index = f"SOMFY_{record.internals['ADDRESS']}_rollingcode"
    if code is None:
        _store(ctx).pop(index, None)
    else:
        _store(ctx)[index] = code


# Perl: SOMFY_getRollCode
def get_roll_code(ctx: DeviceContext, record: DeviceRecord, auto_store: bool | None = None) -> str:
    rolling = str(record.reading("rolling_code", "0000")).upper()
    if auto_store is None:
        auto_store = _true(record.attr("autoStoreRollingCode", 0))
    if auto_store:
        stored = str(_store(ctx).get(f"SOMFY_{record.internals['ADDRESS']}_rollingcode", "0000")).upper()
        if not re.search(r"[0-9A-F]{4}", stored):
            stored = "0000"
        if hex_(stored) > hex_(rolling):
            rolling = stored
    return rolling


# Perl: SOMFY_SendCommand (SIGNALduino)
def send_command(ctx: DeviceContext, record: DeviceRecord, args: list[str]) -> list[Write]:
    if record.ignored or _disabled(record):
        return []
    cmd = args[0]
    if cmd == "z_custom" and (len(args) == 1 or (len(args) == 2 and not re.fullmatch(r"[a-fA-F0-9]{2}", args[1]))):
        raise DeviceError("Bad custom control code, use 2 digit hex codes only")
    command = C2B.get(cmd)
    if command is None:
        raise DeviceError(f"Unknown argument {cmd}, choose one of {' '.join(sorted(C2B))}")
    enckey = str(record.reading("enc_key", "A0")).upper()
    rolling = get_roll_code(ctx, record)
    if command == "XX":
        command = args[1]
    new_enc_key = enckey
    if not _true(record.attr("fixed_enckey", 0)) and not is_switch(record):
        new_enc_key = f"{(hex_(enckey) + 1) & 0xAF:02X}"
    new_rolling = f"{hex_(rolling) + 1:04X}"
    message = "s" + new_enc_key + command + new_rolling + str(record.internals["ADDRESS"]).upper()
    repeats = record.attr("repetition", "6")
    dec = message[1:9] + message[13:15] + message[11:13] + message[9:11]
    check = rts_check(dec)
    enc = rts_crypt("e", dec[:3] + check + dec[4:])
    writes = [Write("sendMsg", f"P43#{enc}#R{repeats}")]
    now = ctx.clock()
    for other in ctx.devices.values():  # all devices with the same address
        if other.module == MODULE and other.internals.get("ADDRESS") == record.internals["ADDRESS"]:
            update = ReadingsUpdate(other, now)
            update.bulk("enc_key", new_enc_key)
            update.bulk("rolling_code", new_rolling)
    if _true(record.attr("autoStoreRollingCode", 0)):
        store_roll_code(ctx, record, new_rolling)
    return writes


DRIVE = drive_mod.Drive(MODULE, send_command, SEND_COMMANDS, send_unknown_moves=True, somfy=True)


# Perl: SOMFY_getTestSets
def _allowed(record: DeviceRecord, cmd: str) -> bool:
    if is_remote(record):
        return False
    if cmd in SETS:
        return True
    return not is_switch(record) and cmd in SETS_ADDITION


def _choices(record: DeviceRecord) -> str:
    if is_remote(record):
        return ""
    items = dict(SETS)
    if not is_switch(record):
        items.update(SETS_ADDITION)
    return " ".join(f"{k}:{v}" for k, v in sorted(items.items()))


def _internal_set(
    ctx: DeviceContext, record: DeviceRecord, mode: str, words: list[str]
) -> tuple[list[Write], list[tuple[str, Any]]]:
    if record.ignored or _disabled(record):
        return [], []
    return drive_mod.internal_set(
        DRIVE,
        ctx,
        record,
        mode,
        words,
        lambda c: _allowed(record, c),
        lambda: _choices(record),
        bool(is_switch(record)),
    )


# Perl: SOMFY_Set
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    if re.search("(virtual|send)", cmd.lower()):
        mode, words = cmd, args
    else:
        mode, words = "send", [cmd, *args]
    writes, values = _internal_set(ctx, record, mode, words)
    others = tuple(
        device_message(
            _SET_MSG,
            other,
            MODULE,
            [("enc_key", other.reading("enc_key")), ("rolling_code", other.reading("rolling_code"))],
        )
        for other in ctx.devices.values()
        if writes
        and other is not record
        and other.module == MODULE
        and other.internals.get("ADDRESS") == record.internals.get("ADDRESS")
    )
    if writes:
        values = [*values, ("enc_key", record.reading("enc_key")), ("rolling_code", record.reading("rolling_code"))]
    return SetResult(tuple(writes), device_message(_SET_MSG, record, MODULE, values), others)


def check_attr(record: DeviceRecord, name: str, value: str) -> dict[str, str]:
    """Perl: SOMFY_Attr (the drive times)."""
    return drive_mod.check_timing_attr(record, name, value, MODULE)


# Perl: SOMFY_DispatchRemoteCmd
def dispatch_remote_cmd(ctx: DeviceContext, record: DeviceRecord, cmd: str) -> list[DeviceMessage]:
    if cmd in ("10", "B0"):
        cmd = "11"  # use "stop" instead of "go-my" / "blind"
    txtcmd = CODES.get(cmd)
    raw = record.attr("rawDevice")
    found: list[DeviceMessage] = []
    if not txtcmd or raw is None:
        return found
    for rawdev in str(raw).upper().split():
        for target in [d for d in ctx.devices.values() if d.module == MODULE and d.internals.get("ADDRESS") == rawdev]:
            try:
                _, values = _internal_set(ctx, target, "virtual", [txtcmd])
            except DeviceError:
                continue
            found.append(device_message(_SET_MSG, target, MODULE, values))
    return found


# Perl: SOMFY_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    data = msg.dmsg
    enc = data[2:]
    if len(enc) not in (14, 20) or not re.fullmatch(r"[0-9A-F]+", enc):
        return []
    dec = rts_crypt("d", enc)
    if rts_check(dec) != dec[3:4]:
        return []  # "Somfy RTS checksum error"
    data = data[:2] + dec
    if data[:2] in ("Yr", "Yt"):
        return []
    if len(data) != 16:
        return []
    address = (data[14:16] + data[12:14] + data[10:12]).upper()
    cmd = f"{hex_(data[4:6]) & 0xF0:X}"
    if cmd == "10":
        cmd = "11"  # use "stop" instead of "go-my"
    new_state = CODES.get(cmd)
    targets = [d for d in ctx.devices.values() if d.module == MODULE and d.internals.get("ADDRESS") == address]
    if not targets:  # FHEM: UNDEFINED SOMFY_<address> SOMFY <address> <enc key> <rolling code> -> autocreate
        targets = [define(ctx, [address, data[2:4], data[6:10]])]
    found: list[DeviceMessage] = []
    for record in targets:
        if record.ignored or _disabled(record):
            return []
        update = ReadingsUpdate(record, ctx.clock())
        update.bulk("received", cmd)
        update.bulk("parsestate", new_state)
        found.append(device_message(msg, record, str(record.attr("model", MODULE)), update.values))
        if is_remote(record):
            found += dispatch_remote_cmd(ctx, record, cmd)
    return found


def commands(record: DeviceRecord) -> list[str]:
    if is_remote(record):
        return []
    items = list(SETS)
    if not is_switch(record):
        items += list(SETS_ADDITION)
    return sorted(items)


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


def _position(record: DeviceRecord, percent: int) -> list[str] | None:
    if drive_mod.timing_values(record) is None:
        return None
    return ["pos", str(drive_mod.pos_for_closed_percent(record, percent))]


def _moving(record: DeviceRecord) -> str | None:
    if record.internals.get("updateState") is None:
        return None
    return {"on": "closing", "off": "opening"}.get(str(record.internals.get("move")))


register(
    MODULE,
    parse,
    match=r"^Ys..............",
    define=define,
    set_=set_,
    commands=commands,
    cover=Cover(
        "off",
        "on",
        "stop",
        drive_mod.closed_percent,
        _position,
        _moving,
        lambda r: not is_remote(r) and not is_switch(r),
    ),
    attr=check_attr,
)
