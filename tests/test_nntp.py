import asyncio
from dataclasses import replace

import pytest

from plonk.nntp import NNTPError

pytestmark = pytest.mark.anyio


async def test_lists_groups(server):
    server.post("One")
    groups = await server.client().list_groups("comp.*")
    assert [(group.name, group.low, group.high) for group in groups] == [("comp.test", 1, 1)]


async def test_overview_returns_only_new_articles(server):
    for number in range(1, 11):
        server.post(f"Post {number}")
    client = server.client()
    high, lines = await client.overview("comp.test", after=7, limit=100)
    assert high == 10
    assert [int(line.split(b"\t")[0]) for line in lines] == [8, 9, 10]
    assert await client.overview("comp.test", after=10, limit=100) == (10, [])


async def test_overview_is_limited_to_the_newest(server):
    for number in range(1, 11):
        server.post(f"Post {number}")
    _, lines = await server.client().overview("comp.test", after=0, limit=3)
    assert len(lines) == 3 and lines[-1].startswith(b"10\t")


@pytest.mark.parametrize("lacks", ["OVER", "XOVER"])
@pytest.mark.parametrize("answer", [b"500 what?\r\n", b"400 Unrecognized command\r\n"])
async def test_overview_works_with_only_one_of_the_two_commands(server, lacks, answer):
    server.post("One")
    server.lacks, server.unknown_command = lacks, answer
    _, lines = await server.client().overview("comp.test", after=0, limit=10)
    assert len(lines) == 1


@pytest.mark.parametrize("answer", [b"500 what?\r\n", b"400 Unrecognized command\r\n"])
async def test_recent_dates_with_and_without_xhdr(server, answer):
    for day in (1, 2, 3):
        server.post("Post", date=f"0{day} Dec 2026 10:00:00 +0000")
    expected = ["02 Dec 2026 10:00:00 +0000", "03 Dec 2026 10:00:00 +0000"]
    assert await server.client().recent_dates("comp.test", 2) == expected
    server.lacks, server.unknown_command = "XHDR", answer
    client = server.client()
    server.commands.clear()
    for _ in range(2):
        assert await client.recent_dates("comp.test", 2) == expected
    assert len([command for command in server.commands if command.startswith("XHDR")]) <= 2
    server.posts.clear()
    assert await client.recent_dates("comp.test", 2) == []


async def test_article_undoes_dot_stuffing(server):
    message_id = server.post("Dots", body=".hidden\n..\nend")
    assert (await server.client().article(message_id)).endswith(b".hidden\r\n..\r\nend")


async def test_reconnects_and_selects_the_group_again(server):
    server.post("One")
    client = server.client()
    await client.overview("comp.test", after=0, limit=10)
    server.hang_up_after = "XOVER"
    _, lines = await client.overview("comp.test", after=0, limit=10)
    assert len(lines) == 1
    assert server.connections == 2


async def test_cancelled_download_does_not_poison_the_connection(server):
    first, second = server.post("One", body="first"), server.post("Two", body="second")
    client = server.client()
    await client.article(first)
    task = asyncio.create_task(client.article(first))
    while server.commands.count(f"ARTICLE {first}") < 2:
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert (await client.article(second)).endswith(b"second")


async def test_errors(server):
    client = server.client()
    with pytest.raises(NNTPError, match="411"):
        await client.overview("no.such.group", after=0, limit=10)
    with pytest.raises(ValueError):
        await client.article("<1@example.com>\r\nPOST")


async def test_starttls_never_falls_back_to_plain_text(server, monkeypatch):
    server.password = "secret"
    client = server.client(username="me", password="secret")
    connect = asyncio.open_connection
    # The client only upgrades on port 119, which the fake server can't listen on.
    monkeypatch.setattr(asyncio, "open_connection", lambda host, port, **options: connect(host, server.port, **options))
    client._server = replace(client._server, port=119, tls=True)
    with pytest.raises(NNTPError, match="500"):
        await client.list_groups("*")
    assert server.commands == ["STARTTLS"]


async def test_login(server):
    server.password = "secret"
    assert await server.client(username="me", password="secret").list_groups("*")
    with pytest.raises(NNTPError, match="login failed") as caught:
        await server.client(username="me", password="wrong-one").list_groups("*")
    assert "wrong-one" not in str(caught.value)
