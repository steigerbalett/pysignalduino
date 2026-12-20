"""Own client modules for the protocols of protocols_extra.json (ids from 1000).

FHEM's SIGNALduino does not decode these devices. The decoders follow
rtl_433 (GPL-2.0-or-later, compatible with the GPL-3.0 of this library),
FHEM modules that a CUL uses (MAX!, Homematic) or published protocol
descriptions; each module names its source. See UPSTREAM.md (own table).
"""

from __future__ import annotations

import importlib
import pkgutil

for _info in pkgutil.iter_modules(__path__):
    if not _info.name.startswith("_"):
        importlib.import_module(f"{__name__}.{_info.name}")
# the packet checks of the parser (method own): imported here, not at the first message in an event loop
importlib.import_module(f"{__name__}._checks")
