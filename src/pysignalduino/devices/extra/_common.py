"""Shared part of the own decoders: one device per id, readings like FHEM's client modules."""

from __future__ import annotations

from typing import Any

from ...parser import DecodedMessage
from .. import DeviceMessage, device_message
from .._context import DeviceContext, ReadingsUpdate


def battery(ok: bool) -> str:
    return "ok" if ok else "low"


def fmt(value: float, decimals: int = 1) -> str:
    return f"{value:.{decimals}f}"


def emit(
    msg: DecodedMessage,
    ctx: DeviceContext,
    module: str,
    device_id: str,
    model: str,
    values: dict[str, Any],
    *,
    state: str | None = None,
) -> list[DeviceMessage]:
    """FHEM's Parse tail: the device (autocreated), its readings, the state reading."""
    record = ctx.record(device_id, module)
    if record.ignored:
        return []
    record.internals["lastMSG"] = msg.dmsg
    update = ReadingsUpdate(record, ctx.clock())
    for name, value in values.items():
        if value is not None:
            update.bulk(name, value)
    if state is None:
        parts = [f"{key[0].upper()}: {values[key]}" for key in ("temperature", "humidity") if key in values]
        state = " ".join(parts) or None
    if state is not None:
        update.bulk("state", state)
    return [device_message(msg, record, model, update.values)]
