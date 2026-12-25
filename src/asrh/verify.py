"""The evidence check. Pure functions: no network, no files, no approval.

``check_span`` settles one question: does this exact passage occur once in the named
source? ``warning_flags`` compares wording and raises advisory flags. A flag changes the
order of the review queue. Nothing in this module can accept a claim.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from asrh import language as lang
from asrh.canonical import sha256_json, sha256_text
from asrh.errors import IntegrityError
from asrh.models import Claim, ClaimStatus, Proposal, Source
from asrh.protocol import Protocol


@dataclass(frozen=True, slots=True)
class SpanCheck:
    status: ClaimStatus
    reason: str
    start: int | None = None
    end: int | None = None


def occurrences(text: str, quote: str) -> list[int]:
    """Every start offset of quote in text, overlapping matches included."""
    found: list[int] = []
    at = text.find(quote)
    while at != -1:
        found.append(at)
        at = text.find(quote, at + 1)
    return found


def check_span(sources: Mapping[str, str], source_id: str, quote: Any) -> SpanCheck:
    """Literal check with the same rules and reason codes as demo.py."""
    if source_id not in sources:
        return SpanCheck(ClaimStatus.HOLD, "unknown_source")
    if not isinstance(quote, str) or not quote.strip():
        return SpanCheck(ClaimStatus.HOLD, "empty_quote")
    found = occurrences(sources[source_id], quote)
    if not found:
        return SpanCheck(ClaimStatus.HOLD, "quote_missing")
    if len(found) > 1:
        return SpanCheck(ClaimStatus.HOLD, "ambiguous_span")
    return SpanCheck(ClaimStatus.REVIEW, "unique_span", found[0], found[0] + len(quote))


def warning_flags(
    claim: str,
    quote: str,
    *,
    context: str = "",
    frontal: Iterable[str] = (),
    parietal: Iterable[str] = (),
) -> list[str]:
    """Advisory differences between a claim and the passage offered for it.

    ``context`` is the full text of the sentences that contain the quote.
    """
    flags: list[str] = []
    if lang.is_null(claim) != lang.is_null(quote):
        flags.append("polarity_mismatch")
    claim_moves, quote_moves = lang.movement(claim), lang.movement(quote)
    if claim_moves and quote_moves and not claim_moves & quote_moves:
        flags.append("direction_conflict")
    if lang.is_hedged(quote) and not lang.is_hedged(claim):
        flags.append("hedge_dropped")
    if lang.is_causal(claim) and lang.is_associative(quote) and not lang.is_causal(quote):
        flags.append("causal_upgrade")
    if lang.numbers(claim) - lang.numbers(quote):
        flags.append("number_not_in_quote")
    for name, terms in (("frontal", tuple(frontal)), ("parietal", tuple(parietal))):
        if lang.mentions(claim, terms) and not lang.mentions(quote, terms):
            flags.append(f"{name}_not_in_quote")
    if context and context != quote:
        omitted = context.replace(quote, " ", 1)
        if (lang.is_null(omitted) and not lang.is_null(quote)) or (
            lang.is_hedged(omitted) and not lang.is_hedged(quote)
        ):
            flags.append("context_omitted")
    return flags


def surrounding(text: str, start: int, end: int) -> str:
    """Whole sentences that overlap a span."""
    hit = [s for s in lang.sentences(text) if s.start < end and s.end > start]
    return text[hit[0].start : hit[-1].end] if hit else text[start:end]


def check_snapshot(source: Source) -> None:
    if sha256_text(source.text) != source.sha256:
        raise IntegrityError(f"{source.source_id}: saved text no longer matches its checksum")


def claim_id(proposal: Proposal) -> str:
    key = [proposal.source_id, proposal.method, proposal.claim, proposal.quote]
    return "C-" + sha256_json(key)[:12]


def verify_proposals(
    sources: Iterable[Source], proposals: Iterable[Proposal], protocol: Protocol
) -> list[Claim]:
    """Check every proposal against frozen sources. Identical proposals collapse to one claim."""
    by_id = {s.source_id: s for s in sources}
    for source in by_id.values():
        check_snapshot(source)
    texts = {key: s.text for key, s in by_id.items()}
    claims: dict[str, Claim] = {}
    for proposal in proposals:
        result = check_span(texts, proposal.source_id, proposal.quote)
        flags: list[str] = []
        if result.start is not None and result.end is not None:
            context = surrounding(texts[proposal.source_id], result.start, result.end)
            flags = warning_flags(
                proposal.claim,
                proposal.quote,
                context=context,
                frontal=protocol.frontal_terms,
                parietal=protocol.parietal_terms,
            )
        source_hash = by_id[proposal.source_id].sha256 if proposal.source_id in by_id else ""
        key = claim_id(proposal)
        claims[key] = Claim(
            claim_id=key,
            source_id=proposal.source_id,
            source_sha256=source_hash,
            claim=proposal.claim,
            quote=proposal.quote,
            start=result.start,
            end=result.end,
            status=result.status.value,
            reason=result.reason,
            flags=flags,
            direction=lang.direction(proposal.quote),
            method=proposal.method,
        )
    return list(claims.values())
