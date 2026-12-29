from plonk import store

from .conftest import make_article


def add(db, *articles):
    db.subscribe("comp.test")
    db.add_articles("comp.test", len(articles), enumerate(articles, start=1))


def test_replies_join_the_thread_of_their_closest_known_ancestor(db):
    root = make_article(1)
    reply = make_article(2, references=(root.message_id,))
    shortened = make_article(3, references=("<unknown@x>", reply.message_id))
    add(db, root, reply, shortened)
    assert {article.thread_id for article in db.articles("comp.test")} == {root.message_id}


def test_crossposts_are_read_everywhere_at_once(db):
    add(db, make_article(1))
    db.subscribe("comp.other")
    db.add_articles("comp.other", 9, [(9, make_article(1))])
    assert db.subscriptions() == [("comp.other", 1), ("comp.test", 1)]
    db.mark_read(["<1@example.com>"])
    assert db.subscriptions() == [("comp.other", 0), ("comp.test", 0)]
    assert db.high("comp.other") == 9


def test_reading_behaviour_never_replaces_an_explicit_choice(db):
    add(db, make_article(1), make_article(2))
    first, second = "<1@example.com>", "<2@example.com>"
    db.signal([first], store.LIKED)
    db.signal([first, second], store.SKIPPED)
    db.signal([second], store.READ)
    assert {article.message_id: kind for article, kind in db.signals()} == {first: store.LIKED, second: store.READ}


def test_summary_is_only_reused_while_the_thread_is_unchanged(db):
    db.save_summary("<t>", 5, "text")
    assert db.summary("<t>", 5) == "text"
    assert db.summary("<t>", 6) is None
