"""Connection to one SIGNALduino (one radio).

Port of the I/O part of FHEM SIGNALduino: ``SD_IO.pm`` (open, init sequence,
keepalive, reset) and from ``00_SIGNALduino.pm`` ``SIGNALduino_Read``, the
write queue (``AddSendQueue``, ``SendFromQueue``, ``HandleWriteQueue``), the
get commands with their response handlers and the set commands.

FHEM drives this with timers and one pending command (``ucCmd``). Here it is
asyncio: one task reads, one task writes the queue, one task sends the
keepalive, and :meth:`Signalduino.get` waits for the answer of a command.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import serial_asyncio_fast

from . import cc1101
from .message import Dispatcher, DispatchResult
from .parser import DecodedMessage, SignalduinoParser
from .protocols import Protocols
from .send import XmitLimit, build_send_msg, fs20_fht_to_send_msg

_LOGGER = logging.getLogger(__name__)

DEFAULT_BAUDRATE = 57600
DEFAULT_TCP_PORT = 23
CONNECT_TIMEOUT = 10.0  # an unreachable host would else take the system's TCP timeout (about 2 minutes)
CLOSE_TIMEOUT = 5.0  # XQ and closing the connection when the SIGNALduino no longer reads
SLOW_LINE = 0.1  # a message that keeps the event loop busy longer than this is logged (seconds)


class DeviceState(StrEnum):
    """FHEM's DevState plus the connection state."""

    DISCONNECTED = "disconnected"
    OPENED = "opened"  # connection is open, init has not started yet
    WAIT_INIT = "waitInit"
    INITIALIZED = "initialized"
    INACTIVE = "INACTIVE"  # no SIGNALduino answered or firmware is too old
    CLOSED = "closed"


class SignalduinoError(Exception):
    """Base class of the errors of this module."""


class NotInitializedError(SignalduinoError):
    """The command needs an initialized device."""


class CommandTimeoutError(SignalduinoError):
    """The firmware did not answer in time."""


# -- transports ------------------------------------------------------------

StreamPair = tuple[asyncio.StreamReader, asyncio.StreamWriter]


@dataclass(frozen=True)
class Transport:
    """Where the SIGNALduino is: a TCP host (ESP) or a serial port (USB)."""

    host: str | None = None
    port: int = DEFAULT_TCP_PORT
    serial_port: str | None = None
    baudrate: int = DEFAULT_BAUDRATE

    @classmethod
    def from_url(cls, url: str) -> Transport:
        """Parse a FHEM style DEF or a URL.

        ``192.168.1.20:23``, ``tcp://esp.local:24``, ``/dev/ttyUSB0@57600``,
        ``serial:///dev/ttyACM0``, ``COM3``.
        """
        if url.startswith("tcp://"):
            url = url[6:]
        elif url.startswith("serial://"):
            url = url[9:]
            return cls._serial(url)
        if url.startswith("/") or re.match(r"(?i)^COM\d+", url):
            return cls._serial(url)
        host, _, port = url.rpartition(":")
        if host and port.isdigit():
            return cls(host=host.strip("[]"), port=int(port))
        return cls(host=url)

    @classmethod
    def _serial(cls, url: str) -> Transport:
        device, _, baud = url.partition("@")
        return cls(serial_port=device, baudrate=int(baud) if baud else DEFAULT_BAUDRATE)

    @property
    def is_serial(self) -> bool:
        return self.serial_port is not None

    def __str__(self) -> str:
        if self.serial_port:
            return f"{self.serial_port}@{self.baudrate}"
        return f"{self.host}:{self.port}"

    async def open(self) -> StreamPair:
        if self.serial_port:
            return await serial_asyncio_fast.open_serial_connection(url=self.serial_port, baudrate=self.baudrate)
        if self.host is None:
            raise SignalduinoError("no host or serial port given")
        async with asyncio.timeout(CONNECT_TIMEOUT):  # TimeoutError is an OSError: reconnect later
            return await asyncio.open_connection(self.host, self.port)


# -- get commands ----------------------------------------------------------


@dataclass(frozen=True)
class GetCommand:
    """One entry of FHEM's %gets: firmware command and the answer it waits for."""

    command: str
    regex: str


# Perl: %gets in 00_SIGNALduino.pm
GETS: dict[str, GetCommand] = {
    "version": GetCommand("V", r"V\s.*SIGNAL(?:duino|ESP|STM).*(?:\s\d\d:\d\d:\d\d)"),
    "freeram": GetCommand("R", r"^[0-9]+"),
    "uptime": GetCommand("t", r"^[0-9]+"),
    "cmds": GetCommand("?", r".*"),
    "ping": GetCommand("P", r"^OK$"),
    "config": GetCommand("CG", r"^M[S|N]=.*"),
    "ccconf": GetCommand("C0DnF", r"C0Dn11=[A-F0-9a-f]+"),
    "ccreg": GetCommand("C", r"^(?:C[A-Fa-f0-9]{2}\s=\s[0-9A-Fa-f]+$|ccreg 00:)"),
    "ccpatable": GetCommand("C3E", r"^C3E\s=\s.*"),
}

_SEND_RE = re.compile(r"^S[RCMN];")
_FRAMED_RE = re.compile(r"^\x02M")


# Perl: SIGNALduino_CheckUptimeResponse
def format_uptime(seconds: int) -> str:
    return f"{seconds // 86400} {(seconds % 86400) // 3600:02d}:{(seconds % 3600) // 60:02d}:{seconds % 60:02d}"


@dataclass
class DeviceInfo:
    """What FHEM keeps as readings and internals of the SIGNALduino device."""

    version: str | None = None
    cc1101_available: bool = False
    cc1101_volatile: bool = False  # firmware knows w, CV and WR (temporary rfmode)
    cc1101_config: cc1101.CC1101Config | None = None
    cc1101_patable: str | None = None
    cc1101_power: str | None = None
    config: str | None = None  # answer to CG, e.g. "MS=1;MU=1;MC=1;Mred=1"
    freeram: int | None = None
    uptime: int | None = None
    cmds: str | None = None
    rfmode: str = "SlowRF"
    rfmode_temp: str | None = None
    msg_count: int = 0
    last_rssi: float | None = None
    xmit_last_hour: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


MessageCallback = Callable[[DecodedMessage], None]
EventCallback = Callable[[str], None]
StateCallback = Callable[[DeviceState], None]
UnknownCallback = Callable[[str], None]


@dataclass
class _Pending:
    name: str
    regex: re.Pattern[str]
    future: asyncio.Future[str]


@dataclass
class _QueueItem:
    text: str
    pending: _Pending | None = None


class Signalduino:
    """One SIGNALduino, reachable over TCP or USB.

    Callbacks run in the event loop: ``on_message`` for each message that
    passed the duplicate filter, ``on_unknown`` for data messages no protocol
    decoded, ``on_event`` for FHEM events (``DMSG u...``, ``TRANSMIT LIMIT
    EXCEEDED``), ``on_state`` when the state changes, ``on_info`` when
    :attr:`info` changed.
    """

    # Perl: constants of SD_IO.pm / 00_SIGNALduino.pm (class attributes, tests make them short)
    INIT_WAIT_XQ = 1.5
    INIT_WAIT = 2.0
    INIT_MAXRETRY = 3
    CMD_TIMEOUT = 10.0
    KEEPALIVE_TIMEOUT = 60.0
    KEEPALIVE_MAXRETRY = 3
    WRITEQUEUE_NEXT = 0.3
    WRITEQUEUE_TIMEOUT = 2.0
    RECONNECT_DELAY = 10.0

    def __init__(
        self,
        transport: Transport | str,
        *,
        name: str = "sduino",
        protocols: Protocols | None = None,
        whitelist: str = "",
        blacklist: str = "",
        development: str = "0",
        max_mu_msg_repeat: int = 4,
        double_msg_check_ids: str = "",
        cc1101_frequency: float = 433.92,
        cc1101_freq_offset: float = 0.0,
        on_message: MessageCallback | None = None,
        on_unknown: UnknownCallback | None = None,
        on_event: EventCallback | None = None,
        on_state: StateCallback | None = None,
        on_info: Callable[[], None] | None = None,
    ) -> None:
        self.transport = Transport.from_url(transport) if isinstance(transport, str) else transport
        self.name = name
        self.protocols = protocols if protocols is not None else Protocols()
        self.parser = SignalduinoParser(
            self.protocols,
            name=name,
            whitelist=whitelist,
            blacklist=blacklist,
            development=development,
            max_mu_msg_repeat=max_mu_msg_repeat,
        )
        self.dispatcher = Dispatcher(self.protocols, name=name)
        self.dispatcher.set_double_msg_check_ids(double_msg_check_ids)
        self.cc1101_frequency = cc1101_frequency
        self.cc1101_freq_offset = cc1101_freq_offset
        self.info = DeviceInfo()
        self.state = DeviceState.DISCONNECTED
        self.xmit = XmitLimit()
        self.on_message = on_message
        self.on_unknown = on_unknown
        self.on_event = on_event
        self.on_state = on_state
        self.on_info = on_info

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._queue: asyncio.Queue[_QueueItem] = asyncio.Queue()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._run_task: asyncio.Task[None] | None = None
        self._get_lock = asyncio.Lock()
        self._pending_get: _Pending | None = None
        self._pending_send: _Pending | None = None
        self._initialized = asyncio.Event()
        self._keepalive_ok = False
        self._keepalive_retry = 0
        self._init_reset_flag = False  # Perl: initResetFlag
        self._give_up = False
        self._running = False

    # -- lifecycle -------------------------------------------------------

    async def start(self) -> None:
        """Connect and keep the connection; returns at once."""
        if self._run_task is not None:
            return
        self._running = True
        self._give_up = False
        self._run_task = asyncio.create_task(self._run(), name=f"signalduino {self.name}")

    async def wait_initialized(self) -> None:
        """Wait until the firmware answered the version query (use asyncio.timeout around it)."""
        await self._initialized.wait()

    async def stop(self) -> None:
        """Switch reception off (XQ) and close (Perl: SIGNALduino_Shutdown)."""
        self._running = False
        if self._writer is not None and not self._writer.is_closing():
            with contextlib.suppress(OSError, SignalduinoError):
                async with asyncio.timeout(CLOSE_TIMEOUT):
                    await self._write("XQ")
        if self._run_task is not None:
            self._run_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._run_task
            self._run_task = None
        await self._close()
        await self._cancel_spawned()
        self._set_state(DeviceState.CLOSED)

    async def reset(self) -> None:
        """Close and open the connection again (Perl: SIGNALduino_ResetDevice)."""
        self._init_reset_flag = False
        self._give_up = False
        await self._close()

    async def _run(self) -> None:
        while self._running:
            try:
                self._reader, self._writer = await self.transport.open()
            except OSError as err:
                _LOGGER.warning("%s: Connect, %s: %s", self.name, self.transport, err)
                self._set_state(DeviceState.DISCONNECTED)
                await asyncio.sleep(self.RECONNECT_DELAY)
                continue
            _LOGGER.info("%s: connected to %s", self.name, self.transport)
            self._set_state(DeviceState.OPENED)
            self._queue = asyncio.Queue()  # Perl: DoInit empties the queue
            workers = [
                asyncio.create_task(self._read_loop(), name=f"{self.name} read"),
                asyncio.create_task(self._write_loop(), name=f"{self.name} write"),
                asyncio.create_task(self._init_sequence(), name=f"{self.name} init"),
            ]
            try:
                done, _ = await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if task.exception() is not None:
                        _LOGGER.warning("%s: connection lost: %r", self.name, task.exception())
            finally:
                for task in workers:
                    task.cancel()
                for task in workers:
                    with contextlib.suppress(asyncio.CancelledError, OSError, SignalduinoError):
                        await task
                await self._close()
                await self._cancel_spawned()
            if self._give_up:
                # Perl: init retry count reached after reset, or old firmware -> device closed
                self._running = False
                self._set_state(DeviceState.INACTIVE)
                break
            if self._running:
                self._set_state(DeviceState.DISCONNECTED)
                await asyncio.sleep(self.RECONNECT_DELAY)

    async def _cancel_spawned(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _close(self) -> None:
        self._initialized.clear()
        for pending in (self._pending_get, self._pending_send):
            if pending is not None and not pending.future.done():
                pending.future.set_exception(SignalduinoError("connection closed"))
        self._pending_get = self._pending_send = None
        writer, self._writer, self._reader = self._writer, None, None
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError, ConnectionError):
                async with asyncio.timeout(CLOSE_TIMEOUT):
                    await writer.wait_closed()

    def _set_state(self, state: DeviceState) -> None:
        if state == self.state:
            return
        self.state = state
        if state == DeviceState.INITIALIZED:
            self._initialized.set()
        else:
            self._initialized.clear()
        if self.on_state:
            self.on_state(state)

    def _info_changed(self) -> None:
        if self.on_info:
            self.on_info()

    def _spawn(self, coro: Awaitable[Any]) -> None:
        async def runner() -> None:
            try:
                await coro
            except SignalduinoError as err:
                _LOGGER.debug("%s: %s", self.name, err)

        task = asyncio.create_task(runner())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- init and keepalive (SD_IO.pm) -----------------------------------

    # Perl: SIGNALduino_DoInit, SIGNALduino_StartInit, SIGNALduino_CheckVersionResp
    async def _init_sequence(self) -> None:
        await asyncio.sleep(self.INIT_WAIT_XQ)
        _LOGGER.info("%s: SimpleWrite_XQ, disable receiver (XQ)", self.name)
        await self._write("XQ")
        await asyncio.sleep(self.INIT_WAIT - self.INIT_WAIT_XQ)
        for retry in range(self.INIT_MAXRETRY):
            _LOGGER.info("%s: StartInit, get version, retry = %d", self.name, retry)
            self._set_state(DeviceState.WAIT_INIT)
            pending = self._new_pending("version")
            self._pending_get = pending
            await self._write("V")
            try:
                version = await asyncio.wait_for(pending.future, self.CMD_TIMEOUT)
            except TimeoutError:
                _LOGGER.error("%s: CheckVersionResp, Not an SIGNALduino device, got for V: undef", self.name)
                continue
            finally:
                self._pending_get = None
            break
        else:
            self._set_state(DeviceState.INACTIVE)
            if not self._init_reset_flag:
                _LOGGER.warning("%s: StartInit, retry count reached. Reset", self.name)
                self._init_reset_flag = True
            else:
                _LOGGER.warning("%s: StartInit, init retry count reached. Closed", self.name)
                self._give_up = True
            return  # ends the connection; _run opens it again (reset) or stops

        self.info.version = version
        if re.match(r"^V 3\.1\.", version):
            _LOGGER.error(
                "%s: CheckVersionResp, Version of your arduino is not compatible, please flash new firmware. "
                "(device closed) Got for V: %s",
                self.name,
                version,
            )
            self._set_state(DeviceState.INACTIVE)
            self._give_up = True
            return
        _LOGGER.info("%s: CheckVersionResp, initialized %s", self.name, version)
        self._init_reset_flag = False
        await self._write("XE")
        self._keepalive_ok = False
        self._keepalive_retry = 0
        self.info.cc1101_available = "cc1101" in version
        self._set_state(DeviceState.INITIALIZED)
        self._info_changed()
        if self.info.cc1101_available:
            for command in ("ccconf", "ccpatable", "cmds"):
                self._spawn(self.get(command))
        else:
            self.info.cc1101_config = None
            self.info.cc1101_patable = None
        await self._keepalive_loop()

    # Perl: SIGNALduino_KeepAlive
    async def _keepalive_loop(self) -> None:
        while True:
            await asyncio.sleep(self.KEEPALIVE_TIMEOUT)
            if self._keepalive_ok:
                _LOGGER.debug("%s: KeepAlive, ok, retry = %d", self.name, self._keepalive_retry)
            elif self._keepalive_retry >= self.KEEPALIVE_MAXRETRY:
                _LOGGER.info("%s: KeepAlive, not ok, retry count reached. Reset", self.name)
                self._set_state(DeviceState.INACTIVE)
                return  # reconnect
            else:
                self._keepalive_retry += 1
                level = logging.DEBUG if self._keepalive_retry == 1 else logging.INFO
                _LOGGER.log(level, "%s: KeepAlive, not ok, retry = %d -> get ping", self.name, self._keepalive_retry)
                self.add_send_queue(GETS["ping"].command)
            self._keepalive_ok = False

    # -- reading (SIGNALduino_Read) --------------------------------------

    async def _read_loop(self) -> None:
        reader = self._reader
        if reader is None:
            return
        while True:
            line = await reader.readline()
            if not line:
                raise ConnectionError("connection closed by the SIGNALduino")
            # latin-1 keeps every byte: compressed messages use bytes >= 0x80
            rmsg = line.decode("latin-1").rstrip("\n").replace("\r", "", 1)
            started = time.perf_counter()
            try:
                self.handle_line(rmsg)
            except Exception:  # an error in a decoder or callback must not end the connection
                _LOGGER.exception("%s: error processing %r", self.name, rmsg)
            if (spent := time.perf_counter() - started) > SLOW_LINE:
                _LOGGER.warning("%s: message took %.0f ms in the event loop: %r", self.name, spent * 1000, rmsg)
            # readline returns at once while lines are buffered: let the other tasks run between messages
            await asyncio.sleep(0)

    def handle_line(self, rmsg: str) -> None:
        """Process one line from the firmware (public for tests and replay)."""
        if not rmsg:
            return
        result = self.parser.parse(rmsg) if _FRAMED_RE.match(rmsg) else None
        if result is not None:
            # Perl: SIGNALduino_Parse sets keepalive ok for every data message
            self._keepalive_ok = True
            self._keepalive_retry = 0
            if not result:
                if self.on_unknown:
                    self.on_unknown(rmsg.strip("\x02\x03"))
                return
            for decoded in result:
                self._dispatch(decoded)
            return
        self._handle_response(rmsg)

    def _dispatch(self, decoded: DecodedMessage) -> None:
        dispatched: DispatchResult = self.dispatcher.dispatch(decoded)
        if dispatched.event and self.on_event:
            self.on_event(dispatched.event)
        if dispatched.message is None:
            return
        self.info.msg_count = self.dispatcher.msgcnt
        if dispatched.message.rssi is not None:
            self.info.last_rssi = dispatched.message.rssi
        if self.on_message:
            self.on_message(dispatched.message)

    def _handle_response(self, line: str) -> None:
        pending_send = self._pending_send
        if pending_send is not None and _SEND_RE.match(line):
            # Perl: SIGNALduino_CheckSendRawResponse
            _LOGGER.debug("%s: CheckSendrawResponse, sendraw answer: %s", self.name, line)
            if not pending_send.future.done():
                pending_send.future.set_result(line)
            return
        pending = self._pending_get
        if pending is not None and pending.regex.search(line):
            self._keepalive_ok = True
            self._keepalive_retry = 0
            if not pending.future.done():
                pending.future.set_result(line)
            return
        if line == "OK":  # answer to the keepalive ping
            self._keepalive_ok = True
            self._keepalive_retry = 0
            return
        _LOGGER.debug("%s: Read, msg: %s", self.name, line)

    # -- writing ---------------------------------------------------------

    async def _write(self, text: str) -> None:
        # Perl: SIGNALduino_SimpleWrite
        writer = self._writer
        if writer is None:
            raise SignalduinoError("not connected")
        _LOGGER.log(5, "%s: SimpleWrite, %s", self.name, text)
        writer.write((text + "\n").encode("latin-1"))
        await writer.drain()

    def _new_pending(self, name: str) -> _Pending:
        regex = GETS[name].regex if name in GETS else ".*"
        return _Pending(name, re.compile(regex), asyncio.get_running_loop().create_future())

    # Perl: SIGNALduino_AddSendQueue
    def add_send_queue(self, text: str) -> None:
        self._queue.put_nowait(_QueueItem(text))

    # Perl: SIGNALduino_HandleWriteQueue / SIGNALduino_SendFromQueue
    async def _write_loop(self) -> None:
        while True:
            item = await self._queue.get()
            if item.text == "":
                continue
            text = item.text
            if self.xmit.check(text):
                _LOGGER.warning("%s: XmitLimitCheck, TRANSMIT LIMIT EXCEEDED", self.name)
                if self.on_event:
                    self.on_event("TRANSMIT LIMIT EXCEEDED")
            self.info.xmit_last_hour = self.xmit.count_last_hour
            if item.pending is not None:
                self._pending_get = item.pending
            if _SEND_RE.match(text):
                send = self._new_pending("sendraw")
                self._pending_send = send
                await self._write(text)
                try:
                    answer = await asyncio.wait_for(send.future, self.WRITEQUEUE_TIMEOUT)
                    if not re.search(r"D=[A-Za-z0-9]+;", answer):
                        await asyncio.sleep(self.WRITEQUEUE_NEXT)
                except TimeoutError:
                    _LOGGER.debug("%s: HandleWriteQueue, sendraw no answer (timeout)", self.name)
                finally:
                    self._pending_send = None
                continue
            await self._write(text)
            self._after_write(text)
            await asyncio.sleep(self.WRITEQUEUE_NEXT)

    def _after_write(self, text: str) -> None:
        """Perl: SendFromQueue reads the settings again after commands that change them."""
        if text.startswith("e"):  # factory reset
            for command in ("ccconf", "ccpatable", "config"):
                self._spawn(self.get(command))
            self.info.rfmode = "SlowRF"
        elif re.match(r"^W(?:0F|10|11|1D|12|17|1F)", text):
            for command in ("ccconf", "config"):
                self._spawn(self.get(command))
        elif text.startswith("x"):
            self._spawn(self.get("ccpatable"))

    # -- get -------------------------------------------------------------

    # Perl: SIGNALduino_Get / SIGNALduino_Get_Command and the Check*Response subs
    async def get(self, name: str, arg: str = "") -> str:
        """Ask the firmware; returns the answer as FHEM shows it.

        ``name`` is one of :data:`GETS` (version, freeram, uptime, cmds, ping,
        config, ccconf, ccreg, ccpatable). ``ccreg`` needs a register as
        ``arg`` (``99`` for all).
        """
        if name not in GETS:
            raise SignalduinoError(f"Unknown argument {name}, choose one of {' '.join(sorted(GETS))}")
        if name.startswith("cc") and not self.info.cc1101_available:
            raise SignalduinoError("This command is only available with a cc1101 receiver")
        if name == "ccreg" and not cc1101.ccreg_valid(arg):
            raise SignalduinoError(f"unknown Register {arg}, please choose a valid cc1101 register")
        self._require_initialized()
        async with self._get_lock:
            pending = self._new_pending(name)
            self._queue.put_nowait(_QueueItem(GETS[name].command + arg, pending))
            try:
                answer = await asyncio.wait_for(pending.future, self.CMD_TIMEOUT)
            except TimeoutError as err:
                raise CommandTimeoutError(f"{self.name}: no answer for {name}") from err
            finally:
                if self._pending_get is pending:
                    self._pending_get = None
        return self._process_response(name, answer)

    def _process_response(self, name: str, answer: str) -> str:
        info = self.info
        result = answer
        if name == "uptime":
            info.uptime = int(re.match(r"\d+", answer).group(0))  # type: ignore[union-attr]
            result = format_uptime(info.uptime)
        elif name == "freeram":
            info.freeram = int(re.match(r"\d+", answer).group(0))  # type: ignore[union-attr]
        elif name == "cmds":
            text = re.sub(r".*Use one of", "", re.sub(rf"{re.escape(self.name)} cmds =>", "", answer))
            info.cmds = text
            info.cc1101_volatile = bool(re.search(r"\sw\s", text))
            result = text
        elif name == "config":
            info.config = answer
        elif name == "ccconf":
            info.cc1101_config = cc1101.parse_ccconf(answer)
            result = f"{info.cc1101_config.text}, {info.cc1101_config.text_ext}"
        elif name == "ccpatable":
            info.cc1101_patable, info.cc1101_power = cc1101.parse_patable(answer, self.cc1101_frequency)
            result = info.cc1101_patable
        elif name == "ccreg":
            result = cc1101.parse_ccreg(answer)
        elif name == "version":
            info.version = answer
        self._info_changed()
        return result

    # -- set -------------------------------------------------------------

    def _require_initialized(self) -> None:
        if self.state != DeviceState.INITIALIZED:
            raise NotInitializedError(
                f"{self.name} is not active, may firmware is not supported, please flash or reset"
            )

    def _require_cc1101(self) -> None:
        self._require_initialized()
        if not self.info.cc1101_available:
            raise SignalduinoError("This command is only available with a cc1101 receiver")

    def _queue_all(self, commands: list[str]) -> None:
        for command in commands:
            self.add_send_queue(command)

    # Perl: SIGNALduino_Set_raw
    def send_raw(self, command: str) -> None:
        """Send a firmware command as it is (``set raw``)."""
        self._require_initialized()
        self.add_send_queue(command)
        if command == "e":
            self.add_send_queue("CDW")  # disable WMBus
        if re.match(r"^C[D|E]R", command):
            self._spawn(self.get("config"))

    # Perl: SIGNALduino_Set_sendMsg
    def send_msg(self, message: str) -> str:
        """Send ``P<id>#<bits or 0xhex>#R<repeats>...``; returns the firmware command."""
        self._require_initialized()
        command = build_send_msg(self.protocols, message, cc1101_available=self.info.cc1101_available)
        _LOGGER.debug("%s: Set_sendMsg, sending : %s", self.name, command)
        self.add_send_queue(command)
        return command

    # Perl: SIGNALduino_Write, for FS20 / FHT messages of the client modules
    def write_fs20_fht(self, message: str) -> str | None:
        converted = fs20_fht_to_send_msg(message)
        return self.send_msg(converted) if converted else None

    # Perl: SIGNALduino_Write
    def write(self, fn: str, message: str) -> str | None:
        """What a client module sends with ``IOWrite($hash, fn, msg)`` (see ``devices.Write``).

        ``sendMsg`` and ``04`` (FS20/FHT) become a send command; ``raw`` and an
        empty fn go to the firmware as they are. Returns the firmware command.
        """
        if fn in ("", "RAW", "raw"):
            self.send_raw(message)
            return message
        if fn == "sendMsg":
            return self.send_msg(message)
        if fn == "04":
            return self.write_fs20_fht(message)
        raise SignalduinoError(f"write: function {fn} is not supported")

    # Perl: SIGNALduino_Set_MessageType
    def set_message_type(self, enable: bool, message_type: str) -> None:
        """Enable or disable syncedMS, unsyncedMU or manchesterMC."""
        self._require_initialized()
        self.add_send_queue(("CE" if enable else "CD") + message_type[-1:])
        self._spawn(self.get("config"))

    # Perl: SD_CC1101::SetFreq
    def set_cc1101_freq(self, frequency: float | None = None) -> str:
        self._require_cc1101()
        commands, real = cc1101.set_freq(frequency if frequency is not None else self.cc1101_frequency)
        self._queue_all(commands)
        return real

    # Perl: SD_CC1101::setrAmpl
    def set_cc1101_rampl(self, value: int) -> None:
        self._require_cc1101()
        self._queue_all(cc1101.set_rampl(value))

    # Perl: SD_CC1101::SetSens
    def set_cc1101_sens(self, value: int) -> None:
        self._require_cc1101()
        self._queue_all(cc1101.set_sens(value))

    # Perl: SD_CC1101::SetPatable
    def set_cc1101_patable(self, power: str) -> None:
        self._require_cc1101()
        self._queue_all(cc1101.set_patable(power, self.cc1101_frequency))

    # Perl: SD_CC1101::SetDeviatn
    def set_cc1101_deviatn(self, value: float) -> float:
        self._require_cc1101()
        commands, real = cc1101.set_deviatn(value)
        self._queue_all(commands)
        return real

    # Perl: SD_CC1101::SetRegisters
    def set_cc1101_reg(self, values: list[str]) -> None:
        self._require_cc1101()
        self._queue_all(cc1101.set_registers(values))

    async def _read_reg10(self) -> str:
        answer = await self.get("ccreg", "10")
        match = re.search(r"0x10\s+\S+\s+-\s+0x\S+\s+-\s+0x([A-Fa-f0-9]{2})", answer)
        if match is None:
            raise SignalduinoError(f"unexpected answer for register 10: {answer!r}")
        return match.group(1)

    # Perl: SIGNALduino_Set_bWidth (two steps: read register 10, then write)
    async def set_cc1101_bwidth(self, bandwidth: float) -> int:
        self._require_cc1101()
        commands, real = cc1101.set_bwidth(await self._read_reg10(), bandwidth)
        self._queue_all(commands)
        return real

    # Perl: SD_CC1101::SetDataRate
    async def set_cc1101_data_rate(self, data_rate: float) -> None:
        self._require_cc1101()
        self._queue_all(cc1101.set_data_rate(await self._read_reg10(), data_rate))

    # Perl: SIGNALduino_Attr_rfmode / SIGNALduino_Set_rfmodeTemp
    def set_rfmode(self, rfmode: str, *, volatile: bool = False) -> None:
        """Switch the CC1101 to an rfmode of the protocol list (SlowRF, Lacrosse_mode1, ...).

        ``volatile`` writes only the chip (firmware commands w/CV), the EEPROM
        keeps its configuration (FHEM: set rfmodeTemp).
        """
        self._require_cc1101()
        if volatile and not self.info.cc1101_volatile:
            raise SignalduinoError(
                "The firmware does not support a temporary rfmode (commands w, CV and WR), please update the firmware"
            )
        cmd_config = "CV" if volatile else "C"
        if rfmode.startswith("WMBus_") and "ESP" not in (self.info.version or "").upper():
            # FHEM checks the hardware attribute (esp*, MAPLE*) here
            _LOGGER.debug("%s: Set_rfmode, WMBus on %s", self.name, self.info.version)
        self.add_send_queue(cmd_config + "DW")  # disable WMBus
        if rfmode == "SlowRF":
            if volatile:
                self._queue_all(cc1101.rfmode_write_register(list(cc1101.FACTORY_REGISTER), volatile=True))
            else:
                self.add_send_queue("e")
        else:
            if not self.parser.id_lists.mn:
                raise SignalduinoError("ERROR: no MN protocols activated in 'Display protocollist'")
            for pid in self.parser.id_lists.mn:
                if self.protocols.check_property(pid, "rfmode", -1) != rfmode:
                    continue
                register = self.protocols.check_property(pid, "register", None)
                if register is None:
                    _LOGGER.error("%s: Set_rfmode, set to %s (ID %s, no register entry found)", self.name, rfmode, pid)
                    continue
                self._queue_all(
                    cc1101.rfmode_write_register(list(register), volatile=volatile, offset_khz=self.cc1101_freq_offset)
                )
                if rfmode.startswith("WMBus_"):
                    self.add_send_queue(cmd_config + ("DT" if rfmode == "WMBus_S" else "ET"))
                    self.add_send_queue(cmd_config + "EW")
                break
            else:
                raise SignalduinoError(f"ERROR: protocol {rfmode} is not activated in 'Display protocollist'")
        if volatile:
            self.info.rfmode_temp = rfmode
            for command in ("ccconf", "config"):
                self._spawn(self.get(command))
        else:
            self.info.rfmode = rfmode
            self.info.rfmode_temp = None
        self._info_changed()

    # Perl: SIGNALduino_Set_rfmodeRestore
    def restore_rfmode(self) -> None:
        self._require_cc1101()
        if not self.info.cc1101_volatile:
            raise SignalduinoError(
                "The firmware does not support a temporary rfmode (commands w, CV and WR), please update the firmware"
            )
        self.add_send_queue("WR")
        self.info.rfmode_temp = None
        for command in ("ccconf", "config"):
            self._spawn(self.get(command))

    def rfmodes(self) -> list[str]:
        """rfmodes the protocol list offers (Perl: @rfmode in SIGNALduino_Initialize)."""
        modes = {"SlowRF"}
        for pid in self.protocols.ids():
            mode = self.protocols.check_property(pid, "rfmode", None)
            if mode and self.protocols.check_property(pid, "register", None) is not None:
                modes.add(str(mode))
        return sorted(modes)

    # Perl: set whitelist_IDs / blacklist_IDs (SIGNALduino_IdList)
    def set_filter(self, *, whitelist: str | None = None, blacklist: str | None = None) -> None:
        self.parser.set_filter(whitelist=whitelist, blacklist=blacklist)
