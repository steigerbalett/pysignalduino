"""Signalduino against a fake firmware."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator

import pytest

from pysignalduino.device import DeviceState, Signalduino, Transport, format_uptime
from pysignalduino.parser import DecodedMessage

from .fake_firmware import FakeFirmware


class FastSignalduino(Signalduino):
    INIT_WAIT_XQ = 0.01
    INIT_WAIT = 0.02
    CMD_TIMEOUT = 0.5
    KEEPALIVE_TIMEOUT = 0.2
    WRITEQUEUE_NEXT = 0.005
    WRITEQUEUE_TIMEOUT = 0.2
    RECONNECT_DELAY = 0.05


@pytest.fixture
async def firmware() -> AsyncIterator[FakeFirmware]:
    fw = FakeFirmware()
    await fw.start()
    yield fw
    await fw.stop()


async def _started(fw: FakeFirmware, **kwargs: object) -> Signalduino:
    sd = FastSignalduino(f"127.0.0.1:{fw.port}", **kwargs)  # type: ignore[arg-type]
    await sd.start()
    async with asyncio.timeout(2):
        await sd.wait_initialized()
    return sd


def test_transport_from_url() -> None:
    assert Transport.from_url("192.168.1.20:23") == Transport(host="192.168.1.20", port=23)
    assert Transport.from_url("tcp://esp.local:24") == Transport(host="esp.local", port=24)
    assert Transport.from_url("/dev/ttyUSB0@57600") == Transport(serial_port="/dev/ttyUSB0", baudrate=57600)
    assert Transport.from_url("serial:///dev/ttyACM0").serial_port == "/dev/ttyACM0"
    assert Transport.from_url("COM3").is_serial


def test_format_uptime() -> None:
    assert format_uptime(90061) == "1 01:01:01"


async def test_init_sequence(firmware: FakeFirmware) -> None:
    sd = await _started(firmware)
    try:
        async with asyncio.timeout(2):
            while len(firmware.received) < 3:
                await asyncio.sleep(0.01)
        assert firmware.received[:3] == ["XQ", "V", "XE"]
        assert sd.state == DeviceState.INITIALIZED
        assert sd.info.cc1101_available
        async with asyncio.timeout(2):
            while sd.info.cc1101_config is None or not sd.info.cc1101_volatile or sd.info.cc1101_power is None:
                await asyncio.sleep(0.01)
        assert sd.info.cc1101_config.frequency == 433.92
        assert sd.info.cc1101_power == "5_dBm"
        assert await sd.get("uptime") == "1 01:01:01"
        assert await sd.get("freeram") == "1234"
        assert await sd.get("config") == "MS=1;MU=1;MC=1;Mred=1"
    finally:
        await sd.stop()
    assert firmware.received[-1] == "XQ"
    assert sd.state == DeviceState.CLOSED


async def test_receive_and_dedup(firmware: FakeFirmware) -> None:
    messages: list[DecodedMessage] = []
    sd = await _started(firmware, on_message=messages.append, whitelist="0.3")
    try:
        rmsg = "MS;P2=463;P3=-1957;P5=-3906;P6=-9157;D=26232523252525232323232323252323232323232325252523252325252323252325232525;CP=2;SP=6;R=75;"
        for _ in range(3):
            await firmware.push(f"\x02{rmsg}\x03")
        async with asyncio.timeout(2):
            while not messages:
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        assert [m.dmsg for m in messages] == ["s5C080EB2B000"]
        assert messages[0].rssi == -36.5
        assert sd.info.msg_count == 1
    finally:
        await sd.stop()


async def test_error_in_callback_keeps_the_connection(firmware: FakeFirmware) -> None:
    messages: list[DecodedMessage] = []

    def on_message(message: DecodedMessage) -> None:
        messages.append(message)
        if len(messages) == 1:
            raise KeyError("bug in a decoder")

    sd = await _started(firmware, on_message=on_message, whitelist="0.3")
    try:
        first = "MS;P2=463;P3=-1957;P5=-3906;P6=-9157;D=26232523252525232323232323252323232323232325252523252325252323252325232525;CP=2;SP=6;R=75;"
        second = "MS;P2=463;P3=-1957;P5=-3906;P6=-9157;D=26232323252525232323232323252323232323232325252523252325252323252325232525;CP=2;SP=6;R=75;"
        await firmware.push(f"\x02{first}\x03")
        await firmware.push(f"\x02{second}\x03")
        async with asyncio.timeout(2):
            while len(messages) < 2:
                await asyncio.sleep(0.01)
        assert firmware.connections == 1
        assert sd.state == DeviceState.INITIALIZED
    finally:
        await sd.stop()


async def test_unknown_message(firmware: FakeFirmware) -> None:
    unknown: list[str] = []
    sd = await _started(firmware, on_unknown=unknown.append, whitelist="0")
    try:
        await firmware.push("\x02MS;P0=100;P1=-200;P2=300;D=0101010101;CP=0;SP=1;\x03")
        async with asyncio.timeout(2):
            while not unknown:
                await asyncio.sleep(0.01)
        assert unknown[0].startswith("MS;P0=100")
    finally:
        await sd.stop()


async def test_send_msg_waits_for_echo(firmware: FakeFirmware) -> None:
    sd = await _started(firmware)
    try:
        command = sd.send_msg("P0#0101#R3#C500")
        assert command == "SR;R=3;P0=500;P1=-8000;P2=-3500;P3=-1500;D=0103020302;"
        async with asyncio.timeout(2):
            while command not in firmware.received:
                await asyncio.sleep(0.01)
        assert sd.info.xmit_last_hour == 1
    finally:
        await sd.stop()


async def test_set_cc1101_commands(firmware: FakeFirmware) -> None:
    sd = await _started(firmware)
    try:
        sd.set_cc1101_freq(868.3)
        assert await sd.set_cc1101_bwidth(58) == 58
        async with asyncio.timeout(2):
            while "W12f7" not in firmware.received:
                await asyncio.sleep(0.01)
        assert firmware.received.index("W0F21") < firmware.received.index("W12f7")
    finally:
        await sd.stop()


async def test_keepalive_reconnects_without_answer(firmware: FakeFirmware) -> None:
    firmware.answers.pop("P")
    sd = await _started(firmware)
    try:
        async with asyncio.timeout(5):
            while firmware.connections < 2:
                await asyncio.sleep(0.02)
        assert firmware.received.count("P") >= 3
    finally:
        await sd.stop()


async def test_no_signalduino_gives_up() -> None:
    fw = FakeFirmware(answers={})
    await fw.start()
    states: list[DeviceState] = []
    sd = FastSignalduino(f"127.0.0.1:{fw.port}", on_state=states.append)
    sd.CMD_TIMEOUT = 0.05
    try:
        await sd.start()
        async with asyncio.timeout(5):
            while fw.connections < 2 or sd._run_task is None or not sd._run_task.done():
                await asyncio.sleep(0.02)
        assert sd.state == DeviceState.INACTIVE
        assert fw.received.count("V") == 6
    finally:
        await sd.stop()
        await fw.stop()


async def test_slow_message_is_logged(firmware: FakeFirmware, caplog: pytest.LogCaptureFixture) -> None:
    def slow(_message: str) -> None:
        time.sleep(0.15)

    sd = await _started(firmware, on_unknown=slow, whitelist="0")
    try:
        await firmware.push("\x02MS;P0=100;P1=-200;P2=300;D=0101010101;CP=0;SP=1;\x03")
        async with asyncio.timeout(2):
            while "in the event loop" not in caplog.text:
                await asyncio.sleep(0.01)
        assert "MS;P0=100" in caplog.text
    finally:
        await sd.stop()
