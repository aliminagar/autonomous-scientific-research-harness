"""Load and validate the frozen research protocol."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asrh import SCHEMA_VERSION
from asrh.canonical import sha256_json
from asrh.errors import ProtocolError

_DATE = re.compile(r"^\d{4}/\d{2}/\d{2}$")
MAX_RECORDS = 20
MAX_OUTPUT_CHARS = 4_000
_TERM_FIELDS = ("frontal_terms", "parietal_terms", "task_terms")


@dataclass(frozen=True, slots=True)
class Protocol:
    raw: dict[str, Any]
    protocol_id: str
    version: str
    question: str
    query: str
    date_from: str
    date_to: str
    max_records: int
    sort: str
    frontal_terms: tuple[str, ...]
    parietal_terms: tuple[str, ...]
    task_terms: tuple[str, ...]
    max_output_chars: int
    max_input_chars: int
    max_findings: int
    max_repairs: int
    limitations: tuple[str, ...]

    @property
    def sha256(self) -> str:
        return sha256_json(self.raw)

    @property
    def full_query(self) -> str:
        return f'{self.query} AND ("{self.date_from}"[dp] : "{self.date_to}"[dp])'


def _need(data: dict[str, Any], field: str, kind: type, expected: str) -> Any:
    value = data.get(field)
    if not isinstance(value, kind) or isinstance(value, bool) or value in ("", []):
        raise ProtocolError(field, expected)
    return value


def _bounded(data: dict[str, Any], field: str, low: int, high: int) -> int:
    value: int = _need(data, field, int, f"an integer from {low} to {high}")
    if not low <= value <= high:
        raise ProtocolError(field, f"an integer from {low} to {high}")
    return value


def _strings(data: dict[str, Any], field: str) -> tuple[str, ...]:
    expected = "a non-empty list of non-empty strings"
    values = _need(data, field, list, expected)
    if not all(isinstance(v, str) and v.strip() for v in values):
        raise ProtocolError(field, expected)
    return tuple(values)


def parse_protocol(data: Any) -> Protocol:
    if not isinstance(data, dict):
        raise ProtocolError("(root)", "a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ProtocolError("schema_version", repr(SCHEMA_VERSION))
    for field in ("date_from", "date_to"):
        if not _DATE.match(str(data.get(field, ""))):
            raise ProtocolError(field, "a date written YYYY/MM/DD")
    if data["date_from"] > data["date_to"]:
        raise ProtocolError("date_to", "a date on or after date_from")
    if data.get("sort") not in ("relevance", "pub_date"):
        raise ProtocolError("sort", "'relevance' or 'pub_date'")
    text = "a non-empty string"
    terms = {field: _strings(data, field) for field in _TERM_FIELDS}
    return Protocol(
        raw=data,
        protocol_id=_need(data, "protocol_id", str, text),
        version=_need(data, "version", str, text),
        question=_need(data, "question", str, text),
        query=_need(data, "query", str, text),
        date_from=data["date_from"],
        date_to=data["date_to"],
        max_records=_bounded(data, "max_records", 1, MAX_RECORDS),
        sort=data["sort"],
        frontal_terms=terms["frontal_terms"],
        parietal_terms=terms["parietal_terms"],
        task_terms=terms["task_terms"],
        max_output_chars=_bounded(data, "max_output_chars", 100, MAX_OUTPUT_CHARS),
        max_input_chars=_bounded(data, "max_input_chars", 100, 20_000),
        max_findings=_bounded(data, "max_findings", 1, 3),
        max_repairs=_bounded(data, "max_repairs", 0, 2),
        limitations=_strings(data, "limitations"),
    )


def load_protocol(path: Path) -> Protocol:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ProtocolError("(file)", f"a readable UTF-8 file at {path}") from exc
    except json.JSONDecodeError as exc:
        raise ProtocolError("(file)", f"valid JSON (line {exc.lineno})") from exc
    return parse_protocol(data)
