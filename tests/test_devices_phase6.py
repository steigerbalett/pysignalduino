"""Phase 6: FHT80b, FHT80TF window contacts, Funkbus remotes, Wireless M-Bus meters."""

from __future__ import annotations

import pytest

from pysignalduino import devices
from pysignalduino.devices import DeviceContext, DeviceError, _wmbus
from pysignalduino.parser import DecodedMessage
from pysignalduino.send import fs20_fht_to_send_msg

# synthetic telegrams (manufacturer ABC, water meter), CRC per block as a SIGNALduino delivers them
WMBUS_PLAIN = "b1D444304785634120107CAA17A2A0000000C1378563412426C7F1C024D51FD170000AF01"
WMBUS_AES_KEY = "000102030405060708090A0B0C0D0E0F"
WMBUS_MODE5 = (
    "b2E4443042143658701075A457A330020059203380A67BB0EAE7D30432811D379A5B302C218F6F6FD7C8BDBA21061BD0608BCF4C1D5705F"
)
# from the comments of SD_Protocols/Data.pm (protocol 134)
WMBUS_T = (
    "b3E44FA1213871122011633057A1C002025417CD28E06770269857D8001EF3B8BBE56BA7E06855CBA0334149F51682F2E6E2960E6"
    "900F800C0001090086B41E003A6F140131414D7D88810A"
)
WMBUS_B = "bY304497264202231800087A3E0020A5EE5B2074920E46E4B4A26B99C92C8DD3A55F44FAF6AE0256B354F9C48C717BFAD43400FB"


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def _decode(ctx: DeviceContext, pid: str, dmsg: str) -> list[devices.DeviceMessage]:
    return devices.decode(DecodedMessage(pid, dmsg, "", "MN"), ctx)


def test_fht_measured_temp_from_two_messages() -> None:
    ctx = DeviceContext()
    assert _decode(ctx, "73", "810c04xx0909a001174042006909") == []  # measured-low only
    found = _decode(ctx, "73", "810c04xx0909a00117404300690100")
    record = ctx.devices["FHT_1740"]
    assert record.reading("measured-temp") == "26.5"  # (1*256 + 0x09) / 10
    assert record.reading("state") == "26.5 C"
    assert found[-1].as_dict()["temperature"] == "26.5"
    record.attributes["tmpcorr"] = "-0.5"
    _decode(ctx, "73", "810c04xx0909a00117404300690100")
    assert record.reading("measured-temp") == "26.0"


def test_fht_desired_temp_mode_warnings() -> None:
    ctx = DeviceContext()
    _decode(ctx, "73", "810c04xx0909a00117404100692a")
    _decode(ctx, "73", "810c04xx0909a00117403e006901")
    _decode(ctx, "73", "810c04xx0909a001174044006921")
    record = ctx.devices["FHT_1740"]
    assert record.reading("desired-temp") == "21.0"
    assert record.reading("mode") == "manual"
    assert record.reading("warnings") == "Battery low, Window open"
    assert record.reading("batteryState") == "low"
    assert record.reading("window") == "open"
    _decode(ctx, "73", "810c04xx0909a00117404100693d")
    assert record.reading("desired-temp") == "on"


def test_fht_set_sends_like_fhem() -> None:
    ctx = DeviceContext()
    record = devices.define(ctx, "FHT", "1740")
    result = devices.set_device(ctx, record.device_id, "desired-temp", "21.5")
    assert [(w.fn, w.msg) for w in result.writes] == [("04", "0201831740412b")]
    assert fs20_fht_to_send_msg(result.writes[0].msg)
    result = devices.set_device(ctx, record.device_id, "mon-from1", "06:35", "mode", "auto")
    assert result.writes[0].msg == "020183174014273e00"  # 6*6 + 3.5 -> %02x = 0x27
    with pytest.raises(DeviceError, match="Invalid temperature"):
        devices.set_device(ctx, record.device_id, "desired-temp", "40")
    with pytest.raises(DeviceError, match="Readonly"):
        devices.set_device(ctx, record.device_id, "measured-temp", "20")
    record.attributes["lazy"] = "1"
    _decode(ctx, "73", "810c04xx0909a00117404100692b")
    assert devices.set_device(ctx, record.device_id, "desired-temp", "21.5").writes == ()


def test_fhttk_drops_repeat_within_5_s() -> None:
    clock = Clock()
    ctx = DeviceContext(clock=clock)
    assert _decode(ctx, "70", "T66E5DC01")[0].as_dict()["state"] == "Open"
    assert _decode(ctx, "70", "T66E5DC01") == []
    clock.now += 6
    assert _decode(ctx, "70", "T66E5DC01")
    found = _decode(ctx, "70", "T66E5DC92")[0].as_dict()
    assert found["state"] == "Closed"
    assert found["batteryState"] == "low"
    assert ctx.devices["CUL_FHTTK_66e5dc"].reading("Previous") == "Open"


def test_ifb_buttons() -> None:
    ctx = DeviceContext()
    found = _decode(ctx, "119", "J2C175F30008F")
    assert found[0].device_id == "IFB43_FAE8_A_1"
    assert found[0].as_dict() == {"action": "D", "long": "0", "batteryState": "ok", "state": "off"}
    assert not devices.can_send("IFB")


def test_wmbus_plain_meter() -> None:
    ctx = DeviceContext()
    found = _decode(ctx, "134", WMBUS_PLAIN)
    assert found[0].device_id == "WMBUS_ABC_12345678_1_7"
    record = ctx.devices["WMBUS_ABC_12345678_1_7"]
    assert record.reading("1_type") == "VIF_VOLUME"
    assert record.reading("1_value") == 12345.678
    assert record.reading("1_unit") == "m³"
    assert record.reading("2_type") == "VIF_TIME_POINT_DATE"
    assert record.reading("2_value") == "2011-12-31"
    assert record.reading("2_storage_no") == 1
    assert record.reading("3_type") == "VIF_ERROR_FLAGS"
    assert record.reading("volume") == 12345.678
    assert record.reading("state") == "no errors"
    assert record.reading("decryption_ok") == 1
    assert record.internals["DeviceMedium"] == "Water"
    # the next message updates the defined device
    record.attributes["useVIFasReadingName"] = "1"
    _decode(ctx, "134", WMBUS_PLAIN)
    assert record.reading("0_VIF_VOLUME_value") == 12345.678


def test_wmbus_mode5_needs_the_key() -> None:
    ctx = DeviceContext()
    _decode(ctx, "133", WMBUS_MODE5)
    record = ctx.devices["WMBUS_ABC_87654321_1_7"]
    assert record.internals["Error"] == "encrypted message and no aeskey provided"
    record.attributes["AESkey"] = "00" * 16
    _decode(ctx, "133", WMBUS_MODE5)
    assert record.reading("state") == "Decryption mode 5 failed, wrong key?"
    record.attributes["AESkey"] = WMBUS_AES_KEY
    _decode(ctx, "133", WMBUS_MODE5)
    assert record.reading("is_encrypted") == 1
    assert record.reading("decryption_ok") == 1
    assert record.reading("1_value") == 12345.678
    with pytest.raises(DeviceError, match="32 digit"):
        devices.check_attributes(ctx, record.device_id, {"AESkey": "123"})


@pytest.mark.parametrize("dmsg", [WMBUS_T, WMBUS_B])
def test_wmbus_recorded_messages_pass_the_crc(dmsg: str) -> None:
    ctx = DeviceContext()
    found = _decode(ctx, "134", dmsg)
    assert found, dmsg
    record = ctx.devices[found[0].device_id]
    assert record.internals["Error"] == "encrypted message and no aeskey provided"
    assert found[0].as_dict()["RSSI"] < 0


def test_wmbus_crc_error_drops_message() -> None:
    ctx = DeviceContext()
    assert _decode(ctx, "134", WMBUS_PLAIN[:-1] + "0") == []


def test_wmbus_tables_and_helpers() -> None:
    assert _wmbus.type2string(7) == "Water"
    assert _wmbus.state2string(0) == ["no errors"]
    assert _wmbus.state2string(0x14) == ["battery low", "temporary error"]
    assert _wmbus.man_id2ascii(0x0443) == "ABC"
    assert _wmbus.WMBus.decode_bcd(8, bytes.fromhex("78563412")) == 12345678
