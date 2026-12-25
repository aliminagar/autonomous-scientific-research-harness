"""Run directories: atomic files, append-only ledgers, stage markers, one writer at a time."""

from __future__ import annotations

import json
import os
import re
import secrets
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asrh import SCHEMA_VERSION
from asrh.canonical import canonical_json, sha256_bytes, sha256_json
from asrh.errors import IntegrityError, LockedError
from asrh.models import Row

_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_run_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)


class RunStore:
    def __init__(self, root: Path, run_id: str) -> None:
        if not _RUN_ID.match(run_id):
            raise ValueError("run ID may use letters, digits, dot, dash and underscore only")
        self.run_id = run_id
        self.path = root / run_id

    # -- files ---------------------------------------------------------------

    def exists(self, name: str) -> bool:
        return (self.path / name).is_file()

    def read_bytes(self, name: str) -> bytes:
        try:
            return (self.path / name).read_bytes()
        except FileNotFoundError as exc:
            raise IntegrityError(f"{self.run_id}: {name} is missing") from exc

    def write_bytes(self, name: str, data: bytes) -> None:
        """Write beside the target, flush, then swap in, so readers never see half a file."""
        target = self.path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        with temporary.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)

    def write_text(self, name: str, text: str) -> None:
        self.write_bytes(name, text.encode("utf-8"))

    def write_json(self, name: str, value: dict[str, Any]) -> None:
        body = {"schema_version": SCHEMA_VERSION, **value}
        self.write_text(name, json.dumps(body, ensure_ascii=False, indent=2) + "\n")

    def read_json(self, name: str) -> dict[str, Any]:
        try:
            data = json.loads(self.read_bytes(name))
        except ValueError as exc:
            raise IntegrityError(f"{self.run_id}: {name} is not valid JSON") from exc
        if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
            raise IntegrityError(f"{self.run_id}: {name} has an unexpected schema version")
        return data

    def write_rows(self, name: str, rows: Iterable[Row]) -> None:
        self.write_text(name, "".join(canonical_json(r.to_dict()) + "\n" for r in rows))

    def append_row(self, name: str, row: dict[str, Any]) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        with (self.path / name).open("ab") as handle:
            handle.write((canonical_json(row) + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())

    def read_rows[R: Row](self, name: str, kind: type[R]) -> list[R]:
        return [kind.from_dict(d) for d in self.read_dicts(name)]

    def read_dicts(self, name: str) -> list[dict[str, Any]]:
        rows = []
        for number, line in enumerate(self.read_bytes(name).decode("utf-8").split("\n"), 1):
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError as exc:
                raise IntegrityError(f"{self.run_id}: {name} line {number} is damaged") from exc
        return rows

    def file_hash(self, name: str) -> str:
        return sha256_bytes(self.read_bytes(name))

    # -- observability -------------------------------------------------------

    def event(self, kind: str, **details: Any) -> None:
        """Trace line. Callers pass identifiers, counts and reason codes, never source text."""
        self.append_row("events.jsonl", {"at": utc_now(), "event": kind, **details})

    # -- one writer at a time ------------------------------------------------

    @contextmanager
    def lock(self) -> Iterator[None]:
        self.path.mkdir(parents=True, exist_ok=True)
        lock_file = self.path / "run.lock"
        try:
            handle = os.open(lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise LockedError(
                f"{self.run_id} is locked. If no other process is using it, delete {lock_file}"
            ) from exc
        try:
            os.write(handle, f"pid {os.getpid()} at {utc_now()}\n".encode())
            os.close(handle)
            yield
        finally:
            lock_file.unlink(missing_ok=True)

    # -- resumable stages ----------------------------------------------------

    def stage(
        self, name: str, inputs: list[str], settings: Any, work: Callable[[], list[str]]
    ) -> bool:
        """Run ``work`` once per input hash. Returns True if it ran, False if it was reused.

        A finished stage is reused only when its inputs are the same and each output file
        still has the hash recorded for it. Anything else is an error, not a silent redo.
        """
        key = sha256_json([name, {i: self.file_hash(i) for i in inputs}, settings])
        marker = f"stages/{name}.json"
        if self.exists(marker):
            saved = self.read_json(marker)
            if saved["input_hash"] != key:
                raise IntegrityError(f"stage {name}: inputs changed; start a new run")
            self.check_outputs(name)
            self.event("stage_reused", stage=name)
            return False
        self.event("stage_started", stage=name)
        outputs = work()
        self.write_json(
            marker,
            {
                "stage": name,
                "input_hash": key,
                "finished_at": utc_now(),
                "outputs": {o: self.file_hash(o) for o in outputs},
            },
        )
        self.event("stage_finished", stage=name, outputs=len(outputs))
        return True

    def check_outputs(self, stage: str) -> None:
        for name, digest in self.read_json(f"stages/{stage}.json")["outputs"].items():
            if self.file_hash(name) != digest:
                raise IntegrityError(f"stage {stage}: {name} changed after it was saved")

    def check_all(self) -> list[str]:
        """Verify every recorded output. Returns the stages checked."""
        stages = sorted(p.stem for p in (self.path / "stages").glob("*.json"))
        if not stages:
            raise IntegrityError(f"{self.run_id}: no finished stages found")
        for stage in stages:
            self.check_outputs(stage)
        return stages
