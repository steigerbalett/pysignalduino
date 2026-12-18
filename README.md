# pysignalduino

Python port of the SIGNALduino module of [FHEM](https://fhem.de)
([RFFHEM](https://github.com/RFD-FHEM/RFFHEM)). It talks to a
[SIGNALduino](https://github.com/RFD-FHEM/SIGNALDuino) (Arduino/ESP with a
433/868 MHz CC1101 receiver), decodes its raw messages and sends commands.
It is the library behind the Home Assistant integration
[Signalduino Hub for HA](https://github.com/steigerbalett/ha-signalduino-hub).

The goal is the same result as FHEM: a raw message of the firmware gives the
same `dmsg` (for example `W33#...`) that FHEM hands to its client modules.
The golden tests check this with FHEM's own test data.

## Install

```bash
pip install pysignalduino
```

Python 3.13 or newer.

## Command line

```bash
# decode raw messages (from a FHEM log, for example)
pysignalduino decode "MS;P1=-372;P2=1098;P3=376;P4=-1096;P5=-6712;D=352121343421343421212121212121343434213421342134212134213421;CP=3;SP=5;R=73;m2;"

# list the devices of fhem.cfg that can be taken over
pysignalduino fhem-import fhem.cfg log/fhem.save
# decode the raw messages of an FHEM log (attr <sduino> verbose 4) again and compare
pysignalduino compare-fhem-log log/fhem-2026-12.log
# show what the SIGNALduino receives (ESP over TCP, USB stick)
pysignalduino listen 192.168.1.20:23
pysignalduino listen /dev/ttyUSB0@57600 --unknown

# query the firmware, send
pysignalduino get 192.168.1.20:23 ccconf
pysignalduino send 192.168.1.20:23 "P3#is11111F0FF0F0#R6"
```

## Library

```python
import asyncio
from pysignalduino import Signalduino


async def main() -> None:
    sd = Signalduino("192.168.1.20:23", on_message=lambda m: print(m.protocol_id, m.dmsg, m.rssi))
    await sd.start()
    async with asyncio.timeout(20):
        await sd.wait_initialized()
    print(sd.info.version, await sd.get("ccconf"))
    await asyncio.Event().wait()


asyncio.run(main())
```

| FHEM | pysignalduino |
|------|---------------|
| `define sduino SIGNALduino 192.168.1.20:23` | `Signalduino("192.168.1.20:23")` |
| attr `whitelist_IDs`, `blacklist_IDs` | `whitelist=`, `blacklist=`, `set_filter()` |
| attr `maxMuMsgRepeat`, `doubleMsgCheck_IDs` | `max_mu_msg_repeat=`, `double_msg_check_ids=` |
| `get version/ccconf/...` | `await sd.get("version")` |
| `set sendMsg P3#...` | `sd.send_msg("P3#...")` |
| `set raw ...` | `sd.send_raw("...")` |
| `set cc1101_freq/bWidth/rAmpl/sens/patable/reg` | `set_cc1101_freq()`, `set_cc1101_bwidth()`, ... |
| attr `rfmode`, `set rfmodeTemp/rfmodeRestore` | `set_rfmode()`, `set_rfmode(..., volatile=True)`, `restore_rfmode()` |
| `get rawmsg` | `SignalduinoParser().parse_raw(...)` |

### Devices (FHEM client modules)

`pysignalduino.devices` turns a dmsg into devices and readings, as FHEM's
client modules do. The module is chosen like FHEM's Dispatch does it (first
`Match` in the order of SD_Clients.pm). A `DeviceContext` holds the devices
with their attributes, readings and internals; keep one per installation and
call `run_timers` every few seconds.

```python
from pysignalduino import devices

ctx = devices.DeviceContext(io_attributes={"longids": "0"})
sd = Signalduino("192.168.1.20:23", on_message=lambda m: print(devices.decode(m, ctx)))
# [DeviceMessage(device_id='SD_WS07_TH_1', module='SD_WS07', model='SD_WS07_TH',
#   values=(Value('state', 'T: 21.3 H: 54'), Value('temperature', 21.3), ...))]
ctx.devices["SD_WS07_TH_1"].attributes["offset-temp"] = "-0.5"  # attr ... offset-temp
```

Ported (receive): SD_WS, SD_WS07, SD_WS09, SD_WS_Maverick, SD_AS, Hideki,
OREGON, CUL_TCM97001, CUL_WS, CUL_TX, CUL_EM, LaCrosse, Revolt, RFXX10REC,
PCA301 and the smoke alarms of FLAMINGO (never sent to). Readings and
attributes have FHEM's names; the words of a FHEM `define` after the code are
attributes too (`devices.define_params("CUL_WS")` gives `corr1`..`corr4`).
Messages of a module that is not ported yet give no devices.

Ported (receive and send): SD_UT (55 models), IT (InterTechno V1/V3,
HomeEasy HE_EU/HE800, EV1527, SBC/FreeTec), FS20, FS10, SD_GT (QUIGG
GT-9000, learns the rolling codes), SD_BELL (doorbells), SD_RSL. A set command
is FHEM's `set <device> <command>`; it returns the writes for the radio and
the readings it changed:

```python
ctx = devices.DeviceContext()
devices.define(ctx, "IT", "F0FFFFFF0F 0F F0")  # define <name> IT ...
devices.set_commands(ctx, "IT_F0FFFFFF0F")  # ['off', 'on']
result = devices.set_device(ctx, "IT_F0FFFFFF0F", "on")
for write in result.writes:
    sd.write(write.fn, write.msg)  # sendMsg P3#isF0FFFFFF0F0F#R6
```

Shutters (receive and send): SOMFY (RTS, rolling code in the readings),
Dooya, SD_Rojaflex, KOPP_FC (Kopp Free Control), SD_Keeloq (JaroLift, enjoy
motors, ...; decrypting and sending needs the manufacturer keys as
attributes), Siro and Fernotron. SOMFY and Dooya follow the position by drive
time (`drive-down-time-to-100` ...), as in FHEM. Timers that send (the stop at
the end of a timed move) queue their writes; send them after `run_timers`:

```python
for device in devices.run_timers(ctx):
    ...
for device_id, write in devices.take_writes(ctx):
    sd.write(write.fn, write.msg)
ctx.next_due()  # when the next timer is due (run it then for an exact stop)
```

`devices.cover(ctx, device_id)` describes a shutter (open/close/stop
commands, position as percent closed), `devices.check_attributes` runs the
module's attribute checks (FHEM's AttrFn).

Heating and meters: FHT (FHT80b, receive and `set desired-temp ...`),
CUL_FHTTK (FHT80TF window contacts), WMBUS (Wireless M-Bus water, heat, gas
and electricity meters in modes S, T and C; encrypted meters need the
attribute `AESkey` and `pip install pysignalduino[wmbus]`) and IFB (Funkbus
remotes of Berker, Gira, Jung; receive only).

Moving from FHEM: `pysignalduino fhem-import fhem.cfg log/fhem.save` lists the
devices of the ported modules with their device id; `fhem_import.read_fhem`
gives them with attributes, room, alias and readings (the SOMFY rolling code,
the SD_Keeloq counters), so an integration can take them over without
teaching the motors again.

Parallel run with FHEM: set `attr <sduino> verbose 4` in FHEM, then
`pysignalduino compare-fhem-log <fhem log>` decodes every raw message of the
log again and lists each one where the protocol id or dmsg differs from FHEM
(MC messages: the protocol id, FHEM logs no dmsg for them). Please report
differences with the log lines.

Devices FHEM's SIGNALduino does not know (own protocols, ids 1000 to 1023 in
`protocols_extra.json`, receive only; decoders after rtl_433 or published
protocol descriptions, see UPSTREAM.md):

| rfmode | Devices |
|--------|---------|
| Ecowitt_868 | Ecowitt / Fine Offset WS80, WS90, WS85, WH45, WH46, WH43, WN34, WN38, WH55 (WH51/WH57/WH31/WH40 go to SD_WS) |
| Bresser_6in1 | Bresser water leakage sensor |
| Bresser_Garden_433 | Bresser garden soil moisture sensors |
| LaCrosse_TX31U_868 | LaCrosse TX31U-IT, TX38U-IT |
| KlimaLogg_868, Marbella_868 | TFA KlimaLogg Pro sensors, TFA Marbella pool thermometer |
| CurrentCost_433, Sparsnas_868, Watchman_433 | CurrentCost EnviR, IKEA Sparsnäs (attribute `sensor_id`), Oil Watchman Advanced / Sonic |
| Danfoss_868, Elero_868, TPMS_433 | Danfoss CFR thermostats, Elero remotes, tire pressure sensors (Renault, Citroën/Peugeot, Ford) |
| Cavius_869, Hekatron_868, BidCos_868 | smoke alarms: Cavius, Hekatron Genius Plus X (FM Basis X), Homematic HM-SEC-SD-2 |
| MAX_868 | eQ-3 MAX! thermostats, wall thermostats, window contacts, eco buttons (receive only) |
| SlowRF (OOK) | Auriol 4-LD5661 (1008), EMOS E6016 (1009), Visonic PowerCode 868.95 MHz (1010), Honeywell ActivLink 868.3 MHz (1011), smoke alarms GS558 / RWM-460 (1012) and Kidde (1013) |
| MobileAlerts_868, XSense_868 | capture only: no published radio format; the packets show up as unknown messages for analysis |

One CC1101 receives one rfmode at a time; a SIGNALduino with several radios
can listen to several. The FSK profiles are built from their radio
parameters by `tools/build_protocols_extra.py`. Never sent to: every smoke
alarm. Not receivable with the SIGNALduino firmware: Efergy (FSK pulse
width) and devices that need two-way pairing.

FHEM's SetExtensions (`on-for-timer` done by FHEM, `blink`, ...) are not
ported; Home Assistant has its own timers. See UPSTREAM.md, Known differences.

Logging: FHEM verbose 1-4 are ERROR, WARNING, INFO and DEBUG of the logger
`pysignalduino`; verbose 5 is level 5.

## Layout

One Python module per Perl file of RFFHEM, see [UPSTREAM.md](UPSTREAM.md):

```
src/pysignalduino/
  protocols.json        generated from SD_Protocols/Data.pm (do not edit)
  protocols_extra.json  own protocols, ids from 1000
  protocols.py          SD_Protocols.pm: protocol table, properties
  sd_protocols.py       SD_Protocols.pm: mcBit2*, postDemo_*, Conv* methods
  parser.py             00_SIGNALduino.pm: Parse_MS/MU/MC/MN, PatternExists, IdList
  message.py            SD_Message.pm: Dispatch (duplicate filter)
  device.py             SD_IO.pm + 00_SIGNALduino.pm: connection, init, queue, get/set
  send.py               00_SIGNALduino.pm: Set_sendMsg, XmitLimitCheck
  cc1101.py             SD_CC1101.pm: CC1101 registers and settings
  cli.py                command line tool
  devices/              FHEM client modules: one file per .pm (14_SD_WS.pm -> sd_ws.py)
tools/
  export_data_pm.py     Data.pm -> protocols.json (no Perl needed)
  import_testdata.py    copies FHEM's test data into tests/golden/
  upstream_status.py    lists Perl files changed since UPSTREAM.md
```

## Taking over changes of FHEM SIGNALduino

1. The workflow `upstream-sync.yml` runs every Monday. It regenerates
   `protocols.json` and the golden test data and opens the pull request
   "Upstream sync from RFFHEM". Its text lists the Perl files that changed,
   with links to the diffs. CI runs the golden tests on it.
2. A new or changed protocol in Data.pm usually needs nothing else.
3. A change in a ported Perl file: look for `# Perl: <function>` in the
   module from the table in UPSTREAM.md, port the change, set the commit in
   UPSTREAM.md.

By hand:

```bash
git clone https://github.com/RFD-FHEM/RFFHEM ../RFFHEM
git clone https://github.com/RFD-FHEM/SIGNALduino_TOOL ../SIGNALduino_TOOL
python tools/export_data_pm.py ../RFFHEM
python tools/import_testdata.py --rffhem ../RFFHEM --sdtool ../SIGNALduino_TOOL
git clone --filter=blob:none --no-checkout https://github.com/fhem/fhem-mirror ../fhem-mirror
python tools/upstream_status.py ../RFFHEM --fhem ../fhem-mirror
pytest
```

A pull request opened by the workflow with the default `GITHUB_TOKEN` does not
start CI. Put a fine-grained token (contents and pull requests: write) into the
secret `UPSTREAM_SYNC_TOKEN`, or start CI on the branch by hand.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest
ruff check . && ruff format --check . && mypy
```

## License

GPL-3.0-or-later, like RFFHEM, whose code and data this is a port of. The
FHEM core modules in `devices/` (CUL_*, LaCrosse, Revolt) are ported from FHEM
(GPL-2.0-or-later).
Authors of the original: S. Butzek (Sidey), Ralf9, HomeAutoUser,
elektron-bbs and the RFD-FHEM contributors.
