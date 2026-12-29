"""A small asyncio NNTP client (RFC 3977). Python dropped nntplib in 3.13."""

import asyncio
import ssl
from dataclasses import dataclass

from .config import ServerSettings

TIMEOUT = 60
# Overview lines carry every message ID of a long thread, so the 64 KiB default can be too short.
LINE_LIMIT = 4 * 1024 * 1024
NO_ARTICLES = (420, 423)  # in the range that was asked for


class NNTPError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(f"{code} {message}")
        self.code = code


@dataclass(frozen=True)
class GroupInfo:
    name: str
    low: int
    high: int


class NNTPClient:
    """One connection, opened when first needed and reopened if the server drops it."""

    def __init__(self, server: ServerSettings):
        self._server = server
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()
        self._has_xhdr = True

    async def list_groups(self, pattern: str) -> list[GroupInfo]:
        """Groups matching a wildmat pattern such as comp.lang.*"""
        async with self._lock:
            _, lines = await self._command(f"LIST ACTIVE {pattern}", {215})
        groups = []
        for line in lines:
            fields = line.decode("utf-8", "replace").split()
            if len(fields) >= 3 and fields[1].isdigit() and fields[2].isdigit():
                groups.append(GroupInfo(fields[0], low=int(fields[2]), high=int(fields[1])))
        return sorted(groups, key=lambda group: group.name)

    async def overview(self, group: str, after: int, limit: int) -> tuple[int, list[bytes]]:
        """The group's newest article number, and the overview lines of up to `limit` articles after `after`."""
        async with self._lock:
            status, _ = await self._command(f"GROUP {group}", set())
            _, low, high = (int(number) for number in status.split()[:3])
            start = max(low, after + 1, high - limit + 1)
            if start > high:
                return high, []
            return high, await self._overview_lines(group, start, high)

    async def recent_dates(self, group: str, limit: int) -> list[str]:
        """The Date headers of the group's last `limit` articles."""
        async with self._lock:
            status, _ = await self._command(f"GROUP {group}", set())
            _, low, high = (int(number) for number in status.split()[:3])
            start = max(low, high - limit + 1)
            if start > high:
                return []
            if self._has_xhdr:
                try:
                    _, lines = await self._command(f"XHDR Date {start}-{high}", {221}, group=group)
                    return [line.decode("utf-8", "replace").partition(" ")[2] for line in lines]
                except NNTPError as error:
                    if error.code in NO_ARTICLES:
                        return []
                    self._has_xhdr = False
            overview = await self._overview_lines(group, start, high)
            return [line.split(b"\t")[3].decode("utf-8", "replace") for line in overview if line.count(b"\t") >= 3]

    async def _overview_lines(self, group: str, start: int, high: int) -> list[bytes]:
        # XOVER is the older name, but the one every server knows. Newshosting answers OVER with
        # "400 Unrecognized command", and 400 otherwise means that the server is closing down.
        try:
            _, lines = await self._command(f"XOVER {start}-{high}", {224}, group=group)
        except NNTPError as error:
            if error.code in NO_ARTICLES:
                return []
            if error.code not in (400, 500):
                raise
            _, lines = await self._command(f"OVER {start}-{high}", {224}, group=group)
        return lines

    async def article(self, message_id: str) -> bytes:
        async with self._lock:
            _, lines = await self._command(f"ARTICLE {message_id}", {220})
        return b"\r\n".join(lines)

    async def close(self) -> None:
        if self._writer:
            self._writer.write(b"QUIT\r\n")
        self._disconnect()

    async def _command(self, line: str, multiline: set[int], group: str | None = None) -> tuple[str, list[bytes]]:
        """Send a command. `multiline` holds the reply codes that are followed by a block of lines.

        `group` is selected again if the command needs a new connection.
        """
        if any(character in line for character in "\r\n\0"):
            raise ValueError("line break in an NNTP command")
        if self._writer:
            try:
                return await self._exchange(line, multiline)
            except ConnectionError, EOFError:
                pass  # an idle connection the server has closed: open a new one
            except NNTPError as error:
                if error.code != 400:
                    raise
        await self._connect()
        if group:
            await self._exchange(f"GROUP {group}", set())
        return await self._exchange(line, multiline)

    async def _connect(self) -> None:
        self._disconnect()
        context = ssl.create_default_context() if self._server.tls else None
        # Port 119 starts in plain text, so TLS there means upgrading with STARTTLS (RFC 4642).
        upgrade = context is not None and self._server.port == 119
        async with asyncio.timeout(TIMEOUT):
            self._reader, self._writer = await asyncio.open_connection(
                self._server.host, self._server.port, ssl=None if upgrade else context, limit=LINE_LIMIT
            )
        await self._exchange(None, set())
        if upgrade:
            await self._start_tls(context)
        try:
            await self._exchange("MODE READER", set())
        except NNTPError as error:
            if error.code not in (480, 500, 501, 502):  # not every server has or needs it
                raise
        if self._server.username:
            try:
                await self._exchange(f"AUTHINFO USER {self._server.username}", set())
                await self._exchange(f"AUTHINFO PASS {self._server.password}", set())
            except NNTPError as error:
                self._disconnect()
                raise NNTPError(error.code, f"login failed: {error}") from None

    async def _start_tls(self, context: ssl.SSLContext) -> None:
        """Upgrade the connection, or drop it: it must never carry on in plain text."""
        try:
            await self._exchange("STARTTLS", set())
            async with asyncio.timeout(TIMEOUT):
                await self._writer.start_tls(context, server_hostname=self._server.host)
        except BaseException:
            self._disconnect()
            raise

    async def _exchange(self, line: str | None, multiline: set[int]) -> tuple[str, list[bytes]]:
        try:
            async with asyncio.timeout(TIMEOUT):
                if line is not None:
                    self._writer.write(line.encode() + b"\r\n")
                    await self._writer.drain()
                status = (await self._read_line()).decode("utf-8", "replace")
                code = int(status[:3]) if status[:3].isdigit() else 0
                if not 100 <= code < 400:
                    raise NNTPError(code, status[4:])
                lines = []
                if code in multiline:
                    while (data := await self._read_line()) != b".":
                        lines.append(data[1:] if data.startswith(b"..") else data)
                return status[4:], lines
        except NNTPError as error:
            if error.code in (0, 400):
                self._disconnect()
            raise
        except BaseException:
            # A half-read response, for example after a cancelled download, would be
            # taken for the answer to the next command.
            self._disconnect()
            raise

    async def _read_line(self) -> bytes:
        line = await self._reader.readline()
        if not line.endswith(b"\n"):
            raise EOFError("the server closed the connection")
        return line.rstrip(b"\r\n")

    def _disconnect(self) -> None:
        if self._writer:
            self._writer.close()
        self._reader = self._writer = None
