"""A fake SIGNALduino firmware on a local TCP port, for tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

VERSION = "V 3.5.4 SIGNALduino cc1101 (R: B4) - compiled at Dec 18 2026 10:00:00"

ANSWERS: dict[str, str] = {
    "V": VERSION,
    "P": "OK",
    "?": "? Use one of V R t X F S P C r W x e w CV WR ",
    "C0DnF": "C0Dn11=10B07157C43023B900070018146C070091",
    "C3E": "C3E = 00 84 00 00 00 00 00 00",
    "CG": "MS=1;MU=1;MC=1;Mred=1",
    "R": "1234",
    "t": "90061",
    "C10": "C10 = 57",
}


class FakeFirmware:
    def __init__(self, answers: dict[str, str] | None = None) -> None:
        self.answers = dict(ANSWERS if answers is None else answers)
        self.received: list[str] = []
        self.writers: list[asyncio.StreamWriter] = []
        self.server: asyncio.Server | None = None
        self.port = 0
        self.on_line: Callable[[str], None] | None = None
        self.connections = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for writer in self.writers:
            writer.close()
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self.writers.append(writer)
        while line := await reader.readline():
            text = line.decode("latin-1").strip()
            self.received.append(text)
            if self.on_line:
                self.on_line(text)
            if text.startswith(("SR;", "SM;", "SC;", "SN;")):
                answer: str | None = text
            else:
                answer = self.answers.get(text)
            if answer is not None:
                writer.write(answer.encode("latin-1") + b"\r\n")
                await writer.drain()

    async def push(self, line: str) -> None:
        for writer in self.writers:
            writer.write(line.encode("latin-1") + b"\r\n")
            await writer.drain()
