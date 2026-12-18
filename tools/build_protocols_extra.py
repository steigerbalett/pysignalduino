"""Write src/pysignalduino/protocols_extra.json, the own protocols (ids from 1000 up).

FHEM's Data.pm holds the CC1101 register lists of its rfmodes as written by
hand. The own profiles are built here from their radio parameters (see
``cc1101.profile_register``), so they can be checked and changed in one
place. ``tests/test_protocols_extra.py`` fails if the JSON differs from what
this script writes::

    python tools/build_protocols_extra.py

The decoders are in ``pysignalduino.devices.extra``; their sources are named
there and in UPSTREAM.md (own table).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from pysignalduino import cc1101  # noqa: E402

TARGET = ROOT / "src" / "pysignalduino" / "protocols_extra.json"

# Bresser 5/6/7-in-1 share FHEM's rfmode Bresser_6in1 (protocol 115); the leakage sensor uses it too.
BRESSER_6IN1 = ["0001", "022E", "0344", "042D", "05D4", "0612", "07C0", "0800", "0D21", "0E65", "0F6A", "1088",
                "114C", "1202", "1322", "14F8", "1551", "1916", "1B43", "1C68"]  # fmt: skip

# MN protocols: id -> (name, comment, client module, rfmode, profile parameters or a register list, length in bytes)
MN: dict[str, dict[str, Any]] = {
    "1000": {
        "name": "Ecowitt 868 MHz",
        "comment": "Fine Offset / Ecowitt WS80, WS90, WS85, WH45/WH46, WH43, WN34/WN38, WH55; "
        "WH51/WH57/WH31/WH40 are handed on to SD_WS",
        "clientmodule": "Ecowitt",
        "rfmode": "Ecowitt_868",
        "profile": {
            "frequency": 868.35,
            "data_rate": 17257.69,
            "deviation": 34.9,
            "bandwidth": 135,
            "sync": "2DD4",
            "pktlen": 39,
        },
        "length": (9, 39),
    },
    "1001": {
        "name": "Bresser water leakage",
        "comment": "Bresser water leakage sensor 7009975 (rtl_433 bresser_leakage.c)",
        "clientmodule": "Bresser",
        "rfmode": "Bresser_6in1",
        "register": BRESSER_6IN1,
        "length": (18, 18),
    },
    "1002": {
        "name": "Bresser garden 433 MHz",
        "comment": "Bresser soil moisture / watering timer of the garden series (rtl_433 bresser_garden.c)",
        "clientmodule": "Bresser",
        "rfmode": "Bresser_Garden_433",
        "profile": {
            "frequency": 433.69,
            "data_rate": 20000,
            "deviation": 36,
            "bandwidth": 135,
            "sync": "5E51",
            "pktlen": 33,
        },
        "length": (33, 33),
    },
    "1003": {
        "name": "LaCrosse TX31U-IT",
        "comment": "LaCrosse TX31U-IT, TX38U-IT (rtl_433 lacrosse_tx31u.c), 8.62 kbit/s",
        "clientmodule": "LaCrosse_TX31U",
        "rfmode": "LaCrosse_TX31U_868",
        "profile": {
            "frequency": 868.3,
            "data_rate": 8620,
            "deviation": 51,
            "bandwidth": 135,
            "sync": "2DD4",
            "pktlen": 20,
        },
        "length": (5, 20),
    },
    "1004": {
        "name": "TFA KlimaLogg",
        "comment": "TFA KlimaLogg Pro 30.3180 sensors (rtl_433 klimalogg.c), NRZ-S",
        "clientmodule": "TFA_868",
        "rfmode": "KlimaLogg_868",
        "profile": {
            "frequency": 868.25,
            "data_rate": 38400,
            "deviation": 51,
            "bandwidth": 203,
            "sync": "3333",
            "pktlen": 30,
        },
        "length": (10, 30),
    },
    "1005": {
        "name": "TFA Marbella",
        "comment": "TFA 30.3238 Marbella pool thermometer (rtl_433 tfa_marbella.c)",
        "clientmodule": "TFA_868",
        "rfmode": "Marbella_868",
        "profile": {
            "frequency": 868.3,
            "data_rate": 9520,
            "deviation": 51,
            "bandwidth": 135,
            "sync": "2DD4",
            "pktlen": 8,
        },
        "length": (8, 8),
    },
    "1006": {
        "name": "Mobile Alerts (capture)",
        "comment": "Mobile Alerts MA10xx at 868.3 MHz: no published radio format, the profile only captures "
        "packets (they appear as unknown messages)",
        "rfmode": "MobileAlerts_868",
        "profile": {
            "frequency": 868.3,
            "data_rate": 38400,
            "deviation": 51,
            "bandwidth": 203,
            "sync": "D391",
            "pktlen": 60,
            "sync_mode": 4,
        },
        "length": (1, 60),
    },
    "1007": {
        "name": "X-Sense (capture)",
        "comment": "X-Sense smoke alarms of the 868 MHz series: format not published, the profile only captures "
        "packets (they appear as unknown messages); receive only",
        "rfmode": "XSense_868",
        "profile": {
            "frequency": 868.0,
            "data_rate": 10000,
            "deviation": 25,
            "bandwidth": 101,
            "sync": "D391",
            "pktlen": 60,
            "modulation": "GFSK",
            "sync_mode": 4,
        },
        "length": (1, 60),
    },
    "1014": {
        "name": "CurrentCost",
        "comment": "CurrentCost EnviR / TX (rtl_433 current_cost.c), FSK Manchester",
        "clientmodule": "SD_Energy_Extra",
        "rfmode": "CurrentCost_433",
        "profile": {
            "frequency": 433.92,
            "data_rate": 4000,
            "deviation": 20,
            "bandwidth": 101,
            "sync": "AA5B",
            "pktlen": 30,
        },
        "length": (10, 30),
    },
    "1015": {
        "name": "IKEA Sparsnäs",
        "comment": "IKEA Sparsnäs energy meter sensor (rtl_433 ikea_sparsnas.c); set the attribute sensor_id",
        "clientmodule": "SD_Energy_Extra",
        "rfmode": "Sparsnas_868",
        "profile": {
            "frequency": 868.0,
            "data_rate": 38400,
            "deviation": 20,
            "bandwidth": 101,
            "sync": "D201",
            "pktlen": 20,
        },
        "length": (18, 20),
    },
    "1016": {
        "name": "Oil Watchman Advanced",
        "comment": "Tekelek / Oil Watchman Advanced and Sonic tank level (rtl_433 tekelek / oil_watchman_advanced.c)",
        "clientmodule": "SD_Energy_Extra",
        "rfmode": "Watchman_433",
        "profile": {
            "frequency": 433.92,
            "data_rate": 2000,
            "deviation": 20,
            "bandwidth": 58,
            "sync": "2DD4",
            "pktlen": 18,
        },
        "length": (16, 18),
    },
    "1017": {
        "name": "Danfoss CFR",
        "comment": "Danfoss CFR thermostat (rtl_433 danfoss.c), 6b/4b coding",
        "clientmodule": "SD_FSK_Extra",
        "rfmode": "Danfoss_868",
        "profile": {
            "frequency": 868.42,
            "data_rate": 10000,
            "deviation": 25,
            "bandwidth": 101,
            "sync": "365C",
            "pktlen": 16,
        },
        "length": (14, 16),
    },
    "1018": {
        "name": "Cavius",
        "comment": "Cavius smoke, heat and water alarms (rtl_433 cavius.c), 869.67 MHz; receive only",
        "clientmodule": "SD_FSK_Extra",
        "rfmode": "Cavius_869",
        "profile": {
            "frequency": 869.67,
            "data_rate": 4800,
            "deviation": 20,
            "bandwidth": 101,
            "sync": "7669",
            "pktlen": 22,
        },
        "length": (11, 22),
    },
    "1019": {
        "name": "Elero",
        "comment": "Elero shutter remotes and motors (rtl_433 elero.c), receive only",
        "clientmodule": "SD_FSK_Extra",
        "rfmode": "Elero_868",
        "profile": {
            "frequency": 868.35,
            "data_rate": 76800,
            "deviation": 34.9,
            "bandwidth": 232,
            "sync": "A723",
            "pktlen": 40,
            "modulation": "GFSK",
        },
        "length": (20, 40),
    },
    "1020": {
        "name": "TPMS 433 MHz",
        "comment": "Tire pressure sensors Renault, Citroën/Peugeot, Ford (rtl_433 tpms_*.c), FSK Manchester",
        "clientmodule": "TPMS",
        "rfmode": "TPMS_433",
        "profile": {
            "frequency": 433.92,
            "data_rate": 19200,
            "deviation": 40,
            "bandwidth": 135,
            "sync": "5556",
            "pktlen": 20,
        },
        "length": (16, 20),
    },
    "1021": {
        "name": "Hekatron Genius Plus X",
        "comment": "Hekatron Genius Plus X with FM Basis X radio module (protocol after "
        "hmbacher.github.io/genius-gateway, own code); receive only",
        "clientmodule": "Hekatron",
        "rfmode": "Hekatron_868",
        # the published register set of the radio module (GFSK 38.38 kBaud, sync D391 30/32, length byte,
        # whitening, CRC); IOCFG2/FIFOTHR/PKTCTRL1 as the SIGNALduino firmware needs them
        "profile": {
            "frequency": 868.3,
            "data_rate": 38383.48,
            "deviation": 47.6,
            "bandwidth": 101.56,
            "sync": "D391",
            "pktlen": 60,
            "modulation": "GFSK",
            "sync_30_32": True,
            "pktctrl0": cc1101.PKTCTRL0_VARIABLE_CRC_WHITENING,
            "overrides": {0x10: 0xCA, 0x11: 0x83, 0x12: 0x13, 0x13: 0x23, 0x15: 0x35},
        },
        "length": (20, 63),
    },
    "1022": {
        "name": "Homematic BidCos smoke alarm",
        "comment": "Homematic HM-SEC-SD-2 smoke alarms (BidCos like culfw rf_asksin, FHEM 10_CUL_HM); receive only",
        "clientmodule": "HM_SD",
        "rfmode": "BidCos_868",
        "profile": {
            "frequency": 868.3,
            "data_rate": 10000,
            "deviation": 19,
            "bandwidth": 101,
            "sync": "E9CA",
            "pktlen": 60,
            "sync_30_32": True,
            "pktctrl0": cc1101.PKTCTRL0_VARIABLE_CRC_WHITENING,
            "overrides": {0x10: 0xC8, 0x11: 0x93, 0x12: 0x03, 0x15: 0x34},
        },
        "length": (10, 63),
    },
    "1023": {
        "name": "MAX!",
        "comment": "eQ-3 MAX! thermostats, wall thermostats, window contacts, eco buttons (culfw rf_moritz, "
        "FHEM 10_MAX); receive only",
        "clientmodule": "MAX",
        "rfmode": "MAX_868",
        "profile": {
            "frequency": 868.3,
            "data_rate": 10000,
            "deviation": 19,
            "bandwidth": 101,
            "sync": "C626",
            "pktlen": 60,
            "sync_30_32": True,
            "pktctrl0": cc1101.PKTCTRL0_VARIABLE_CRC_WHITENING,
            "overrides": {0x10: 0xC8, 0x11: 0x93, 0x12: 0x03, 0x15: 0x34},
        },
        "length": (10, 63),
    },
}

# SlowRF (OOK) protocols in FHEM's MS/MU format, from the timings of the rtl_433 decoders
OOK: dict[str, dict[str, Any]] = {
    "1008": {
        "name": "Auriol 4-LD5661",
        "comment": "Lidl Auriol 4-LD5661/4-LD5972/4-LD6313, Aldi Sempre 4-AH0423-4 (rtl_433 auriol_4ld5661.c)",
        "knownFreqs": "433.92",
        "clockabs": 500,
        "zero": [1, -2],
        "one": [1, -4],
        "length_min": "52",
        "length_max": "52",
    },
    "1009": {
        "name": "EMOS E6016 rain",
        "comment": "EMOS E6016 rain gauge (rtl_433 emos_e6016_rain.c)",
        "knownFreqs": "433.92",
        "clockabs": 275,
        "one": [3, -1],
        "zero": [1, -3],
        "length_min": "72",
        "length_max": "73",
    },
    "1010": {
        "name": "Visonic PowerCode",
        "comment": "Visonic PowerCode MCT-302 and others at 868.95 MHz (rtl_433 visonic_powercode.c); "
        "set the frequency with cc1101_frequency",
        "knownFreqs": "868.95",
        "clockabs": 400,
        "one": [1, -2],
        "zero": [2, -1],
        "length_min": "37",
        "length_max": "37",
    },
    "1011": {
        "name": "Honeywell ActivLink",
        "comment": "Honeywell ActivLink doorbells, PIR and contacts at 868.3 MHz (rtl_433 honeywell_wdb.c)",
        "knownFreqs": "868.3",
        "clockabs": 170,
        "one": [1, -2],
        "zero": [2, -1],
        "length_min": "48",
        "length_max": "48",
    },
    "1012": {
        "name": "GS558 smoke alarm",
        "comment": "Siterwell GS558, VisorTech RWM-460 smoke alarms (rtl_433 smoke_gs558.c); receive only",
        "knownFreqs": "433.92",
        "clockabs": 436,
        "sync": [1, -27],
        "one": [3, -1],
        "zero": [1, -3],
        "length_min": "24",
        "length_max": "27",
    },
    "1013": {
        "name": "Kidde smoke alarm",
        "comment": "Kidde RF-SM-DC smoke alarms, heartbeat with the house code (rtl_433 kidde_smoke.c); "
        "PCM chips of 400 us, receive only",
        "knownFreqs": "433.92",
        "clockabs": 400,
        "format": "pcm",
        "length_min": "60",
        "length_max": "1000",
    },
}

OOK_CLIENT = "SD_OOK_Extra"


def build() -> dict[str, Any]:
    protocols: dict[str, dict[str, Any]] = {}
    for pid, spec in MN.items():
        if "register" in spec:
            register = list(spec["register"])
            profile: dict[str, Any] | None = None
        else:
            profile = dict(spec["profile"])
            register = cc1101.profile_register(**profile)
        proto: dict[str, Any] = {"name": spec["name"], "comment": spec["comment"], "id": pid}
        if profile is not None:
            proto["knownFreqs"] = f"{profile['frequency']}"
            proto["datarate"] = f"{profile['data_rate']}"
            proto["sync"] = profile["sync"]
            proto["modulation"] = profile.get("modulation", "2-FSK")
        else:
            proto["modulation"] = "2-FSK"
        proto["regexMatch"] = {"regex": "^[a-fA-F0-9]", "flags": ""}
        proto["preamble"] = f"X{pid}#"
        proto["register"] = register
        proto["rfmode"] = spec["rfmode"]
        low, high = spec["length"]
        proto["length_min"] = str(low * 2)
        proto["length_max"] = str(high * 2)
        if "clientmodule" in spec:
            proto["clientmodule"] = spec["clientmodule"]
            proto["method"] = "own"
        else:
            # capture only: matches no packet, so every packet of the profile shows up as unknown message
            proto["regexMatch"] = {"regex": "^(?!)", "flags": ""}
        protocols[pid] = proto
    for pid, spec in OOK.items():
        proto = {"name": spec["name"], "comment": spec["comment"], "id": pid}
        proto.update({key: value for key, value in spec.items() if key not in ("name", "comment")})
        proto.setdefault("format", "twostate")
        proto["preamble"] = f"X{pid}#"
        proto["clientmodule"] = OOK_CLIENT
        proto["method"] = "own"
        protocols[pid] = proto
    ordered = {pid: protocols[pid] for pid in sorted(protocols, key=float)}
    return {
        "comment": "Protocols of pysignalduino that FHEM SIGNALduino does not have. Ids from 1000 up. Same keys as "
        "Data.pm; method 'own' = the client module checks the message before it is dispatched. "
        "Generated by tools/build_protocols_extra.py, do not edit.",
        "protocols": ordered,
    }


def render() -> str:
    return json.dumps(build(), indent=2, ensure_ascii=False) + "\n"


def main() -> None:
    TARGET.write_text(render(), encoding="utf-8")
    print(f"wrote {TARGET} ({len(build()['protocols'])} protocols)")


if __name__ == "__main__":
    main()
