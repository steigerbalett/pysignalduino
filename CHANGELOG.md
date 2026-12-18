# Changelog

## 0.6.0

Phase 7 of the port plan: moving from FHEM.

- `pysignalduino.fhem_import`: reads fhem.cfg (`define`, `attr`, continued
  lines, `;;`) and the statefile (`setstate` readings) and returns the
  devices of the ported modules with device id, attributes without FHEM's own
  (`room`, `icon`, ...), room, alias, IODev and readings. Radios, devices of
  modules that are not ported and refused defines are listed separately.
- Command `pysignalduino fhem-import fhem.cfg [fhem.save] [--json]`; the
  device keeps FHEM's whole define (SOMFY enc key and rolling code words).
- `pysignalduino.fhem_log.compare_fhem_log` and command
  `pysignalduino compare-fhem-log <log>`: decodes the raw messages of an FHEM
  log (verbose 4) again and lists the differences to FHEM.

## 0.5.0

Phase 6 of the port plan: heating, Funkbus and Wireless M-Bus.

- Ported from FHEM (fhem-mirror 07b4f60): FHT (FHT80b room thermostats,
  receive and `set` through the SIGNALduino), CUL_FHTTK (FHT80TF window
  contacts, receive only), WMBUS with the WMBus.pm parser (modes S, T, C,
  frame types A and B, AES modes 5 and 7, ELL with AES-CTR, Kamstrup compact
  frames). The VIF tables are generated from WMBus.pm
  (`tools/export_module_data.py --fhem`, also in the weekly sync).
- Own implementation: IFB (Funkbus / Instafunk remotes of Berker, Gira, Jung;
  protocol 119), fields after rtl_433 funkbus.c, names after the recordings.
- New optional extra `pysignalduino[wmbus]` (cryptography) for encrypted meters.
- `export_data_pm.py` tokenizer reads `0x..`/`0b..` numbers and numeric keys.

## 0.4.0

Phase 5 of the port plan: shutters and drives.

- Ported from FHEM (fhem-mirror 07b4f60): SOMFY (SIGNALduino path; rolling
  code and key in the readings, remotes with `rawDevice`, switches), Dooya,
  KOPP_FC. The position logic by drive time both carry is one module
  (`devices/_drive.py`).
- Ported from RFFHEM 8b71e51: SD_Rojaflex.
- Ported from fhem/SD_Keeloq 4067c9f (SD_Keeloq left RFFHEM in 2020; new
  table in UPSTREAM.md, `upstream_status.py --keeloq`): JaroLift and the
  HCS300/301 remotes, KeeLoq cipher.
- Own implementations (no licensed source): Siro (P72) and Fernotron (P82),
  listed in UPSTREAM.md.
- `devices.take_writes` (writes of timers), `DeviceContext.next_due`,
  `devices.cover` (shutter description for an integration),
  `devices.check_attributes` (the modules' AttrFn; also for IT
  `userV1setCodes`, FS10 `repetition`, SD_BELL `model`).

## 0.3.0

Phase 4 of the port plan: switches, remotes and doorbells, receive and send.

- `devices.define`, `set_commands`, `set_device`, `can_send`: FHEM's define,
  `set ?` and `set` of a client module. A set command returns `SetResult`
  (the `Write(fn, msg)` calls of FHEM's IOWrite and the changed readings, also
  of other devices with the same code); `Signalduino.write(fn, msg)` sends them.
- Ported from RFFHEM 8b71e51: SD_UT (all 55 models, `%models` generated into
  `devices/data/sd_ut_models.json` by `tools/export_module_data.py`,
  `sd_ut.select_model` for the unknown device), SD_GT, SD_BELL, FS10,
  FLAMINGO (receive only: `Testalarm` is not ported, nothing is ever sent to
  smoke alarms).
- Ported from FHEM (fhem-mirror 07b4f60): IT, FS20, SD_RSL, RFXX10REC,
  PCA301 (receive only, as with a SIGNALduino in FHEM).
- Golden tests for these modules (4 list entries need the attribute
  `userV1setCodes` and are marked), and send tests: every command of every
  device in the test data is sent, turned into the dmsg the receiver sees and
  decoded again.
- `DeviceContext.module_data` for state a module keeps beside its devices.

## 0.2.0

Phase 3 of the port plan: the receive-only sensor modules.

- `pysignalduino.devices`: FHEM's client modules with routing like FHEM's
  Dispatch (SD_Clients.pm order and each module's `Match`), a `DeviceContext`
  with devices, attributes, readings, internals and timers, and
  `autocreate_threshold` / `define_params` for the integration.
- Ported from RFFHEM 8b71e51: SD_WS (41 protocols), SD_WS07, SD_WS09,
  SD_WS_Maverick (inactivity timers), SD_AS, Hideki, OREGON.
- Ported from FHEM (fhem-mirror 07b4f60): CUL_TCM97001, CUL_WS, CUL_TX,
  CUL_EM, LaCrosse (incl. `replace_battery`), Revolt.
- Golden tests for the readings of every message in RFFHEM's testData and
  SD_Device_ProtocolList for these modules (4 list entries are older than the
  modules and marked).
- `upstream_status.py --fhem` and the weekly sync also check fhem-mirror.
- `decode(msg)` now needs a `DeviceContext` for state across messages (without
  one a shared default context is used).

## 0.1.0a1

First version: Phase 0 and 1 of the port plan.

- `protocols.json` generated from RFFHEM `SD_Protocols/Data.pm` (161 protocols,
  RFFHEM 8b71e51), own protocols in `protocols_extra.json` (ids from 1000).
- Receive path of `00_SIGNALduino.pm`: Parse_MS, Parse_MU, Parse_MC, Parse_MN,
  compressed messages, whitelist/blacklist/development, all protocol methods of
  `SD_Protocols.pm`.
- Duplicate filter of `SD_Message::Dispatch` (2 s window, doubleMsgCheck_IDs).
- Connection over TCP and USB with the FHEM init sequence, keepalive, write
  queue, get commands, sendMsg, CC1101 settings and rfmode.
- Golden tests: all 289 messages of RFFHEM's testData and 345 of the 351 of
  SD_Device_ProtocolList give the same dmsg as FHEM (6 list entries are older
  than the protocol definitions).
- CLI `pysignalduino decode|listen|get|send`.
