from __future__ import annotations

import json

import pytest
from conftest import make_source

from asrh.errors import ProposerOutputError, ProtocolError
from asrh.language import sentences
from asrh.proposers import FaultyProposer, PairProposer, build, parse_findings, task_packet
from asrh.protocol import parse_protocol
from asrh.screen import screen


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema_version", "9"), ("question", ""), ("query", None), ("date_from", "2020-01-01"),
        ("date_to", "2019/01/01"), ("max_records", 21), ("max_records", True),
        ("max_records", 0), ("sort", "random"), ("frontal_terms", []), ("task_terms", [" "]),
        ("max_findings", 4), ("max_repairs", 3), ("limitations", "none"),
    ],
)
def test_invalid_protocol_names_the_field(protocol, field, value):
    with pytest.raises(ProtocolError) as caught:
        parse_protocol({**protocol.raw, field: value})
    assert caught.value.field == field


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("Sure! {}", "not_json"),
        ("[]", "unexpected_top_level_keys"),
        ('{"findings": [], "approved": true}', "unexpected_top_level_keys"),
        ('{"findings": {}}', "findings_not_a_list"),
        ('{"findings": [{"claim": "a", "quote": "b", "status": "ACCEPT"}]}',
         "unexpected_finding_keys"),
        ('{"findings": [{"claim": "a", "quote": 1}]}', "finding_value_not_text"),
        ('{"findings": [{"claim": " ", "quote": "b"}]}', "claim_length"),
        (json.dumps({"findings": [{"claim": "a", "quote": "b"}] * 4}), "too_many_findings"),
        (json.dumps({"findings": [{"claim": "a", "quote": "b" * 1201}]}), "quote_length"),
        ("x" * 5000, "output_too_long"),
    ],
)
def test_output_contract(protocol, raw, reason):
    with pytest.raises(ProposerOutputError) as caught:
        parse_findings(raw, protocol)
    assert caught.value.reason == reason


def test_every_scripted_fault_is_reachable_and_deterministic(protocol):
    proposer = FaultyProposer()
    seen = {}
    for n in range(60):
        source = make_source(f"Frontal and parietal activation increased in block {n}.")
        fault = proposer.fault_for(source)
        assert proposer.propose(source, protocol) == proposer.propose(source, protocol)
        seen[fault] = seen.get(fault, 0) + 1
    assert set(seen) == set(FaultyProposer.FAULTS)


def test_pair_joins_split_findings(protocol):
    source = make_source("RESULTS: Frontal power increased. Parietal power decreased.")
    found = parse_findings(PairProposer().propose(source, protocol), protocol)
    assert [f["quote"] for f in found] == ["Frontal power increased. Parietal power decreased."]


def test_unknown_proposer():
    with pytest.raises(ValueError, match="unknown proposer"):
        build("gpt")


def test_task_packet_holds_no_identifier_beyond_the_file_name(protocol):
    packet = task_packet(make_source("Text.", pmid="42"), protocol)
    assert packet["answer_file"] == "42.json"
    assert set(packet) == {"answer_file", "instructions", "abstract"}


@pytest.mark.parametrize(
    ("text", "extra", "decision", "reason"),
    [
        ("Adults performed a vigilance task.", {}, "INCLUDE", "meets_rules"),
        ("", {}, "UNCLEAR", "no_abstract"),
        ("People performed a vigilance task.", {}, "UNCLEAR", "age_not_stated"),
        ("Children and adults performed a vigilance task.", {}, "UNCLEAR", "mixed_ages"),
        ("Children performed a vigilance task.", {}, "EXCLUDE", "no_adults"),
        ("Mice performed a vigilance task.", {}, "EXCLUDE", "nonhuman"),
        ("Adults performed a vigilance task.", {"publication_types": ["Review"]}, "EXCLUDE",
         "review_article"),
        ("Adults had resting-state scans.", {}, "EXCLUDE", "resting_state_only"),
        ("Adults were scanned.", {}, "UNCLEAR", "task_not_explicit"),
    ],
)
def test_screening(protocol, text, extra, decision, reason):
    result = screen(make_source(text, **extra), protocol)
    assert result.decision == decision
    assert reason in result.reasons


def test_sentences_keep_offsets_and_abbreviations():
    text = "Effects (e.g. Fig. 2) held vs. Baseline. It fell.\nNew line"
    spans = sentences(text)
    assert [s.text for s in spans] == ["Effects (e.g. Fig. 2) held vs. Baseline.", "It fell.",
                                       "New line"]
    assert all(text[s.start : s.end] == s.text for s in spans)
