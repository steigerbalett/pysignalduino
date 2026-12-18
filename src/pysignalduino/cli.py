"""Command line tool: ``pysignalduino listen|decode|get|send|fhem-import|compare-fhem-log``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Sequence
from dataclasses import asdict

from . import __version__
from .device import Signalduino
from .fhem_import import read_fhem
from .fhem_log import compare_fhem_log
from .parser import DecodedMessage, SignalduinoParser
from .protocols import Protocols


def _print_message(msg: DecodedMessage, as_json: bool) -> None:
    if as_json:
        print(json.dumps(asdict(msg)), flush=True)
    else:
        rssi = f" RSSI {msg.rssi}" if msg.rssi is not None else ""
        print(f"{msg.protocol_id:>6} {msg.dmsg}{rssi}", flush=True)


def _fhem_import(args: argparse.Namespace) -> int:
    with open(args.cfg, encoding="utf-8", errors="replace") as file:
        cfg = file.read()
    state = ""
    if args.statefile:
        with open(args.statefile, encoding="utf-8", errors="replace") as file:
            state = file.read()
    result = read_fhem(cfg, state)
    if args.json:
        print(json.dumps(asdict(result), indent=1, ensure_ascii=False))
        return 0
    for device in result.devices:
        print(f"{device.name:30} {device.module:14} {device.device_id:30} readings: {len(device.readings)}")
    for other in result.not_ported:
        print(f"{other.name:30} {other.module:14} (module not ported)")
    for error in result.errors:
        print(f"error: {error}", file=sys.stderr)
    return 0


def _compare_fhem_log(args: argparse.Namespace) -> int:
    parser = SignalduinoParser(Protocols(), whitelist=args.whitelist or "")
    with open(args.log, encoding="latin-1") as file:
        result = compare_fhem_log(file, parser)
    for diff in result.differences:
        print(f"line {diff.line}: {diff.rmsg}")
        print(f"  FHEM:          {', '.join(diff.fhem) or '-'}")
        print(f"  pysignalduino: {', '.join(diff.ours) or '-'}")
    print(f"{result.messages} messages, {result.same} the same, {len(result.differences)} different")
    return 1 if result.differences else 0


def _decode(args: argparse.Namespace) -> int:
    parser = SignalduinoParser(Protocols(), whitelist=args.whitelist or "", max_mu_msg_repeat=args.max_mu_msg_repeat)
    lines = args.rmsg or [line for line in sys.stdin.read().splitlines() if line.strip()]
    found = 0
    for line in lines:
        rmsg = line.strip().strip("\x02\x03")
        result = parser.parse_raw(rmsg)
        if not result and not args.json:
            print(f"     - no protocol for {rmsg[:60]}")
        for msg in result:
            found += 1
            _print_message(msg, args.json)
    return 0 if found else 1


async def _connected(args: argparse.Namespace, **kwargs: object) -> Signalduino:
    sd = Signalduino(args.device, whitelist=args.whitelist or "", **kwargs)  # type: ignore[arg-type]
    await sd.start()
    async with asyncio.timeout(args.timeout):
        await sd.wait_initialized()
    print(f"# {sd.info.version}", file=sys.stderr)
    return sd


async def _listen(args: argparse.Namespace) -> int:
    def unknown(rmsg: str) -> None:
        if args.unknown:
            print(f"     ? {rmsg}", flush=True)

    sd = await _connected(args, on_message=lambda m: _print_message(m, args.json), on_unknown=unknown)
    try:
        await asyncio.Event().wait()
    finally:
        await sd.stop()
    return 0


async def _get(args: argparse.Namespace) -> int:
    sd = await _connected(args)
    try:
        print(await sd.get(args.command, args.arg or ""))
    finally:
        await sd.stop()
    return 0


async def _send(args: argparse.Namespace) -> int:
    sd = await _connected(args)
    try:
        print(sd.send_msg(args.message))
        await asyncio.sleep(3)  # let the write queue send it
    finally:
        await sd.stop()
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="pysignalduino", description="SIGNALduino tool (port of FHEM SIGNALduino)")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    ap.add_argument("-v", "--verbose", action="count", default=0, help="more log output (-vv for debug)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    dec = sub.add_parser("decode", help="decode raw messages (arguments or stdin)")
    dec.add_argument("rmsg", nargs="*", help="raw messages like MS;P0=...;D=...;")
    dec.add_argument("--whitelist", help="comma separated protocol ids")
    dec.add_argument("--max-mu-msg-repeat", type=int, default=4)
    dec.add_argument("--json", action="store_true")

    imp = sub.add_parser("fhem-import", help="list the devices of fhem.cfg this library can take over")
    imp.add_argument("cfg", help="fhem.cfg")
    imp.add_argument("statefile", nargs="?", help="fhem.save (readings: rolling codes, counters)")
    imp.add_argument("--json", action="store_true")

    cmp = sub.add_parser("compare-fhem-log", help="decode the raw messages of an FHEM log (verbose 4) and compare")
    cmp.add_argument("log", help="FHEM log file with attr <SIGNALduino> verbose 4")
    cmp.add_argument("--whitelist", help="comma separated protocol ids (FHEM's whitelist_IDs)")

    for name, text in (("listen", "print received messages"), ("get", "query the firmware"), ("send", "sendMsg")):
        p = sub.add_parser(name, help=text)
        p.add_argument("device", help="host:port, /dev/ttyUSB0@57600 or COM3")
        p.add_argument("--whitelist", help="comma separated protocol ids")
        p.add_argument("--timeout", type=float, default=20.0, help="seconds to wait for the init")
        if name == "listen":
            p.add_argument("--json", action="store_true")
            p.add_argument("--unknown", action="store_true", help="also print messages no protocol decoded")
        elif name == "get":
            p.add_argument("command", help="version, freeram, uptime, cmds, ping, config, ccconf, ccreg, ccpatable")
            p.add_argument("arg", nargs="?", help="register for ccreg (99 = all)")
        else:
            p.add_argument("message", help="P<id>#<bits or 0xhex>[#R<repeats>][#C<clock>][#F<freq>]")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    level = {0: logging.WARNING, 1: logging.INFO}.get(args.verbose, logging.DEBUG)
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.cmd == "decode":
        return _decode(args)
    if args.cmd == "fhem-import":
        return _fhem_import(args)
    if args.cmd == "compare-fhem-log":
        return _compare_fhem_log(args)
    runner = {"listen": _listen, "get": _get, "send": _send}[args.cmd]
    try:
        return asyncio.run(runner(args))
    except KeyboardInterrupt:
        return 130
    except TimeoutError:
        print("no SIGNALduino answered", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
