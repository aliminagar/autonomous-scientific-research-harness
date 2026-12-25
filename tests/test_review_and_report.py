from __future__ import annotations

import json

import pytest
from conftest import DEV, HELD_OUT, ROOT

from asrh.cli import main
from asrh.errors import IntegrityError, ReviewError
from asrh.evaluate import load_labels, ratio, score_run, stress
from asrh.models import Claim, Decision
from asrh.pipeline import Pipeline, RunConfig
from asrh.report import load_packet, write_reports
from asrh.retrieve import parse_fetch
from asrh.review import load_reviews, record
from asrh.store import RunStore


def claims(store):
    return store.read_rows("claims.jsonl", Claim)


def test_corrections_are_appended_and_linked(run):
    store = run()
    key = claims(store)[0].claim_id
    first = record(store, key, Decision.ACCEPT, "Test Reviewer", "looks right")
    second = record(store, key, Decision.REJECT, "Test Reviewer", "missed the caveat")
    assert second.prior_review_id == first.review_id
    assert len(load_reviews(store)) == 2
    packet = write_reports(store)
    assert packet.with_decision(Decision.ACCEPT) == []
    assert [c.claim_id for c in packet.with_decision(Decision.REJECT)] == [key]


@pytest.mark.parametrize("damage", ["edit", "drop_first"])
def test_ledger_tampering_is_detected(run, damage):
    store = run()
    for claim in claims(store)[:2]:
        record(store, claim.claim_id, Decision.REJECT, "Test Reviewer", "no")
    path = store.path / "reviews.jsonl"
    text = path.read_text(encoding="utf-8")
    changed = text.replace("REJECT", "ACCEPT", 1) if damage == "edit" else text.split("\n", 1)[1]
    path.write_text(changed, encoding="utf-8")
    with pytest.raises(IntegrityError, match="chain broken"):
        load_reviews(store)


def test_held_claims_cannot_be_accepted(run):
    store = run("faulty")
    held = next(c for c in claims(store) if c.status == "HOLD")
    with pytest.raises(ReviewError, match="HOLD"):
        record(store, held.claim_id, Decision.ACCEPT, "Test Reviewer", "trust me")
    record(store, held.claim_id, Decision.REJECT, "Test Reviewer", "invented")


@pytest.mark.parametrize(("name", "reason"), [("", "x"), ("x", " ")])
def test_name_and_reason_are_required(run, name, reason):
    store = run()
    with pytest.raises(ReviewError, match="required"):
        record(store, claims(store)[0].claim_id, Decision.REJECT, name, reason)


def repeated_quote_run(tmp_path, protocol, quote="Frontal and parietal power fell."):
    """A file proposer quotes a sentence that the abstract contains twice."""
    records, answers = tmp_path / "in", tmp_path / "answers"
    records.mkdir()
    answers.mkdir()
    (records / "esearch.json").write_text(
        '{"esearchresult": {"count": "1", "idlist": ["7"]}}', encoding="utf-8")
    (records / "efetch.xml").write_text(
        "<S><PubmedArticle><MedlineCitation><PMID>7</PMID><Article><ArticleTitle>"
        "&lt;script&gt;alert(1)&lt;/script&gt;</ArticleTitle><Abstract><AbstractText>Adults did a "
        "vigilance task. Frontal and parietal power fell. Later, Frontal and parietal power fell."
        "</AbstractText></Abstract></Article></MedlineCitation></PubmedArticle></S>",
        encoding="utf-8")
    (answers / "7.json").write_text(
        json.dumps({"findings": [{"claim": quote, "quote": quote}]}), encoding="utf-8")
    store = RunStore(tmp_path, "r")
    Pipeline(store, RunConfig(protocol, records, (f"file:{answers}",))).run()
    return store


def test_reviewer_must_choose_between_repeats(tmp_path, protocol):
    store = repeated_quote_run(tmp_path, protocol)
    claim = claims(store)[0]
    assert claim.reason == "ambiguous_span"
    for wrong in (None, 3):
        with pytest.raises(ReviewError, match="repeats"):
            record(store, claim.claim_id, Decision.ACCEPT, "Test Reviewer", "ok", wrong)
    record(store, claim.claim_id, Decision.ACCEPT, "Test Reviewer", "first one", 29)
    labels = [{"source_id": "PMID:7", "eligibility": "INCLUDE", "findings": []}]
    assert score_run(store, labels)["source_integrity"]["hits"] == 1


def test_report_escapes_source_text(tmp_path, protocol):
    store = repeated_quote_run(tmp_path, protocol)
    assert "<script>" not in store.read_bytes("report.html").decode()
    assert "<script>" not in store.read_bytes("report.md").decode()


def test_ratio_is_honest_about_small_and_empty_samples():
    assert ratio(0, 0)["rate"] is None
    small = ratio(8, 10)
    assert (small["low"], small["high"]) == (0.49, 0.943)


def test_published_results_match_the_code(run, protocol):
    """The README quotes these files. If the rules change, this fails until they are re-measured."""
    saved = ROOT / "docs" / "results"
    labels = load_labels(HELD_OUT / "labels.json")
    sources = parse_fetch((HELD_OUT / "efetch.xml").read_bytes(), "")
    expected = json.loads((saved / "held_out_stress.json").read_text(encoding="utf-8"))
    assert stress(sources, labels, protocol) == expected
    store = run("rule", "pair", "faulty", records=HELD_OUT)
    expected = json.loads((saved / "held_out_evaluation.json").read_text(encoding="utf-8"))
    assert score_run(store, labels) == expected


def test_command_line_round_trip(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    base = ["--runs", str(tmp_path)]
    assert main(["demo"]) == 0
    assert main([*base, "run", "--run-id", "a", "--proposer", "rule"]) == 0
    for command in ("status", "report", "replay", "trace"):
        assert main([*base, command, "a"]) == 0
    assert main([*base, "evaluate", "a", "--labels", str(DEV / "labels.json")]) == 0
    assert main(["stress"]) == 0
    assert main(["tasks", "--out", str(tmp_path / "t")]) == 0
    assert "5 task files" in capsys.readouterr().out
    assert main([*base, "status", "missing"]) == 2


def test_piped_input_cannot_review(run, monkeypatch, capsys):
    store = run()
    monkeypatch.setattr("sys.stdin", _Pipe())
    assert main(["--runs", str(store.path.parent), "review", "r1"]) == 2
    assert load_reviews(store) == []


def test_person_at_a_terminal_can_review(run, monkeypatch):
    store = run()
    total = len(load_packet(store).undecided)
    answers = iter(["Test Reviewer", "a", "matches the passage", "r", "too broad",
                    *["s"] * (total - 2)])
    monkeypatch.setattr("sys.stdin", _Pipe(terminal=True))
    monkeypatch.setattr("builtins.input", lambda _="": next(answers))
    assert main(["--runs", str(store.path.parent), "review", "r1"]) == 0
    assert [r.decision for r in load_reviews(store)] == ["ACCEPT", "REJECT"]


class _Pipe:
    def __init__(self, terminal=False):
        self.terminal = terminal

    def isatty(self):
        return self.terminal
