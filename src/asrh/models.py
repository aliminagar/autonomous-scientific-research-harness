"""Data contracts. Every persisted row carries a schema version and rejects unknown shapes."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from enum import StrEnum
from typing import Any, Self

from asrh import SCHEMA_VERSION
from asrh.errors import IntegrityError


class ClaimStatus(StrEnum):
    """Automated outcomes. There is deliberately no ACCEPTED value here."""

    REVIEW = "REVIEW"
    HOLD = "HOLD"


class Decision(StrEnum):
    """Human outcomes. Only the review ledger stores these."""

    ACCEPT = "ACCEPT"
    REJECT = "REJECT"
    UNCERTAIN = "UNCERTAIN"


class Eligibility(StrEnum):
    INCLUDE = "INCLUDE"
    EXCLUDE = "EXCLUDE"
    UNCLEAR = "UNCLEAR"


class RunStatus(StrEnum):
    RUNNING = "RUNNING"
    DRAFT_READY = "DRAFT_READY"
    INCOMPLETE = "INCOMPLETE"
    DEFERRED = "DEFERRED"
    STOPPED = "STOPPED"


@dataclass(frozen=True, slots=True)
class Row:
    """Base for JSONL rows: strict on read, versioned on write."""

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, **asdict(self)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        payload = dict(data)
        version = payload.pop("schema_version", None)
        if version != SCHEMA_VERSION:
            raise IntegrityError(
                f"{cls.__name__}: schema version {version!r}, expected {SCHEMA_VERSION!r}"
            )
        known = {f.name for f in fields(cls)}
        if set(payload) != known:
            raise IntegrityError(
                f"{cls.__name__}: fields differ from the contract: {sorted(set(payload) ^ known)}"
            )
        return cls(**payload)


@dataclass(frozen=True, slots=True)
class Source(Row):
    source_id: str
    pmid: str
    doi: str | None
    title: str
    year: str | None
    publication_types: list[str]
    mesh_terms: list[str]
    text: str
    sha256: str
    retrieved_at: str
    rights_note: str


@dataclass(frozen=True, slots=True)
class Screening(Row):
    source_id: str
    decision: str
    reasons: list[str]


@dataclass(frozen=True, slots=True)
class Proposal(Row):
    """What a proposer said, before any check. source_id is attached by Python."""

    source_id: str
    claim: str
    quote: str
    method: str


@dataclass(frozen=True, slots=True)
class Claim(Row):
    claim_id: str
    source_id: str
    source_sha256: str
    claim: str
    quote: str
    start: int | None
    end: int | None
    status: str
    reason: str
    flags: list[str]
    direction: str
    method: str


@dataclass(frozen=True, slots=True)
class Review(Row):
    review_id: str
    claim_id: str
    claim_sha256: str
    reviewer: str
    decided_at: str
    decision: str
    reason: str
    selected_start: int | None
    prior_review_id: str | None
    prev_hash: str
    entry_hash: str
