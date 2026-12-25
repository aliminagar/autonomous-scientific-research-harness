"""Record collection: search, fetch, parse, reconcile. This prototype opens no connection.

Requests go to an injected transport. The only one shipped here reads saved files in the
PubMed E-utilities formats and can act out a failing service, so pacing, retries and
deferral run for real while the network stays untouched.
"""

from __future__ import annotations

import email.utils
import json
import random
import time
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from asrh.canonical import canonical_text, sha256_text
from asrh.errors import DeferredError, RetrievalError
from asrh.models import Source
from asrh.protocol import Protocol as ResearchProtocol

PARSER_VERSION = "efetch-xml/1.0"
RETRY_DELAYS = (2.0, 4.0)
MAX_WAIT = 30.0
RIGHTS_NOTE = "Abstract text may be under copyright. Keep private unless reuse is permitted."


@dataclass(frozen=True, slots=True)
class Response:
    status: int
    headers: dict[str, str]
    body: bytes


class Transport(Protocol):
    def __call__(self, endpoint: str, params: dict[str, str], timeout: float) -> Response: ...


def fixture_transport(folder: Path, faults: Iterable[str] = ()) -> Transport:
    """Serve saved esearch.json and efetch.xml, after acting out any scripted faults.

    A fault is ``timeout``, an HTTP status such as ``503``, or a status with a server delay
    such as ``429:7``.
    """
    pending = list(faults)

    def send(endpoint: str, params: dict[str, str], timeout: float) -> Response:
        if pending:
            fault = pending.pop(0)
            if fault == "timeout":
                raise TimeoutError
            status, _, delay = fault.partition(":")
            return Response(int(status), {"retry-after": delay} if delay else {}, b"")
        name = "esearch.json" if endpoint.startswith("esearch") else "efetch.xml"
        return Response(200, {}, (folder / name).read_bytes())

    return send


class RecordClient:
    """At most one request per second, two retries, finite timeout."""

    def __init__(
        self,
        transport: Transport,
        *,
        timeout: float = 20.0,
        min_interval: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._transport = transport
        self._timeout = timeout
        self._interval = min_interval
        self._sleep = sleep
        self._clock = clock
        self._jitter = jitter
        self._last: float | None = None
        self.requests = 0
        self.retries: list[str] = []

    def search(self, protocol: ResearchProtocol) -> bytes:
        return self._send(
            "esearch.fcgi",
            {
                "db": "pubmed",
                "retmode": "json",
                "retmax": str(protocol.max_records),
                "sort": protocol.sort,
                "term": protocol.full_query,
            },
        )

    def fetch(self, pmids: list[str]) -> bytes:
        return self._send(
            "efetch.fcgi", {"db": "pubmed", "retmode": "xml", "id": ",".join(pmids)}
        )

    def _send(self, endpoint: str, params: dict[str, str]) -> bytes:
        params = {**params, "tool": "asrh"}
        problem = ""
        for attempt in range(len(RETRY_DELAYS) + 1):
            self._pace()
            wait = 0.0
            try:
                self.requests += 1
                reply = self._transport(endpoint, params, self._timeout)
            except (TimeoutError, ConnectionError) as exc:
                problem = f"{endpoint}: {type(exc).__name__}"
            else:
                if reply.status == 200:
                    return reply.body
                problem = f"{endpoint}: HTTP {reply.status}"
                if reply.status != 429 and reply.status < 500:
                    raise RetrievalError(f"{problem} is permanent; not retried")
                wait = _retry_after(reply.headers.get("retry-after"))
            if wait > MAX_WAIT:
                raise DeferredError(wait)
            if attempt < len(RETRY_DELAYS):
                self.retries.append(problem)
                self._sleep(max(wait, RETRY_DELAYS[attempt] + self._jitter()))
        raise RetrievalError(f"{problem} after {len(RETRY_DELAYS) + 1} attempts")

    def _pace(self) -> None:
        now = self._clock()
        if self._last is not None and now - self._last < self._interval:
            self._sleep(self._interval - (now - self._last))
        self._last = self._clock()


def _retry_after(value: str | None) -> float:
    if not value:
        return 0.0
    if value.strip().isdigit():
        return float(value)
    try:
        return max(0.0, email.utils.parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError):
        return 0.0


@dataclass(frozen=True, slots=True)
class SearchResult:
    total: int
    ids: list[str]
    translation: str


def parse_search(body: bytes) -> SearchResult:
    try:
        result = json.loads(body)["esearchresult"]
        if "ERROR" in result:
            raise RetrievalError("esearch returned an error in its body")
        ids = [str(i) for i in result["idlist"]]
        if not all(i.isdigit() for i in ids):
            raise ValueError("non-numeric PMID")
        return SearchResult(int(result["count"]), ids, str(result.get("querytranslation", "")))
    except (KeyError, TypeError, ValueError, UnicodeDecodeError) as exc:
        raise RetrievalError(f"esearch response has an unexpected shape: {exc}") from exc


def parse_fetch(body: bytes, retrieved_at: str) -> list[Source]:
    """Parse EFetch XML. Records without abstracts keep an empty text; nothing is invented."""
    if b"<!ENTITY" in body:
        raise RetrievalError("efetch XML declares entities; refused")
    try:
        root = ET.fromstring(body)  # noqa: S314 - entity declarations refused above
    except ET.ParseError as exc:
        raise RetrievalError(f"efetch returned malformed XML: {exc}") from exc
    return [_source(node, retrieved_at) for node in root.iter("PubmedArticle")]


def _flat(node: ET.Element | None) -> str:
    return canonical_text(" ".join("".join(node.itertext()).split())) if node is not None else ""


def _source(node: ET.Element, retrieved_at: str) -> Source:
    pmid = _flat(node.find("MedlineCitation/PMID"))
    if not pmid.isdigit():
        raise RetrievalError("efetch returned an article with no PMID")
    sections = []
    for part in node.findall("MedlineCitation/Article/Abstract/AbstractText"):
        body = _flat(part)
        label = " ".join(part.get("Label", "").upper().split())
        if body:
            sections.append(f"{label}: {body}" if label else body)
    text = canonical_text("\n".join(sections))
    doi = next(
        (
            _flat(e).lower()
            for e in node.findall("PubmedData/ArticleIdList/ArticleId")
            if e.get("IdType") == "doi"
        ),
        None,
    )
    article = "MedlineCitation/Article"
    date = _flat(node.find(f"{article}/Journal/JournalIssue/PubDate/Year"))
    medline = _flat(node.find(f"{article}/Journal/JournalIssue/PubDate/MedlineDate"))
    return Source(
        source_id=f"PMID:{pmid}",
        pmid=pmid,
        doi=doi or None,
        title=_flat(node.find(f"{article}/ArticleTitle")),
        year=(date or medline[:4]) or None,
        publication_types=[
            _flat(e) for e in node.findall(f"{article}/PublicationTypeList/PublicationType")
        ],
        mesh_terms=[
            _flat(e)
            for e in node.findall("MedlineCitation/MeshHeadingList/MeshHeading/DescriptorName")
        ],
        text=text,
        sha256=sha256_text(text),
        retrieved_at=retrieved_at,
        rights_note=RIGHTS_NOTE,
    )


def reconcile(ordered_ids: list[str], fetched: list[Source]) -> tuple[list[Source], dict[str, Any]]:
    """Account for every requested identifier and keep the search order."""
    unique = list(dict.fromkeys(ordered_ids))
    by_pmid: dict[str, Source] = {}
    for source in fetched:
        by_pmid.setdefault(source.pmid, source)
    kept = [by_pmid[p] for p in unique if p in by_pmid]
    dois = Counter(s.doi for s in kept if s.doi)
    summary: dict[str, Any] = {
        "ordered_ids": ordered_ids,
        "listed": len(ordered_ids),
        "duplicates_in_list": len(ordered_ids) - len(unique),
        "requested": len(unique),
        "retrieved": len(kept),
        "missing": [p for p in unique if p not in by_pmid],
        "unexpected": sorted(set(by_pmid) - set(unique)),
        "repeated_in_response": len(fetched) - len(by_pmid),
        "without_abstract": [s.pmid for s in kept if not s.text],
        "doi_collisions": {
            doi: [s.pmid for s in kept if s.doi == doi] for doi, n in dois.items() if n > 1
        },
    }
    summary["balanced"] = summary["retrieved"] + len(summary["missing"]) == summary["requested"]
    return kept, summary
