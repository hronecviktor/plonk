"""Turning what the server sends into articles that are safe to show in a terminal."""

import email
import email.header
import email.message
import email.utils
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC
from html.parser import HTMLParser

# Posts can hold terminal escape sequences and characters that reverse the text direction.
_UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_REPLY = re.compile(r"^\s*re\s*(\[\d+\])?:\s*", re.IGNORECASE)


@dataclass(frozen=True)
class Article:
    message_id: str
    subject: str
    author: str
    date: int
    references: tuple[str, ...] = ()
    lines: int = 0
    xref: str = ""
    group: str = ""
    thread_id: str = ""
    read: bool = False

    @property
    def identity(self) -> str:
        """The part of From that tells this author from others: normally the address.

        Mailing lists rewrite some senders to "Ann via Some-list <some-list@example.com>". Those all share the
        list's address, so only the name tells them apart.
        """
        name, address = email.utils.parseaddr(self.author)
        return (name if " via " in name else address or self.author).lower()

    @property
    def name(self) -> str:
        name, address = email.utils.parseaddr(self.author)
        return name.split(" via ")[0] or address or self.author

    @property
    def base_subject(self) -> str:
        subject = self.subject
        while (shorter := _REPLY.sub("", subject)) != subject:
            subject = shorter
        return subject or "(no subject)"


def clean(text: str) -> str:
    return _UNSAFE.sub("", text.replace("\r\n", "\n")).expandtabs(8)


def _decode(data: bytes, charset: str | None = None) -> str:
    for candidate in (charset, "utf-8"):
        try:
            return data.decode(candidate or "utf-8")
        except LookupError, UnicodeDecodeError:
            pass
    return data.decode("latin-1")


def _header(data: bytes) -> str:
    text = _decode(data)
    try:
        parts = email.header.decode_header(text)
    except email.header.HeaderParseError:
        parts = [(text, None)]
    decoded = "".join(part if isinstance(part, str) else _decode(part, charset) for part, charset in parts)
    return " ".join(clean(decoded).split())


def parse_date(text: str) -> int:
    """A Date header as a timestamp, or 0 if it makes no sense."""
    try:
        date = email.utils.parsedate_to_datetime(text)
        return int((date if date.tzinfo else date.replace(tzinfo=UTC)).timestamp())
    except ValueError, OverflowError:
        return 0


def parse_overview(line: bytes) -> tuple[int, Article] | None:
    """An OVER line: number, subject, from, date, message ID, references, bytes, lines, then extra headers."""
    fields = line.split(b"\t")
    if len(fields) < 8 or not fields[0].isdigit() or not fields[4].strip():
        return None
    extra = [_decode(field) for field in fields[8:]]
    return int(fields[0]), Article(
        message_id=clean(_decode(fields[4])).strip(),
        subject=_header(fields[1]),
        author=_header(fields[2]),
        date=parse_date(_decode(fields[3])),
        references=tuple(re.findall(r"<[^<>\s]+>", _decode(fields[5]))),
        lines=int(fields[7]) if fields[7].isdigit() else 0,
        xref=next((clean(field[5:]).strip() for field in extra if field.lower().startswith("xref:")), ""),
    )


class _TextOfHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._hidden += 1
        elif tag in ("p", "br", "div", "li", "tr"):
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._hidden:
            self._hidden -= 1

    def handle_data(self, data):
        if not self._hidden:
            self.text.append(data)


def body_text(raw: bytes) -> str:
    """The readable text of a full article: plain text if there is any, otherwise the text of the HTML."""
    message = email.message_from_bytes(raw)
    plain, html, attachments = [], [], []
    for part in message.walk():
        if part.is_multipart():
            continue
        filename = part.get_filename()
        kind = part.get_content_type()
        if filename or kind not in ("text/plain", "text/html"):
            attachments.append(f"[attachment: {clean(filename or kind)}]")
            continue
        text = _decode(part.get_payload(decode=True) or b"", part.get_content_charset())
        (plain if kind == "text/plain" else html).append(text)
    if not plain and html:
        parser = _TextOfHTML()
        parser.feed("\n".join(html))
        plain = [re.sub(r"\n\s*\n\s*", "\n\n", "".join(parser.text)).strip()]
    text = clean("\n".join(plain))
    if re.search(r"^(=ybegin |begin [0-7]{3} )", text, re.MULTILINE):
        text = "[binary post]"
    return "\n".join([text.rstrip(), *attachments]).strip("\n")


def without_noise(body: str, quote_lines: int = 4) -> str:
    """The body without its signature, and with long quotes cut to their last lines."""
    body = re.split(r"^-- ?$", body, maxsplit=1, flags=re.MULTILINE)[0]
    kept: list[str] = []
    quote: list[str] = []
    for line in [*body.splitlines(), ""]:
        if line.startswith(">"):
            quote.append(line)
            continue
        if len(quote) > quote_lines:
            quote = ["> [...]", *quote[-quote_lines:]]
        kept += quote
        quote = []
        kept.append(line)
    return "\n".join(kept).strip()


def thread_order(articles: Iterable[Article]) -> list[tuple[int, Article]]:
    """Articles as (depth, article), every reply below the post it answers."""
    articles = sorted(articles, key=lambda article: article.date)
    known = {article.message_id for article in articles}
    children: dict[str | None, list[Article]] = {}
    for article in articles:
        parent = next((ref for ref in reversed(article.references) if ref in known and ref != article.message_id), None)
        children.setdefault(parent, []).append(article)
    ordered: list[tuple[int, Article]] = []
    seen: set[str] = set()
    # Forged references can form a loop with no root, so whatever the roots don't reach starts its own tree.
    for root in [*children.get(None, []), *articles]:
        stack = [(0, root)]
        while stack:
            depth, article = stack.pop()
            if article.message_id in seen:
                continue
            seen.add(article.message_id)
            ordered.append((depth, article))
            stack += [(depth + 1, child) for child in reversed(children.get(article.message_id, []))]
    return ordered
