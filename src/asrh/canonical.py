"""One canonical text form and one hash. Offsets are only meaningful against this form."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any

_INLINE_SPACE = re.compile(r"[^\S\n]+")


def canonical_text(text: str) -> str:
    """NFC, LF line endings, single inline spaces, no blank lines, no outer whitespace.

    Characters are otherwise left alone. Dashes, quotes and Greek letters stay as the
    source printed them, so a proposer that "tidies" punctuation will fail the check.
    """
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    lines = (_INLINE_SPACE.sub(" ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_json(value: Any) -> str:
    return sha256_text(canonical_json(value))
