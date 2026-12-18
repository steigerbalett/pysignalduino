"""Port of FHEM/14_SD_Keeloq.pm (github.com/fhem/SD_Keeloq, 2021-08-12): KeeLoq remotes (P87, P88).

JaroLift TDRC 16W / TDRCT 04W (P87), enjoy motors HS, PR3_4207_002,
RP_S1_HS_RF11, Roto and Waeco MA650 TX (HCS300/301, P88).

Without the keys (attributes ``KeeLoq_NLF``, ``MasterMSB``, ``MasterLSB``,
which the user must buy from the manufacturer) the messages are received
with the plain part only (serial, button, battery). With the keys the hopping
code is decrypted and JaroLift motors can be sent to (``Serial_send``).
enjoy motors HS can repeat a received message or the attribute
``RollingCodes``.

Not ported: the FHEMWEB user interface (``UI``, ``ShowIcons``, ``ChannelNames``
tables, reading ``DDSelected``). Added: a JaroLift ``set up`` without channel
uses ``ChannelFixed`` (FHEM needs the channel), so HA can show a cover for it.
"""

from __future__ import annotations

import re
from typing import Any

from .._perl import bin_str, num
from ..parser import DecodedMessage
from . import Cover, DeviceError, DeviceMessage, SetResult, Write, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "SD_Keeloq"

JARO_CHANNELS = {n: f"{n - 1:04b}" for n in range(1, 17)}
MODELS: dict[str, dict[str, Any]] = {
    "enjoy_motors_HS": {"Button": {"stop": "1000", "up": "1010", "down": "1100"}, "Protocol": "P88"},
    "JaroLift": {
        "Button": {
            "up": "1000",
            "stop": "0100",
            "down": "0010",
            "learn": "0001",
            "shade": "0101",
            "shade_learn": "",
            "updown": "1010",
        },
        "Channel": JARO_CHANNELS,
        "Protocol": "P87",
    },
    "PR3_4207_002": {"Button": {"one": "0010", "two": "0100", "three": "1000", "four": "0001"}, "Protocol": "P88"},
    "RP_S1_HS_RF11": {"Button": {"one": "1000", "two": "0010", "one+two": "1010"}, "Protocol": "P88"},
    "Roto": {"Button": {"up": "0100", "down": "1001", "stop": "0001"}, "Protocol": "P88"},
    "Waeco_MA650_TX": {"Button": {"blue": "0010", "grey": "0100", "blue+grey": "0110"}, "Protocol": "P88"},
    "unknown": {"Protocol": "any"},
}
NEEDS_KEYS = "Please input KeeLoq_NLF, MasterMSB and MasterLSB Key!"


def _bit(value: int, bit: int) -> int:
    """Perl: SD_Keeloq_bitRead."""
    return (value >> bit) & 0x01


def _nlf(record: DeviceRecord) -> int:
    text = str(record.attr("KeeLoq_NLF", ""))
    return int(text, 16) if text.lower().startswith("0x") else int(num(text))


# Perl: SD_Keeloq_encrypt
def encrypt(x: int, key_high: int, key_low: int, nlf: int) -> int:
    for r in range(528):
        key_bit_no = r & 63
        key_bit = _bit(key_low, key_bit_no) if key_bit_no < 32 else _bit(key_high, key_bit_no - 32)
        index = _bit(x, 1) + 2 * _bit(x, 9) + 4 * _bit(x, 20) + 8 * _bit(x, 26) + 16 * _bit(x, 31)
        bit_val = _bit(x, 0) ^ _bit(x, 16) ^ _bit(nlf, index) ^ key_bit
        x = ((x >> 1) & 0xFFFFFFFF) ^ (bit_val << 31)
    return x


# Perl: SD_Keeloq_decrypt
def decrypt(x: int, key_high: int, key_low: int, nlf: int) -> int:
    for r in range(528):
        key_bit_no = (15 - r) & 63
        key_bit = _bit(key_low, key_bit_no) if key_bit_no < 32 else _bit(key_high, key_bit_no - 32)
        index = _bit(x, 0) + 2 * _bit(x, 8) + 4 * _bit(x, 19) + 8 * _bit(x, 25) + 16 * _bit(x, 30)
        bit_val = _bit(x, 31) ^ _bit(x, 15) ^ _bit(nlf, index) ^ key_bit
        x = ((x << 1) & 0xFFFFFFFF) ^ bit_val
    return x


def _hex(text: str) -> int:
    """Perl hex() of "0x..." attributes."""
    return int(text, 16) if text else 0


# Perl: Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    if not words or len(words) > 2:
        raise DeviceError("wrong syntax: define <name> SD_Keeloq <Serial> <optional IODEV>")
    if not re.match(r"^[0-9a-fA-F]{6,7}", words[0]):
        raise DeviceError(f"ERROR: your <Serial> {words[0]} is wrong! Please use only hexadecimal input.")
    record = ctx.define(f"SD_Keeloq_{words[0]}", MODULE)
    record.internals.update(DEF=words[0], CODE=words[0])
    record.attributes.setdefault("model", "JaroLift" if len(words[0]) == 6 else "unknown")
    return record


def check_attr(record: DeviceRecord, name: str, value: str) -> None:
    """Perl: Attr (the value checks)."""
    model = str(record.attr("model", "unknown"))
    if name in ("MasterLSB", "MasterMSB", "KeeLoq_NLF") and not re.fullmatch(r"0x[a-fA-F0-9]{8}", value):
        raise DeviceError(f"ERROR: wrong {name} key format! [only in hex format | example: 0x23ac34de]")
    if model == "JaroLift":
        if name == "addGroups" and not re.fullmatch(r"[a-zA-Z0-9_\-äÄüÜöÖ:,\s]+[^,.:\D]", value):
            raise DeviceError(f"ERROR: wrong {name} syntax!\nexample: South:1,3,5 North:2,4")
        if name == "Serial_send" and not re.match(r"^[0-9a-fA-F]{4}00", value):
            raise DeviceError(
                f"ERROR: your {name} attribut with value {value} is wrong!\nOnly support values with 00 at END!"
            )
        if name == "ChannelFixed" and num(value) > num(record.attr("Channels", 1)):
            raise DeviceError(f"ERROR: your {name} attribut with value {value} is wrong!")
    if name == "Serial_send" and str(record.reading("serial_receive", 0)) == value:
        raise DeviceError("ERROR: your value must be different from the reading serial_receive!")
    if model in ("Roto", "Waeco_MA650_TX", "unknown") and name in (
        "addGroups", "Channels", "ChannelNames", "ChannelFixed", "LearnVersion", "ShowIcons", "ShowLearn", "ShowShade",
    ):  # fmt: skip
        raise DeviceError(f"ERROR: the attribute {name} are not support on typ {model}")
    if model == "enjoy_motors_HS" and name == "RollingCodes":
        codes = rolling_codes(value)
        if not codes:
            raise DeviceError('ERROR: The command must informat { "down" => "P88#0x0123456789ABCDEF0#R1", }')
        for button, dmsg in codes.items():
            if button not in MODELS[model]["Button"]:
                raise DeviceError(f'ERROR: your button "{button}" is not allowed!')
            if not re.fullmatch(r"P88#0x[A-Fa-f0-9]+(#R\d)", dmsg):
                raise DeviceError(f'ERROR: DMSG "{dmsg}" from button {button} contains invalid characters!')


def rolling_codes(text: str) -> dict[str, str]:
    """The Perl hash of attribute RollingCodes (``{ "down" => "P88#0x...#R1", ... }``), without eval."""
    return dict(re.findall(r"""["']?([\w+]+)["']?\s*=>\s*["']([^"']+)["']""", text))


def _has_keys(record: DeviceRecord) -> bool:
    return all(record.attr(a, "") != "" for a in ("MasterMSB", "MasterLSB", "KeeLoq_NLF"))


def _channels(record: DeviceRecord, arg: str) -> list[str]:
    """The channels of a JaroLift set argument: channel, group of addGroups or a list of both."""
    groups = str(record.attr("addGroups", "")).split()
    found: list[str] = []
    for item in arg.split(","):
        if re.fullmatch(r"\d+", item):
            found.append(item)
            continue
        for group in groups:
            gname, _, chans = group.partition(":")
            if gname == item:
                found += chans.split(",")
                break
        else:
            raise DeviceError(f"ERROR: {arg} is not support!")
    return found


# Perl: Set
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    model = str(record.attr("model", "unknown"))
    serial_send = str(record.attr("Serial_send", ""))
    repeats = int(num(record.attr("Repeats", 3)))
    if model == "JaroLift":
        if not args and record.attr("ChannelFixed") is not None:
            args = [str(record.attr("ChannelFixed"))]
        if not args:
            raise DeviceError("ERROR: no set value specified!")
        if len(args) > 1:
            raise DeviceError("ERROR: too much set value specified!")
        if not _has_keys(record):
            missing = next(a for a in ("MasterMSB", "MasterLSB", "KeeLoq_NLF") if record.attr(a, "") == "")
            raise DeviceError(f"ERROR: no value, set Attributes {missing} please!")
        if serial_send == "":
            raise DeviceError("ERROR: no value, set Attributes Serial_send please!")
        if cmd not in MODELS[model]["Button"]:
            raise DeviceError(
                f"ERROR: command {cmd} is not support!\n\ncommands are: {' | '.join(sorted(MODELS[model]['Button']))}"
            )
        channels = _channels(record, args[0])
        for chan in channels:
            if int(chan) < 1 or int(chan) > 16:
                raise DeviceError(f"ERROR: your channels {args[0]} are not support! (not in list - failed 3)")
            if int(chan) > int(num(record.attr("Channels", 1))) and re.fullmatch(r"\d", args[0]):
                active = record.attr("Channels", 1)
                raise DeviceError(f"ERROR: channel {args[0]} is not activated! you have activated {active} Channels.")
        learning = str(record.attr("LearnVersion", "old"))
        steps: list[str]
        if learning != "old" and cmd == "learn":
            steps = ["updown", "stop"]  # LearnVersion new
        elif cmd == "shade_learn":
            steps = ["stop"] * 4  # userreport: 4 repeats only
        else:
            steps = [cmd]
        nlf = _nlf(record)
        msb, lsb = _hex(str(record.attr("MasterMSB"))), _hex(str(record.attr("MasterLSB")))
        writes = []
        update = ReadingsUpdate(record, ctx.clock())
        channel = int(channels[0])
        bit0to7 = "".join("1" if str(n) in channels else "0" for n in range(1, 9))[::-1]
        bit64to71 = "".join("1" if str(n) in channels else "0" for n in range(9, 17))[::-1]
        serial_bits = f"{int(serial_send, 16):024b}"
        device_key = int(serial_bits + JARO_CHANNELS[channel], 2)
        for step in steps:
            buttonbits = MODELS[model]["Button"]["stop" if step == "shade" else step]
            counter = int(num(record.reading("counter_send", 0))) + 1
            key_lsb = decrypt(device_key | 0x20000000, msb, lsb, nlf)
            key_msb = decrypt(device_key | 0x60000000, msb, lsb, nlf)
            disc = bit0to7 + "0000" + JARO_CHANNELS[channel]  # Hopcode
            result = (int(disc, 2) << 16) | counter
            encoded = encrypt(result, key_msb, key_lsb, nlf)
            bits = (
                f"{encoded:032b}"[::-1]
                + JARO_CHANNELS[channel][::-1]
                + serial_bits[::-1]
                + buttonbits[::-1]
                + bit64to71[::-1]
            )
            step_repeats = 15 if step == "shade" else repeats
            writes.append(Write("sendMsg", f"P87#{bits}P#R{step_repeats}"))
            update.bulk("button", step)
            update.bulk("channel", channel)
            update.bulk("counter_send", counter)
            update.bulk("state", f"send {step}")
            for chan in channels:
                update.bulk(f"LastAction_Channel_{int(chan):02d}", step)
            update.bulk("channel_control", "no" if len(channels) == 1 else ",".join(channels))
        return SetResult(tuple(writes), device_message(_SET_MSG, record, model, update.values))

    if model == "enjoy_motors_HS":
        if args:
            raise DeviceError("ERROR: no set value specified!")
        if cmd not in MODELS[model]["Button"]:
            raise DeviceError(f"ERROR: command {cmd} is not support!")
        bit_msg = record.internals.get("bitMSG")
        codes = rolling_codes(str(record.attr("RollingCodes", "")))
        msg = codes.get(cmd, "")
        if msg == "":
            if not bit_msg:
                raise DeviceError("ERROR: no message received yet and no RollingCodes for this button")
            encoded = bit_msg[:32]
            serial_rev = f"{int(str(record.internals['DEF']), 16):028b}"[::-1]
            bits = encoded + serial_rev + MODELS[model]["Button"][cmd][::-1] + bit_msg[64:65] + bit_msg[65:66]
            bits += bit_msg[66:68]
            msg = f"P88#0x{int(encoded, 2):08X}{int(bits[32:64], 2):08X}{int(bits[64:68], 2):01X}#R{repeats}"
        update = ReadingsUpdate(record, ctx.clock())
        update.bulk("button", cmd)
        update.bulk("state", f"send {cmd}")
        return SetResult((Write("sendMsg", msg),), device_message(_SET_MSG, record, model, update.values))

    if model in ("PR3_4207_002", "RP_S1_HS_RF11", "Roto", "Waeco_MA650_TX"):
        if not _has_keys(record) or serial_send == "":
            raise DeviceError(
                "ERROR: no value, set Attributes MasterMSB, MasterLSB, KeeLoq_NLF and Serial_send please!"
            )
        raise DeviceError(f"ERROR: the function from model {model} are in development!")
    raise DeviceError(f"ERROR: model {model} can not send")


def _rev(text: str) -> str:
    return text[::-1]


# Perl: Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    raw = msg.dmsg.split("#")[1]
    hlen = len(raw)
    bit_data = bin_str(raw)
    if hlen == 17:
        devicedef = f"{int(_rev(bit_data[32:60]), 2):07X}"
    elif hlen == 18:
        devicedef = f"{int(_rev(bit_data[36:60]), 2):06X}"
    else:
        return []
    record = ctx.get(f"SD_Keeloq_{devicedef}")
    if record is None:  # FHEM: UNDEFINED -> autocreate
        record = define(ctx, [devicedef])
    if record.ignored:
        return []
    model = str(record.attr("model", "unknown"))
    record.internals["lastMSG"] = raw
    record.internals["bitMSG"] = bit_data
    encrypted = not _has_keys(record)
    info = NEEDS_KEYS if encrypted else "none"
    # Perl: ( reverse(substr(...)), 'encrypted' )[$encrypted] - reverse in list context does not reverse
    counter: Any = "encrypted" if encrypted else bit_data[16:32]
    modus = "only_limited" if encrypted else "all_functions"
    serial = _rev(bit_data[32:60])
    button: Any = _rev(bit_data[60:64])
    group_value: Any = None
    channel: Any = None
    bit0to7: Any = None
    bit8to15: Any = None
    vlow: str | None = None
    rpt: str | None = None
    group8_15_zeros = 0
    bit0to15 = bit16to27 = bit28to31 = ""

    if model == "JaroLift":
        bit0to7 = "encrypted" if encrypted else bit_data[0:8]  # list context, see counter
        bit8to15 = "encrypted" if encrypted else bit_data[8:16]
        bit64to71 = _rev(bit_data[64:72])
        groups8_15 = list(_rev(bit64to71))
        group_value = "".join(f"{i + 9}," for i in range(8) if i < len(groups8_15) and groups8_15[i] == "1")
        group8_15_zeros = bit64to71.count("0")
        if group8_15_zeros == 8:
            group_value = "< 9"
        group_value = group_value.rstrip(",") if group_value.endswith(",") else group_value
        button = next((k for k, v in MODELS[model]["Button"].items() if v == button), None)
        bits = _rev(bit_data[32:36])
        channel = next((k for k, v in JARO_CHANNELS.items() if v == bits), None)
    elif model in ("enjoy_motors_HS", "PR3_4207_002", "RP_S1_HS_RF11", "Roto", "Waeco_MA650_TX"):
        vlow = bit_data[64:65]
        rpt = bit_data[65:66]
        button = next((k for k, v in MODELS[model]["Button"].items() if v == button), None)
        bit0to15 = _rev(bit_data[0:16])
        bit16to27 = _rev(bit_data[16:28])
        bit28to31 = _rev(bit_data[28:32])
    if model == "enjoy_motors_HS":
        channel = f"{(int(raw[8:9], 16) >> 2) + 1:x}"

    serial_num = int(serial, 2)
    counter_decr = None
    state: str
    if not encrypted and model != "unknown":
        nlf = _nlf(record)
        msb, lsb = _hex(str(record.attr("MasterMSB"))), _hex(str(record.attr("MasterLSB")))
        hopcode = (
            (str(bit0to7) + str(bit8to15) + str(counter)) if model == "JaroLift" else bit0to15 + bit16to27 + bit28to31
        )
        hop = int(_rev(hopcode), 2)
        key_lsb = decrypt(serial_num | 0x20000000, msb, lsb, nlf)
        key_msb = decrypt(serial_num | 0x60000000, msb, lsb, nlf)
        decoded = f"{decrypt(hop, key_msb, key_lsb, nlf):032b}"
        if model == "JaroLift":
            bit0to7 = decoded[0:8]
            counter_decr = int(decoded[16:32], 2)
            group0_7 = "".join(f"{i + 1}," for i, c in enumerate(_rev(bit0to7)) if c == "1")
            if group8_15_zeros == 8 and group0_7 != "":
                group_value = ""
            if group8_15_zeros == 8 and group0_7 == "":
                group_value = "16"
            group0_7 = group0_7.rstrip(",") if group0_7.endswith(",") else group0_7
            group_value = f"{group0_7},{group_value}".strip(",")
            if re.fullmatch(r"\d+", group_value):
                group_value = "no"
            bit8to15 = next((k for k, v in JARO_CHANNELS.items() if v == decoded[12:16]), None)
            if group_value == "no":
                state = f"receive {button} on single control"
            elif group_value == "< 9":
                state = f"receive {button} on single control or group control"
            else:
                state = f"receive {button} group control"
        else:
            counter_decr = int(decoded[0:16], 2)
            state = f"receive {button}"
    else:
        state = "Please change your model via attribut!" if model == "unknown" else "receive"

    update = ReadingsUpdate(record, ctx.clock())
    update.bulk("button", button)
    update.bulk("channel", channel)
    if group_value is not None:
        update.bulk("channel_control", group_value)
    if counter_decr is not None:
        update.bulk("counter_receive", counter_decr)
    if bit8to15 is not None:
        update.bulk("last_digits", bit8to15)
    if rpt is not None:
        update.bulk("repeat_message", "no" if rpt == "0" else "yes")
    if vlow is not None:
        update.bulk("batteryState", "ok" if vlow == "0" else "low")
    update.bulk("serial_receive", devicedef)
    update.bulk("state", state)
    if model != "enjoy_motors_HS":
        update.bulk("user_modus", modus)
        update.bulk("user_info", info)
    if model == "JaroLift":
        if group_value == "no":
            update.bulk(f"LastAction_Channel_{int(num(channel)):02d}", button)
        elif group_value not in ("no", "< 9"):
            for chan in str(group_value).split(","):
                if chan:
                    update.bulk(f"LastAction_Channel_{int(num(chan)):02d}", button)
    return [device_message(msg, record, model, update.values)]


def commands(record: DeviceRecord) -> list[str]:
    model = str(record.attr("model", "unknown"))
    if model == "JaroLift":
        if _has_keys(record) and record.attr("Serial_send", "") != "":
            return sorted(MODELS[model]["Button"])
        return []
    if model == "enjoy_motors_HS":
        if record.internals.get("bitMSG") or record.attr("RollingCodes"):
            return sorted(MODELS[model]["Button"])
    return []


_SET_MSG = DecodedMessage("", "", "", "", None, None, MODULE)


def _is_cover(record: DeviceRecord) -> bool:
    model = str(record.attr("model", ""))
    if model == "JaroLift":
        return record.attr("ChannelFixed") is not None and bool(commands(record))
    return model == "enjoy_motors_HS" and bool(commands(record))


def _closed(record: DeviceRecord) -> int | None:
    return {"up": 0, "down": 100}.get(str(record.reading("button")))


register(
    MODULE,
    parse,
    match=r"^P(?:87|88)#.*",
    autocreate={r"SD_Keeloq_.*": "5:180"},
    define=define,
    set_=set_,
    commands=commands,
    cover=Cover("up", "down", "stop", _closed, applies=_is_cover),
    attr=check_attr,
)
