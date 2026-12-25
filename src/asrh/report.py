"""Render the packet as Markdown and as one self-contained HTML page."""

from __future__ import annotations

import html
from collections import Counter
from dataclasses import dataclass
from typing import Any

from asrh.models import Claim, ClaimStatus, Decision, Eligibility, Review, Screening, Source
from asrh.review import check_reviews, latest, load_reviews
from asrh.store import RunStore
from asrh.verify import surrounding

FLAG_HELP = {
    "polarity_mismatch": "claim and quote disagree about a null result",
    "direction_conflict": "claim and quote point in opposite directions",
    "hedge_dropped": "the quote is cautious and the claim is not",
    "causal_upgrade": "the quote reports an association, the claim a cause",
    "number_not_in_quote": "the claim has a number the quote lacks",
    "frontal_not_in_quote": "the claim names a frontal region the quote lacks",
    "parietal_not_in_quote": "the claim names a parietal region the quote lacks",
    "context_omitted": "the full sentence holds a negation or caution the quote leaves out",
}


@dataclass(frozen=True, slots=True)
class Packet:
    manifest: dict[str, Any]
    protocol: dict[str, Any]
    search: dict[str, Any]
    reconciliation: dict[str, Any]
    sources: dict[str, Source]
    screening: list[Screening]
    claims: list[Claim]
    decisions: dict[str, Review]
    history: int
    quarantine: list[dict[str, Any]]

    def with_decision(self, decision: Decision) -> list[Claim]:
        return [c for c in self.claims
                if c.claim_id in self.decisions
                and self.decisions[c.claim_id].decision == decision.value]

    @property
    def undecided(self) -> list[Claim]:
        """Most warnings first, so the riskiest wording is read first."""
        waiting = [c for c in self.claims
                   if c.status == ClaimStatus.REVIEW.value and c.claim_id not in self.decisions]
        return sorted(waiting, key=lambda c: (-len(c.flags), c.claim_id))

    @property
    def held(self) -> list[Claim]:
        return [c for c in self.claims
                if c.status == ClaimStatus.HOLD.value and c.claim_id not in self.decisions]

    @property
    def label(self) -> str:
        complete = self.manifest["status"] == "DRAFT_READY"
        done = bool(self.decisions) and not self.undecided and not self.held
        return "REVIEWED" if complete and done else "DRAFT"


def load_packet(store: RunStore) -> Packet:
    """Load a run for display, after checking hashes, the ledger and claim links."""
    store.check_all()
    claims = store.read_rows("claims.jsonl", Claim)
    reviews = load_reviews(store)
    check_reviews(claims, reviews)
    return Packet(
        manifest=store.read_json("manifest.json"),
        protocol=store.read_json("protocol.json"),
        search=store.read_json("search.json"),
        reconciliation=store.read_json("reconciliation.json"),
        sources={s.source_id: s for s in store.read_rows("sources.jsonl", Source)},
        screening=store.read_rows("screening.jsonl", Screening),
        claims=claims,
        decisions=latest(reviews),
        history=len(reviews),
        quarantine=store.read_dicts("quarantine.jsonl"),
    )


def write_reports(store: RunStore) -> Packet:
    packet = load_packet(store)
    store.write_text("report.md", markdown(packet))
    store.write_text("report.html", page(packet))
    return packet


def flow(packet: Packet) -> list[tuple[str, int]]:
    screened = Counter(s.decision for s in packet.screening)
    return [
        ("Records matching the search", packet.search["total"]),
        ("Identifiers listed", packet.reconciliation["listed"]),
        ("Records retrieved", packet.reconciliation["retrieved"]),
        ("Included by rules", screened[Eligibility.INCLUDE.value]),
        ("Unclear, needs a person", screened[Eligibility.UNCLEAR.value]),
        ("Excluded by rules", screened[Eligibility.EXCLUDE.value]),
        ("Claims proposed", len(packet.claims)),
        ("Waiting for review", len(packet.undecided)),
        ("On hold", len(packet.held)),
        ("Accepted by a reviewer", len(packet.with_decision(Decision.ACCEPT))),
        ("Rejected by a reviewer", len(packet.with_decision(Decision.REJECT))),
        ("Marked uncertain", len(packet.with_decision(Decision.UNCERTAIN))),
        ("Quarantined responses", len(packet.quarantine)),
    ]


def _inline(text: str) -> str:
    """Keep source text from acting as Markdown or HTML."""
    text = html.escape(text, quote=False).replace("\n", " ")
    for char in "\\`*_[]|#!":
        text = text.replace(char, "\\" + char)
    return text


def markdown(p: Packet) -> str:
    out = [
        f"# {p.label}: evidence packet {p.manifest['run_id']}",
        "",
        f"**Question.** {_inline(p.protocol['question'])}",
        "",
        f"**Protocol.** {_inline(p.protocol['protocol_id'])} {_inline(p.protocol['version'])}, "
        f"SHA-256 `{p.manifest['protocol_sha256'][:16]}`",
        "",
        f"**Run status.** {p.manifest['status']}. Proposers: "
        f"{_inline(', '.join(p.manifest['settings']['proposers']))}.",
        "",
        "## Flow",
        "",
        "| Step | Count |",
        "| --- | ---: |",
        *(f"| {name} | {count} |" for name, count in flow(p)),
        "",
        "## Accepted claims",
        "",
    ]
    accepted = p.with_decision(Decision.ACCEPT)
    out += [line for c in accepted for line in _claim_lines(p, c)] or [
        "None. No reviewer has accepted a claim in this run.", ""]
    out += ["## Unresolved", ""]
    unresolved = p.undecided + p.held + p.with_decision(Decision.UNCERTAIN)
    out += [line for c in unresolved for line in _claim_lines(p, c)] or ["None.", ""]
    out += ["## Rejected", ""]
    out += [line for c in p.with_decision(Decision.REJECT) for line in _claim_lines(p, c)] or [
        "None.", ""]
    out += ["## Records not used", ""]
    unused = [s for s in p.screening if s.decision != Eligibility.INCLUDE.value]
    out += [f"- {s.source_id} {s.decision}: {', '.join(s.reasons)}" for s in unused] or ["None."]
    missing = p.reconciliation["missing"]
    out += [f"- PMID:{m} was listed by the search and missing from the response" for m in missing]
    out += ["", "## Limitations", ""]
    out += [f"- {_inline(x)}" for x in p.protocol["limitations"]]
    if not p.claims:
        out.append("- An empty packet is not evidence that no relevant study exists.")
    return "\n".join(out) + "\n"


def _claim_lines(p: Packet, c: Claim) -> list[str]:
    span = f" [{c.start}, {c.end})" if c.start is not None else ""
    lines = [
        f"### {c.claim_id}",
        "",
        f"- Claim: {_inline(c.claim)}",
        f"- Quote: \"{_inline(c.quote)}\"",
        f"- Source: {c.source_id}{span}",
        f"- Check: {c.status}, {c.reason}. Method: {_inline(c.method)}",
    ]
    if c.flags:
        lines.append("- Warnings: " + "; ".join(FLAG_HELP[f] for f in c.flags))
    if review := p.decisions.get(c.claim_id):
        lines.append(f"- Decision: {review.decision} by {_inline(review.reviewer)}, "
                     f"{review.decided_at}. {_inline(review.reason)}")
    return [*lines, ""]


_CSS = """
:root{--ink:#17324a;--muted:#566b7c;--line:#d5dfe6;--card:#fff;--bg:#f4f7f8;--teal:#1f756d;
--amber:#8a5200;--amberbg:#fff0d9;--mark:#cdeee7}
@media (prefers-color-scheme:dark){:root{--ink:#e4edf3;--muted:#a3b5c2;--line:#33495a;
--card:#182833;--bg:#101c24;--teal:#6fd0c4;--amber:#ffc879;--amberbg:#40300f;--mark:#1d5a53}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:16px/1.55 system-ui,"Segoe UI",sans-serif}main{max-width:980px;margin:auto;padding:32px 20px}
h1{font-size:1.7rem;line-height:1.25;margin:.2em 0}h2{margin:2em 0 .6em;font-size:1.2rem}
.tag{display:inline-block;padding:2px 10px;border-radius:99px;border:1px solid;font-size:.8rem;
font-weight:600}.hold,.warn{color:var(--amber);background:var(--amberbg)}.review{color:var(--teal)}
table{border-collapse:collapse;width:100%;background:var(--card)}
td{border:1px solid var(--line);padding:6px 12px}td:last-child{text-align:right;
font-variant-numeric:tabular-nums}
article{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 20px;
margin:14px 0;overflow-wrap:anywhere}blockquote{margin:12px 0;padding:10px 14px;
border-left:3px solid var(--teal)}mark{background:var(--mark);color:inherit;padding:1px 2px}
.meta{color:var(--muted);font-size:.88rem}ul{padding-left:1.2em}
"""


def _card(p: Packet, c: Claim) -> str:
    e = html.escape
    tone = "review" if c.status == ClaimStatus.REVIEW.value else "hold"
    source = p.sources.get(c.source_id)
    if source and c.start is not None and c.end is not None:
        context = surrounding(source.text, c.start, c.end)
        before, after = context.split(c.quote, 1)
        passage = f"{e(before)}<mark>{e(c.quote)}</mark>{e(after)}"
    else:
        passage = f"Not located in the source: {e(c.quote) or '(blank)'}"
    warnings = "".join(f"<li>{e(FLAG_HELP[f])}</li>" for f in c.flags)
    review = p.decisions.get(c.claim_id)
    decided = (f"<p><strong>{review.decision}</strong> by {e(review.reviewer)}: "
               f"{e(review.reason)}</p>" if review else "")
    return (
        f'<article><span class="tag {tone}">{c.status} · {e(c.reason)}</span>'
        f"<p><strong>Claim.</strong> {e(c.claim)}</p><blockquote>{passage}</blockquote>"
        + (f'<ul class="warn">{warnings}</ul>' if warnings else "")
        + decided
        + f'<p class="meta">{c.claim_id} · {e(c.source_id)} · {e(source.title if source else "")}'
        f" · {e(c.method)}</p></article>"
    )


def page(p: Packet) -> str:
    e = html.escape
    groups = [
        ("Accepted by a reviewer", p.with_decision(Decision.ACCEPT)),
        ("Waiting for review", p.undecided),
        ("On hold", p.held),
        ("Uncertain", p.with_decision(Decision.UNCERTAIN)),
        ("Rejected", p.with_decision(Decision.REJECT)),
    ]
    body = "".join(
        f"<h2>{name} ({len(claims)})</h2>" + "".join(_card(p, c) for c in claims)
        for name, claims in groups
    )
    rows = "".join(f"<tr><td>{e(n)}</td><td>{c}</td></tr>" for n, c in flow(p))
    limits = "".join(f"<li>{e(x)}</li>" for x in p.protocol["limitations"])
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; "
        "style-src 'unsafe-inline'\">"
        f"<title>{p.label} {e(p.manifest['run_id'])}</title><style>{_CSS}</style></head>"
        "<body><main>"
        f'<span class="tag">{p.label}</span><h1>{e(p.protocol["question"])}</h1>'
        f'<p class="meta">Run {e(p.manifest["run_id"])} · {e(p.manifest["status"])}</p>'
        f"<h2>Flow</h2><table>{rows}</table>{body}<h2>Limitations</h2><ul>{limits}</ul>"
        "</main></body></html>\n"
    )
