"""The terminal interface."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import DataTable, Footer, Header, Input, Static

from . import killfile, learn, store
from .articles import Article, body_text, clean, parse_date, parse_overview, thread_order
from .config import Settings
from .nntp import NNTPClient, NNTPError
from .scoring import Score, score
from .summarize import SummaryError, summarize, transcript

NETWORK_ERRORS = (NNTPError, OSError, EOFError)
# Leaving a post sooner than this counts as skipping it, not reading it.
GLANCE_SECONDS = 3
MAX_GROUP_RESULTS = 500
# How many of a group's latest posts are checked to see how active it is.
ACTIVITY_POSTS = 500
DAY = 24 * 60 * 60


@dataclass(frozen=True)
class Thread:
    thread_id: str
    articles: list[Article]
    scores: dict[str, Score]

    @property
    def visible(self) -> list[Article]:
        return [article for article in self.articles if not self.scores[article.message_id].killed]

    @property
    def unread(self) -> list[Article]:
        return [article for article in self.visible if not article.read]

    @property
    def points(self) -> int:
        """The best unread post decides, so one good reply lifts a dull thread."""
        return max((self.scores[a.message_id].points for a in self.unread or self.visible or self.articles), default=0)

    @property
    def first(self) -> Article:
        return min(self.articles, key=lambda article: (len(article.references), article.date))

    @property
    def latest(self) -> int:
        return max(article.date for article in self.articles)


def number_text(value: int | str, style: str, width: int = 6) -> Text:
    return Text(f"{value:>{width}}", style=style)


def points_text(points: int) -> Text:
    style = "bold green" if points >= 20 else "green" if points > 0 else "red" if points < 0 else "dim"
    return number_text(f"{points:+d}" if points else "0", style)


def date_text(date: int) -> Text:
    if not date:
        return Text("")
    when = datetime.fromtimestamp(date)
    return Text(when.strftime("%d %b %H:%M" if when.year == datetime.now().year else "%d %b %Y"), style="dim")


def activity(dates: list[str], now: float) -> tuple[str, int]:
    """Posts in the last 30 days, and the date of the last one. Dates in the future are forged or wrong."""
    known = [date for date in map(parse_date, dates) if 0 < date <= now + DAY]
    recent = sum(date > now - 30 * DAY for date in known)
    more = "+" if recent and recent == len(known) and len(dates) >= ACTIVITY_POSTS else ""
    return f"{recent}{more}", max(known, default=0)


def body_as_text(body: str) -> Text:
    text = Text()
    signature = False
    for line in body.splitlines():
        signature = signature or line.rstrip() == "--"
        depth = len(line) - len(line.lstrip("> ")) if line.startswith(">") else 0
        quotes = line[:depth].count(">")
        style = "dim" if signature else ("", "cyan", "magenta")[min(quotes, 2)]
        text.append(line + "\n", style=style)
    return text


class Table(DataTable):
    BINDINGS = [Binding("j", "cursor_down", show=False), Binding("k", "cursor_up", show=False)]

    def __init__(self):
        super().__init__(cursor_type="row", zebra_stripes=False)

    @property
    def selected(self) -> str | None:
        if not self.is_valid_row_index(self.cursor_row):
            return None
        return self.coordinate_to_cell_key((self.cursor_row, 0)).row_key.value

    def select(self, key: str | None, fallback_row: int = 0) -> None:
        row = fallback_row
        if key is not None and key in self.rows:
            row = self.get_row_index(key)
        self.move_cursor(row=min(row, max(self.row_count - 1, 0)))


class PlonkScreen(Screen):
    app: PlonkApp


class SubscribeScreen(ModalScreen[str | None]):
    """Search the server's groups and pick one."""

    app: PlonkApp
    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Input(placeholder="Find a group: python, or a pattern like comp.lang.*")
            yield Table()
            yield Footer()

    def on_mount(self) -> None:
        table = self.query_one(Table)
        for label in ("Group", "Articles", "Last 30 days", "Last post"):
            table.add_column(label, key=label)

    @on(Input.Submitted)
    @work(exclusive=True)
    async def search(self, event: Input.Submitted) -> None:
        words = event.value.split()
        if not words:
            return
        pattern = words[0] if "*" in words[0] else f"*{words[0]}*"
        table = self.query_one(Table)
        table.loading = True
        try:
            groups = await self.app.client.list_groups(pattern)
        except NETWORK_ERRORS as error:
            self.app.complain(error)
            return
        finally:
            table.loading = False
        table.clear()
        for group in groups[:MAX_GROUP_RESULTS]:
            articles = max(group.high - group.low + 1, 0)
            table.add_row(
                Text(clean(group.name)),
                number_text(articles, "", len("Articles")),
                number_text("…", "dim", len("Last 30 days")),
                "",
                key=group.name,
            )
        if len(groups) > MAX_GROUP_RESULTS:
            self.notify(f"Showing {MAX_GROUP_RESULTS} of {len(groups)} groups. Narrow the search to see the rest.")
        elif not groups:
            self.notify("No groups match")
        if groups:
            table.focus()
            await self.show_activity([group.name for group in groups[:MAX_GROUP_RESULTS]])

    async def show_activity(self, groups: list[str]) -> None:
        """Fill in how active the groups are, starting with those around the cursor."""
        table = self.query_one(Table)
        pending = dict(enumerate(groups))
        while pending:
            group = pending.pop(min(pending, key=lambda row: abs(row - table.cursor_row)))
            # Shielded, because cancelling a request halfway costs the connection, and with it a new login.
            request = asyncio.ensure_future(self.app.client.recent_dates(group, ACTIVITY_POSTS))
            try:
                recent, last = activity(await asyncio.shield(request), time.time())
            except NNTPError:
                recent, last = "?", 0
            except NETWORK_ERRORS as error:
                self.app.complain(error)
                return
            table.update_cell(
                group, "Last 30 days", number_text(recent, "bold" if recent != "0" else "dim", len("Last 30 days"))
            )
            day = datetime.fromtimestamp(last).strftime("%d %b %Y") if last else ""
            table.update_cell(group, "Last post", Text(day, style="dim"), update_width=True)

    @on(DataTable.RowSelected)
    def pick(self, event: DataTable.RowSelected) -> None:
        self.dismiss(event.row_key.value)


class TextScreen(ModalScreen[None]):
    """A box of text over the current screen."""

    app: PlonkApp
    BINDINGS = [Binding("escape,q,enter", "dismiss(None)", "Close")]

    def __init__(self, title: str, text: Text | str = ""):
        super().__init__()
        self._title = title
        self._text = text

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(Text(self._title, style="bold"), classes="title")
            with VerticalScroll():
                yield Static(self._as_text(self._text), id="text")
            yield Footer()

    def show(self, text: Text | str) -> None:
        self.query_one("#text", Static).update(self._as_text(text))

    @staticmethod
    def _as_text(text: Text | str) -> Text:
        return Text(text) if isinstance(text, str) else text


class SummaryScreen(TextScreen):
    def __init__(self, thread: Thread):
        super().__init__(f"Summary: {thread.first.base_subject}", "Fetching posts…")
        self._thread = thread

    def on_mount(self) -> None:
        self.write_summary()

    @work(exclusive=True)
    async def write_summary(self) -> None:
        articles = self._thread.visible
        saved = self.app.store.summary(self._thread.thread_id, len(articles))
        if saved:
            self.show(saved)
            return
        try:
            posts = []
            for number, article in enumerate(articles, start=1):
                self.show(f"Fetching posts… {number}/{len(articles)}")
                posts.append((article, await self.app.fetch_body(article)))
            text = transcript(posts)
            self.show(f"Reading {len(posts)} posts (about {len(text) // 4:,} tokens)…")
            summary = ""
            async for chunk in self.app.summarizer(text, self.app.settings.summary_model):
                summary += clean(chunk)
                self.show(summary)
        except (SummaryError, *NETWORK_ERRORS) as error:
            self.show(Text(str(error), style="red"))
            return
        self.app.store.save_summary(self._thread.thread_id, len(articles), summary)


class GroupsScreen(PlonkScreen):
    BINDINGS = [
        Binding("a", "add", "Add group"),
        Binding("r", "refresh", "Refresh"),
        Binding("u", "unsubscribe", "Unsubscribe"),
        Binding("q", "app.quit", "Quit"),
    ]

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(Text("No groups yet. Press a to find one."), id="empty")
        yield Table()
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(Table).add_columns("Unread", "Group")
        self.show_groups()
        self.action_refresh()

    def on_screen_resume(self) -> None:
        if self.query_one(Table).columns:
            self.show_groups()

    def show_groups(self) -> None:
        table = self.query_one(Table)
        selected, row = table.selected, table.cursor_row
        table.clear()
        groups = self.app.store.subscriptions()
        for name, unread in groups:
            count = number_text(unread, "bold" if unread else "dim")
            table.add_row(count, Text(name, style="" if unread else "dim"), key=name)
        table.select(selected, row)
        self.query_one("#empty").display = not groups
        table.display = bool(groups)
        if groups:
            table.focus()

    @work(exclusive=True)
    async def action_refresh(self) -> None:
        for name, _ in self.app.store.subscriptions():
            self.sub_title = f"checking {name}…"
            try:
                await self.app.sync(name)
            except NNTPError as error:  # one missing group shouldn't stop the others
                self.app.complain(error, name)
            except NETWORK_ERRORS as error:
                self.app.complain(error)
                break
            self.show_groups()
        self.sub_title = self.app.settings.server.host

    @work
    async def action_add(self) -> None:
        group = await self.app.push_screen_wait(SubscribeScreen())
        if group:
            self.app.store.subscribe(group)
            self.show_groups()
            self.query_one(Table).select(group)
            self.action_refresh()

    def action_unsubscribe(self) -> None:
        group = self.query_one(Table).selected
        if group:
            self.app.store.unsubscribe(group)
            self.show_groups()
            self.notify(f"Unsubscribed from {group}", markup=False)

    @on(DataTable.RowSelected)
    def open_group(self, event: DataTable.RowSelected) -> None:
        self.app.push_screen(ThreadsScreen(event.row_key.value))


class ThreadsScreen(PlonkScreen):
    BINDINGS = [
        Binding("space", "open_next", "Next unread"),
        Binding("plus,equals_sign", "like", "Like", key_display="+"),
        Binding("minus", "dislike", "Dislike", key_display="-"),
        Binding("K", "plonk", "Plonk author"),
        Binding("d", "kill_thread", "Kill thread"),
        Binding("s", "summarize", "Summarize"),
        Binding("e", "explain", "Explain score"),
        Binding("c", "catch_up", "Catch up"),
        Binding("x", "toggle_killed", "Show killed"),
        Binding("r", "refresh", "Refresh", show=False),
        Binding("escape,q", "app.pop_screen", "Back"),
    ]

    def __init__(self, group: str):
        super().__init__()
        self.group = group
        self.sub_title = group
        self.threads: dict[str, Thread] = {}
        self.show_killed = False

    def compose(self) -> ComposeResult:
        yield Header()
        yield Table()
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one(Table)
        for label, width in [("Score", 6), ("Unread", 6), ("Posts", 6), ("Subject", 40), ("Started by", 22)]:
            table.add_column(label, width=width, key=label)
        table.add_column("Latest", width=12, key="Latest")

    def on_resize(self) -> None:
        """Give the subject whatever the other columns leave."""
        table = self.query_one(Table)
        others = sum(column.get_render_width(table) for key, column in table.columns.items() if key != "Subject")
        padding = 2 * table.cell_padding + table.styles.scrollbar_size_vertical
        table.columns["Subject"].width = max(20, self.size.width - others - padding)
        table.refresh(layout=True)

    def on_screen_resume(self) -> None:
        self.update_threads()

    @work(exclusive=True, group="update")
    async def update_threads(self) -> None:
        await self.app.learn()
        self.show_threads()

    def show_threads(self) -> None:
        self.threads = self.app.threads(self.group)
        table = self.query_one(Table)
        selected, row = table.selected, table.cursor_row
        table.clear()
        shown = [t for t in self.threads.values() if self.show_killed or t.visible]
        for thread in sorted(shown, key=lambda t: (not t.unread, -t.points, -t.latest)):
            killed, unread = not thread.visible, len(thread.unread)
            style = "strike dim" if killed else "" if unread else "dim"
            table.add_row(
                number_text("kill", "red") if killed else points_text(thread.points),
                number_text(unread or "", "bold"),
                number_text(len(thread.articles), "dim"),
                Text(thread.first.base_subject, style=style, no_wrap=True, overflow="ellipsis"),
                Text(thread.first.name, style=style, no_wrap=True, overflow="ellipsis"),
                date_text(thread.latest),
                key=thread.thread_id,
            )
        table.select(selected, row)

    @property
    def current(self) -> Thread | None:
        return self.threads.get(self.query_one(Table).selected or "")

    def best_article(self, thread: Thread) -> Article:
        candidates = thread.unread or thread.visible or thread.articles
        return max(candidates, key=lambda article: thread.scores[article.message_id].points)

    @on(DataTable.RowSelected)
    def open_selected(self) -> None:
        if self.current:
            self.app.push_screen(ArticleScreen(self.group, self.current.thread_id))

    def action_open_next(self) -> None:
        unread = [thread for thread in self.threads.values() if thread.unread]
        if not unread:
            self.notify("Nothing unread here")
            return
        best = max(unread, key=lambda thread: (thread.points, thread.latest))
        self.query_one(Table).select(best.thread_id)
        self.app.push_screen(ArticleScreen(self.group, best.thread_id))

    def _judge(self, kind: str) -> None:
        if self.current:
            self.app.store.signal([self.best_article(self.current).message_id], kind)
            self.update_threads()

    def action_like(self) -> None:
        self._judge(store.LIKED)

    def action_dislike(self) -> None:
        self._judge(store.DISLIKED)

    def action_plonk(self) -> None:
        if self.current:
            self.app.plonk(self.current.first)
            self.update_threads()

    def action_kill_thread(self) -> None:
        thread = self.current
        if not thread:
            return
        if thread.thread_id in self.app.store.killed_threads():
            self.app.store.revive_thread(thread.thread_id)
        else:
            self.app.store.kill_thread(thread.thread_id)
            self.app.store.mark_read(article.message_id for article in thread.articles)
            self.app.store.signal([self.best_article(thread).message_id], store.DISLIKED)
        self.update_threads()

    def action_catch_up(self) -> None:
        unread = [article.message_id for thread in self.threads.values() for article in thread.unread]
        self.app.store.signal(unread, store.SKIPPED)
        self.app.store.mark_read(unread)
        self.notify(f"Marked {len(unread)} posts as read")
        self.update_threads()

    def action_toggle_killed(self) -> None:
        self.show_killed = not self.show_killed
        self.show_threads()

    def action_summarize(self) -> None:
        if self.current and self.current.visible:
            self.app.push_screen(SummaryScreen(self.current))

    def action_explain(self) -> None:
        if self.current:
            self.app.explain(self.best_article(self.current), self.current)

    @work(exclusive=True, group="sync")
    async def action_refresh(self) -> None:
        try:
            await self.app.sync(self.group)
        except NETWORK_ERRORS as error:
            self.app.complain(error)
            return
        self.show_threads()


class ArticleScreen(PlonkScreen):
    BINDINGS = [
        Binding("space", "page", "Page / next", priority=True),
        Binding("n", "next", "Next unread"),
        Binding("plus,equals_sign", "like", "Like", key_display="+"),
        Binding("minus", "dislike", "Dislike", key_display="-"),
        Binding("K", "plonk", "Plonk author"),
        Binding("d", "kill_thread", "Kill thread"),
        Binding("s", "summarize", "Summarize"),
        Binding("e", "explain", "Explain score"),
        Binding("escape,q", "close", "Back"),
    ]

    def __init__(self, group: str, thread_id: str):
        super().__init__()
        self.group = group
        self.thread_id = thread_id
        self.sub_title = group
        self.article: Article | None = None
        self.opened_at: float | None = None

    @property
    def thread(self) -> Thread:
        return self.app.threads(self.group)[self.thread_id]

    def compose(self) -> ComposeResult:
        yield Header()
        yield Table()
        yield Static(id="headers")
        with VerticalScroll(id="body"):
            yield Static(id="text")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(Table).add_columns("Score", "Post", "Date")
        self.show_posts()
        self.open_post((self._next_unread() or thread_order(self.thread.articles)[0][1]).message_id)

    def on_unmount(self) -> None:
        self._leave_article()

    def show_posts(self) -> None:
        table = self.query_one(Table)
        selected = table.selected
        thread = self.thread
        with self.prevent(DataTable.RowHighlighted):
            table.clear()
            for depth, article in thread_order(thread.visible or thread.articles):
                label = Text("  " * min(depth, 20) + article.name, style="dim" if article.read else "bold")
                points = thread.scores[article.message_id].points
                table.add_row(points_text(points), label, date_text(article.date), key=article.message_id)
            if selected:
                table.select(selected)

    @on(DataTable.RowHighlighted)
    def highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key.value == self.query_one(Table).selected:  # not a late event for an earlier row
            self.open_post(event.row_key.value)

    def open_post(self, message_id: str) -> None:
        self.query_one(Table).select(message_id)
        if self.article and self.article.message_id == message_id:
            return
        article = next((a for a in self.thread.articles if a.message_id == message_id), None)
        if article:
            self._leave_article()
            self.article = article
            self.show_article(article)

    @work(exclusive=True)
    async def show_article(self, article: Article) -> None:
        self.query_one("#headers", Static).update(
            Text.assemble((article.subject, "bold"), "\n", (article.author, "dim"), no_wrap=True)
        )
        text = self.query_one("#text", Static)
        text.update(Text("Fetching…", style="dim"))
        self.query_one("#body").scroll_home(animate=False)
        try:
            body = await self.app.fetch_body(article)
        except NETWORK_ERRORS as error:
            text.update(Text(str(error), style="red"))
            return
        text.update(body_as_text(body))
        self.opened_at = self.app.clock()
        self.app.store.mark_read([article.message_id])
        self.show_posts()

    def _leave_article(self) -> None:
        """How long the post was open tells the model whether it was read."""
        if self.article and self.opened_at is not None:
            read = self.app.clock() - self.opened_at >= GLANCE_SECONDS
            self.app.store.signal([self.article.message_id], store.READ if read else store.SKIPPED)
        self.opened_at = None

    def _next_unread(self) -> Article | None:
        ordered = [article for _, article in thread_order(self.thread.visible)]
        current = next(
            (i for i, a in enumerate(ordered) if self.article and a.message_id == self.article.message_id), -1
        )
        return next((article for article in ordered[current + 1 :] + ordered if not article.read), None)

    def action_page(self) -> None:
        body = self.query_one("#body")
        if body.scroll_offset.y < body.max_scroll_y:
            body.scroll_page_down(animate=False)
        else:
            self.action_next()

    def action_next(self) -> None:
        article = self._next_unread()
        if article:
            self.open_post(article.message_id)
        else:
            self.action_close()

    def action_close(self) -> None:
        self._leave_article()
        self.app.pop_screen()

    def _judge(self, kind: str) -> None:
        if self.article:
            self.app.store.signal([self.article.message_id], kind)
            self.update_scores()

    @work(exclusive=True, group="scores")
    async def update_scores(self) -> None:
        await self.app.learn()
        self.show_posts()

    def action_like(self) -> None:
        self._judge(store.LIKED)

    def action_dislike(self) -> None:
        self._judge(store.DISLIKED)

    def action_plonk(self) -> None:
        if self.article:
            self.app.plonk(self.article)
            self.action_next()
            self.show_posts()

    def action_kill_thread(self) -> None:
        self.app.store.kill_thread(self.thread_id)
        self.app.store.mark_read(article.message_id for article in self.thread.articles)
        if self.article:
            self.app.store.signal([self.article.message_id], store.DISLIKED)
        self.action_close()

    def action_summarize(self) -> None:
        self.app.push_screen(SummaryScreen(self.thread))

    def action_explain(self) -> None:
        if self.article:
            self.app.explain(self.article, self.thread)


class PlonkApp(App):
    TITLE = "plonk"
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    Table { height: 1fr; }
    #empty { padding: 1 2; }
    #headers { height: 2; padding: 0 1; background: $panel; }
    ArticleScreen Table { height: auto; max-height: 30%; }
    ArticleScreen #body { height: 1fr; padding: 1 1 0 1; }
    ModalScreen { align: center middle; }
    .dialog { width: 90%; max-width: 100; height: 80%; border: round $primary; background: $surface; padding: 0 1; }
    .dialog .title { margin-bottom: 1; }
    """

    def __init__(
        self,
        settings: Settings,
        db: store.Store,
        killfile_path: Path,
        client: NNTPClient | None = None,
        summarizer: Callable[[str, str], AsyncIterator[str]] = summarize,
        clock: Callable[[], float] = time.monotonic,
    ):
        super().__init__()
        self.settings = settings
        self.store = db
        self.killfile_path = killfile_path
        self.rules = killfile.load(killfile_path)
        self.model = learn.Model()
        self.client = client or NNTPClient(settings.server)
        self.summarizer = summarizer
        self.clock = clock

    async def on_mount(self) -> None:
        await self.learn()
        self.push_screen(GroupsScreen())

    async def on_unmount(self) -> None:
        await self.client.close()

    def complain(self, error: Exception, about: str = "") -> None:
        message = str(error) or type(error).__name__
        self.notify(clean(f"{about}: {message}" if about else message), severity="error", markup=False)

    async def learn(self) -> None:
        self.model = await asyncio.to_thread(learn.train, self.store.signals())

    async def sync(self, group: str) -> None:
        """Fetch what's new in a group. What the killfile junks counts as read, as it did in rn."""
        high, lines = await self.client.overview(group, self.store.high(group), self.settings.fetch_limit)
        articles = [parsed for line in lines if (parsed := parse_overview(line))]
        self.store.add_articles(group, high, articles)
        self.junk(group)

    def junk(self, group: str) -> None:
        killed = [
            article.message_id
            for thread in self.threads(group).values()
            for article in thread.articles
            if not article.read and thread.scores[article.message_id].killed
        ]
        self.store.mark_read(killed)

    def threads(self, group: str) -> dict[str, Thread]:
        killed_threads = self.store.killed_threads()
        threads: dict[str, Thread] = {}
        for article in self.store.articles(group):
            thread = threads.setdefault(article.thread_id, Thread(article.thread_id, [], {}))
            thread.articles.append(article)
            thread.scores[article.message_id] = score(article, self.rules, self.model, killed_threads)
        return threads

    async def fetch_body(self, article: Article) -> str:
        body = self.store.body(article.message_id)
        if body is None:
            body = body_text(await self.client.article(article.message_id))
            self.store.save_body(article.message_id, body)
        return body

    def plonk(self, article: Article) -> None:
        killfile.plonk(self.killfile_path, article)
        self.rules = killfile.load(self.killfile_path)
        for group, _ in self.store.subscriptions():
            self.junk(group)
        self.notify(f"*plonk* {article.name}", markup=False)

    def explain(self, article: Article, thread: Thread) -> None:
        result = thread.scores[article.message_id]
        text = Text(f"{article.name}: {article.subject}\n\n")
        if not result.reasons:
            text.append("Nothing speaks for or against this post yet.")
        for points, reason in result.reasons:
            text.append(" kill" if points is None else f"{points:+5d}", style="bold")
            text.append(f"  {reason}\n")
        text.append(f"\n{result.points:+5d}  in total", style="bold")
        self.push_screen(TextScreen("Why this score", text))
