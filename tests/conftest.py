from __future__ import annotations

from pathlib import Path

import pytest

from asrh.canonical import canonical_text, sha256_text
from asrh.models import RunStatus, Source
from asrh.pipeline import Pipeline, RunConfig
from asrh.protocol import Protocol, load_protocol
from asrh.store import RunStore

ROOT = Path(__file__).resolve().parent.parent
DEV = ROOT / "fixtures" / "dev"
HELD_OUT = ROOT / "fixtures" / "held_out"


def make_source(text: str, pmid: str = "1", title: str = "A study", **extra) -> Source:
    text = canonical_text(text)
    values = {
        "source_id": f"PMID:{pmid}", "pmid": pmid, "doi": None, "title": title, "year": "2024",
        "publication_types": ["Journal Article"], "mesh_terms": [], "text": text,
        "sha256": sha256_text(text), "retrieved_at": "", "rights_note": "",
    }
    return Source(**{**values, **extra})


@pytest.fixture(scope="session")
def protocol() -> Protocol:
    return load_protocol(ROOT / "protocols" / "sustained_attention.json")


@pytest.fixture
def run(tmp_path, protocol):
    """Run the pipeline on the development records and return its store."""

    def go(*proposers: str, run_id: str = "r1", records: Path = DEV) -> RunStore:
        store = RunStore(tmp_path, run_id)
        status = Pipeline(store, RunConfig(protocol, records, proposers or ("rule",))).run()
        assert status in (RunStatus.DRAFT_READY, RunStatus.INCOMPLETE)
        return store

    return go
