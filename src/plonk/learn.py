"""Learns from reading behaviour which articles to put first.

A logistic regression over a few plain features (author, thread, group, subject words), trained
from scratch on the stored signals. Every feature's weight can be shown to the user as points.
"""

import math
import random
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from .articles import Article
from .store import DISLIKED, LIKED, READ, SKIPPED

# kind: (wanted, how much it counts). Skipping is a weak hint, a keypress is a clear one.
SIGNALS = {READ: (1.0, 1.0), SKIPPED: (0.0, 0.5), LIKED: (1.0, 3.0), DISLIKED: (0.0, 3.0)}
MIN_PER_SIDE = 5
MAX_POINTS = 50
POINTS_PER_WEIGHT = 10

_WORD = re.compile(r"[^\W\d_][\w+#]+(?:[.-]\w+)*")
_LIST_TAG = re.compile(r"\[[^\]]*\]")
_STOPWORDS = frozenset(
    re.findall(
        r"\w+",
        """about after all and any are but can did does doing for from get getting had has have how into its just more
        not now off one only other our out over should some than that the their them then there these they this was
        were what when where which who why will with would you your an as at be by do if in is it my no of on or so
        to up us we""",
    )
)


def features(article: Article) -> list[str]:
    words = dict.fromkeys(_WORD.findall(_LIST_TAG.sub(" ", article.base_subject).lower()))
    found = [
        f"author {article.identity}",
        f"thread {article.thread_id}",
        f"group {article.group}",
        "a reply" if article.references else "a new thread",
    ]
    return found + [f"word {word}" for word in words if word not in _STOPWORDS]


@dataclass(frozen=True)
class Model:
    weights: dict[str, float] = field(default_factory=dict)

    def reasons(self, article: Article) -> list[tuple[int, str]]:
        points = [(round(self.weights.get(name, 0) * POINTS_PER_WEIGHT), name) for name in features(article)]
        return [(value, name) for value, name in points if value]

    def points(self, article: Article) -> int:
        """Capped, so that handwritten rules can always outweigh the model."""
        return max(-MAX_POINTS, min(MAX_POINTS, sum(value for value, _ in self.reasons(article))))


def train(signals: Iterable[tuple[Article, str]], epochs: int = 20, rate: float = 0.3, decay: float = 0.01) -> Model:
    examples = [(features(article), *SIGNALS[kind]) for article, kind in signals]
    wanted = sum(target for _, target, _ in examples)
    if min(wanted, len(examples) - wanted) < MIN_PER_SIDE:
        return Model()
    weights: dict[str, float] = {}
    squares: dict[str, float] = {}
    bias = bias_squares = 0.0
    shuffle = random.Random(0).shuffle
    for _ in range(epochs):
        shuffle(examples)
        for names, target, importance in examples:
            total = bias + sum(weights.get(name, 0.0) for name in names)
            error = importance * (1 / (1 + math.exp(-max(-30.0, min(30.0, total)))) - target)
            bias_squares += error * error
            bias -= rate * error / math.sqrt(bias_squares + 1e-8)
            for name in names:
                weight = weights.get(name, 0.0)
                gradient = error + decay * weight
                squares[name] = squares.get(name, 0.0) + gradient * gradient
                weights[name] = weight - rate * gradient / math.sqrt(squares[name] + 1e-8)
    return Model(weights)
