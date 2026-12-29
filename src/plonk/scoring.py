"""One score per article, from the killfile and the learned model."""

from collections.abc import Iterable
from dataclasses import dataclass

from .articles import Article
from .killfile import Rule
from .learn import Model


@dataclass(frozen=True)
class Score:
    points: int
    killed: bool
    reasons: list[tuple[int | None, str]]  # None is a kill


def score(article: Article, rules: Iterable[Rule], model: Model, killed_threads: set[str]) -> Score:
    """Only the user's own rules and keypresses hide an article. The model just sorts."""
    reasons: list[tuple[int | None, str]] = [
        (rule.points, f"killfile {rule.text}") for rule in rules if rule.matches(article)
    ]
    if article.thread_id in killed_threads:
        reasons.append((None, "you killed this thread"))
    points = sum(value for value, _ in reasons if value is not None) + model.points(article)
    learned = sorted(model.reasons(article), key=lambda reason: -abs(reason[0]))
    names = {f"thread {article.thread_id}": "this thread"}
    reasons += [(value, f"learned: {names.get(name, name)}") for value, name in learned]
    return Score(points, any(value is None for value, _ in reasons), reasons)
