"""What plonk remembers, in one SQLite file."""

import sqlite3
import time
from collections.abc import Iterable
from pathlib import Path

from .articles import Article

SCHEMA = """
CREATE TABLE IF NOT EXISTS groups (name TEXT PRIMARY KEY, high INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS articles (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    author TEXT NOT NULL,
    date INTEGER NOT NULL,
    refs TEXT NOT NULL,
    lines INTEGER NOT NULL,
    xref TEXT NOT NULL,
    read INTEGER NOT NULL DEFAULT 0,
    body TEXT
);
CREATE INDEX IF NOT EXISTS articles_thread ON articles (thread_id);
CREATE TABLE IF NOT EXISTS postings (
    group_name TEXT NOT NULL,
    number INTEGER NOT NULL,
    message_id TEXT NOT NULL REFERENCES articles,
    PRIMARY KEY (group_name, number)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS postings_article ON postings (message_id);
CREATE TABLE IF NOT EXISTS signals (
    message_id TEXT PRIMARY KEY REFERENCES articles,
    kind TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS killed_threads (thread_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS summaries (thread_id TEXT PRIMARY KEY, posts INTEGER NOT NULL, text TEXT NOT NULL);
"""

# What the user did with an article. The explicit ones are never replaced by a guess from reading behaviour.
READ, SKIPPED, LIKED, DISLIKED = "read", "skipped", "liked", "disliked"
EXPLICIT = (LIKED, DISLIKED)

_COLUMNS = "a.message_id, a.subject, a.author, a.date, a.refs, a.lines, a.xref, p.group_name, a.thread_id, a.read"


def _article(row: tuple) -> Article:
    return Article(*row[:4], tuple(row[4].split()), *row[5:9], bool(row[9]))


class Store:
    def __init__(self, path: Path | str):
        self._db = sqlite3.connect(path)
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    def subscribe(self, group: str) -> None:
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO groups (name) VALUES (?)", (group,))

    def unsubscribe(self, group: str) -> None:
        with self._db:
            self._db.execute("DELETE FROM groups WHERE name = ?", (group,))

    def subscriptions(self) -> list[tuple[str, int]]:
        """Subscribed groups with their unread counts."""
        return self._db.execute(
            """SELECT g.name, COUNT(a.message_id) FROM groups g
               LEFT JOIN postings p ON p.group_name = g.name
               LEFT JOIN articles a ON a.message_id = p.message_id AND NOT a.read
               GROUP BY g.name ORDER BY g.name"""
        ).fetchall()

    def high(self, group: str) -> int:
        row = self._db.execute("SELECT high FROM groups WHERE name = ?", (group,)).fetchone()
        return row[0] if row else 0

    def add_articles(self, group: str, high: int, articles: Iterable[tuple[int, Article]]) -> None:
        with self._db:
            for number, article in sorted(articles, key=lambda item: item[0]):
                self._db.execute(
                    """INSERT OR IGNORE INTO articles (message_id, thread_id, subject, author, date, refs, lines, xref)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        article.message_id,
                        self._thread_of(article),
                        article.subject,
                        article.author,
                        article.date,
                        " ".join(article.references),
                        article.lines,
                        article.xref,
                    ),
                )
                self._db.execute(
                    "INSERT OR REPLACE INTO postings VALUES (?, ?, ?)", (group, number, article.message_id)
                )
            self._db.execute("UPDATE groups SET high = ? WHERE name = ?", (high, group))

    def _thread_of(self, article: Article) -> str:
        """The closest known ancestor's thread. Clients shorten References, so the first isn't always the root."""
        for reference in reversed(article.references):
            row = self._db.execute("SELECT thread_id FROM articles WHERE message_id = ?", (reference,)).fetchone()
            if row:
                return row[0]
        return article.references[0] if article.references else article.message_id

    def articles(self, group: str, limit: int = 5000) -> list[Article]:
        rows = self._db.execute(
            f"""SELECT {_COLUMNS} FROM postings p JOIN articles a USING (message_id)
                WHERE p.group_name = ? ORDER BY p.number DESC LIMIT ?""",
            (group, limit),
        )
        return [_article(row) for row in rows]

    def body(self, message_id: str) -> str | None:
        row = self._db.execute("SELECT body FROM articles WHERE message_id = ?", (message_id,)).fetchone()
        return row[0] if row else None

    def save_body(self, message_id: str, body: str) -> None:
        with self._db:
            self._db.execute("UPDATE articles SET body = ? WHERE message_id = ?", (body, message_id))

    def mark_read(self, message_ids: Iterable[str]) -> None:
        with self._db:
            self._db.executemany("UPDATE articles SET read = 1 WHERE message_id = ?", [(mid,) for mid in message_ids])

    def signal(self, message_ids: Iterable[str], kind: str) -> None:
        keep = "" if kind in EXPLICIT else f"WHERE signals.kind NOT IN {EXPLICIT}"
        with self._db:
            self._db.executemany(
                f"""INSERT INTO signals VALUES (?, ?, ?)
                    ON CONFLICT (message_id) DO UPDATE SET kind = excluded.kind, at = excluded.at {keep}""",
                [(message_id, kind, time.time()) for message_id in message_ids],
            )

    def signals(self, limit: int = 5000) -> list[tuple[Article, str]]:
        """The latest things the model can learn from, oldest first."""
        rows = self._db.execute(
            f"""SELECT {_COLUMNS}, s.kind FROM signals s JOIN articles a USING (message_id)
                JOIN postings p ON p.message_id = a.message_id
                GROUP BY a.message_id ORDER BY s.at DESC, a.message_id LIMIT ?""",
            (limit,),
        ).fetchall()
        return [(_article(row[:10]), row[10]) for row in reversed(rows)]

    def kill_thread(self, thread_id: str) -> None:
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO killed_threads VALUES (?)", (thread_id,))

    def revive_thread(self, thread_id: str) -> None:
        with self._db:
            self._db.execute("DELETE FROM killed_threads WHERE thread_id = ?", (thread_id,))

    def killed_threads(self) -> set[str]:
        return {row[0] for row in self._db.execute("SELECT thread_id FROM killed_threads")}

    def summary(self, thread_id: str, posts: int) -> str | None:
        """The saved summary, unless the thread has grown since."""
        row = self._db.execute(
            "SELECT text FROM summaries WHERE thread_id = ? AND posts = ?", (thread_id, posts)
        ).fetchone()
        return row[0] if row else None

    def save_summary(self, thread_id: str, posts: int, text: str) -> None:
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO summaries VALUES (?, ?, ?)", (thread_id, posts, text))
