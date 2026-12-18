"""Energy and tank meters: CurrentCost EnviR (1014), IKEA Sparsnäs (1015), Watchman Sonic / Tekelek (1016).

After rtl_433 (GPL-2.0-or-later) src/devices/current_cost.c, ikea_sparsnas.c,
oil_watchman_advanced.c at 81c4bbb.

- CurrentCost EnviR: 433.92 MHz 2-FSK, 250 us per bit (4 kBaud), inverted,
  Manchester after the init pattern 55555555A457 (inverted). rfmode
  CurrentCost_433 syncs on AA5B (inverted 55A4); 7 init bits remain.
- Sparsnäs: 868 MHz, 38.4 kBaud, sync D201, 20 bytes; bytes 5..17 are XORed
  with a key from the sender id. rtl_433 searches the id by brute force;
  here it is solved from the packet (the sender id has at most 6 digits),
  or taken from the device attribute ``sensor_id`` (sticker in the battery
  compartment, last 6 digits). Attribute ``pulses_per_kwh`` (default 1000).
- Watchman Sonic Advanced / Plus, Tekelek: 433.92 MHz 2-FSK, 2 kBaud, sync
  2DD4, length byte 0E, 16 bytes with CRC-16.
"""

from __future__ import annotations

from ..._perl import num
from ...parser import DecodedMessage
from .. import DeviceMessage, register
from .._context import DeviceContext
from ._bits import Bits, crc16, hex_bits, payload
from ._common import emit, fmt

MODULE = "SD_Energy_Extra"

SPARSNAS_KEY_SUB = 0x5D38E8CB


def _currentcost(msg: DecodedMessage, ctx: DeviceContext, raw: Bits) -> list[DeviceMessage]:
    bits = raw.invert()
    packet = bits.manchester(7)  # 7 bits of the init pattern follow the sync word
    if len(packet) < 64:
        return []
    b = packet.extract_bytes(0, 64)
    device_id = (b[0] & 0x0F) << 8 | b[1]
    if b[0] & 0xF0 == 0x00:
        values: dict[str, object] = {}
        for channel, pos in enumerate((2, 4, 6)):
            values[f"power{channel}"] = (b[pos] & 0x7F) << 8 | b[pos + 1] if b[pos] & 0x80 else 0
        state = f"P: {values['power0']}"
        return emit(msg, ctx, MODULE, f"CurrentCost_{device_id}", "EnviR", values, state=state)
    if b[0] & 0xF0 == 0x40:
        counter = b[4] << 24 | b[5] << 16 | b[6] << 8 | b[7]
        values = {"counter": counter, "sensorType": {2: "electric", 3: "gas", 4: "water"}.get(b[3], b[3])}
        return emit(msg, ctx, MODULE, f"CurrentCost_{device_id}_counter", "EnviR_Counter", values, state=str(counter))
    return []


def sparsnas_sensor_id(b: bytearray) -> int | None:
    """The sender id that makes bytes 5..8 decrypt to itself (rtl_433 brute force, solved)."""
    d3 = b[8] ^ 0x47
    k0 = b[5]  # the id is below 0x01000000, so its top byte decrypts to 0 and k0 is b[5]
    for high in range((999999 >> 8) + 1):
        candidate = high << 8 | d3
        if candidate > 999999:
            break
        sub = (candidate - SPARSNAS_KEY_SUB) & 0xFFFFFFFF
        if sub >> 24 != k0:
            continue
        k1, k2 = sub & 0xFF, (sub >> 8) & 0xFF
        if (b[6] ^ k1) == (candidate >> 16) & 0xFF and (b[7] ^ k2) == (candidate >> 8) & 0xFF and b[17] ^ k2 <= 100:
            return candidate
    return None


def _sparsnas(msg: DecodedMessage, ctx: DeviceContext, b: bytearray) -> list[DeviceMessage]:
    if len(b) < 20 or crc16(b[:18], 0x8005, 0xFFFF) != (b[18] << 8 | b[19]):
        return []
    device_id = f"Sparsnas_{b[1]:02X}"
    record = ctx.get(device_id)
    sensor = int(num(record.attr("sensor_id", 0))) if record is not None else 0
    if not sensor:
        sensor = sparsnas_sensor_id(b) or 0
    if not sensor:
        return []
    sub = (sensor - SPARSNAS_KEY_SUB) & 0xFFFFFFFF
    key = [(sub >> 24) & 0xFF, sub & 0xFF, (sub >> 8) & 0xFF, 0x47, (sub >> 16) & 0xFF]
    d = bytearray(b[:5]) + bytearray(b[5 + i] ^ key[i % 5] for i in range(13))
    if (d[5] << 24 | d[6] << 16 | d[7] << 8 | d[8]) != sensor or d[0] != 0x11 or d[3] != 0x07:
        return []
    record = ctx.record(device_id, MODULE)
    per_kwh = num(record.attr("pulses_per_kwh", 1000)) or 1000
    pulses = d[13] << 24 | d[14] << 16 | d[15] << 8 | d[16]
    values: dict[str, object] = {
        "sensor_id": sensor,
        "power": d[11] << 8 | d[12],
        "energy": fmt(pulses / per_kwh, 3),
        "pulses": pulses,
        "batteryPercent": d[17],
    }
    return emit(msg, ctx, MODULE, device_id, "Sparsnas", values, state=f"P: {values['power']}")


def _watchman(msg: DecodedMessage, ctx: DeviceContext, raw: Bits) -> list[DeviceMessage]:
    b = raw.extract_bytes(0, 8 * 17 + 1)
    if b[0] != 0x0E:
        return []
    crc = crc16(b[:15], 0x8005, 0)
    if crc != (b[15] << 8 | b[16]) and crc != ((b[15] << 9 | b[16] << 1 | b[17] >> 7) & 0xFFFF):
        return []
    if (b[1] << 8 | b[2]) not in (0x0401, 0x0106, 0x0101):
        return []
    serial = b[3] << 16 | b[4] << 8 | b[5]
    values: dict[str, object] = {
        "temperature": fmt(int((b[7] - 0x48) / 2), 0),
        "depth": ((b[9] & 0x0F) << 8) | b[10],
        "status": f"{b[6]:02X}",
    }
    return emit(msg, ctx, MODULE, f"Watchman_{serial:08d}", "Sonic_Advanced", values, state=f"D: {values['depth']}")


def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    kind = msg.dmsg.partition("#")[0]
    if kind == "X1015":
        data = payload(msg.dmsg)
        return _sparsnas(msg, ctx, data) if data is not None else []
    bits = hex_bits(msg.dmsg)
    if bits is None:
        return []
    return _currentcost(msg, ctx, bits) if kind == "X1014" else _watchman(msg, ctx, bits)


register(MODULE, parse, match=r"^X101[456]#[A-Fa-f0-9]+", autocreate={r".*": "2:180"}, params=("sensor_id",))
