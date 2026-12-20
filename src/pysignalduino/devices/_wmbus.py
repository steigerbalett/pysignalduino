"""Port of FHEM/WMBus.pm (fhem-mirror): the Wireless M-Bus parser behind 36_WMBUS.pm.

The VIF tables, device types and states are generated from WMBus.pm by
``tools/export_module_data.py --fhem`` into ``data/wmbus_tables.json``.

Differences: Perl walks the VIF tables in hash order (random); here the entry
with the most specific ``typeMask`` wins, then the order of the file (the
tables have no overlapping entries today). ``state2string`` lists the states
in ascending bit order. AES needs the ``cryptography`` package (extra
``pysignalduino[wmbus]``, Home Assistant ships it); without it an encrypted
message gives FHEM's "not installed" error. Perl's CBC decrypt with padding
mode 2 dies on a length that is no multiple of 16; that is the "fatal
decryption error" here too. An unencrypted ELL with session number
(CI 8D/8F) is checked against its own payload CRC; Perl reads the CRC from an
undefined payload there and always reports a CRC error.
"""

from __future__ import annotations

import json
import re
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

# AES (extra "wmbus"): imported with the module, not at the first encrypted message (in an event loop)
_CRYPTO: tuple[Any, Any, Any, Any] | None
try:
    from cryptography.hazmat.primitives import cmac
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
except ImportError:  # pragma: no cover
    _CRYPTO = None
else:
    _CRYPTO = (Cipher, algorithms, modes, cmac)

_TABLES: dict[str, Any] = json.loads(
    (Path(__file__).parent / "data" / "wmbus_tables.json").read_text(encoding="utf-8")
)["data"]

TL_BLOCK_SIZE = 10
LL_BLOCK_SIZE = 16
CRC_SIZE = 2

CI_RESP_4 = 0x7A
CI_RESP_12 = 0x72
CI_RESP_0 = 0x78
CI_ERROR = 0x70
CI_TL_4 = 0x8A
CI_TL_12 = 0x8B
CI_ELL_2 = 0x8C
CI_ELL_10 = 0x8E
CI_ELL_8 = 0x8D
CI_ELL_16 = 0x8F
CI_AFL = 0x90
CI_RESP_SML_4 = 0x7E
CI_RESP_SML_12 = 0x7F
CI_SND_UD_MODE_1 = 0x51
CI_SND_UD_MODE_2 = 0x55

DIF_NONE = 0x00
DIF_INT8 = 0x01
DIF_INT16 = 0x02
DIF_INT24 = 0x03
DIF_INT32 = 0x04
DIF_FLOAT32 = 0x05
DIF_INT48 = 0x06
DIF_INT64 = 0x07
DIF_READOUT = 0x08
DIF_BCD2 = 0x09
DIF_BCD4 = 0x0A
DIF_BCD6 = 0x0B
DIF_BCD8 = 0x0C
DIF_VARLEN = 0x0D
DIF_BCD12 = 0x0E
DIF_SPECIAL = 0x0F
DIF_IDLE_FILLER = 0x2F
DIF_EXTENSION_BIT = 0x80
VIF_EXTENSION = 0xFB
VIF_EXTENSION_BIT = 0x80

ERR_NO_ERROR = 0
ERR_CRC_FAILED = 1
ERR_UNKNOWN_VIFE = 2
ERR_UNKNOWN_VIF = 3
ERR_TOO_MANY_DIFE = 4
ERR_UNKNOWN_LVAR = 5
ERR_UNKNOWN_DATAFIELD = 6
ERR_UNKNOWN_CIFIELD = 7
ERR_DECRYPTION_FAILED = 8
ERR_NO_AESKEY = 9
ERR_UNKNOWN_ENCRYPTION = 10
ERR_TOO_MANY_VIFE = 11
ERR_MSG_TOO_SHORT = 12
ERR_SML_PAYLOAD = 13
ERR_FRAGMENT_UNSUPPORTED = 14
ERR_UNKNOWN_COMPACT_FORMAT = 15
ERR_CIPHER_NOT_INSTALLED = 16
ERR_LINK_LAYER_INVALID = 17

VIF_TYPE_MANUFACTURER_SPECIFIC = "MANUFACTURER SPECIFIC"
FRAME_TYPE_A = "A"
FRAME_TYPE_B = "B"


def _int_keys(table: dict[str, Any]) -> dict[int, Any]:
    return {int(key): value for key, value in table.items()}


TIME_SPEC: dict[int, str] = _int_keys(_TABLES["TimeSpec"])
VALID_DEVICE_TYPES: dict[int, str] = _int_keys(_TABLES["validDeviceTypes"])
VALID_STATES: dict[int, str] = _int_keys(_TABLES["validStates"])
ENCRYPTION_MODES: dict[int, str] = _int_keys(_TABLES["encryptionModes"])
FUNCTION_FIELD_TYPES: dict[int, str] = _int_keys(_TABLES["functionFieldTypes"])


def _sorted_vif(table: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Most specific typeMask first (see module doc), stable."""
    return dict(sorted(table.items(), key=lambda item: -bin(item[1]["typeMask"]).count("1")))


VIF_INFO = _sorted_vif(_TABLES["VIFInfo"])
VIF_INFO_FD = _sorted_vif(_TABLES["VIFInfo_FD"])
VIF_INFO_FB = _sorted_vif(_TABLES["VIFInfo_FB"])
VIF_INFO_OTHER = _sorted_vif(_TABLES["VIFInfo_other"])
VIF_INFO_ESY = _sorted_vif(_TABLES["VIFInfo_ESY"])
VIF_INFO_ESY2 = _sorted_vif(_TABLES["VIFInfo_ESY2"])
VIF_INFO_KAM = _sorted_vif(_TABLES["VIFInfo_KAM"])
VIF_INFO_KAM2 = _sorted_vif(_TABLES["VIFInfo_KAM2"])


def _looks_like_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int | float):
        return True
    return isinstance(value, str) and re.fullmatch(r"\s*[-+]?(\d+\.?\d*([eE][-+]?\d+)?|\.\d+)\s*", value) is not None


def value_calc_numeric(value: Any, block: dict[str, Any]) -> Any:
    if value is not None and block.get("valueFactor") is not None and _looks_like_number(value):
        result = float(f"{float(value) * block['valueFactor']:.15g}")  # Perl prints numbers with %.15g
        return int(result) if result == int(result) and abs(result) < 2**53 else result
    return 0


def value_calc_date(value: int, block: dict[str, Any]) -> str:
    day = value & 0b11111
    month = (value & 0b111100000000) >> 8
    year = (((value & 0b1111000000000000) >> 9) | ((value & 0b11100000) >> 5)) + 2000
    if day > 31 or month > 12 or year > 2099:
        return f"invalid: {value:x}"
    return f"{year:04d}-{month:02d}-{day:02d}"


def value_calc_date_time(value: int, block: dict[str, Any]) -> str:
    date_part = value >> 16
    time_invalid = value & 0b10000000
    date_time = value_calc_date(date_part, block)
    if time_invalid == 0:
        minute = value & 0b111111
        hour = (value >> 8) & 0b11111
        su = value & 0b1000000000000000
        if minute > 59 or hour > 23:
            date_time = f"invalid: {value:x}"
        else:
            date_time += f" {hour:02d}:{minute:02d} {'DST' if su else ''}"
    return date_time


def value_calc_hex(value: Any, block: dict[str, Any]) -> str:
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, int):  # Perl: unpack("H*", <number>) packs the decimal text
        return str(value).encode("latin-1").hex()
    return str(value).encode("latin-1", errors="replace").hex()


def value_calc_ascii(value: Any, block: dict[str, Any]) -> str:
    data = value if isinstance(value, bytes) else str(value).encode("latin-1", errors="replace")
    return "".join("?" if b < 0x20 or b >= 0x7F else chr(b) for b in data)


def value_calc_u(value: int, block: dict[str, Any]) -> str:
    return ("upper" if value & 0b00001000 else "lower") + " limit"


def value_calc_ufnn(value: int, block: dict[str, Any]) -> str:
    result = ("upper" if value & 0b00001000 else "lower") + " limit"
    result += ", " + ("first" if value & 0b00000100 else "last")
    result += f", duration {value & 0b11}"
    return result


def value_calc_mult_corr_1000(value: Any, block: dict[str, Any]) -> str:
    block["value"] = value_calc_numeric(block.get("value"), {"valueFactor": 1000})
    return "correction by factor 1000"


def value_calc_timeperiod(value: Any, block: dict[str, Any]) -> Any:
    block["unit"] = TIME_SPEC.get(block.get("exponent", -1))
    return value


CALC_FUNCS: dict[str, Callable[[Any, dict[str, Any]], Any]] = {
    "valueCalcNumeric": value_calc_numeric,
    "valueCalcDate": value_calc_date,
    "valueCalcDateTime": value_calc_date_time,
    "valueCalcHex": value_calc_hex,
    "valueCalcAscii": value_calc_ascii,
    "valueCalcu": value_calc_u,
    "valueCalcufnn": value_calc_ufnn,
    "valueCalcMultCorr1000": value_calc_mult_corr_1000,
    "valueCalcTimeperiod": value_calc_timeperiod,
}


def type2string(device_type: int) -> str:
    return VALID_DEVICE_TYPES.get(device_type) or "unknown"


def state2string(state: int) -> list[str]:
    if state:
        return [text for mask, text in sorted(VALID_STATES.items()) if state & mask]
    return [VALID_STATES[0]]


# Perl: Digest::CRC width 16, poly 0x3D65, init 0, xorout 0xffff, no reflection
def calc_crc(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x3D65) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc ^ 0xFFFF


def man_id2ascii(idhex: int) -> str:
    return chr((idhex >> 10) + 64) + chr(((idhex >> 5) & 0b00011111) + 64) + chr((idhex & 0b00011111) + 64)


def man_id2hex(idascii: str) -> int:
    """Perl: manId2hex (starts at the 2nd character, as in WMBus.pm)."""
    return (ord(idascii[1]) - 64) << 10 | (ord(idascii[2]) - 64) << 5 | (ord(idascii[3]) - 64)


def _u8(data: bytes, offset: int) -> int:
    """Perl: unpack('C', substr(...)): 0 for a missing byte (undef in a comparison)."""
    return data[offset] if 0 <= offset < len(data) else 0


def _unpack(fmt: str, data: bytes, offset: int = 0) -> tuple[Any, ...]:
    """struct.unpack that, like Perl, fills missing bytes with zeros."""
    size = struct.calcsize(fmt)
    chunk = data[offset : offset + size]
    return struct.unpack(fmt, chunk + bytes(size - len(chunk)))


class WMBus:
    """Perl: the WMBus object (``new WMBus``); attribute names follow the hash keys."""

    def __init__(self) -> None:
        self.crc_size = CRC_SIZE
        self.frame_type = FRAME_TYPE_A
        self.errormsg = ""
        self.errorcode = ERR_NO_ERROR
        self.msg = b""
        self.aeskey: bytes | None = None
        self.mode_bit = 0
        self.ell: dict[str, Any] = {}
        self.afl: dict[str, Any] = {}
        self.cw_parts: dict[str, Any] = {}
        self.datablocks: Any = []
        self.remaining_data: bytes | None = None
        self.decrypted = 0
        self.is_encrypted = 0
        self.manufacturer = ""
        self.meter_id_raw: bytes | None = None
        self.values: dict[str, Any] = {}

    def __getattr__(self, name: str) -> Any:
        # fields set while parsing (lfield, cifield, meter_id, ...): undef before
        values = self.__dict__.get("values")
        if values is not None and name in values:
            return values[name]
        raise AttributeError(name)

    def _set(self, **fields: Any) -> None:
        self.values.update(fields)

    def set_crc_size(self, size: int) -> None:
        self.crc_size = size

    def get_crc_size(self) -> int:
        return self.crc_size

    def set_frame_type(self, frame_type: str) -> None:
        self.frame_type = frame_type

    def get_frame_type(self) -> str:
        return self.frame_type

    def _error(self, code: int, message: str) -> int:
        self.errormsg = message
        self.errorcode = code
        return 0

    # Perl: removeCRC
    def remove_crc(self, msg: bytes) -> bytes | None:
        blocksize = LL_BLOCK_SIZE
        blocksize_with_crc = LL_BLOCK_SIZE + self.crc_size
        msg_len = self.datalen
        no_of_blocks = self.datablocks
        rest = msg_len % LL_BLOCK_SIZE
        if self.crc_size == 0:
            return msg
        res = b""
        for i in range(no_of_blocks):
            crcoffset = blocksize_with_crc * i + LL_BLOCK_SIZE
            if rest > 0 and crcoffset + self.crc_size > (no_of_blocks - 1) * blocksize_with_crc + rest:
                crcoffset = (no_of_blocks - 1) * blocksize_with_crc + rest
                blocksize = msg_len - (i * blocksize)
            (crc,) = _unpack(">H", msg, crcoffset)
            start = blocksize_with_crc * i
            if crc != calc_crc(msg[start : start + blocksize]):
                self._error(ERR_CRC_FAILED, f"crc check failed for block {i}")
                return None
            res += msg[start : start + blocksize]
        return res

    # Perl: decodeConfigword
    def decode_configword(self) -> None:
        cw1, cw2, cw3 = self.cw_1, self.cw_2, self.cw_3
        parts = self.cw_parts
        parts["mode"] = cw2 & 0b00011111
        if parts["mode"] in (5, 0):
            parts["bidirectional"] = (cw2 & 0b10000000) >> 7
            parts["accessability"] = (cw2 & 0b01000000) >> 6
            parts["synchronous"] = (cw2 & 0b00100000) >> 5
            parts["encrypted_blocks"] = (cw1 & 0b11110000) >> 4
            parts["content"] = (cw1 & 0b00001100) >> 2
            parts["repeated_access"] = (cw1 & 0b00000010) >> 1
            parts["hops"] = cw1 & 0b00000001
        elif parts["mode"] == 7:
            parts["key_id"] = cw3 & 0b00001111
            parts["dynamic_key"] = (cw3 & 0b01110000) >> 4
            parts["content"] = (cw2 & 0b11000000) >> 6
            parts["encrypted_blocks"] = (cw1 & 0b11110000) >> 4

    @staticmethod
    def decode_bcd(digits: int, bcd: bytes) -> int:
        val = 0
        mult = 1
        i = 0
        while i < digits / 2:
            byte = _u8(bcd, i)
            val += (byte & 0x0F) * mult
            mult *= 10
            val += ((byte & 0xF0) >> 4) * mult
            mult *= 10
            i += 1
        return val

    @staticmethod
    def find_vif(vif: int, vif_info: dict[str, dict[str, Any]] | None, block: dict[str, Any]) -> bool:
        if vif_info is None:
            return True
        for vif_type, info in vif_info.items():
            if (vif & info["typeMask"]) == info["type"]:
                block["vif"] = vif
                bias = info.get("bias")
                block["exponent"] = vif & info["expMask"]
                block["type"] = vif_type
                block["unit"] = info.get("unit")
                if bias is not None:
                    block["valueFactor"] = 10 ** (block["exponent"] + bias)
                else:
                    block["valueFactor"] = 1
                block["calcFunc"] = info.get("calcFunc")
                return True
        return False

    def decode_plaintext(self, vib: bytes, block: dict[str, Any], offset: int) -> int:
        vif_length = _u8(vib, offset)
        offset += 1
        block["type"] = "see unit"
        unit = vib[offset : offset + vif_length].decode("latin-1")
        block["unit"] = unit if self.mode_bit else unit[::-1]
        return offset + vif_length

    # Perl: decodeValueInformationBlock
    def decode_value_information_block(self, vib: bytes, block: dict[str, Any]) -> int:
        offset = 0
        vif_extension = 0
        vif_ext_no = 0
        extensions: list[dict[str, Any]] = []
        analyze_vif = True
        block["type"] = ""
        vif_info: dict[str, dict[str, Any]] | None = VIF_INFO
        vif = 0
        while True:
            vif = _u8(vib, offset)
            offset += 1
            is_extension = vif & VIF_EXTENSION_BIT
            if is_extension:
                block["vif"] = vif
            if not is_extension:
                break
            vif_ext_no += 1
            if vif_ext_no > 10:
                block["errormsg"] = "too many VIFE"
                block["errorcode"] = ERR_TOO_MANY_VIFE
                break
            vif_extension = vif
            vif &= ~VIF_EXTENSION_BIT
            if vif == 0x7D:
                vif_info = VIF_INFO_FD
            elif vif == 0x7B:
                vif_info = VIF_INFO_FB
            elif vif == 0x7C:
                offset = self.decode_plaintext(vib, block, offset)
                analyze_vif = False
                break
            elif vif == 0x7F:
                if self.manufacturer == "ESY":
                    vif = _u8(vib, offset)
                    offset += 1
                    vif_info = VIF_INFO_ESY
                elif self.manufacturer == "KAM":
                    vif = _u8(vib, offset)
                    offset += 1
                    vif_info = VIF_INFO_KAM
                elif self.manufacturer == "EIE":
                    offset += 1  # Ignore next byte
                    block["type"] = VIF_TYPE_MANUFACTURER_SPECIFIC
                    block["unit"] = ""
                    analyze_vif = False
                else:
                    block["type"] = VIF_TYPE_MANUFACTURER_SPECIFIC
                    block["unit"] = ""
                    analyze_vif = False
                break
            else:
                ext: dict[str, Any] = {}
                if self.manufacturer == "ESY":
                    vif_info = VIF_INFO_ESY2
                    ext["value"] = _u8(vib, 2) * 100
                elif self.manufacturer == "KAM":
                    vif_info = VIF_INFO_KAM2
                else:
                    ext["value"] = vif
                    vif_info = VIF_INFO_OTHER
                if self.find_vif(vif, vif_info, ext):
                    extensions.append(ext)
                else:
                    block["type"] = "unknown"
                    block["errormsg"] = f"unknown VIFE {vif_extension:x} at offset {offset - 1}"
                    block["errorcode"] = ERR_UNKNOWN_VIFE
        if analyze_vif:
            if vif == 0x7C:
                offset = self.decode_plaintext(vib, block, offset)
            elif not self.find_vif(vif, vif_info, block):
                block["errormsg"] = f"unknown VIFE {vif_extension:x} at offset {offset - 1}"
                block["errorcode"] = ERR_UNKNOWN_VIFE
        block["VIFExtensions"] = extensions
        if block["type"] == "":
            block["type"] = "unknown"
            block["errormsg"] = f"in VIFExtension {vif_extension:x} unknown VIF {vif:x}"
            block["errorcode"] = ERR_UNKNOWN_VIF
        return offset

    # Perl: decodeDataInformationBlock
    def decode_data_information_block(self, dib: bytes, block: dict[str, Any]) -> int:
        tariff = 0
        dif_ext_no = 0
        dev_unit = 0
        dif = _u8(dib, 0)
        offset = 1
        is_extension = dif & DIF_EXTENSION_BIT
        storage_no = (dif & 0b01000000) >> 6
        function_field = (dif & 0b00110000) >> 4
        df = dif & 0b00001111
        block["dif"] = dif
        while is_extension:
            if offset >= len(dib):
                break
            dif = dib[offset]
            offset += 1
            is_extension = dif & DIF_EXTENSION_BIT
            dif_ext_no += 1
            if dif_ext_no > 10:
                block["errormsg"] = "too many DIFE"
                block["errorcode"] = ERR_TOO_MANY_DIFE
                break
            storage_no |= (dif & 0b00001111) << (dif_ext_no * 4 + 1)
            tariff |= ((dif & 0b00110000) >> 4) << ((dif_ext_no - 1) * 2)
            dev_unit |= ((dif & 0b01000000) >> 6) << (dif_ext_no - 1)
        block["functionField"] = function_field
        block["functionFieldText"] = FUNCTION_FIELD_TYPES.get(function_field)
        block["dataField"] = df
        block["storageNo"] = storage_no
        block["tariff"] = tariff
        block["devUnit"] = dev_unit
        return offset

    def decode_data_record_header(self, drh: bytes, block: dict[str, Any]) -> int:
        offset = self.decode_data_information_block(drh, block)
        offset += self.decode_value_information_block(drh[offset:], block)
        return offset

    # Perl: decodePayload
    def decode_payload(self, payload: bytes) -> int:
        offset = 0
        block_no = 0
        blocks: list[dict[str, Any]] = []
        while offset < len(payload):
            block_no += 1
            block: dict[str, Any] = {"number": block_no, "unit": ""}
            stop = False
            while _u8(payload, offset) == 0x2F:
                offset += 1
                if offset >= len(payload):
                    stop = True
                    break
            if stop:
                break
            offset += self.decode_data_record_header(payload[offset:], block)
            value: Any = None
            df = block["dataField"]
            if df in (DIF_NONE, DIF_READOUT):
                block_no -= 1
                offset += 1
            elif df == DIF_BCD2:
                value = self.decode_bcd(2, payload[offset : offset + 1])
                offset += 1
            elif df == DIF_BCD4:
                value = self.decode_bcd(4, payload[offset : offset + 2])
                offset += 2
            elif df == DIF_BCD6:
                value = self.decode_bcd(6, payload[offset : offset + 3])
                offset += 3
            elif df == DIF_BCD8:
                value = self.decode_bcd(8, payload[offset : offset + 4])
                offset += 4
            elif df == DIF_BCD12:
                value = self.decode_bcd(12, payload[offset : offset + 6])
                offset += 6
            elif df == DIF_INT8:
                (value,) = _unpack("<b", payload, offset)
                offset += 1
            elif df == DIF_INT16:
                (value,) = _unpack("<h", payload, offset)
                offset += 2
            elif df == DIF_INT24:
                b = _unpack("<BBB", payload, offset)
                offset += 3
                value = b[0] + (b[1] << 8) + (b[2] << 16)
                if b[2] & 0x80:
                    value -= 1 << 24
            elif df == DIF_INT32:
                (value,) = _unpack("<i", payload, offset)
                offset += 4
            elif df == DIF_INT48:
                words = _unpack("<HHH", payload, offset)
                value = words[0] + (words[1] << 16) + (words[2] << 32)
                if words[2] & 0x8000:
                    value -= 1 << 48
                offset += 6
            elif df == DIF_INT64:
                (value,) = _unpack("<q", payload, offset)
                offset += 8
            elif df == DIF_FLOAT32:
                (value,) = _unpack("<f", payload, offset)
                offset += 4
            elif df == DIF_VARLEN:
                lvar = _u8(payload, offset)
                offset += 1
                if lvar <= 0xBF:
                    chunk = payload[offset : offset + lvar]
                    if block["type"] == "MANUFACTURER SPECIFIC":
                        value = chunk.hex()
                    else:
                        value = value_calc_ascii(chunk, block)
                        if self.manufacturer == "ESY":
                            value = value[::-1]
                    offset += lvar
                elif 0xC0 <= lvar <= 0xCF:
                    value = self.decode_bcd((lvar - 0xC0) * 2, payload[offset : offset + lvar - 0xC0])
                    offset += lvar - 0xC0
                elif 0xD0 <= lvar <= 0xDF:
                    value = -self.decode_bcd((lvar - 0xD0) * 2, payload[offset : offset + lvar - 0xD0])
                    offset += lvar - 0xD0
                else:
                    return self._error(ERR_UNKNOWN_LVAR, f"in datablock {block_no}: unhandled LVAR field {lvar:x}")
            elif df == DIF_SPECIAL:
                value = payload[offset:].hex()
                break  # Perl: last PAYLOAD (the block is not added)
            else:
                return self._error(ERR_UNKNOWN_DATAFIELD, f"in datablock {block_no}: unhandled datafield {df:x}")

            calc = CALC_FUNCS.get(block.get("calcFunc") or "")
            if calc is not None:
                block["value"] = calc(value, block)
            elif value is not None:
                block["value"] = value
            else:
                block["value"] = ""
            for ext in block["VIFExtensions"]:
                block["extension_unit"] = ext.get("unit")
                ext_calc = CALC_FUNCS.get(ext.get("calcFunc") or "")
                if ext_calc is not None:
                    # Perl passes the data block, not the extension (its valueFactor)
                    block["extension_value"] = ext_calc(ext.get("value"), block)
                elif ext.get("value") is not None:
                    block["extension_value"] = f"{int(ext['value']):x}"
            blocks.append(block)
        self.datablocks = blocks
        return 1

    def _aes(self) -> Any:
        if _CRYPTO is None:
            return None
        return _CRYPTO

    def _cbc_decrypt(self, encrypted: bytes, key: bytes, iv: bytes) -> bytes:
        aes = self._aes()
        assert aes is not None
        cipher_cls, algorithms, modes, _ = aes
        if len(encrypted) % 16:
            raise ValueError("data length is not a multiple of the block size")
        decryptor = cipher_cls(algorithms.AES(key), modes.CBC(iv)).decryptor()
        plain: bytes = decryptor.update(encrypted) + decryptor.finalize()
        return plain

    def decrypt_mode5(self, encrypted: bytes) -> bytes:
        assert self.aeskey is not None
        iv = self.msg[2:10] + bytes([self.access_no & 0xFF]) * 8
        return self._cbc_decrypt(encrypted, self.aeskey, iv)

    def decrypt_mode7(self, encrypted: bytes) -> bytes:
        aes = self._aes()
        assert aes is not None and self.aeskey is not None
        _, algorithms, _, cmac = aes
        mac = cmac.CMAC(algorithms.AES(self.aeskey))
        mac.update(b"\x00")
        mac.update(self.afl.get("mcr", b""))
        identno = self.meter_id_raw if self.meter_id_raw is not None else self.afield_identno
        mac.update(identno)
        mac.update(bytes.fromhex("07070707070707"))
        key = mac.finalize()
        return self._cbc_decrypt(encrypted, key, bytes(16))

    # Perl: decodeAFL
    def decode_afl(self, afl_data: bytes) -> int:
        afl = self.afl
        offset = 0
        (afl["fcl"],) = _unpack("<H", afl_data)
        offset += 2
        fcl = afl["fcl"]
        afl["fcl_mf"] = (fcl & 0b0100000000000000) != 0
        afl["fcl_mclp"] = (fcl & 0b0010000000000000) != 0
        afl["fcl_mlp"] = (fcl & 0b0001000000000000) != 0
        afl["fcl_mcrp"] = (fcl & 0b0000100000000000) != 0
        afl["fcl_macp"] = (fcl & 0b0000010000000000) != 0
        afl["fcl_kip"] = (fcl & 0b0000001000000000) != 0
        afl["fcl_fid"] = fcl & 0b0000000011111111
        if afl["fcl_mclp"]:
            mcl = _u8(afl_data, offset)
            afl["mcl"] = mcl
            offset += 1
            afl["mcl_mlmp"] = (mcl & 0b01000000) != 0
            afl["mcl_mcmp"] = (mcl & 0b00100000) != 0
            afl["mcl_kimp"] = (mcl & 0b00010000) != 0
            afl["mcl_at"] = (mcl & 0b00001100) >> 2
            afl["mcl_ato"] = mcl & 0b00000011
        if afl["fcl_mcrp"]:
            afl["mcr"] = afl_data[offset : offset + 4]
            offset += 4
        if afl["fcl_mlp"]:
            (afl["ml"],) = _unpack("<H", afl_data, offset)
            offset += 2
        if afl.get("mcl_at") == 1:
            mac_len = 0
            if afl.get("mcl_ato") == 1:
                mac_len = 8
                high, low = _unpack(">II", afl_data, offset)
                afl["mac"] = high << 32 | low
            offset += mac_len
        if afl["fcl_kip"]:
            (ki,) = _unpack("<H", afl_data)  # Perl: unpack('v', $afl) reads from the start
            afl["ki"] = ki
            afl["ki_key_version"] = (ki & 0b1111111100000000) >> 8
            afl["ki_kdf_selection"] = (ki & 0b0000000001110000) >> 4
            afl["ki_key_id"] = ki & 0b0000000000001111
            offset += 2
        return offset

    # Perl: decodeCompactFrame
    def decode_compact_frame(self, compact: bytes) -> bytes:
        signature = self.format_signature

        def crc(hexes: str) -> int:
            return calc_crc(bytes.fromhex(hexes))

        def h(hexes: str) -> bytes:
            return bytes.fromhex(hexes)

        for vif in ("13", "14", "15", "16"):
            vif_ext = "9" + vif[1]
            if signature == crc("02FF20" + f"04{vif}" + f"44{vif}"):
                return h("02FF20") + compact[5:7] + h(f"04{vif}") + compact[7:11] + h(f"44{vif}") + compact[11:15]
            if signature == crc("02FF20" + "0413" + "523B" + f"04{vif_ext}3C"):
                return (
                    h("02FF20") + compact[5:7] + h(f"04{vif}") + compact[7:11] + h("523B") + compact[11:13]
                    + h(f"04{vif_ext}3C") + compact[13:17]
                )  # fmt: skip
            if signature == crc("02FF20" + f"04{vif}" + "523B"):
                return h("02FF20") + compact[5:7] + h(f"04{vif}") + compact[7:11] + h("523B") + compact[11:13]
            if signature == crc("02FF20" + f"04{vif}" + f"44{vif}" + "615B" + "6167"):
                return (
                    h("02FF20") + compact[5:7] + h(f"04{vif}") + compact[7:11] + h(f"44{vif}") + compact[11:15]
                    + h("615B") + compact[15:16] + h("6167") + compact[16:17]
                )  # fmt: skip
            if signature == crc("02FF20" + f"04{vif}" + f"44{vif}" + "615B" + "5167"):
                return (
                    h("02FF20") + compact[5:7] + h(f"04{vif}") + compact[7:11] + h(f"44{vif}") + compact[11:15]
                    + h("615B") + compact[15:16] + h("5167") + compact[16:17]
                )  # fmt: skip
            if signature == crc(
                "0406" + "04FF07" + "04FF08" + f"04{vif}" + "043B" + "0259" + "025d" + "04FF22" + "026c" + "4406"
                + f"44{vif}" + "426c"
            ):  # fmt: skip
                return (
                    h("0406") + compact[5:9] + h("04FF07") + compact[9:13] + h("04FF08") + compact[13:17]
                    + h(f"04{vif}") + compact[17:21] + h("043b") + compact[21:25] + h("0259") + compact[25:27]
                    + h("025d") + compact[27:29] + h("04FF22") + compact[29:33] + h("026c") + compact[33:35]
                    + h("4406") + compact[35:39] + h(f"44{vif}") + compact[39:43] + h("426c") + compact[43:45]
                )  # fmt: skip
        return b""

    # Perl: decodeApplicationLayer
    def decode_application_layer(self) -> int:
        al: bytes = self.applicationlayer
        payload = b""
        self.is_encrypted = 0
        if self.errorcode != ERR_NO_ERROR:
            return 0
        self._set(cifield=_u8(al, 0))
        offset = 1
        ell = self.ell
        ci = self.cifield
        if ci == CI_ELL_2:
            ell["cc"], ell["access_no"] = _unpack("<BB", al, offset)
            offset += 2
        elif ci == CI_ELL_10:
            ell["cc"], ell["access_no"] = _unpack("<BB", al, offset)
            offset += 2
            ell["manufacturer"] = al[offset : offset + 2]
            offset += 2
            ell["identno"] = al[offset : offset + 4]
            offset += 4
            ell["version"], ell["device"] = _unpack("<BB", al, offset)
            offset += 2
        elif ci == CI_ELL_8:
            ell["cc"], ell["access_no"], ell["session_number"] = _unpack("<BBI", al, offset)
            offset += 6
        elif ci == CI_ELL_16:
            # Perl: ($cc, $access_no, $m2, $a2, $session_number) = unpack('CCvC6V', ...): a2 and
            # session_number get the first two bytes of the A field
            values = _unpack("<BBH6BI", al, offset)
            ell["cc"], ell["access_no"], ell["m2"], ell["a2"], ell["session_number"] = values[:5]
            offset += 14

        if "session_number" in ell:
            sn = ell["session_number"]
            ell["session_number_enc"] = sn >> 29
            ell["session_number_time"] = (sn & 0b0001111111111111111111111111111) >> 4
            ell["session_number_session"] = sn & 0b1111
            self.is_encrypted = int(ell["session_number_enc"] != 0)
            self.decrypted = 0
            if self.is_encrypted:
                if not self.aeskey:
                    return self._error(ERR_NO_AESKEY, "encrypted message and no aeskey provided")
                aes = self._aes()
                if aes is None:
                    return self._error(
                        ERR_CIPHER_NOT_INSTALLED, "cryptography is not installed (pip install pysignalduino[wmbus])"
                    )
                cipher_cls, algorithms, modes, _ = aes
                iv = struct.pack("<H", self.mfield) + self.afield + struct.pack("<BI", ell["cc"], sn) + bytes(3)
                decryptor = cipher_cls(algorithms.AES(self.aeskey), modes.CTR(iv)).decryptor()
                payload = decryptor.update(al[offset:]) + decryptor.finalize()
            else:
                payload = al[offset:]  # Perl: $payload stays undef; the CRC is read from the plain data
            (ell["crc"],) = _unpack("<H", payload)
            offset += 2
            if ell["crc"] != calc_crc(payload[2 : 2 + self.lfield - 20]):
                return self._error(
                    ERR_CRC_FAILED,
                    "Payload CRC check failed on ELL" + (", wrong AES key?" if self.is_encrypted else ""),
                )
            self.decrypted = 1
            al = payload
            offset = 2

        if offset > 1:
            al = al[offset:]
            self._set(cifield=_u8(al, 0))
            offset = 1
            if self.cifield == CI_AFL:
                afll = _u8(al, offset)
                self.afl["afll"] = afll
                offset += 1
                self.decode_afl(al[offset : offset + afll])
                offset += afll
                if self.afl["fcl_mf"]:
                    return self._error(ERR_FRAGMENT_UNSUPPORTED, "fragmented messages are not yet supported")
        if offset > 1:
            al = al[offset:]
            self._set(cifield=_u8(al, 0))
            offset = 1

        self._set(cw_1=0, cw_2=0, cw_3=0, status=0, statusstring="", access_no=0, sent_from_master=0)
        ci = self.cifield
        if ci in (CI_RESP_4, CI_RESP_SML_4):
            access_no, status, cw1, cw2, cw3 = _unpack("<BBBBB", al, offset)
            self._set(access_no=access_no, status=status, cw_1=cw1, cw_2=cw2, cw_3=cw3)
            offset += 4
        elif ci in (CI_RESP_12, CI_RESP_SML_12):
            self.meter_id_raw = al[offset : offset + 4]
            man, vers, dev, access_no, status, cw1, cw2, cw3 = _unpack("<HBBBBBBB", al, offset + 4)
            self._set(
                meter_man=man, meter_vers=vers, meter_dev=dev, access_no=access_no, status=status,
                cw_1=cw1, cw_2=cw2, cw_3=cw3,
                meter_id=f"{_unpack('<I', self.meter_id_raw)[0]:08d}",
                meter_devtypestring=VALID_DEVICE_TYPES.get(dev) or "unknown",
                meter_manufacturer=man_id2ascii(man).upper(),
            )  # fmt: skip
            offset += 12
        elif ci in (CI_RESP_0, 0x30):
            pass
        elif ci == 0x79 and self.manufacturer == "KAM":
            (signature,) = _unpack("<H", al, offset)
            offset += 2
            (full_crc,) = _unpack("<H", al, offset)
            offset += 2
            self._set(format_signature=signature, full_frame_payload_crc=full_crc)
            al = self.decode_compact_frame(al)
            if al == b"":
                return self._error(ERR_UNKNOWN_COMPACT_FORMAT, "Unknown Kamstrup compact frame format")
            offset = 0
            if full_crc != calc_crc(al):
                return self._error(ERR_CRC_FAILED, "Kamstrup compact frame format payload CRC error")
        elif ci in (CI_SND_UD_MODE_1, CI_SND_UD_MODE_2):
            self._set(sent_from_master=1)
            self.mode_bit = ci & 4
        else:
            self.decode_configword()
            return self._error(
                ERR_UNKNOWN_CIFIELD, f"Unsupported CI Field {ci:x}, remaining payload is {al[offset:].hex()}"
            )
        self._set(statusstring=", ".join(state2string(self.status)))
        self.decode_configword()
        if ci in (CI_RESP_SML_4, CI_RESP_SML_12):
            return self._error(
                ERR_SML_PAYLOAD, f"payload is SML encoded, can't be decoded, SML payload is {al[offset:].hex()}"
            )
        mode = self.cw_parts["mode"]
        self._set(encryptionMode=ENCRYPTION_MODES.get(mode))
        if mode == 0:
            if not self.is_encrypted:
                self.decrypted = 1
            payload = al[offset:]
        elif mode in (5, 7):
            self.is_encrypted = 1
            self.decrypted = 0
            if not self.aeskey:
                return self._error(ERR_NO_AESKEY, "encrypted message and no aeskey provided")
            if self._aes() is None:
                return self._error(
                    ERR_CIPHER_NOT_INSTALLED, "cryptography is not installed (pip install pysignalduino[wmbus])"
                )
            encrypted_length = self.cw_parts["encrypted_blocks"] * 16
            try:
                if mode == 5:
                    payload = self.decrypt_mode5(al[offset : offset + encrypted_length])
                else:
                    offset += 1  # account for codeword byte 3
                    payload = self.decrypt_mode7(al[offset : offset + encrypted_length])
            except ValueError as err:
                return self._error(ERR_DECRYPTION_FAILED, f"fatal decryption error for mode {mode}: {err}")
            payload += al[offset + encrypted_length :]
            if _unpack(">H", payload)[0] == 0x2F2F:
                self.decrypted = 1
            else:
                return self._error(ERR_DECRYPTION_FAILED, f"Decryption mode {mode} failed, wrong key?")
        else:
            self.is_encrypted = 1
            self.decrypted = 0
            return self._error(ERR_UNKNOWN_ENCRYPTION, f"Encryption mode {mode:x} not implemented")
        return self.decode_payload(payload)

    # Perl: decodeLinkLayer
    def decode_link_layer(self, linklayer: bytes) -> int:
        if len(linklayer) < TL_BLOCK_SIZE + self.crc_size:
            return self._error(ERR_LINK_LAYER_INVALID, "link layer too short")
        lfield, cfield, mfield = _unpack("<BBH", linklayer)
        afield = linklayer[4:10]
        ver, dev = _unpack("<BB", linklayer, 8)
        self._set(
            lfield=lfield, cfield=cfield, mfield=mfield, afield=afield, afield_identno=afield[0:4],
            afield_id=f"{self.decode_bcd(8, linklayer[4:8]):08d}", afield_ver=ver, afield_type=dev,
        )  # fmt: skip
        msg = self.msg
        if self.frame_type == FRAME_TYPE_A:
            if self.crc_size > 0:
                (crc0,) = _unpack(">H", linklayer, TL_BLOCK_SIZE)
                if crc0 != calc_crc(linklayer[0:TL_BLOCK_SIZE]):
                    return self._error(ERR_CRC_FAILED, "CRC check failed on link layer")
            datalen = lfield - (TL_BLOCK_SIZE - 1)
            datablocks = int(datalen / LL_BLOCK_SIZE)
            if datalen % LL_BLOCK_SIZE != 0:
                datablocks += 1
            msglen = TL_BLOCK_SIZE + self.crc_size + datalen + datablocks * self.crc_size
            self._set(datalen=datalen, msglen=msglen)
            self.datablocks = datablocks
            if len(msg) < msglen:
                return self._error(ERR_MSG_TOO_SHORT, f"message too short, expected {msglen}, got {len(msg)} bytes")
            application = self.remove_crc(msg[TL_BLOCK_SIZE + self.crc_size :])
            if self.errorcode:
                return 0
            self._set(applicationlayer=application)
        else:
            if len(msg) < lfield:
                return self._error(ERR_MSG_TOO_SHORT, f"message too short, expected {lfield}, got {len(msg)} bytes")
            length = lfield + 1
            if self.crc_size > 0:
                crcoffset = length - self.crc_size
                max_first = TL_BLOCK_SIZE + 1 + 115 + self.crc_size
                if length > max_first:
                    crcoffset = max_first - self.crc_size
                (crc0,) = _unpack(">H", msg, crcoffset)
                if crc0 != calc_crc(msg[0:crcoffset]):
                    return self._error(ERR_CRC_FAILED, "CRC check failed on block 1")
                self._set(msglen=lfield + 1 - self.crc_size)
                application = msg[TL_BLOCK_SIZE : TL_BLOCK_SIZE + length - TL_BLOCK_SIZE - self.crc_size]
                if length > 128:
                    crcoffset = length - self.crc_size
                    length -= 128
                    (crc0,) = _unpack(">H", msg, crcoffset)
                    if crc0 != calc_crc(msg[128 : 128 + length - self.crc_size]):
                        return self._error(ERR_CRC_FAILED, "CRC check failed on block 2")
                    application += msg[128 : 128 + length - self.crc_size]
                self._set(applicationlayer=application)
            else:
                self._set(applicationlayer=msg[TL_BLOCK_SIZE:])
                # Perl: msglen stays undef here (0 in the comparison below)
                self._set(msglen=0)
        if len(msg) > self.msglen:
            self.remaining_data = msg[self.msglen :]
        self.manufacturer = man_id2ascii(mfield).upper()
        self._set(typestring=VALID_DEVICE_TYPES.get(dev) or "unknown")
        return 1

    def parse(self, msg: bytes) -> int:
        self.msg = msg
        self.errormsg = ""
        self.errorcode = ERR_NO_ERROR
        if len(msg) < 12:
            self._error(ERR_MSG_TOO_SHORT, "Message too short")
            return 1
        if msg[0:4] == bytes.fromhex("543D543D"):
            self.set_frame_type(FRAME_TYPE_B)
            self.msg = msg[4:]
        if self.decode_link_layer(self.msg[0:12]):
            self._set(linkLayerOk=1)
            return self.decode_application_layer()
        return 0

    def parse_link_layer(self, msg: bytes) -> int:
        self.msg = msg
        self.errormsg = ""
        self.errorcode = ERR_NO_ERROR
        ok = self.decode_link_layer(msg[0:12])
        self._set(linkLayerOk=ok)
        return ok

    def parse_application_layer(self) -> int:
        self.errormsg = ""
        self.errorcode = ERR_NO_ERROR
        return self.decode_application_layer()
