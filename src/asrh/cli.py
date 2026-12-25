"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from asrh import __version__
from asrh.errors import AsrhError
from asrh.evaluate import load_labels, score_run, show, stress
from asrh.models import Claim, Decision, Eligibility, Source
from asrh.pipeline import Pipeline, RunConfig, replay, saved_protocol
from asrh.proposers import task_packet
from asrh.protocol import load_protocol
from asrh.report import FLAG_HELP, flow, load_packet, write_reports
from asrh.retrieve import parse_fetch
from asrh.review import load_reviews, record
from asrh.screen import screen
from asrh.store import RunStore, new_run_id
from asrh.verify import check_span, occurrences, surrounding, warning_flags

DEFAULT_PROTOCOL = Path("protocols/sustained_attention.json")
DEMO_SOURCES = {
    "DEMO-01": "Both regions were measured.",
    "DEMO-02": "No improvement was observed.",
}
DEMO_CASES = [
    ("DEMO-01", "Both regions were measured.", "Both regions were measured."),
    ("DEMO-02", "Attention improved.", "No improvement was observed."),
    ("DEMO-99", "Both regions were measured.", "Both regions were measured."),
    ("DEMO-01", "Activity doubled.", "Activity doubled."),
    ("DEMO-01", "Both regions were measured.", ""),
]


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = _parser().parse_args(argv)
    try:
        code: int = args.handler(args)
        return code
    except AsrhError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="asrh", description="Traceable claims, human approval.")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--runs", type=Path, default=Path("runs"), help="folder for run records")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, handler: Any, text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(handler=handler)
        return p

    add("demo", _demo, "show the five smallest evidence checks")

    p = add("run", _run, "build a draft packet from saved records, or resume one")
    p.add_argument("--protocol", type=Path, default=DEFAULT_PROTOCOL)
    p.add_argument("--records", type=Path, default=Path("fixtures/dev"))
    p.add_argument("--proposer", action="append", metavar="NAME",
                   help="rule, pair, faulty or file:FOLDER; repeat to use several")
    p.add_argument("--faults", default="", help="service faults to act out, e.g. 429:3,timeout")
    p.add_argument("--include-unclear", action="store_true")
    p.add_argument("--run-id", help="name a new run, or resume an existing one")

    p = add("tasks", _tasks, "write one task file per eligible record for a file proposer")
    p.add_argument("--protocol", type=Path, default=DEFAULT_PROTOCOL)
    p.add_argument("--records", type=Path, default=Path("fixtures/dev"))
    p.add_argument("--out", type=Path, required=True)

    for name, handler, text in (
        ("status", _status, "show the flow counts of a run"),
        ("review", _review, "read claims in context and decide, one at a time"),
        ("report", _report, "check the run and write report.md and report.html again"),
        ("replay", _replay, "recompute decisions from saved inputs and compare"),
        ("trace", _trace, "print the event trace of a run"),
    ):
        add(name, handler, text).add_argument("run_id")

    p = add("evaluate", _evaluate, "score a run against labels")
    p.add_argument("run_id")
    p.add_argument("--labels", type=Path, required=True)
    p.add_argument("--json", action="store_true")

    p = add("stress", _stress, "attack the checks with known errors and count what is caught")
    p.add_argument("--protocol", type=Path, default=DEFAULT_PROTOCOL)
    p.add_argument("--records", type=Path, default=Path("fixtures/dev"))
    p.add_argument("--json", action="store_true")
    return parser


def _demo(args: argparse.Namespace) -> int:
    for number, (source_id, claim, quote) in enumerate(DEMO_CASES, 1):
        r = check_span(DEMO_SOURCES, source_id, quote)
        where = f" [{r.start},{r.end})" if r.start is not None else ""
        print(f"C{number} {source_id} {r.status} {r.reason}{where}")
        print(f"   claim: {claim} | quote: {quote or '(blank)'}")
        for flag in warning_flags(claim, quote) if r.start is not None else []:
            print(f"   warning: {FLAG_HELP[flag]}")
    print("REVIEW means a person must still decide. Nothing here was accepted.")
    return 0


def _run(args: argparse.Namespace) -> int:
    config = RunConfig(
        protocol=load_protocol(args.protocol),
        records=args.records,
        proposers=tuple(dict.fromkeys(args.proposer or ["rule"])),
        faults=tuple(f for f in args.faults.split(",") if f),
        include_unclear=args.include_unclear,
    )
    store = RunStore(args.runs, args.run_id or new_run_id())
    status = Pipeline(store, config).run()
    print(f"run {store.run_id}: {status}")
    _print_flow(store)
    print(f"packet: {store.path / 'report.html'}")
    return 0


def _tasks(args: argparse.Namespace) -> int:
    protocol = load_protocol(args.protocol)
    sources = parse_fetch((args.records / "efetch.xml").read_bytes(), "")
    args.out.mkdir(parents=True, exist_ok=True)
    count = 0
    for source in sources:
        if screen(source, protocol).decision == Eligibility.INCLUDE.value:
            target = args.out / f"{source.pmid}.task.json"
            target.write_text(
                json.dumps(task_packet(source, protocol), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            count += 1
    print(f"{count} task files in {args.out}. Put answers beside them, then run with "
          f"--proposer file:{args.out.as_posix()}")
    return 0


def _print_flow(store: RunStore) -> None:
    for name, count in flow(load_packet(store)):
        print(f"  {name:<28}{count:>4}")


def _status(args: argparse.Namespace) -> int:
    store = RunStore(args.runs, args.run_id)
    packet = load_packet(store)
    print(f"{packet.label} · {packet.manifest['status']} · {packet.history} ledger entries")
    _print_flow(store)
    return 0


def _review(args: argparse.Namespace) -> int:
    if not sys.stdin.isatty():
        print("review needs a person at a terminal; piped input is refused", file=sys.stderr)
        return 2
    store = RunStore(args.runs, args.run_id)
    packet = load_packet(store)
    queue = packet.undecided + packet.held
    if not queue:
        print("Nothing is waiting.")
        return 0
    reviewer = input("Your name for the ledger: ").strip()
    for number, claim in enumerate(queue, 1):
        _show_claim(claim, packet.sources.get(claim.source_id), number, len(queue))
        choice = input("[a]ccept  [r]eject  [u]ncertain  [s]kip  [q]uit: ").strip().lower()[:1]
        if choice == "q":
            break
        decision = {"a": Decision.ACCEPT, "r": Decision.REJECT, "u": Decision.UNCERTAIN}.get(choice)
        if decision is None:
            continue
        start = None
        if claim.reason == "ambiguous_span" and decision is Decision.ACCEPT:
            start = int(input("Start offset of the occurrence you mean: "))
        try:
            entry = record(store, claim.claim_id, decision, reviewer, input("Reason: "), start)
            print(f"saved {entry.review_id}")
        except AsrhError as exc:
            print(f"not saved: {exc}")
    write_reports(store)
    return 0


def _show_claim(claim: Claim, source: Source | None, number: int, total: int) -> None:
    print(f"\n--- {number} of {total}: {claim.claim_id} · {claim.status} {claim.reason}")
    print(f"source:  {claim.source_id} {source.title if source else ''}")
    print(f"claim:   {claim.claim}")
    print(f"quote:   {claim.quote}")
    if source and claim.start is not None and claim.end is not None:
        print(f"context: {surrounding(source.text, claim.start, claim.end)}")
    if source and claim.reason == "ambiguous_span":
        for start in occurrences(source.text, claim.quote):
            before = source.text[max(0, start - 40) : start].replace("\n", " ")
            print(f"repeat:  offset {start}, after \"{before}\"")
    for flag in claim.flags:
        print(f"warning: {FLAG_HELP[flag]}")


def _report(args: argparse.Namespace) -> int:
    store = RunStore(args.runs, args.run_id)
    packet = write_reports(store)
    print(f"{packet.label}: {store.path / 'report.md'} and {store.path / 'report.html'}")
    return 0


def _replay(args: argparse.Namespace) -> int:
    differences = replay(RunStore(args.runs, args.run_id))
    print("\n".join(differences) if differences else "MATCH: every decision reproduced")
    return 1 if differences else 0


def _trace(args: argparse.Namespace) -> int:
    for row in RunStore(args.runs, args.run_id).read_dicts("events.jsonl"):
        details = " ".join(f"{k}={v}" for k, v in row.items() if k not in ("at", "event"))
        print(f"{row['at']}  {row['event']:<18}{details}")
    return 0


def _evaluate(args: argparse.Namespace) -> int:
    store = RunStore(args.runs, args.run_id)
    reviews = load_reviews(store)
    result = score_run(store, load_labels(args.labels))
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    print(f"screening agreement   {show(result['screening'])}")
    for name, m in result["methods"].items():
        print(f"{name}")
        print(f"  findings recovered  {show(m['recovered'])}")
        print(f"  claims on a label   {show(m['matched_claims'])}")
        print(f"  on hold             {m['held']}")
    print(f"source integrity      {show(result['source_integrity'])}")
    print(f"ledger entries        {len(reviews)}; protocol {saved_protocol(store).version}")
    return 0


def _stress(args: argparse.Namespace) -> int:
    protocol = load_protocol(args.protocol)
    sources = parse_fetch((args.records / "efetch.xml").read_bytes(), "")
    result = stress(sources, load_labels(args.records / "labels.json"), protocol)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print("Literal gate: bad evidence stopped")
    for name, r in result["gate"].items():
        print(f"  {name:<24}{show(r)}")
    print(f"  authentic quotes passed {show(result['authentic_quotes_passed'])}")
    print("Meaning warnings: unfaithful claims flagged")
    for name, r in result["meaning"].items():
        print(f"  {name:<24}{r['hits']}/{r['total']}")
    print(f"  overall                 {show(result['meaning_overall'])}")
    print(f"  false alarms            {show(result['false_alarms'])}")
    for m in result["missed"]:
        print(f"  missed {m['source_id']} ({m['error']}): {m['claim']}")
    return 0
