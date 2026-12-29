import time
from datetime import datetime
from email.utils import formatdate

import pytest
from textual.widgets import Input, Static

from plonk import store
from plonk.app import (
    ACTIVITY_POSTS,
    ArticleScreen,
    GroupsScreen,
    PlonkApp,
    SummaryScreen,
    Table,
    TextScreen,
    ThreadsScreen,
    activity,
)
from plonk.config import ServerSettings, Settings
from plonk.summarize import SummaryError

pytestmark = pytest.mark.anyio


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def summaries():
    return []


@pytest.fixture
def app(server, db, tmp_path, clock, summaries):
    async def summarizer(text, model):
        summaries.append(text)
        yield "All "
        yield "agree."

    settings = Settings(ServerSettings("127.0.0.1", server.port, tls=False))
    return PlonkApp(settings, db, tmp_path / "killfile", server.client(), summarizer, clock)


async def settle(pilot):
    for _ in range(3):
        # The add worker waits for its dialog. An empty list would mean every worker.
        busy = [worker for worker in pilot.app.workers if worker.name != "action_add"]
        if busy:
            await pilot.app.workers.wait_for_complete(busy)
        await pilot.pause()


async def press(pilot, *keys):
    for key in keys:
        await pilot.press(key)
        await settle(pilot)


def rows(app):
    table = app.screen.query_one(Table)
    return [[str(cell).strip() for cell in table.get_row_at(row)] for row in range(table.row_count)]


def signals(app):
    return {article.message_id: kind for article, kind in app.store.signals()}


async def open_group(pilot):
    pilot.app.store.subscribe("comp.test")
    pilot.app.screen.show_groups()
    pilot.app.screen.action_refresh()
    await settle(pilot)
    await press(pilot, "enter")
    assert isinstance(pilot.app.screen, ThreadsScreen)


def test_activity():
    now = 1_800_000_000

    def dates(*days_ago):
        return [formatdate(now - days * 86400) for days in days_ago]

    assert activity(dates(40, 29, 1), now) == ("2", now - 86400)
    assert activity([*dates(5), "nonsense", *dates(-400)], now) == ("1", now - 5 * 86400)
    assert activity([], now) == ("0", 0)
    assert activity(dates(*[1] * ACTIVITY_POSTS), now)[0] == f"{ACTIVITY_POSTS}+"
    assert activity(dates(31, *[1] * (ACTIVITY_POSTS - 1)), now)[0] == str(ACTIVITY_POSTS - 1)


async def test_find_and_subscribe_to_a_group(app, server):
    server.post("Old", date=formatdate(time.time() - 90 * 86400))
    server.post("Hello", date=formatdate(time.time() - 86400))
    async with app.run_test(size=(140, 40)) as pilot:
        await settle(pilot)
        await press(pilot, "a")
        app.screen.query_one(Input).value = "test"
        await press(pilot, "enter")
        assert "LIST ACTIVE *test*" in server.commands
        yesterday = datetime.fromtimestamp(time.time() - 86400).strftime("%d %b %Y")
        [[name, articles, recent, last]] = rows(app)
        assert (name, articles, recent, last) == ("comp.test", "2", "1", yesterday)
        await press(pilot, "enter")
        assert isinstance(app.screen, GroupsScreen)
        assert rows(app) == [["2", "comp.test"]]
        assert server.connections == 1


async def test_read_a_thread(app, server, clock):
    root = server.post("Tabs or [b]spaces[/b]?", body="Which?")
    server.post("Re: Tabs or [b]spaces[/b]?", author="Bob <bob@example.com>", references=[root], body="> Which?\nTabs")
    async with app.run_test(size=(140, 40)) as pilot:
        await settle(pilot)
        await open_group(pilot)
        assert [row[1:5] for row in rows(app)] == [["2", "2", "Tabs or [b]spaces[/b]?", "Ann Author"]]
        await press(pilot, "space")
        assert isinstance(app.screen, ArticleScreen)
        assert [row[1] for row in rows(app)] == ["Ann Author", "Bob"]
        assert str(app.screen.query_one("#text", Static).render()).strip() == "Which?"
        clock.now += 10
        await press(pilot, "space")
        assert "Tabs" in str(app.screen.query_one("#text", Static).render())
        clock.now += 1
        await press(pilot, "space")  # nothing unread is left, so back to the list
        assert isinstance(app.screen, ThreadsScreen)
        assert rows(app)[0][1] == ""
        assert signals(app) == {"<1@example.com>": store.READ, "<2@example.com>": store.SKIPPED}


async def test_plonk_hides_the_author_and_can_be_shown(app, server):
    server.post("Buy now", author="Spammer <spam@example.com>")
    server.post("Real question")
    async with app.run_test(size=(140, 40)) as pilot:
        await settle(pilot)
        await open_group(pilot)
        app.screen.query_one(Table).select("<1@example.com>")
        await press(pilot, "K")
        assert [row[3] for row in rows(app)] == ["Real question"]
        assert app.killfile_path.read_text() == "/spam@example\\.com/f:j\n"
        assert app.store.subscriptions() == [("comp.test", 1)]
        await press(pilot, "x")
        assert [row[0] for row in rows(app)] == ["0", "kill"]
        server.post("Buy again", author="Other Name <spam@example.com>")
        await press(pilot, "r")
        assert app.store.subscriptions() == [("comp.test", 1)]


async def test_kill_thread_covers_later_replies_and_can_be_undone(app, server):
    root = server.post("Flame war")
    server.post("Fine")
    async with app.run_test(size=(140, 40)) as pilot:
        await settle(pilot)
        await open_group(pilot)
        app.screen.query_one(Table).select(root)
        await press(pilot, "d")
        server.post("Re: Flame war", references=[root])
        await press(pilot, "r")
        assert [row[3] for row in rows(app)] == ["Fine"]
        await press(pilot, "x")
        app.screen.query_one(Table).select(root)
        await press(pilot, "d", "x")
        assert {row[3] for row in rows(app)} == {"Fine", "Flame war"}


async def test_catching_up_teaches_the_model_and_sorts_the_next_batch(app, server, clock):
    for number in range(8):
        server.post(f"asyncio question {number}")
        server.post(f"job offer {number}", author="HR <hr@example.com>")
    async with app.run_test(size=(140, 40)) as pilot:
        await settle(pilot)
        await open_group(pilot)
        for number in range(1, 17, 2):
            app.screen.query_one(Table).select(f"<{number}@example.com>")
            await press(pilot, "enter")
            clock.now += 30
            await press(pilot, "escape")
        await press(pilot, "c")
        assert sorted(signals(app).values()) == [store.READ] * 8 + [store.SKIPPED] * 8
        server.post("asyncio again")
        server.post("job again", author="HR <hr@example.com>")
        await press(pilot, "r")
        top = rows(app)[:2]
        assert [row[3] for row in top] == ["asyncio again", "job again"]
        assert int(top[0][0]) > 0 > int(top[1][0])
        await press(pilot, "e")
        assert isinstance(app.screen, TextScreen)
        assert "learned: " in str(app.screen.query_one("#text", Static).render())


async def test_summary_is_streamed_and_saved(app, server, summaries):
    root = server.post("Tabs or spaces?", body="Which?")
    server.post("Re: Tabs or spaces?", references=[root], body="Tabs")
    async with app.run_test(size=(140, 40)) as pilot:
        await settle(pilot)
        await open_group(pilot)
        for _ in range(2):
            await press(pilot, "s")
            assert isinstance(app.screen, SummaryScreen)
            assert str(app.screen.query_one("#text", Static).render()) == "All agree."
            await press(pilot, "escape")
        assert len(summaries) == 1


async def test_failed_summary_is_shown_and_not_saved(app, server):
    async def failing(text, model):
        yield "Half a"
        raise SummaryError("The summary was cut off")

    app.summarizer = failing
    root = server.post("Tabs or spaces?")
    async with app.run_test(size=(140, 40)) as pilot:
        await settle(pilot)
        await open_group(pilot)
        await press(pilot, "s")
        assert str(app.screen.query_one("#text", Static).render()) == "The summary was cut off"
        assert app.store.summary(root, 1) is None


async def test_offline_still_shows_what_was_fetched(app, server):
    server.post("Hello")
    async with app.run_test(size=(140, 40)) as pilot:
        await settle(pilot)
        await open_group(pilot)
        await server.__aexit__()
        await app.client.close()
        await press(pilot, "r")
        assert [row[3] for row in rows(app)] == ["Hello"]
        await press(pilot, "enter")
        assert "Connect" in str(app.screen.query_one("#text", Static).render())
