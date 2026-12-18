from __future__ import annotations

from pysignalduino import devices
from pysignalduino.devices import DeviceContext
from pysignalduino.parser import DecodedMessage


def test_registry() -> None:
    msg = DecodedMessage("9999", "X#01", "MS;", "MS", -50.0, None, "TEST_MODULE")
    assert devices.decode(msg) == []

    def decoder(m: DecodedMessage, ctx: DeviceContext) -> list[devices.DeviceMessage]:
        record = ctx.record("TEST_1", "TEST_MODULE")
        return [devices.device_message(m, record, "test", [("temperature", 21.5)])]

    devices.register("TEST_MODULE", decoder, match=r"^X#", autocreate={"TEST_.*": "2:120"})
    try:
        result = devices.decode(msg, DeviceContext())
        assert result[0].as_dict() == {"temperature": 21.5}
        assert result[0].rssi == -50.0
        assert "TEST_MODULE" in devices.modules()
        assert devices.client_module("X#01") == "TEST_MODULE"
        assert devices.autocreate_threshold("TEST_MODULE", "TEST_1") == (2, 120)
        assert devices.autocreate_threshold("TEST_MODULE", "OTHER") == (1, 0)
    finally:
        devices.unregister("TEST_MODULE")


def test_routing_follows_fhem_client_order() -> None:
    assert devices.client_module("P14#123") == "SD_UT"
    # a module that is not ported (SIGNALduino_un) gives no device, like an unknown module
    assert devices.client_module("u30#123") == "SIGNALduino_un"
    assert devices.decode(DecodedMessage("30", "u30#123", "", "MU")) == []
    assert devices.client_module("nothing") is None


def test_pstr() -> None:
    assert devices.pstr(25.0) == "25"
    assert devices.pstr(-0.0) == "0"
    assert devices.pstr(28.2) == "28.2"
    assert devices.pstr(None) == ""
    assert devices.pstr(7) == "7"


def test_context_state() -> None:
    now = [100.0]
    ctx = DeviceContext({"longids": "1"}, clock=lambda: now[0])
    record = ctx.define("A", "M", {"model": "x"})
    assert ctx.record("A", "M") is record
    assert record.attr("model") == "x"
    assert not record.ignored
    record.attributes["ignore"] = "1"
    assert record.ignored
    assert record.reading_age("state", -1, now[0]) == -1
    record.readings["state"] = devices.Reading("on", 90.0)
    assert record.reading_age("state", 0, now[0]) == 10
    assert record.reading_time("state") == 90.0
    assert ctx.io_attr("longids") == "1"
    ctx.remove("A")
    assert ctx.get("A") is None
