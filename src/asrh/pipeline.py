"""The orchestrator. Python owns every transition; proposers only answer when asked."""

from __future__ import annotations

import subprocess
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from asrh import __version__
from asrh.canonical import canonical_json
from asrh.errors import AsrhError, DeferredError, IntegrityError, ProposerOutputError
from asrh.models import (
    Claim,
    ClaimStatus,
    Eligibility,
    Proposal,
    RunStatus,
    Screening,
    Source,
)
from asrh.proposers import Proposer, build, parse_findings
from asrh.protocol import Protocol, parse_protocol
from asrh.report import write_reports
from asrh.retrieve import (
    PARSER_VERSION,
    RecordClient,
    Transport,
    fixture_transport,
    parse_fetch,
    parse_search,
    reconcile,
)
from asrh.screen import screen
from asrh.store import RunStore, utc_now
from asrh.verify import check_span, verify_proposals

STAGES = ("search", "fetch", "screen", "propose", "verify")


@dataclass(frozen=True, slots=True)
class RunConfig:
    protocol: Protocol
    records: Path
    proposers: tuple[str, ...] = ("rule",)
    faults: tuple[str, ...] = ()
    include_unclear: bool = False

    def settings(self) -> dict[str, Any]:
        return {
            "records": self.records.as_posix(),
            "proposers": list(self.proposers),
            "include_unclear": self.include_unclear,
        }


@dataclass(slots=True)
class Pipeline:
    store: RunStore
    config: RunConfig
    transport: Transport | None = None
    sleep: Callable[[float], None] | None = None
    proposers: list[Proposer] = field(default_factory=list)

    def run(self) -> RunStatus:
        """Run or resume. Finished stages are verified and reused."""
        with self.store.lock():
            self._open_manifest()
            try:
                self._search()
                self._fetch()
                self._screen()
                self._propose()
                self._verify()
                incomplete = bool(self.store.read_dicts("quarantine.jsonl"))
                status = RunStatus.INCOMPLETE if incomplete else RunStatus.DRAFT_READY
                self._close_manifest(status, "")
            except AsrhError as exc:
                deferred = isinstance(exc, DeferredError)
                stopped = RunStatus.DEFERRED if deferred else RunStatus.STOPPED
                self._close_manifest(stopped, exc.code)
                self.store.event("run_stopped", status=stopped.value, code=exc.code)
                raise
            write_reports(self.store)
            self.store.event("run_finished", status=status.value)
            return status

    # -- manifest ------------------------------------------------------------

    def _open_manifest(self) -> None:
        if self.store.exists("manifest.json"):
            manifest = self.store.read_json("manifest.json")
            if manifest["protocol_sha256"] != self.config.protocol.sha256:
                raise IntegrityError("the protocol changed; start a new run")
            if manifest["settings"] != self.config.settings():
                raise IntegrityError("the run settings changed; start a new run")
            manifest["attempts"] += 1
        else:
            self.store.write_json("protocol.json", self.config.protocol.raw)
            manifest = {
                "run_id": self.store.run_id,
                "started_at": utc_now(),
                "attempts": 1,
                "asrh_version": __version__,
                "parser_version": PARSER_VERSION,
                "git_commit": _git_commit(),
                "protocol_sha256": self.config.protocol.sha256,
                "query": self.config.protocol.full_query,
                "settings": self.config.settings(),
            }
        manifest.update(status=RunStatus.RUNNING.value, finished_at=None, stop_code="")
        self.store.write_json("manifest.json", manifest)
        self.store.event("run_started", attempt=manifest["attempts"])

    def _close_manifest(self, status: RunStatus, code: str) -> None:
        manifest = self.store.read_json("manifest.json")
        manifest.update(status=status.value, finished_at=utc_now(), stop_code=code)
        if self.store.exists("sources.jsonl"):
            manifest["source_count"] = len(self.store.read_dicts("sources.jsonl"))
        self.store.write_json("manifest.json", manifest)

    # -- stages --------------------------------------------------------------

    def _client(self) -> RecordClient:
        if self.transport is None:
            self.transport = fixture_transport(self.config.records, self.config.faults)
        # Saved files need no pacing. The one-second interval matters only for a real service.
        extra: dict[str, Any] = {"sleep": self.sleep} if self.sleep else {}
        return RecordClient(self.transport, min_interval=0.0, **extra)

    def _call(self, name: str, send: Callable[[RecordClient], bytes]) -> bytes:
        client = self._client()
        try:
            return send(client)
        finally:
            for problem in client.retries:
                self.store.event("retry", stage=name, problem=problem)

    def _search(self) -> None:
        def work() -> list[str]:
            body = self._call("search", lambda c: c.search(self.config.protocol))
            result = parse_search(body)
            self.store.write_bytes("raw/esearch.json", body)
            self.store.write_json(
                "search.json",
                {
                    "query": self.config.protocol.full_query,
                    "translation": result.translation,
                    "total": result.total,
                    "ordered_ids": result.ids[: self.config.protocol.max_records],
                    "retrieved_at": utc_now(),
                },
            )
            return ["raw/esearch.json", "search.json"]

        self.store.stage("search", ["protocol.json"], None, work)

    def _fetch(self) -> None:
        def work() -> list[str]:
            ids = self.store.read_json("search.json")["ordered_ids"]
            sources: list[Source] = []
            outputs = ["sources.jsonl", "reconciliation.json"]
            if ids:
                body = self._call("fetch", lambda c: c.fetch(list(dict.fromkeys(ids))))
                self.store.write_bytes("raw/efetch.xml", body)
                outputs.append("raw/efetch.xml")
                sources = parse_fetch(body, utc_now())
            kept, summary = reconcile(ids, sources)
            self.store.write_rows("sources.jsonl", kept)
            self.store.write_json("reconciliation.json", summary)
            return outputs

        self.store.stage("fetch", ["search.json"], PARSER_VERSION, work)

    def _screen(self) -> None:
        def work() -> list[str]:
            rows = [
                screen(s, self.config.protocol)
                for s in self.store.read_rows("sources.jsonl", Source)
            ]
            self.store.write_rows("screening.jsonl", rows)
            self.store.event("screened", **Counter(r.decision for r in rows))
            return ["screening.jsonl"]

        self.store.stage("screen", ["protocol.json", "sources.jsonl"], __version__, work)

    def _eligible(self) -> list[Source]:
        allowed = {Eligibility.INCLUDE.value}
        if self.config.include_unclear:
            allowed.add(Eligibility.UNCLEAR.value)
        chosen = {
            r.source_id
            for r in self.store.read_rows("screening.jsonl", Screening)
            if r.decision in allowed
        }
        return [
            s
            for s in self.store.read_rows("sources.jsonl", Source)
            if s.source_id in chosen and s.text
        ]

    def _propose(self) -> None:
        proposers = self.proposers or [build(p) for p in self.config.proposers]

        def work() -> list[str]:
            accepted: list[Proposal] = []
            attempts: list[dict[str, Any]] = []
            quarantine: list[dict[str, Any]] = []
            for source in self._eligible():
                for proposer in proposers:
                    accepted += self._ask(proposer, source, attempts, quarantine)
            self.store.write_rows("proposals.jsonl", accepted)
            self._write_dicts("attempts.jsonl", attempts)
            self._write_dicts("quarantine.jsonl", quarantine)
            return ["proposals.jsonl", "attempts.jsonl", "quarantine.jsonl"]

        self.store.stage(
            "propose",
            ["protocol.json", "sources.jsonl", "screening.jsonl"],
            [p.name for p in proposers],
            work,
        )

    def _write_dicts(self, name: str, rows: list[dict[str, Any]]) -> None:
        self.store.write_text(name, "".join(canonical_json(r) + "\n" for r in rows))

    def _ask(
        self,
        proposer: Proposer,
        source: Source,
        attempts: list[dict[str, Any]],
        quarantine: list[dict[str, Any]],
    ) -> list[Proposal]:
        """Propose, check, and allow a bounded repair.

        Feedback carries only mechanical reason codes. Meaning warnings are never sent back,
        because that would teach a proposer to word claims around the warnings.
        """
        protocol = self.config.protocol
        if len(source.text) > protocol.max_input_chars:
            quarantine.append(_quarantined(source, proposer, "input_too_long", ""))
            return []
        feedback = ""
        for attempt in range(protocol.max_repairs + 1):
            raw = ""
            findings: list[dict[str, str]] = []
            try:
                raw = (
                    proposer.repair(source, protocol, feedback)
                    if attempt
                    else proposer.propose(source, protocol)
                )
                findings = parse_findings(raw, protocol)
                bad = [
                    r.reason
                    for f in findings
                    if (r := check_span({source.source_id: source.text}, source.source_id,
                                        f["quote"])).status is ClaimStatus.HOLD
                ]
                outcome = bad[0] if bad else "ok"
                rejected = False
            except ProposerOutputError as exc:
                outcome, rejected = exc.reason, True
            attempts.append(
                {
                    "source_id": source.source_id,
                    "proposer": proposer.name,
                    "attempt": attempt + 1,
                    "outcome": outcome,
                    "findings": len(findings),
                    "response": raw,
                }
            )
            self.store.event("proposal_checked", source_id=source.source_id,
                             proposer=proposer.name, attempt=attempt + 1, outcome=outcome)
            if outcome == "ok":
                break
            feedback = outcome
        if rejected:
            quarantine.append(_quarantined(source, proposer, outcome, raw))
            return []
        return [
            Proposal(source.source_id, f["claim"], f["quote"], proposer.name) for f in findings
        ]

    def _verify(self) -> None:
        def work() -> list[str]:
            claims = verify_proposals(
                self.store.read_rows("sources.jsonl", Source),
                self.store.read_rows("proposals.jsonl", Proposal),
                self.config.protocol,
            )
            self.store.write_rows("claims.jsonl", claims)
            self.store.event("verified", **Counter(c.status for c in claims))
            return ["claims.jsonl"]

        self.store.stage(
            "verify", ["protocol.json", "sources.jsonl", "proposals.jsonl"], __version__, work
        )


def _quarantined(source: Source, proposer: Proposer, reason: str, raw: str) -> dict[str, Any]:
    return {
        "source_id": source.source_id,
        "proposer": proposer.name,
        "reason": reason,
        "response": raw,
    }


def _git_commit() -> str:
    try:
        done = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607 - fixed command, no input
            capture_output=True, text=True, timeout=5, check=True,
            cwd=Path(__file__).parent,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return done.stdout.strip()


def saved_protocol(store: RunStore) -> Protocol:
    return parse_protocol(store.read_json("protocol.json"))


STABLE_CLAIM_FIELDS = ("claim_id", "source_sha256", "start", "end", "status", "reason", "flags")


def replay(store: RunStore) -> list[str]:
    """Recompute screening and claims from saved inputs and list every difference.

    Saved proposals are reused, so a replay never asks a proposer anything. An empty list
    means the decisions reproduce.
    """
    store.check_all()
    protocol = saved_protocol(store)
    sources = store.read_rows("sources.jsonl", Source)
    differences: list[str] = []
    screened = {r.source_id: r for r in store.read_rows("screening.jsonl", Screening)}
    for source in sources:
        if screen(source, protocol) != screened.get(source.source_id):
            differences.append(f"{source.source_id}: screening differs")
    if store.exists("raw/efetch.xml"):
        fresh = {s.source_id: s.sha256
                 for s in parse_fetch(store.read_bytes("raw/efetch.xml"), "")}
        differences += [
            f"{s.source_id}: parsed text differs"
            for s in sources
            if fresh.get(s.source_id) != s.sha256
        ]

    def stable(claims: list[Claim]) -> dict[str, list[Any]]:
        return {c.claim_id: [getattr(c, f) for f in STABLE_CLAIM_FIELDS] for c in claims}

    old = stable(store.read_rows("claims.jsonl", Claim))
    new = stable(verify_proposals(sources, store.read_rows("proposals.jsonl", Proposal), protocol))
    differences += [f"{k}: claim differs" for k in sorted(old.keys() | new.keys())
                    if old.get(k) != new.get(k)]
    store.event("replayed", differences=len(differences))
    return differences
