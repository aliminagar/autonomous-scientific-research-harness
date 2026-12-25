from __future__ import annotations

import json

import pytest
from conftest import DEV

from asrh.errors import DeferredError, RetrievalError
from asrh.retrieve import (
    RecordClient,
    Response,
    fixture_transport,
    parse_fetch,
    parse_search,
    reconcile,
)


class Clock:
    def __init__(self):
        self.now, self.slept = 0.0, []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def client(replies, clock=None):
    """Each reply is a Response or an exception to raise."""
    clock = clock or Clock()
    queue = list(replies)

    def send(endpoint, params, timeout):
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return RecordClient(send, sleep=clock.sleep, clock=lambda: clock.now, jitter=lambda: 0.5), clock


OK = Response(200, {}, b"ok")


def test_two_retries_after_two_and_four_seconds_plus_jitter():
    c, clock = client([TimeoutError(), Response(503, {}, b""), OK])
    assert c.fetch(["1"]) == b"ok"
    assert clock.slept == [2.5, 4.5]
    assert c.requests == 3


def test_gives_up_after_three_attempts():
    c, _ = client([Response(500, {}, b"")] * 3)
    with pytest.raises(RetrievalError, match="3 attempts"):
        c.fetch(["1"])


def test_permanent_error_is_not_retried():
    c, clock = client([Response(400, {}, b"")])
    with pytest.raises(RetrievalError, match="permanent"):
        c.fetch(["1"])
    assert clock.slept == []


def test_longer_server_delay_wins():
    c, clock = client([Response(429, {"retry-after": "9"}, b""), OK])
    c.fetch(["1"])
    assert clock.slept == [9.0]


def test_very_long_server_delay_defers():
    c, _ = client([Response(429, {"retry-after": "600"}, b"")])
    with pytest.raises(DeferredError):
        c.fetch(["1"])


def test_requests_are_paced_one_second_apart():
    c, clock = client([OK, OK])
    c.fetch(["1"])
    c.fetch(["2"])
    assert clock.slept == [1.0]


def test_scripted_faults_then_saved_file(tmp_path):
    (tmp_path / "esearch.json").write_bytes(b"{}")
    send = fixture_transport(tmp_path, ["429:3", "timeout"])
    assert send("esearch.fcgi", {}, 1).headers == {"retry-after": "3"}
    with pytest.raises(TimeoutError):
        send("esearch.fcgi", {}, 1)
    assert send("esearch.fcgi", {}, 1).body == b"{}"


@pytest.mark.parametrize("body", [b"", b"[]", b'{"esearchresult":{}}',
                                  b'{"esearchresult":{"count":"1","idlist":["x"]}}',
                                  b'{"esearchresult":{"ERROR":"bad"}}'])
def test_malformed_search_is_an_error(body):
    with pytest.raises(RetrievalError):
        parse_search(body)


def test_zero_results_are_valid():
    body = json.dumps({"esearchresult": {"count": "0", "idlist": []}}).encode()
    assert parse_search(body).ids == []


def test_entities_and_broken_xml_are_refused():
    with pytest.raises(RetrievalError, match="entities"):
        parse_fetch(b'<!DOCTYPE a [<!ENTITY x "y">]><a/>', "")
    with pytest.raises(RetrievalError, match="malformed"):
        parse_fetch(b"<a>", "")


def test_labels_inline_markup_and_missing_abstracts():
    xml = b"""<S><PubmedArticle><MedlineCitation><PMID>5</PMID><Article><ArticleTitle>T
      </ArticleTitle><Abstract><AbstractText Label="Results">Power <i>fell</i>
      by 2%.</AbstractText></Abstract></Article></MedlineCitation></PubmedArticle></S>"""
    assert parse_fetch(xml, "")[0].text == "RESULTS: Power fell by 2%."
    empty = [s for s in parse_fetch((DEV / "efetch.xml").read_bytes(), "") if not s.text]
    assert [s.pmid for s in empty] == ["99000008"]


def test_reconcile_accounts_for_everything():
    fetched = parse_fetch((DEV / "efetch.xml").read_bytes(), "")
    one, two = fetched[0], fetched[1]
    kept, summary = reconcile([two.pmid, one.pmid, two.pmid, "777"], [one, two, two, fetched[2]])
    assert [s.pmid for s in kept] == [two.pmid, one.pmid]
    assert summary["duplicates_in_list"] == 1
    assert summary["missing"] == ["777"]
    assert summary["unexpected"] == [fetched[2].pmid]
    assert summary["repeated_in_response"] == 1
    assert summary["balanced"]
