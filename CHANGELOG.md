# Changelog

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
