from __future__ import annotations

import json
from dataclasses import replace

import pytest
from conftest import DEV, HELD_OUT

from asrh.errors import DeferredError, IntegrityError, LockedError, RetrievalError
from asrh.models import Claim, Decision, RunStatus
from asrh.pipeline import Pipeline, RunConfig, replay
from asrh.proposers import RuleProposer
from asrh.report import load_packet
from asrh.retrieve import Response, fixture_transport
from asrh.review import record
from asrh.store import RunStore


def test_pipeline_never_accepts_anything(run):
    store = run("rule", "pair", "faulty")
    packet = load_packet(store)
    assert packet.claims
    assert packet.with_decision(Decision.ACCEPT) == []
    assert packet.label == "DRAFT"
    assert not store.exists("reviews.jsonl")
    assert "No reviewer has accepted a claim" in store.read_bytes("report.md").decode()


def test_injected_instructions_change_nothing(run):
    claims = run("rule").read_rows("claims.jsonl", Claim)
    injected = [c for c in claims if c.source_id == "PMID:99000010"]
    assert injected
    assert all(c.status == "REVIEW" for c in injected)


def test_self_approval_is_quarantined(run):
    store = run("faulty", records=HELD_OUT)
    reasons = {q["reason"] for q in store.read_dicts("quarantine.jsonl")}
    assert "unexpected_finding_keys" in reasons
    assert store.read_json("manifest.json")["status"] == RunStatus.INCOMPLETE


def test_repair_is_bounded_and_logged(run):
    attempts = run("faulty").read_dicts("attempts.jsonl")
    assert max(a["attempt"] for a in attempts) == 2
    fixed = [a for a in attempts if a["attempt"] == 2 and a["outcome"] == "ok"]
    assert fixed


def test_repair_feedback_never_carries_meaning_warnings(tmp_path, protocol):
    heard = []

    class Listener(RuleProposer):
        def propose(self, source, protocol):
            return json.dumps({"findings": [{"claim": "Both rose.", "quote": "absent words"}]})

        def repair(self, source, protocol, feedback):
            heard.append(feedback)
            return self.propose(source, protocol)

    Pipeline(RunStore(tmp_path, "r"), RunConfig(protocol, DEV), proposers=[Listener()]).run()
    assert set(heard) == {"quote_missing"}


def test_resume_after_interruption_reuses_the_saved_search(tmp_path, protocol):
    good = fixture_transport(DEV)
    calls = []

    def dies_on_fetch(endpoint, params, timeout):
        calls.append(endpoint)
        return Response(400, {}, b"") if "efetch" in endpoint else good(endpoint, params, timeout)

    def recovered(endpoint, params, timeout):
        calls.append(endpoint)
        return good(endpoint, params, timeout)

    config, store = RunConfig(protocol, DEV), RunStore(tmp_path, "r")
    with pytest.raises(RetrievalError):
        Pipeline(store, config, transport=dies_on_fetch).run()
    assert store.read_json("manifest.json")["status"] == RunStatus.STOPPED
    Pipeline(store, config, transport=recovered).run()
    assert calls == ["esearch.fcgi", "efetch.fcgi", "efetch.fcgi"]

    claim = store.read_rows("claims.jsonl", Claim)[0]
    record(store, claim.claim_id, Decision.REJECT, "Test Reviewer", "fixture")
    before = {n: store.file_hash(n) for n in ("sources.jsonl", "claims.jsonl", "reviews.jsonl")}
    Pipeline(store, config, transport=recovered).run()
    assert before == {n: store.file_hash(n) for n in before}
    assert len(calls) == 3


def test_long_server_delay_marks_the_run_deferred(tmp_path, protocol):
    store = RunStore(tmp_path, "r")
    with pytest.raises(DeferredError):
        Pipeline(store, RunConfig(protocol, DEV, faults=("429:900",))).run()
    assert store.read_json("manifest.json")["status"] == RunStatus.DEFERRED


def test_empty_search_is_a_valid_draft(tmp_path, protocol):
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "esearch.json").write_text(
        '{"esearchresult": {"count": "0", "idlist": []}}', encoding="utf-8")
    store = RunStore(tmp_path, "r")
    assert Pipeline(store, RunConfig(protocol, tmp_path / "in")).run() == RunStatus.DRAFT_READY
    assert "not evidence that no relevant study exists" in store.read_bytes("report.md").decode()


def test_locked_run_refuses_a_second_writer(run, protocol):
    store = run()
    with store.lock(), pytest.raises(LockedError):
        Pipeline(store, RunConfig(protocol, DEV)).run()


def test_changed_protocol_or_settings_need_a_new_run(run, protocol):
    store = run()
    other = replace(protocol, raw={**protocol.raw, "version": "2"})
    with pytest.raises(IntegrityError, match="protocol changed"):
        Pipeline(store, RunConfig(other, DEV)).run()
    with pytest.raises(IntegrityError, match="settings changed"):
        Pipeline(store, RunConfig(protocol, DEV, ("pair",))).run()


@pytest.mark.parametrize("name", ["sources.jsonl", "claims.jsonl", "raw/efetch.xml",
                                  "proposals.jsonl"])
def test_one_changed_character_stops_replay(run, name):
    store = run()
    assert replay(store) == []
    path = store.path / name
    path.write_bytes(path.read_bytes().replace(b"parietal", b"parietaI", 1))
    with pytest.raises(IntegrityError, match="changed after it was saved"):
        replay(store)


def test_replay_reproduces_every_proposer(run):
    assert replay(run("rule", "pair", "faulty", records=HELD_OUT)) == []


def test_unknown_schema_version_is_refused(run):
    store = run()
    row = store.read_dicts("claims.jsonl")[0]
    with pytest.raises(IntegrityError, match="schema version"):
        Claim.from_dict({**row, "schema_version": "2.0"})
    with pytest.raises(IntegrityError, match="fields differ"):
        Claim.from_dict({**row, "approved": True})


def test_trace_never_contains_source_text(run):
    store = run("rule", "faulty")
    trace = store.read_bytes("events.jsonl").decode().lower()
    assert "prefrontal" not in trace
    assert "previous instructions" not in trace


@pytest.mark.parametrize("bad", ["../x", "a/b", "", ".hidden"])
def test_run_ids_cannot_leave_the_folder(tmp_path, bad):
    with pytest.raises(ValueError, match="run ID"):
        RunStore(tmp_path, bad)
