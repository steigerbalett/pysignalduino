"""Device state that FHEM keeps in ``$defs{...}``: readings, attributes, internals."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any


def pstr(value: object) -> str:
    """The text FHEM stores for a reading: Perl's number formatting (%.15g)."""
    if isinstance(value, bool):
        return "1" if value else ""
    if isinstance(value, float):
        text = f"{value:.15g}"
        return "0" if text == "-0" else text
    if value is None:
        return ""
    return str(value)


@dataclass
class Reading:
    value: Any
    time: float


@dataclass
class DeviceRecord:
    """One defined device: FHEM's device hash."""

    device_id: str
    module: str
    attributes: dict[str, str] = field(default_factory=dict)
    readings: dict[str, Reading] = field(default_factory=dict)
    internals: dict[str, Any] = field(default_factory=dict)

    # Perl: AttrVal
    def attr(self, name: str, default: Any = None) -> Any:
        return self.attributes.get(name, default)

    # Perl: ReadingsVal
    def reading(self, name: str, default: Any = None) -> Any:
        entry = self.readings.get(name)
        return default if entry is None else entry.value

    # Perl: ReadingsAge (seconds since the reading was set)
    def reading_age(self, name: str, default: float, now: float) -> float:
        entry = self.readings.get(name)
        return default if entry is None else now - entry.time

    # Perl: ReadingsTimestamp
    def reading_time(self, name: str) -> float | None:
        entry = self.readings.get(name)
        return None if entry is None else entry.time

    @property
    def ignored(self) -> bool:
        """Perl: IsIgnored."""
        return self.attributes.get("ignore", "0") not in ("0", "")


class DeviceContext:
    """All devices a decoder knows, plus the attributes of the IO device.

    ``io_attributes`` are the attributes FHEM reads from the SIGNALduino
    itself (``longids``, ``minsecs``). ``clock`` gives the time in seconds,
    used for reading ages.
    """

    def __init__(
        self,
        io_attributes: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.io_attributes: dict[str, str] = dict(io_attributes or {})
        self.clock = clock
        self.devices: dict[str, DeviceRecord] = {}
        # Perl: InternalTimer / RemoveInternalTimer, keyed by (device id, function name)
        self.timers: dict[tuple[str, str], tuple[float, Callable[[DeviceRecord, float], list[tuple[str, Any]]]]] = {}
        # Perl: what a module keeps in $modules{X}{defptr}{...} besides the devices (SD_BELL doubleCode)
        self.module_data: dict[str, dict[str, Any]] = {}
        # (device id, Write) a timer sends (the stop at the end of a timed move); see devices.take_writes
        self.outbox: list[tuple[str, Any]] = []

    def io_attr(self, name: str, default: Any = None) -> Any:
        return self.io_attributes.get(name, default)

    def get(self, device_id: str) -> DeviceRecord | None:
        """Perl: ``$modules{X}{defptr}{$code}``."""
        return self.devices.get(device_id)

    def define(self, device_id: str, module: str, attributes: Mapping[str, str] | None = None) -> DeviceRecord:
        record = self.devices.get(device_id)
        if record is None or record.module != module:
            record = self.devices[device_id] = DeviceRecord(device_id, module)
        if attributes:
            record.attributes.update(attributes)
        return record

    def record(self, device_id: str, module: str) -> DeviceRecord:
        """The device, defined on first use (what FHEM's autocreate does)."""
        record = self.devices.get(device_id)
        if record is None:
            record = self.define(device_id, module)
        return record

    def remove(self, device_id: str) -> None:
        self.devices.pop(device_id, None)
        for key in [key for key in self.timers if key[0] == device_id]:
            del self.timers[key]

    def add_timer(
        self, record: DeviceRecord, name: str, when: float, func: Callable[[DeviceRecord, float], list[tuple[str, Any]]]
    ) -> None:
        """Perl: RemoveInternalTimer + InternalTimer. ``func`` returns the readings it updated."""
        self.timers[(record.device_id, name)] = (when, func)

    def next_due(self) -> float | None:
        """When the next timer is due (None: no timer)."""
        return min((when for when, _ in self.timers.values()), default=None)

    def due_timers(self, now: float | None = None) -> list[tuple[DeviceRecord, list[tuple[str, Any]]]]:
        """Run the timers that are due; returns each device with the readings its timer updated.

        Call this regularly (every few seconds); :func:`pysignalduino.devices.run_timers`
        wraps the result in device messages.
        """
        now = self.clock() if now is None else now
        done = []
        for key, (when, func) in sorted(self.timers.items(), key=lambda item: item[1][0]):
            if when > now:
                continue
            del self.timers[key]
            record = self.devices.get(key[0])
            if record is not None:
                done.append((record, func(record, now)))
        return done


class ReadingsUpdate:
    """Perl: readingsBeginUpdate / readingsBulkUpdate / readingsEndUpdate."""

    def __init__(self, record: DeviceRecord, now: float) -> None:
        self.record = record
        self.now = now
        self.values: list[tuple[str, Any]] = []

    def bulk(self, name: str, value: Any) -> None:
        if value is None:
            return
        self.record.readings[name] = Reading(value, self.now)
        self.values = [(n, v) for n, v in self.values if n != name]
        self.values.append((name, value))

    def bulk_if_changed(self, name: str, value: Any) -> None:
        """Perl: readingsBulkUpdateIfChanged."""
        if value is None:
            return
        if name in self.record.readings and pstr(self.record.readings[name].value) == pstr(value):
            return
        self.bulk(name, value)

    def delete(self, name: str) -> None:
        """``delete $hash->{READINGS}{$name}``."""
        self.record.readings.pop(name, None)
        self.values = [(n, v) for n, v in self.values if n != name]
