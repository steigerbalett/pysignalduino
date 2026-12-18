"""Take over devices from FHEM: read fhem.cfg and the statefile (fhem.save).

FHEM keeps the definition of each device in ``fhem.cfg``
(``define <name> <TYPE> <DEF>``, ``attr <name> <attribute> <value>``) and the
readings in the statefile (``setstate <name> <time> <reading> <value>``,
default ``log/fhem.save``). Readings carry the state that must not get lost
on a move: the rolling code and key of SOMFY, the counters of SD_Keeloq.

:func:`read_fhem` returns the devices of the ported client modules with the
device id this library gives them, their attributes (without FHEM's own,
like ``room`` or ``icon``), the FHEM room and alias, and the readings.

Perl: the parts of fhem.pl that read the files (``CommandDefine``,
``CommandAttr``, ``CommandSetstate``, ``AnalyzeCommandChain`` with ``;;`` and
line continuation by a trailing backslash).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from . import devices
from .devices import DeviceContext, DeviceError

# attributes FHEM itself, FHEMWEB or other modules use: not device attributes of the client module
FHEM_ATTRIBUTES = frozenset(
    {
        "room", "alias", "group", "icon", "devStateIcon", "devStateStyle", "webCmd", "webCmdLabel", "widgetOverride",
        "stateFormat", "userReadings", "eventMap", "event-on-change-reading", "event-on-update-reading",
        "event-min-interval", "event-aggregator", "timestamp-on-change-reading", "oldreadings", "comment",
        "sortby", "verbose", "cmdIcon", "genericDeviceType", "userattr", "IODev", "DbLogExclude", "DbLogInclude",
        "DbLogValueFn", "alexaName", "alexaRoom", "siriName", "homebridgeMapping", "fp_Grundriss", "showtime",
        "do_not_notify", "dummy", "readingFnAttributes", "disabledAfterTrigger", "suppressReading", "setList",
        "readingList", "useSetExtensions", "htmlattr", "imageLink", "notifyIcon", "fhemweb",
    }
)  # fmt: skip
# FHEM's own readings that are no device values
SKIP_READINGS = frozenset({"IODev"})


@dataclass
class FhemDevice:
    """One ``define`` of fhem.cfg with its attributes and readings."""

    name: str
    module: str
    definition: str
    attributes: dict[str, str] = field(default_factory=dict)
    readings: dict[str, tuple[str, float]] = field(default_factory=dict)


@dataclass
class ImportedDevice:
    """A device of a ported module, ready to add."""

    name: str  # the FHEM name
    module: str
    definition: str
    device_id: str
    model: str
    attributes: dict[str, str]  # the client module's attributes (FHEM ones removed)
    room: str | None
    alias: str | None
    io_device: str | None  # FHEM attribute IODev: the SIGNALduino it was bound to
    readings: dict[str, tuple[str, float]]


@dataclass
class FhemImport:
    devices: list[ImportedDevice]
    radios: list[FhemDevice]  # the SIGNALduino devices (define <name> SIGNALduino <dev>)
    not_ported: list[FhemDevice]  # devices of client modules of the SIGNALduino that are not ported
    errors: list[str]  # defines the module refused (with FHEM's message)


def _commands(text: str) -> list[str]:
    """The commands of fhem.cfg / fhem.save: lines with a trailing backslash continue, ``;;`` is ``;``."""
    commands: list[str] = []
    buffer = ""
    for line in text.splitlines():
        if buffer:
            buffer += "\n" + line
        else:
            buffer = line
        if buffer.endswith("\\"):
            buffer = buffer[:-1]
            continue
        command, buffer = buffer.strip(), ""
        if not command or command.startswith("#"):
            continue
        # Perl: AnalyzeCommandChain splits at a single ";" (";;" is a literal ";")
        commands += [part.replace("\0", ";").strip() for part in command.replace(";;", "\0").split(";") if part.strip()]
    return commands


def parse_cfg(text: str) -> dict[str, FhemDevice]:
    """The ``define`` and ``attr`` commands of fhem.cfg (by device name)."""
    found: dict[str, FhemDevice] = {}
    for command in _commands(text):
        words = command.split(None, 3)
        if len(words) >= 3 and words[0] == "define":
            name, module = words[1], words[2]
            found[name] = FhemDevice(name, module, words[3].strip() if len(words) > 3 else "")
        elif len(words) >= 3 and words[0] == "attr":
            for name in _names(words[1], found):
                found[name].attributes[words[2]] = words[3].strip() if len(words) > 3 else "1"
    return found


def _names(spec: str, found: dict[str, FhemDevice]) -> list[str]:
    """Perl: devspec2array for a plain name or a simple regex (``attr SOMFY_.* model ...``)."""
    if spec in found:
        return [spec]
    try:
        pattern = re.compile(spec)
    except re.error:
        return []
    return [name for name in found if pattern.fullmatch(name)]


def _time(text: str) -> float:
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return 0.0


def parse_statefile(text: str) -> dict[str, dict[str, tuple[str, float]]]:
    """The readings of fhem.save: ``setstate <name> <YYYY-MM-DD HH:MM:SS> <reading> <value>``.

    ``setstate <name> <value>`` (the STATE) is skipped.
    """
    readings: dict[str, dict[str, tuple[str, float]]] = {}
    for command in _commands(text):
        match = re.match(r"setstate\s+(\S+)\s+(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\s+(\S+)\s?(.*)$", command, re.S)
        if match:
            name, when, reading, value = match.groups()
            readings.setdefault(name, {})[reading] = (value, _time(when))
    return readings


def read_fhem(cfg: str, statefile: str = "") -> FhemImport:
    """The devices of fhem.cfg (and their readings from the statefile) this library can take over."""
    found = parse_cfg(cfg)
    for name, values in parse_statefile(statefile).items():
        if name in found:
            found[name].readings.update(values)
    ported = set(devices.modules())
    clients = set(devices.CLIENT_ORDER) | set(devices.MATCHLIST)
    ctx = DeviceContext()
    result = FhemImport([], [], [], [])
    taken: dict[str, str] = {}  # device id -> FHEM name
    for device in found.values():
        if device.module == "SIGNALduino":
            result.radios.append(device)
            continue
        if device.module not in ported:
            if device.module in clients:
                result.not_ported.append(device)
            continue
        try:
            record = devices.define(ctx, device.module, device.definition)
        except DeviceError as err:
            result.errors.append(f"{device.name} ({device.module} {device.definition}): {err}")
            continue
        if record.device_id in taken:
            result.errors.append(f"{device.name}: the same device as {taken[record.device_id]} ({record.device_id})")
            continue
        taken[record.device_id] = device.name
        attributes = {k: v for k, v in device.attributes.items() if k not in FHEM_ATTRIBUTES}
        room = device.attributes.get("room")
        result.devices.append(
            ImportedDevice(
                name=device.name,
                module=device.module,
                definition=str(record.internals.get("DEF") or device.definition),
                device_id=record.device_id,
                model=str(attributes.get("model") or record.attr("model") or device.module),
                attributes=attributes,
                room=room.split(",")[0].strip() if room else None,
                alias=device.attributes.get("alias"),
                io_device=device.attributes.get("IODev"),
                readings={k: v for k, v in device.readings.items() if k not in SKIP_READINGS},
            )
        )
    return result
