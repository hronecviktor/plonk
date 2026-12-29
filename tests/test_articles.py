from plonk.articles import body_text, parse_overview, thread_order, without_noise

from .conftest import make_article


def overview(subject=b"Hi", author=b"Ann <ann@example.com>", date=b"Tue, 01 Dec 2026 10:00:00 +0000", refs=b""):
    return b"\t".join([b"7", subject, author, date, b"<a@b>", refs, b"100", b"12", b"Xref: host g.one:1 g.two:2"])


def test_overview():
    number, article = parse_overview(overview(subject=b"Re: Re[2]: =?iso-8859-1?q?caf=E9?=", refs=b"<x@y> <z@w>"))
    assert number == 7
    assert article.subject == "Re: Re[2]: café"
    assert article.base_subject == "café"
    assert (article.name, article.identity) == ("Ann", "ann@example.com")
    assert article.references == ("<x@y>", "<z@w>")
    assert article.lines == 12
    assert article.xref == "host g.one:1 g.two:2"


def test_overview_with_broken_headers():
    _, article = parse_overview(overview(subject=b"\xff\xfe =?nope?q?x?=", date=b"yesterday"))
    assert article.date == 0
    assert "ÿþ" in article.subject
    assert parse_overview(b"garbage") is None


def test_escape_sequences_never_reach_the_terminal():
    _, article = parse_overview(overview(subject=b"\x1b]0;owned\x07 =?utf-8?q?=1B[31mred=C2=9B?="))
    assert not set(article.subject) & {"\x1b", "\x07", "\x9b"}
    assert body_text(b"Subject: x\n\n\x1b[2Jboo \xe2\x80\xaeabc") == "[2Jboo abc"


def test_body_prefers_plain_text_and_names_attachments():
    raw = b"""Content-Type: multipart/mixed; boundary=X

--X
Content-Type: text/plain; charset=no-such-charset
Content-Transfer-Encoding: quoted-printable

caf=C3=A9
--X
Content-Type: text/html

<p>html</p>
--X
Content-Type: application/pdf
Content-Disposition: attachment; filename="a.pdf"

x
--X--
"""
    assert body_text(raw) == "café\n[attachment: a.pdf]"


def test_body_from_html_only():
    raw = b"Content-Type: text/html\n\n<style>p{}</style><p>One &amp; two</p><script>x()</script><p>Three</p>"
    assert body_text(raw).split() == ["One", "&", "two", "Three"]


def test_binary_posts_are_not_shown():
    assert body_text(b"Subject: x\n\n=ybegin line=128 size=1 name=a.bin\n\x01\x02") == "[binary post]"


def test_without_noise_shortens_quotes_and_drops_the_signature():
    body = "\n".join([*(f"> line {n}" for n in range(10)), "I agree", "-- ", "Ann"])
    assert without_noise(body).splitlines() == [
        "> [...]",
        "> line 6",
        "> line 7",
        "> line 8",
        "> line 9",
        "I agree",
    ]


def test_thread_order_nests_replies_and_survives_loops():
    one, two, three, four = (make_article(n) for n in range(1, 5))
    two = make_article(2, references=(one.message_id,))
    three = make_article(3, references=(one.message_id, "<missing@x>", two.message_id))
    four = make_article(4, references=(one.message_id,))
    order = [(depth, article.message_id[1]) for depth, article in thread_order([four, three, two, one])]
    assert order == [(0, "1"), (1, "2"), (2, "3"), (1, "4")]
    loop = [make_article(1, references=("<2@example.com>",)), make_article(2, references=("<1@example.com>",))]
    assert len(thread_order(loop)) == 2
