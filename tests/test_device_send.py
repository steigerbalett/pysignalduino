"""Send tests: set command -> sendMsg -> dmsg the receiver would see -> own decoder -> same state.

FHEM has few send examples; the decoders check the encoders. The devices are
the ones of the golden test data (DEF of a received message).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from pysignalduino import devices
from pysignalduino.devices import DeviceContext
from pysignalduino.parser import DecodedMessage
from pysignalduino.sd_protocols import conv_itv1_tristate_to_bit
from pysignalduino.send import fs20_fht_to_send_msg

GOLDEN = Path(__file__).parent / "golden"

# (module, model) -> why the state after receiving is not the command
NOT_SAME_STATE: dict[tuple[str, str], str] = {
    ("SD_UT", "TR60C1"): "the state is light and fan together",
    ("SD_UT", "SA_434_1_mini"): "one button: set 'send', received 'receive'",
    ("SD_UT", "HS1_868_BS"): "one button: set 'send', received 'receive'",
    ("SD_UT", "Navaris"): "one button: set 'send', received 'receive'",
    ("SD_UT", "xavax"): "the end pulse (0P) adds a nibble the receiver does not report",
    ("SD_UT", "RH787T"): "FHEM's BeEasy_TX lookup overwrites the RH787T device found before",
}
# shutters: the state is a position, not the command (tests in test_devices_phase5.py)
SHUTTERS = {"Dooya", "SOMFY", "SD_Rojaflex", "Siro", "KOPP_FC", "Fernotron", "SD_Keeloq"}
# every FHT command needs a value and the FHT80b confirms it by radio (tests in test_devices_phase6.py)
OWN_TESTS = {*SHUTTERS, "FHT"}
# models that need more received messages before they can send
NEEDS_MORE = {("SD_UT", "RC_10"): "needs the on and the off message of the remote"}


def _definitions() -> list[Any]:
    sendable = [m for m in devices.modules() if devices.can_send(m)]
    found: dict[tuple[str, str], str] = {}
    for path in [*sorted((GOLDEN / "rffhem").glob("*.json")), GOLDEN / "SD_Device_ProtocolList.json"]:
        data = json.loads(path.read_text(encoding="utf-8"))
        for test_set in data["protocols"] if isinstance(data, dict) else data:
            module = test_set.get("module")
            if module not in sendable or module in OWN_TESTS:
                continue
            for item in test_set.get("data", []):
                definition = item.get("internals", {}).get("DEF")
                if definition and "dmsg" in item and definition != "unknown":
                    found.setdefault((module, definition), item["dmsg"])
    return [pytest.param(m, d, msg, id=f"{m}-{d}") for (m, d), msg in sorted(found.items())]


def _receive(ctx: DeviceContext, dmsg: str) -> list[devices.DeviceMessage]:
    pid = dmsg.split("#", 1)[0][1:] if "#" in dmsg else ""
    return devices.decode(DecodedMessage(pid, dmsg, "", "MS", -70.0, None, None), ctx)


def _hex(bits: str) -> str:
    bits += "0" * (-len(bits) % 4)
    return "".join(f"{int(bits[i : i + 4], 2):X}" for i in range(0, len(bits), 4))


def _it_dmsg(pid: str, data: str) -> str:
    """The dmsg SIGNALduino dispatches to IT (preamble i / ih) for the data of an IT sendMsg."""
    if data.startswith("is"):  # V1, EV1527, SBC: tristate
        return "i" + _hex(conv_itv1_tristate_to_bit(data[2:]))
    if pid == "P17":  # V3: one tristate = 2 bits
        return "i" + _hex("".join({"1": "10", "0": "01", "D": "00", "2": "11"}[c] for c in data))
    return "ih" + _hex(data)  # HE800, HE_EU: bits


def _write_dmsg(write: devices.Write) -> str:
    if write.fn == "04":  # FS20: 010101 HHHH BB CC [TT] -> 81..04..0101a001 HHHH BB 00 CC [TT]
        assert fs20_fht_to_send_msg(write.msg)
        return "810b04f70101a001" + write.msg[6:12].upper() + "00" + write.msg[12:].upper()
    if write.fn == "raw":  # SD_BELL Grothe: firmware SM command with the hex data
        match = re.search(r"SM;R=\d+;C=\d+;D=([0-9A-F]+);", write.msg)
        assert match, write
        return "P96#" + match.group(1)
    assert write.fn == "sendMsg", write
    return _as_dmsg(write.msg)


def _as_dmsg(send_msg: str) -> str:
    """The dmsg of a sendMsg: P<id>#<bits>#R.. -> P<id>#<hex>."""
    pid, data = send_msg.split("#")[0:2]
    if pid in ("P3", "P17", "P35", "P65"):
        return _it_dmsg(pid, data)
    if pid == "P61":  # FS10: the first message, up to the pause
        data = data.split("P")[0]
    if data.startswith("0x"):
        return f"{pid}#{data[2:].upper()}"
    if pid == "P112":  # FSK protocol, data is hex
        return f"{pid}#{data}"
    return f"{pid}#" + _hex(re.sub(r"[^01]", "", data))


@pytest.mark.parametrize(("module", "definition", "dmsg"), _definitions())
def test_set_then_receive(module: str, definition: str, dmsg: str) -> None:
    ctx = DeviceContext(clock=lambda: 1_800_000_000.0)
    record = devices.define(ctx, module, definition)
    _receive(ctx, dmsg)
    model = str(record.attr("model", module))
    commands = devices.set_commands(ctx, record.device_id)
    if not commands:
        pytest.skip(f"{model} cannot send (a sensor)")
    if (module, model) in NEEDS_MORE:
        with pytest.raises(devices.DeviceError):
            devices.set_device(ctx, record.device_id, commands[0])
        return
    for command in commands:
        args = ["50"] if command == "dim" else []
        result = devices.set_device(ctx, record.device_id, command, *args)
        assert result.writes, command
        if (module, model) in NOT_SAME_STATE:
            continue
        expected = "dim50%" if command == "dim" and module in ("FS20", "IT") else command
        assert ctx.devices[record.device_id].reading("state") == expected
        receiver = DeviceContext(clock=lambda: 1_800_000_000.0)
        devices.define(receiver, module, definition)
        for write in result.writes:
            _receive(receiver, _write_dmsg(write))
        assert receiver.devices[record.device_id].reading("state") == expected, (command, result.writes)
