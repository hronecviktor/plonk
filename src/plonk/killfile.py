"""Killfiles in the style of rn: /pattern/modifiers:command

    /make money fast/:j             junk by subject
    /troll@example\\.com/f:j         junk by author
    /^Xref:( \\S+){6}/h:j            junk crossposts to five or more groups
    /asyncio/:+50                   score up instead
    [comp.lang.*]                   the rules below only apply to these groups

Modifiers: f matches From, h matches all known headers, c makes the pattern case-sensitive.
"""

import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from .articles import Article

_RULE = re.compile(r"^/(?P<pattern>.+)/(?P<modifiers>[a-z]*):(?P<command>j|[+-]\d+)$")
_SECTION = re.compile(r"^\[(?P<groups>[^\]\s]+)\]$")


class KillfileError(Exception):
    pass


@dataclass(frozen=True)
class Rule:
    text: str
    pattern: re.Pattern
    modifiers: str
    points: int | None  # None junks the article
    groups: str = "*"

    def matches(self, article: Article) -> bool:
        if not fnmatchcase(article.group, self.groups):
            return False
        if "h" in self.modifiers:
            target = headers(article)
        elif "f" in self.modifiers:
            target = article.author
        else:
            target = article.subject
        return bool(self.pattern.search(target))


def headers(article: Article) -> str:
    return "\n".join(
        [
            f"Subject: {article.subject}",
            f"From: {article.author}",
            f"Message-ID: {article.message_id}",
            f"References: {' '.join(article.references)}",
            f"Lines: {article.lines}",
            f"Xref: {article.xref}",
        ]
    )


def parse(text: str) -> list[Rule]:
    rules = []
    groups = "*"
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if section := _SECTION.match(line):
            groups = section["groups"]
            continue
        rule = _RULE.match(line)
        if not rule or set(rule["modifiers"]) - set("fhc"):
            raise KillfileError(f"line {number}: expected /pattern/:j or /pattern/:+10, got {line}")
        flags = re.MULTILINE | (0 if "c" in rule["modifiers"] else re.IGNORECASE)
        try:
            pattern = re.compile(rule["pattern"], flags)
        except re.error as error:
            raise KillfileError(f"line {number}: {error}") from None
        points = None if rule["command"] == "j" else int(rule["command"])
        rules.append(Rule(line, pattern, rule["modifiers"], points, groups))
    return rules


def load(path: Path) -> list[Rule]:
    try:
        return parse(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (KillfileError, UnicodeDecodeError) as error:
        raise KillfileError(f"{path}: {error}") from None


def plonk(path: Path, article: Article) -> None:
    """Add the article's author to the killfile, for every group."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    sections = [line.strip() for line in text.splitlines() if _SECTION.match(line.strip())]
    if sections and sections[-1] != "[*]":
        text += "\n[*]\n"
    # Normally the address alone, so a new display name doesn't bring them back.
    text += f"/{re.escape(article.identity)}/f:j\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
