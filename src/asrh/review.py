"""The human decision ledger. This is the only module that can record an acceptance.

Entries are appended, never edited. Each one names the decision it replaces and carries the
hash of the entry before it, so a rewritten or deleted middle row breaks the chain. The chain
reveals tampering. It does not prove who typed the name.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from asrh.canonical import sha256_json
from asrh.errors import IntegrityError, ReviewError
from asrh.models import Claim, ClaimStatus, Decision, Review, Source
from asrh.store import RunStore, utc_now
from asrh.verify import check_snapshot, occurrences

LEDGER = "reviews.jsonl"
GENESIS = "0" * 64


def claim_hash(claim: Claim) -> str:
    return sha256_json(claim.to_dict())


def _entry_hash(row: dict[str, Any]) -> str:
    return sha256_json({k: v for k, v in row.items() if k != "entry_hash"})


def load_reviews(store: RunStore) -> list[Review]:
    """Read the ledger and walk its hash chain."""
    if not store.exists(LEDGER):
        return []
    reviews = store.read_rows(LEDGER, Review)
    previous = GENESIS
    for number, review in enumerate(reviews, 1):
        if review.prev_hash != previous or review.entry_hash != _entry_hash(review.to_dict()):
            raise IntegrityError(f"review ledger: chain broken at entry {number}")
        previous = review.entry_hash
    return reviews


def latest(reviews: Iterable[Review]) -> dict[str, Review]:
    """Current decision per claim. Earlier ones stay in the ledger."""
    return {r.claim_id: r for r in reviews}


def record(
    store: RunStore,
    claim_id: str,
    decision: Decision,
    reviewer: str,
    reason: str,
    selected_start: int | None = None,
) -> Review:
    """Append one decision by a named person, with a reason."""
    if not reviewer.strip() or not reason.strip():
        raise ReviewError("a reviewer name and a reason are both required")
    claims = store.read_rows("claims.jsonl", Claim)
    claim = next((c for c in claims if c.claim_id == claim_id), None)
    if claim is None:
        raise ReviewError(f"no claim {claim_id} in run {store.run_id}")
    source = next(
        (s for s in store.read_rows("sources.jsonl", Source) if s.source_id == claim.source_id),
        None,
    )
    if source is not None:
        check_snapshot(source)
    if claim.reason == "ambiguous_span" and source is not None:
        if decision is Decision.ACCEPT and selected_start not in occurrences(
            source.text, claim.quote
        ):
            raise ReviewError("the quote repeats; select the start offset of one occurrence")
    elif selected_start is not None:
        raise ReviewError("a start offset applies only to a repeated quote")
    elif decision is Decision.ACCEPT and claim.status != ClaimStatus.REVIEW.value:
        raise ReviewError(f"{claim_id} is on HOLD ({claim.reason}) and cannot be accepted")

    with store.lock():
        reviews = load_reviews(store)
        prior = latest(reviews).get(claim_id)
        entry = Review(
            review_id=f"R-{len(reviews) + 1:04d}",
            claim_id=claim_id,
            claim_sha256=claim_hash(claim),
            reviewer=reviewer.strip(),
            decided_at=utc_now(),
            decision=decision.value,
            reason=reason.strip(),
            selected_start=selected_start,
            prior_review_id=prior.review_id if prior else None,
            prev_hash=reviews[-1].entry_hash if reviews else GENESIS,
            entry_hash="",
        )
        row = entry.to_dict()
        row["entry_hash"] = _entry_hash(row)
        store.append_row(LEDGER, row)
        store.event("review_recorded", review_id=entry.review_id, claim_id=claim_id,
                    decision=decision.value)
    return Review.from_dict(row)


def check_reviews(claims: Iterable[Claim], reviews: Iterable[Review]) -> None:
    """Every decision must still point at the exact claim the reviewer saw."""
    by_id = {c.claim_id: c for c in claims}
    for review in reviews:
        claim = by_id.get(review.claim_id)
        if claim is None or claim_hash(claim) != review.claim_sha256:
            raise IntegrityError(f"{review.review_id}: claim changed after it was reviewed")
