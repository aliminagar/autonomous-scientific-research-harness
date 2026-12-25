"""Typed failures. Each one maps to a recorded stop, never to a silent success."""

from __future__ import annotations


class AsrhError(Exception):
    """Base class for every expected failure."""

    code = "error"


class ProtocolError(AsrhError):
    """The protocol is invalid. Raised before any service call."""

    code = "invalid_protocol"

    def __init__(self, field: str, expected: str) -> None:
        self.field = field
        self.expected = expected
        super().__init__(f"protocol field '{field}': expected {expected}")


class IntegrityError(AsrhError):
    """A saved file no longer matches its recorded hash, schema or chain."""

    code = "integrity_failure"


class RetrievalError(AsrhError):
    """The source service failed permanently or ran out of retries."""

    code = "retrieval_failed"


class DeferredError(AsrhError):
    """The server asked for a longer wait than this process will hold."""

    code = "deferred"

    def __init__(self, retry_after: float) -> None:
        self.retry_after = retry_after
        super().__init__(f"server asked for a {retry_after:.0f} s delay; resume the run later")


class LockedError(AsrhError):
    """Another process holds this run."""

    code = "run_locked"


class ProposerOutputError(AsrhError):
    """A proposer broke the output contract. The response is quarantined."""

    code = "proposer_output_rejected"

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class ReviewError(AsrhError):
    """A review decision broke the ledger rules."""

    code = "review_rejected"
