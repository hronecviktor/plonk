import random

import pytest

from plonk import killfile, learn, store
from plonk.killfile import KillfileError, parse
from plonk.scoring import score

from .conftest import make_article


def verdict(rules: str, **changes):
    return score(make_article(**changes), parse(rules), learn.Model(), set())


def test_rules():
    assert verdict("/MAKE MONEY FAST/:j", subject="make money fast!!!").killed
    assert not verdict("/MAKE MONEY FAST/c:j", subject="make money fast!!!").killed
    assert verdict("/From:.*ann@example\\.com/h:j").killed
    assert verdict("/ann@/f:+100\n/subject/:-30").points == 70
    assert verdict("/a\\/b/:+5\n# comment\n\n/x/y/:+7", subject="a/b x/y").points == 12


def test_crosspost_rule_from_the_docs():
    rule = "/^Xref:( \\S+){6}/h:j"
    assert verdict(rule, xref="host a:1 b:2 c:3 d:4 e:5").killed
    assert not verdict(rule, xref="host a:1 b:2").killed


def test_sections_limit_rules_to_groups():
    rules = "[alt.*]\n/x/:-1\n[comp.*]\n/x/:-10\n[*]\n/x/:-100"
    assert verdict(rules, subject="x", group="comp.test").points == -110


@pytest.mark.parametrize("line", ["nonsense", "/x/q:j", "/(/:j", "/x/:10", "/x/"])
def test_bad_rules_name_the_line(line):
    with pytest.raises(KillfileError, match="line 2"):
        parse(f"# first\n{line}")


def test_plonk_applies_to_every_group_and_keeps_the_file(tmp_path):
    path = tmp_path / "killfile"
    path.write_text("# mine\n[alt.*]\n/x/:j")
    killfile.plonk(path, make_article(author="Troll <a+b@example.com>"))
    rules = killfile.load(path)
    assert path.read_text().startswith("# mine\n[alt.*]\n/x/:j\n")
    assert score(make_article(author="New Name <A+B@example.com>"), rules, learn.Model(), set()).killed
    assert not score(make_article(author="aab@example.com"), rules, learn.Model(), set()).killed


def test_plonk_on_a_mailing_list_spares_the_others(tmp_path):
    """Lists rewrite senders to their own address, so the address would match everybody."""
    path = tmp_path / "killfile"
    ann = make_article(author="Ann via Python-list <python-list@python.org>")
    killfile.plonk(path, ann)
    assert ann.name == "Ann"
    rules = killfile.load(path)
    assert score(ann, rules, learn.Model(), set()).killed
    bob = make_article(author="Bob via Python-list <python-list@python.org>")
    assert not score(bob, rules, learn.Model(), set()).killed


def reader(seed: int, count: int):
    """Someone who reads Ann, and anything on asyncio, and skips the rest."""
    pick = random.Random(seed)
    for number in range(count):
        author = pick.choice(["ann", "bob", "cyd", "dan", "eve"])
        topic = pick.choice(["asyncio", "packaging", "typing", "jobs", "windows"])
        article = make_article(number, author=f"{author}@example.com", subject=f"Question on {topic} {pick.random()}")
        yield article, store.READ if author == "ann" or topic == "asyncio" else store.SKIPPED


def test_model_ranks_unseen_articles_by_what_was_read():
    model = learn.train(reader(seed=1, count=150))
    unseen = list(reader(seed=2, count=200))
    wanted = [model.points(article) for article, kind in unseen if kind == store.READ]
    unwanted = [model.points(article) for article, kind in unseen if kind == store.SKIPPED]
    pairs = [good > bad for good in wanted for bad in unwanted]
    assert sum(pairs) / len(pairs) > 0.95


def test_model_waits_for_enough_of_both_kinds():
    assert not learn.train((make_article(n), store.READ) for n in range(50)).weights
    assert not learn.train([]).weights


def test_one_keypress_outweighs_a_skip():
    signals = [*reader(seed=1, count=100), (make_article(900, author="bob@example.com", subject="zebra"), store.LIKED)]
    skipped = [*signals[:-1], (signals[-1][0], store.SKIPPED)]
    zebra = make_article(901, author="new@example.com", subject="zebra")
    assert learn.train(signals).points(zebra) > 0 > learn.train(skipped).points(zebra)


def test_model_alone_never_hides_and_rules_always_win():
    article = make_article(author="bob@example.com")
    hated = learn.Model({"author bob@example.com": -99.0})
    result = score(article, [], hated, set())
    assert (result.points, result.killed) == (-learn.MAX_POINTS, False)
    assert score(article, parse("/bob/f:+100"), hated, set()).points == 50
    assert score(article, [], hated, {article.thread_id}).killed
