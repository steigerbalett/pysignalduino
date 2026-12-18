"""Port of FHEM/36_WMBUS.pm (fhem-mirror): Wireless M-Bus meters (modes S, T and C; 868 MHz).

The parser is :mod:`._wmbus` (WMBus.pm). The device id is FHEM's autocreate
name ``WMBUS_<manufacturer>_<ident no>_<version>_<type>``; the define is
``<manufacturer> <ident no> <version> <type>`` (or a raw message ``b...``).
Encrypted meters need the attribute ``AESkey`` (32 hex digits).

Differences: the IO device's ``MessageEncoding`` internal is kept on the
device. ``set rawmsg`` parses the message given, the Letrika commands
(``requestCurrentPower``) are not ported (FHEM sends nothing useful through a
SIGNALduino for them). ``useVIFasReadingName`` changes the reading names from
the next message on (FHEM re-parses the last raw message at once).
"""

from __future__ import annotations

import re
from typing import Any

from ..parser import DecodedMessage
from . import DeviceError, DeviceMessage, SetResult, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate
from ._wmbus import CI_RESP_12, ERR_MSG_TOO_SHORT, FRAME_TYPE_B, TL_BLOCK_SIZE, WMBus, type2string

MODULE = "WMBUS"


# Perl: WMBUS_RSSIAsRaw
def rssi_as_raw(rssi: float | None) -> str:
    if rssi is None:
        return ""
    raw = (rssi + 74) * 2 + 256 if rssi < -74 else (rssi + 74) * 2
    return f"{int(raw):02X}"


# Perl: WMBUS_HandleEncoding
def handle_encoding(mb: WMBus, msg: str) -> tuple[str, float | None, str]:
    encoding = "CUL"
    msg, _, rssi_text = msg.partition("::")
    rssi = float(rssi_text) if rssi_text else None
    if msg[1:4] == "AMB":
        encoding = "AMB"
        mb.set_crc_size(0)
        msglen = f"{int(msg[4:5], 16) - 1:1x}"
        msg = "b" + msglen + msg[5:]
    else:
        if msg[1:2] == "Y":
            mb.set_frame_type(FRAME_TYPE_B)
            msg = "b" + msg[2:]
        msg += rssi_as_raw(rssi)
    return msg, rssi, encoding


def _pack(hexes: str) -> bytes:
    """Perl: pack('H*', ...) (an odd last digit is padded with 0)."""
    hexes = re.sub(r"[^0-9A-Fa-f]", "0", hexes)
    if len(hexes) % 2:
        hexes += "0"
    return bytes.fromhex(hexes)


def _address(mb: WMBus) -> str:
    return "_".join(str(v) for v in (mb.manufacturer, mb.afield_id, mb.afield_ver, mb.afield_type))


def _device(ctx: DeviceContext, addr: str) -> DeviceRecord | None:
    return next((r for r in ctx.devices.values() if r.module == MODULE and r.internals.get("addr") == addr), None)


# Perl: WMBUS_Define
def define(ctx: DeviceContext, words: list[str]) -> DeviceRecord:
    mb: WMBus | None = None
    internals: dict[str, Any] = {}
    if len(words) not in (1, 4, 5):
        raise DeviceError(
            "wrong syntax: define <name> WMBUS <ManufacturerID> <SerialNo> <Version> <Type> [<MessageEncoding>]"
            "|b[<MessageEncoding>]<HexMessage>"
        )
    if len(words) == 1:
        mb = WMBus()
        msg, _rssi, internals["MessageEncoding"] = handle_encoding(mb, words[0])
        min_size = (mb.get_crc_size() + TL_BLOCK_SIZE) * 2
        if not re.search(rf"b[a-zA-Z0-9]{{{min_size},}}", msg):
            raise DeviceError(
                "a WMBus message must match the pattern b[<MessageEncoding>]<HexMessage> and <HexMessage> "
                f"must be a least {min_size} bytes long: {msg}"
            )
        if not mb.parse_link_layer(_pack(msg[1:])):
            error = f"failed to parse msg: {mb.errormsg}"
            if mb.errorcode == ERR_MSG_TOO_SHORT and internals["MessageEncoding"] == "CUL":
                error += ". Please make sure that TTY_BUFSIZE in culfw is at least two times the message length + 1"
            raise DeviceError(error)
        internals.update(
            Manufacturer=mb.manufacturer, IdentNumber=mb.afield_id, Version=mb.afield_ver, DeviceType=mb.afield_type
        )
        if mb.errormsg:
            internals["Error"] = mb.errormsg
    else:
        encoding = "CUL"
        if not re.search(r"[A-Z]{3}", words[0]):
            raise DeviceError(f"{words[0]} is not a valid WMBUS manufacturer id")
        if not re.search(r"[0-9]{1,8}", words[1]):
            raise DeviceError(f"{words[1]} is not a valid WMBUS serial number")
        if not re.search(r"[0-9]{1,2}", words[2]):
            raise DeviceError(f"{words[2]} is not a valid WMBUS version")
        if not re.search(r"[0-9]{1,2}", words[3]):
            raise DeviceError(f"{words[3]} is not a valid WMBUS type")
        if len(words) == 5:
            encoding = words[4]
        if encoding not in ("CUL", "AMB"):
            raise DeviceError(f"{encoding} isn't a supported encoding, use either CUL or AMB")
        internals.update(
            Manufacturer=words[0], IdentNumber=f"{int(re.sub(r'\D', '', words[1]) or 0):08d}", Version=words[2],
            DeviceType=words[3], MessageEncoding=encoding,
        )  # fmt: skip
    addr = "_".join(str(internals[k]) for k in ("Manufacturer", "IdentNumber", "Version", "DeviceType"))
    device_id = f"WMBUS_{addr}"
    other = _device(ctx, addr)
    if other is not None and other.device_id != device_id:
        raise DeviceError(f"WMBUS device {addr} already used for {other.device_id}.")
    record = ctx.define(device_id, MODULE)
    record.internals.update(internals, addr=addr)
    record.internals["DEF"] = " ".join(
        str(internals[k]) for k in ("Manufacturer", "IdentNumber", "Version", "DeviceType")
    )
    record.internals["DeviceMedium"] = type2string(int(internals["DeviceType"]))
    if mb is not None:
        _set_rssi(record, mb, ReadingsUpdate(record, ctx.clock()))
        if mb.parse_application_layer():
            set_readings(record, mb, ReadingsUpdate(record, ctx.clock()))
        else:
            record.internals["Error"] = mb.errormsg
    return record


# Perl: WMBUS_SetRSSI
def _set_rssi(record: DeviceRecord, mb: WMBus, update: ReadingsUpdate) -> None:
    data = mb.remaining_data
    if data is not None and len(data) >= 2:
        lqi, raw = data[0], data[1]
        rssi = (raw - 256) / 2 - 74 if raw >= 128 else raw / 2 - 74
        update.bulk("RSSI", int(rssi) if rssi == int(rssi) else rssi)
        update.bulk("LQI", lqi)


def _attr_true(record: DeviceRecord, name: str, default: str = "0") -> bool:
    return str(record.attr(name, default)) not in ("0", "")


# Perl: WMBUS_SetReadings
def set_readings(record: DeviceRecord, mb: WMBus, update: ReadingsUpdate) -> None:
    if mb.cifield == CI_RESP_12:
        record.internals.update(
            Meter_Id=mb.meter_id, Meter_Manufacturer=mb.meter_manufacturer, Meter_Version=mb.meter_vers,
            Meter_Dev=mb.meter_devtypestring, Access_No=mb.access_no, Status=mb.status,
        )  # fmt: skip
    # Perl: decode master messages only if ignoreMasterMessages (default 1) ... as written in 36_WMBUS.pm
    if mb.decrypted and (mb.sent_from_master == 0 or _attr_true(record, "ignoreMasterMessages", "1")):
        use_vif = _attr_true(record, "useVIFasReadingName")
        for block in mb.datablocks:
            if _attr_true(record, "ignoreUnknownDataBlocks") and block["type"] == "MANUFACTURER SPECIFIC":
                continue
            if use_vif:
                base = f"{block['storageNo']}_{block['type']}"
                if block.get("extension_value") is not None:
                    base += f"_{block['extension_value']}"
            else:
                base = str(block["number"])
                update.bulk(f"{base}_type", block["type"])
                update.bulk(f"{base}_storage_no", block["storageNo"])
                if block.get("extension_value") is not None:
                    update.bulk(f"{base}_extension_value", block["extension_value"])
            update.bulk(f"{base}_value", block["value"])
            update.bulk(f"{base}_unit", block["unit"])
            update.bulk(f"{base}_value_type", block["functionFieldText"])
            if block.get("extension_unit") is not None:
                update.bulk(f"{base}_extension_unit", block["extension_unit"])
            if block.get("errormsg"):
                update.bulk(f"{base}_errormsg", block["errormsg"])
        update.bulk("batteryState", "low" if mb.status & 4 else "ok")
        _set_device_specific_readings(record, mb, update)
    update.bulk("is_encrypted", mb.is_encrypted)
    update.bulk("decryption_ok", mb.decrypted)
    update.bulk("state", mb.statusstring if mb.decrypted else "decryption failed")
    if _attr_true(record, "rawmsg_as_reading"):
        # Perl: "Y" if frame type B, else "" . hex (precedence: the hex is only there for frame type A)
        update.bulk("rawmsg", "Y" if mb.get_frame_type() == FRAME_TYPE_B else mb.msg.hex())


# Perl: WMBUS_SetDeviceSpecificReadings
def _set_device_specific_readings(record: DeviceRecord, mb: WMBus, update: ReadingsUpdate) -> None:
    if mb.manufacturer == "FFD":
        if mb.afield_ver == 1:
            if mb.afield_type == 2:
                value = record.reading("1_value", 0)
                update.bulk("energy", _num(value) / 1000)
                update.bulk("unit", "kWh")
            elif mb.afield_type in (3, 7):
                update.bulk("volume", record.reading("1_value", 0))
                update.bulk("unit", "m³")
    elif mb.afield_type in (3, 7):
        for block in mb.datablocks:
            if block["type"] == "VIF_VOLUME" and block["functionFieldText"] == "Instantaneous value":
                update.bulk("volume", block["value"])
                update.bulk("unit", block["unit"])


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


# Perl: WMBUS_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    raw = msg.dmsg
    if not raw.startswith("b"):
        return []
    mb = WMBus()
    text, _rssi, encoding = handle_encoding(mb, raw)
    if text[0:8].upper() == "1144FF03":  # Perl compares with the leading "b": never true
        return []
    if not mb.parse_link_layer(_pack(text[1:])):
        return []
    addr = _address(mb)
    record = _device(ctx, addr)
    if record is None:
        try:
            record = define(ctx, [raw])  # Perl: return "UNDEFINED WMBUS_$addr WMBUS $rawMsg"
        except DeviceError:
            return []
        update = ReadingsUpdate(record, ctx.clock())
        update.values = [(n, r.value) for n, r in record.readings.items()]
        return [device_message(msg, record, _model(mb), update.values)]
    if record.ignored:
        return []
    record.internals["rawMsg"] = raw
    record.internals["MessageEncoding"] = encoding
    record.internals["model"] = _model(mb)
    update = ReadingsUpdate(record, ctx.clock())
    _set_rssi(record, mb, update)
    aeskey = record.attr("AESkey")
    mb.aeskey = _pack(str(aeskey)) if aeskey else None
    if mb.parse_application_layer():
        set_readings(record, mb, update)
    else:
        update.bulk("state", mb.errormsg)
    return [device_message(msg, record, _model(mb), update.values)]


def _model(mb: WMBus) -> str:
    return "_".join(str(v) for v in (mb.manufacturer, mb.afield_type, mb.afield_ver))


# Perl: WMBUS_Attr (AESkey check)
def check_attr(record: DeviceRecord, name: str, value: str) -> None:
    if name == "AESkey" and not re.fullmatch(r"[0-9A-Fa-f]{32}", value):
        raise DeviceError("AESkey must be a 32 digit hexadecimal value")


def commands(record: DeviceRecord) -> list[str]:
    return ["rawmsg"]


# Perl: WMBUS_Set (rawmsg: parse the given message as if received)
def set_(ctx: DeviceContext, record: DeviceRecord, cmd: str, args: list[str]) -> SetResult:
    if cmd != "rawmsg":
        raise DeviceError(f"Unknown argument {cmd}, choose one of rawmsg")
    found = parse(DecodedMessage("", "b" + "".join(args), "", "MN"), ctx)
    message = next((m for m in found if m.device_id == record.device_id), None)
    if message is None:
        message = DeviceMessage(record.device_id, MODULE, MODULE, "", ())
    return SetResult((), message, tuple(m for m in found if m is not message))


register(MODULE, parse, match=r"^b.*", define=define, set_=set_, commands=commands, sends=False, attr=check_attr)
