"""The deterministic baseline proposer.

It copies whole sentences that name a frontal and a parietal term and read like a result.
Because the claim is the quotation, the baseline cannot misquote. It can still miss findings
that are spread over two sentences, and it can pick sentences that are not findings.
"""

from __future__ import annotations

import re

from asrh import language as lang
from asrh.models import Source
from asrh.protocol import Protocol

_LABEL = re.compile(r"^([A-Z][A-Z /&,-]{2,60}):\s")
_SKIP_LABEL = re.compile(r"BACKGROUND|INTRODUCTION|OBJECTIVE|AIM|PURPOSE|METHOD|DESIGN|IMPORTANCE")
_NOT_RESULT = re.compile(
    r"\b(?:we (?:aimed|hypothesi[sz]ed|investigated|examined|tested|asked|recorded|measured|"
    r"applied|used|recruited)|(?:this|the present) study (?:aimed|investigated|examined|tested)|"
    r"previous(?:ly)?|prior (?:work|studies|research)|it is (?:known|unclear|unknown)|"
    r"has been (?:shown|implicated|proposed)|have been (?:shown|implicated|proposed)|"
    r"remains? (?:unclear|unknown)|future (?:studies|work|research)|to (?:test|examine) whether)\b",
    re.I,
)
_RESULT = re.compile(
    r"\b(?:show(?:ed|s)?|found|reveal(?:ed|s)?|observed|report(?:ed)?|demonstrat\w+|"
    r"activat\w+|associat\w+|correlat\w+|predict\w+|engag\w+|recruit(?:ed|ment)|differ(?:ed|ence)?|"
    r"connectivity|significant(?:ly)?|exhibit(?:ed)?)\b",
    re.I,
)


def strip_label(text: str) -> str:
    return _LABEL.sub("", text)


def section_of(text: str, position: int) -> str:
    """Label of the structured-abstract section that holds a position, or an empty string."""
    line_start = text.rfind("\n", 0, position) + 1
    match = _LABEL.match(text[line_start:])
    return match.group(1) if match else ""


def find_result_sentences(source: Source, protocol: Protocol) -> list[str]:
    found: list[str] = []
    for sentence in lang.sentences(source.text):
        if _SKIP_LABEL.search(section_of(source.text, sentence.start)):
            continue
        body = strip_label(sentence.text)
        if not (
            lang.mentions(body, protocol.frontal_terms)
            and lang.mentions(body, protocol.parietal_terms)
        ):
            continue
        if _NOT_RESULT.search(body):
            continue
        if not (_RESULT.search(body) or lang.movement(body) or lang.is_null(body)):
            continue
        found.append(body)
        if len(found) == protocol.max_findings:
            break
    return found
