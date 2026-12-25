"""Score a run against labels and measure what the checks catch.

All counts are reported with their denominators. An empty denominator is N/A, never 100%.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

from asrh.errors import IntegrityError
from asrh.models import Claim, ClaimStatus, Decision, Screening, Source
from asrh.protocol import Protocol
from asrh.review import latest, load_reviews
from asrh.store import RunStore
from asrh.verify import check_span, surrounding, warning_flags


def ratio(hits: int, total: int) -> dict[str, Any]:
    """Count, denominator and a 95% Wilson interval."""
    if total == 0:
        return {"hits": 0, "total": 0, "rate": None, "low": None, "high": None}
    z = 1.959964
    p = hits / total
    centre = (p + z * z / (2 * total)) / (1 + z * z / total)
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total**2)) / (1 + z * z / total)
    return {
        "hits": hits, "total": total, "rate": round(p, 3),
        "low": round(max(0.0, centre - half), 3), "high": round(min(1.0, centre + half), 3),
    }


def show(r: dict[str, Any]) -> str:
    if r["rate"] is None:
        return "N/A (0 items)"
    return f"{r['hits']}/{r['total']} ({r['rate']:.0%}, 95% CI {r['low']:.0%} to {r['high']:.0%})"


def load_labels(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))["records"]
    return records


def score_run(store: RunStore, labels: list[dict[str, Any]]) -> dict[str, Any]:
    """Screening agreement, finding recovery and narrative integrity for one run."""
    store.check_all()
    screened = {s.source_id: s.decision for s in store.read_rows("screening.jsonl", Screening)}
    sources = {s.source_id: s for s in store.read_rows("sources.jsonl", Source)}
    claims = store.read_rows("claims.jsonl", Claim)
    unknown = [r["source_id"] for r in labels if r["source_id"] not in screened]
    if unknown:
        raise IntegrityError(f"labels name records that this run does not hold: {unknown}")

    confusion = Counter((r["eligibility"], screened[r["source_id"]]) for r in labels)
    methods: dict[str, Any] = {}
    gold = [(r["source_id"], f) for r in labels for f in r["findings"]]
    for method in sorted({c.method for c in claims}):
        mine = [c for c in claims if c.method == method and c.status == ClaimStatus.REVIEW.value]
        found = 0
        used: set[str] = set()
        for source_id, finding in gold:
            begin = sources[source_id].text.find(finding["quote"])
            end = begin + len(finding["quote"])
            for c in mine:
                if c.source_id == source_id and _same_span(c, begin, end) \
                        and c.direction == finding["direction"]:
                    found += 1
                    used.add(c.claim_id)
                    break
        methods[method] = {
            "recovered": ratio(found, len(gold)),
            "matched_claims": ratio(len(used), len(mine)),
            "held": sum(c.method == method and c.status == ClaimStatus.HOLD.value for c in claims),
        }
    decisions = latest(load_reviews(store))
    accepted = [c for c in claims if c.claim_id in decisions
                and decisions[c.claim_id].decision == Decision.ACCEPT.value]
    exact = 0
    for c in accepted:
        chosen = decisions[c.claim_id].selected_start
        start = c.start if chosen is None else chosen
        text = sources[c.source_id].text
        exact += start is not None and text[start : start + len(c.quote)] == c.quote
    return {
        "screening": ratio(sum(n for (a, b), n in confusion.items() if a == b), len(labels)),
        "screening_confusion": {f"{a}->{b}": n for (a, b), n in sorted(confusion.items())},
        "methods": methods,
        "source_integrity": ratio(exact, len(accepted)),
    }


def _same_span(claim: Claim, start: int, end: int) -> bool:
    """At least half of the labelled span is covered, and half of the claim span is used."""
    if claim.start is None or claim.end is None or start < 0:
        return False
    shared = min(claim.end, end) - max(claim.start, start)
    return shared * 2 >= end - start and shared * 2 >= claim.end - claim.start


def stress(sources: list[Source], labels: list[dict[str, Any]], protocol: Protocol
           ) -> dict[str, Any]:
    """Two questions. Does the literal gate stop bad evidence? Do warnings spot bad meaning?

    Evidence errors are generated from each labelled quote. Meaning errors are the
    handwritten unfaithful claims. Faithful paraphrases are the control group.
    """
    texts = {s.source_id: s.text for s in sources}
    ids = [i for i in texts if texts[i]]
    gate: Counter[str] = Counter()
    gate_total: Counter[str] = Counter()
    meaning: Counter[str] = Counter()
    meaning_total: Counter[str] = Counter()
    missed: list[dict[str, str]] = []
    false_alarms: list[dict[str, Any]] = []
    controls = passed = 0
    for record in labels:
        source_id = record["source_id"]
        for finding in record["findings"]:
            quote = finding["quote"]
            other = next(i for i in ids if i != source_id and quote not in texts[i])
            words = quote.split(" ")
            swapped = " ".join([words[1], words[0], *words[2:]])
            attacks = {
                "unknown_source": ("PMID:0", quote),
                "wrong_source": (other, quote),
                "one_character_changed": (source_id, _change_character(quote)),
                "words_reordered": (source_id, swapped),
                "ellipsis_splice": (source_id, " ".join(words[:3]) + " ... " + words[-1]),
                "blank_quote": (source_id, " \n "),
                "paraphrase_as_quote": (source_id, finding["faithful"]),
            }
            for name, (target, bad) in attacks.items():
                gate_total[name] += 1
                gate[name] += check_span(texts, target, bad).status is ClaimStatus.HOLD

            span = check_span(texts, source_id, quote)
            controls += 1
            passed += span.status is ClaimStatus.REVIEW
            if span.start is None or span.end is None:
                raise IntegrityError(f"{source_id}: a labelled quote is not unique in its source")
            context = surrounding(texts[source_id], span.start, span.end)

            def flags(claim: str, quote: str = quote, context: str = context) -> list[str]:
                return warning_flags(claim, quote, context=context,
                                     frontal=protocol.frontal_terms,
                                     parietal=protocol.parietal_terms)

            meaning_total[finding["error"]] += 1
            if flags(finding["unfaithful"]):
                meaning[finding["error"]] += 1
            else:
                missed.append({"source_id": source_id, "error": finding["error"],
                               "claim": finding["unfaithful"]})
            if raised := flags(finding["faithful"]):
                false_alarms.append({"source_id": source_id, "flags": raised,
                                     "claim": finding["faithful"]})
    return {
        "gate": {k: ratio(gate[k], gate_total[k]) for k in gate_total},
        "gate_overall": ratio(gate.total(), gate_total.total()),
        "authentic_quotes_passed": ratio(passed, controls),
        "meaning": {k: ratio(meaning[k], meaning_total[k]) for k in sorted(meaning_total)},
        "meaning_overall": ratio(meaning.total(), meaning_total.total()),
        "false_alarms": ratio(len(false_alarms), controls),
        "missed": missed,
        "false_alarm_details": false_alarms,
    }


def _change_character(quote: str) -> str:
    at = len(quote) // 2
    return quote[:at] + ("x" if quote[at] != "x" else "y") + quote[at + 1 :]


