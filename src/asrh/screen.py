"""Rule-based eligibility. Missing information goes to UNCLEAR, never to EXCLUDE."""

from __future__ import annotations

import re

from asrh.language import mentions
from asrh.models import Eligibility, Screening, Source
from asrh.protocol import Protocol

_REVIEW_TYPES = {"review", "systematic review", "meta-analysis", "scoping review"}
_REVIEW_TEXT = re.compile(
    r"\b(?:systematic review|meta-analy\w+|scoping review|narrative review|"
    r"(?:this|the present|our) review|we review(?:ed)?)\b",
    re.I,
)
_ANIMAL = re.compile(r"\b(?:mice|mouse|rats?|rodents?|macaques?|monkeys?|marmosets?|zebrafish)\b",
                     re.I)
_HUMAN = re.compile(
    r"\b(?:humans?|participants?|volunteers?|patients?|adults?|men|women|people|students?|"
    r"individuals|veterans|drivers|pilots)\b",
    re.I,
)
_CHILD = re.compile(
    r"\b(?:child(?:ren|hood)?|adolescen\w+|infants?|toddlers?|p(?:a)?ediatric|school-aged?|"
    r"teenagers?)\b",
    re.I,
)
_ADULT = re.compile(
    r"\b(?:adults?|undergraduates?|university students|veterans|elderly|middle-aged|"
    r"aged (?:1[89]|[2-9]\d)|(?:1[89]|[2-9]\d)(?:\s*(?:-|–|to)\s*\d+)? years)\b",
    re.I,
)
_REST = re.compile(r"\bresting[- ]state\b", re.I)
_EXPLICIT_TASK = re.compile(
    r"\b(?:tasks?|tests?|performed|performance|paradigm|SART|gradCPT|PVT|CPT)\b", re.I
)


def screen(source: Source, protocol: Protocol) -> Screening:
    """Apply the protocol's rules in a fixed order and keep every reason."""
    if not source.text:
        return _result(source, Eligibility.UNCLEAR, "no_abstract")
    text = f"{source.title}\n{source.text}"
    mesh = {m.lower() for m in source.mesh_terms}
    types = {t.lower() for t in source.publication_types}

    excluded: list[str] = []
    if types & _REVIEW_TYPES or _REVIEW_TEXT.search(text):
        excluded.append("review_article")
    animal_mesh = "animals" in mesh and "humans" not in mesh
    if animal_mesh or (_ANIMAL.search(text) and not _HUMAN.search(text)):
        excluded.append("nonhuman")
    child = bool(_CHILD.search(text)) or bool(mesh & {"child", "adolescent", "infant"})
    adult = bool(_ADULT.search(text)) or bool(
        mesh & {"adult", "young adult", "aged", "middle aged"}
    )
    if child and not adult:
        excluded.append("no_adults")
    has_task = mentions(text, protocol.task_terms) and bool(_EXPLICIT_TASK.search(text))
    if _REST.search(text) and not has_task:
        excluded.append("resting_state_only")
    if excluded:
        return _result(source, Eligibility.EXCLUDE, *excluded)

    unclear: list[str] = []
    if child and adult:
        unclear.append("mixed_ages")
    if not adult and not child:
        unclear.append("age_not_stated")
    if not has_task:
        unclear.append("task_not_explicit")
    if unclear:
        return _result(source, Eligibility.UNCLEAR, *unclear)
    return _result(source, Eligibility.INCLUDE, "meets_rules")


def _result(source: Source, decision: Eligibility, *reasons: str) -> Screening:
    return Screening(source.source_id, decision.value, list(reasons))
