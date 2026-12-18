from __future__ import annotations

from pysignalduino import devices
from pysignalduino.parser import DecodedMessage


def test_registry() -> None:
    msg = DecodedMessage("9999", "X#01", "MS;", "MS", -50.0, None, "TEST_MODULE")
    assert devices.decode(msg) == []

    def decoder(m: DecodedMessage) -> list[devices.DeviceMessage]:
        return [
            devices.DeviceMessage(
                "TEST_1",
                "TEST_MODULE",
                "test",
                m.protocol_id,
                (devices.Value("temperature", 21.5, "°C"),),
                m.dmsg,
                m.rssi,
            )
        ]

    devices.register("TEST_MODULE", decoder)
    try:
        result = devices.decode(msg)
        assert result[0].as_dict() == {"temperature": 21.5}
        assert "TEST_MODULE" in devices.modules()
    finally:
        devices._DECODERS.pop("TEST_MODULE")
