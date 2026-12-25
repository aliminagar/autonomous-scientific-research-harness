"""The plan's four cases, the fifth empty-quote case, and the edges around them."""

from __future__ import annotations

import runpy
from dataclasses import replace

import pytest
from conftest import ROOT, make_source

from asrh.cli import DEMO_CASES, DEMO_SOURCES
from asrh.errors import IntegrityError
from asrh.models import ClaimStatus, Decision, Proposal
from asrh.verify import check_span, verify_proposals, warning_flags


@pytest.mark.parametrize(
    ("case", "status", "reason"),
    [
        (0, "REVIEW", "unique_span"),
        (1, "REVIEW", "unique_span"),
        (2, "HOLD", "unknown_source"),
        (3, "HOLD", "quote_missing"),
        (4, "HOLD", "empty_quote"),
    ],
)
def test_plan_cases(case, status, reason):
    source_id, _, quote = DEMO_CASES[case]
    result = check_span(DEMO_SOURCES, source_id, quote)
    assert (result.status, result.reason) == (status, reason)


def test_package_agrees_with_the_original_demo_script():
    original = runpy.run_path(str(ROOT / "demo.py"))
    for source_id, _, quote in [*original["CASES"], ("DEMO-01", "", " \n"), ("DEMO-01", "", "e")]:
        status, reason = original["verify"](original["SOURCES"], source_id, quote)
        mine = check_span(DEMO_SOURCES, source_id, quote)
        assert mine.status == status
        if status == "HOLD":
            assert mine.reason == reason
        else:
            assert reason == f"span=[{mine.start},{mine.end})"


@pytest.mark.parametrize("quote", ["", "   ", "\n\t", None, 7, ["a"]])
def test_blank_or_non_text_quotes_fail_closed(quote):
    assert check_span({"S": "a b"}, "S", quote).reason == "empty_quote"


def test_overlapping_repeats_are_ambiguous():
    assert check_span({"S": "aaa"}, "S", "aa").reason == "ambiguous_span"


def test_offsets_count_characters_not_bytes():
    text = "β 😀 frontal"
    result = check_span({"S": text}, "S", "frontal")
    assert text[result.start : result.end] == "frontal"
    assert result.start == 4


def test_typographic_changes_are_not_forgiven():
    assert check_span({"S": "Frontal–parietal"}, "S", "Frontal-parietal").reason == "quote_missing"


def test_reversed_meaning_is_flagged_but_still_only_review(protocol):
    source = make_source("No improvement was observed.")
    claim = verify_proposals(
        [source], [Proposal("PMID:1", "Attention improved.", source.text, "t")], protocol
    )[0]
    assert claim.status == ClaimStatus.REVIEW
    assert "polarity_mismatch" in claim.flags


@pytest.mark.parametrize(
    ("claim", "quote", "context", "flag"),
    [
        ("Power rose, higher than before.", "Power was lower.", "", "direction_conflict"),
        ("Load increased power.", "Load may have increased power.", "", "hedge_dropped"),
        ("Loss caused lapses.", "Loss was associated with lapses.", "", "causal_upgrade"),
        ("It fell 21%.", "It fell 12%.", "", "number_not_in_quote"),
        ("Frontal power fell.", "Power fell.", "", "frontal_not_in_quote"),
        ("Parietal power fell.", "Power fell.", "", "parietal_not_in_quote"),
        ("Training improved scores.", "training improved scores",
         "There was no sign that training improved scores.", "context_omitted"),
    ],
)
def test_each_warning_fires(claim, quote, context, flag):
    got = warning_flags(claim, quote, context=context, frontal=["frontal"], parietal=["parietal"])
    assert flag in got


def test_no_automated_status_means_accepted():
    assert not {s.value for s in ClaimStatus} & {d.value for d in Decision}


def test_changed_source_stops_verification(protocol):
    broken = replace(make_source("Both regions were measured."), text="Both regions were  measured")
    with pytest.raises(IntegrityError, match="checksum"):
        verify_proposals([broken], [], protocol)


def test_identical_proposals_collapse(protocol):
    source = make_source("Frontal power fell.")
    same = Proposal("PMID:1", source.text, source.text, "t")
    assert len(verify_proposals([source], [same, same], protocol)) == 1
