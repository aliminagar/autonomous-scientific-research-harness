"""Small, inspectable language rules shared by screening, extraction and warnings.

These are word patterns, not understanding. They exist to order a reviewer's queue.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

_ABBREVIATION = re.compile(
    r"(?:\b(?:e\.g|i\.e|vs|cf|al|fig|figs|approx|dr|ca|resp|st)|(?:^|[\s(])[A-Za-z])\.$", re.I
)
_BOUNDARY = re.compile(r"[.!?][\"')\]]*(?=\s+[\"'(\[]?[A-Z0-9])|\n")

_NULL = re.compile(
    r"\b(?:no|not|neither|nor|without|never|cannot|absence of|absent|lack(?:ed|s)? of|"
    r"fail(?:ed|s|ure)? to|unchanged|non-?significant(?:ly)?|unaffected|unrelated|"
    r"comparable|similar)\b|n't\b",
    re.I,
)
_UP = re.compile(
    r"\b(?:increas\w*|great(?:er|est)|higher|stronger|enhanc\w*|elevat\w*|improv\w*|"
    r"larger|rose|gain(?:s|ed)?|strengthen\w*|faster|better)\b",
    re.I,
)
_DOWN = re.compile(
    r"\b(?:decreas\w*|reduc\w*|lower(?:ed)?|weaker|weaken\w*|declin\w*|attenuat\w*|"
    r"diminish\w*|impair\w*|smaller|fell|worse\w*|deteriorat\w*|slower)\b",
    re.I,
)
_HEDGE = re.compile(
    r"\b(?:may|might|could|suggest\w*|possib\w+|potential\w*|preliminary|trend\w*|"
    r"appear(?:s|ed)?|seem(?:s|ed)?|tentative\w*|exploratory|uncorrected|likely|perhaps)\b",
    re.I,
)
_CAUSAL = re.compile(
    r"\b(?:caus(?:e|es|ed|ing|al)|led to|leads to|lead to|drives?|drove|produc(?:e|es|ed)|"
    r"results? in|resulted in|due to|because of|makes?|made)\b",
    re.I,
)
_ASSOCIATION = re.compile(
    r"\b(?:associat\w*|correlat\w*|related to|relationship|predict\w*|linked|covari\w*)\b", re.I
)
_NUMBER = re.compile(r"\d+(?:\.\d+)?")


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    end: int
    text: str


def sentences(text: str) -> list[Span]:
    """Split canonical text into sentences with offsets. A newline always ends a sentence."""
    spans: list[Span] = []
    start = 0
    for match in _BOUNDARY.finditer(text):
        if match.group() != "\n" and _ABBREVIATION.search(text[start : match.start() + 1]):
            continue
        _add(spans, text, start, match.end())
        start = match.end()
    _add(spans, text, start, len(text))
    return spans


def _add(spans: list[Span], text: str, start: int, end: int) -> None:
    raw = text[start:end]
    left = start + len(raw) - len(raw.lstrip())
    body = raw.strip()
    if body:
        spans.append(Span(left, left + len(body), body))


def mentions(text: str, terms: Iterable[str]) -> bool:
    return any(re.search(rf"(?<![\w]){re.escape(t)}(?![\w])", text, re.I) for t in terms)


def is_null(text: str) -> bool:
    return bool(_NULL.search(text))


def is_hedged(text: str) -> bool:
    return bool(_HEDGE.search(text))


def is_causal(text: str) -> bool:
    return bool(_CAUSAL.search(text))


def is_associative(text: str) -> bool:
    return bool(_ASSOCIATION.search(text))


def numbers(text: str) -> set[str]:
    return set(_NUMBER.findall(text))


def movement(text: str) -> set[str]:
    found = set()
    if _UP.search(text):
        found.add("up")
    if _DOWN.search(text):
        found.add("down")
    return found


def direction(text: str) -> str:
    """Coarse label for a finding: null, increase, decrease, mixed or unspecified."""
    moves = movement(text)
    if is_null(text):
        return "mixed" if moves and re.search(r"\b(?:but|whereas|while|although)\b", text, re.I) \
            else "null"
    if len(moves) == 2:
        return "mixed"
    if moves:
        return "increase" if "up" in moves else "decrease"
    return "unspecified"
