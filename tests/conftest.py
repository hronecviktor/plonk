import asyncio

import pytest

from plonk.articles import Article
from plonk.config import ServerSettings
from plonk.nntp import NNTPClient
from plonk.store import Store


@pytest.fixture
def anyio_backend():
    return "asyncio"


def make_article(number: int = 1, **changes) -> Article:
    fields = {
        "message_id": f"<{number}@example.com>",
        "subject": f"Subject {number}",
        "author": "Ann Author <ann@example.com>",
        "date": 1_790_000_000 + number * 60,
        "group": "comp.test",
        "thread_id": f"<{number}@example.com>",
    }
    return Article(**(fields | changes))


class FakeServer:
    """A news server with one group, speaking just enough NNTP."""

    def __init__(self):
        self.posts: dict[int, dict] = {}
        self.commands: list[str] = []
        self.connections = 0
        self.hang_up_after: str | None = None  # drop the connection once, on this command
        self.password: str | None = None
        self.unknown_command = b"500 what?\r\n"
        self.lacks = ""
        self.port = 0

    def post(self, subject, author="Ann Author <ann@example.com>", references=(), body="Hello", number=None, date=None):
        number = number or len(self.posts) + 1
        message_id = f"<{number}@example.com>"
        self.posts[number] = {
            "subject": subject,
            "author": author,
            "id": message_id,
            "refs": " ".join(references),
            "body": body,
            "date": date or f"Tue, 01 Dec 2026 10:{number % 60:02d}:00 +0000",
        }
        return message_id

    async def __aenter__(self):
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_):
        self._server.close()

    def client(self, **changes) -> NNTPClient:
        return NNTPClient(ServerSettings("127.0.0.1", self.port, tls=False, **changes))

    async def _serve(self, reader, writer):
        self.connections += 1
        writer.write(b"200 ready\r\n")
        while line := await reader.readline():
            command = line.decode().strip()
            self.commands.append(command)
            if self.hang_up_after and command.startswith(self.hang_up_after):
                self.hang_up_after = None
                break
            writer.write(self._answer(command))
            await writer.drain()
        writer.close()

    def _answer(self, command: str) -> bytes:
        name, _, argument = command.partition(" ")
        if name == self.lacks:
            return self.unknown_command
        high = max(self.posts, default=0)
        if name == "MODE":
            return b"200 reader\r\n"
        if name == "AUTHINFO":
            if argument.startswith("USER"):
                return b"381 password please\r\n"
            return b"281 welcome\r\n" if argument == f"PASS {self.password}" else b"481 wrong password\r\n"
        if name == "LIST":
            return f"215 list\r\ncomp.test {high:010d} 0000000001 y\r\n.\r\n".encode()
        if name == "GROUP":
            if argument != "comp.test":
                return b"411 no such group\r\n"
            return f"211 {len(self.posts)} 1 {high} comp.test\r\n".encode()
        if name in ("OVER", "XOVER"):
            first, last = (int(number) for number in argument.split("-"))
            lines = [
                "\t".join(
                    [str(number), p["subject"], p["author"], p["date"], p["id"], p["refs"], "100", "5"]
                    + [f"Xref: x comp.test:{number}"]
                )
                for number, p in self.posts.items()
                if first <= number <= last
            ]
            return "\r\n".join(["224 overview", *lines, ".", ""]).encode() if lines else b"423 none\r\n"
        if name == "XHDR":
            first, last = (int(number) for number in argument.removeprefix("Date ").split("-"))
            lines = [f"{number} {p['date']}" for number, p in self.posts.items() if first <= number <= last]
            return "\r\n".join(["221 dates", *lines, ".", ""]).encode()
        if name == "ARTICLE":
            post = next((p for p in self.posts.values() if p["id"] == argument), None)
            if not post:
                return b"430 no such article\r\n"
            body = "\r\n".join("." + line if line.startswith(".") else line for line in post["body"].splitlines())
            return f"220 0 {argument}\r\nSubject: {post['subject']}\r\n\r\n{body}\r\n.\r\n".encode()
        return self.unknown_command


@pytest.fixture
async def server():
    async with FakeServer() as fake:
        yield fake


@pytest.fixture
def db():
    store = Store(":memory:")
    yield store
    store.close()
