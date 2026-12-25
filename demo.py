"""Offline source checks. All records are fictional. No scientific approval."""
SOURCES = {
    "DEMO-01": "Both regions were measured.",
    "DEMO-02": "No improvement was observed.",
}
# Each tuple contains a source ID, proposed claim and proposed quotation.
CASES = [
    ("DEMO-01", "Both regions were measured.", "Both regions were measured."),
    ("DEMO-02", "Attention improved.", "No improvement was observed."),
    ("DEMO-99", "Both regions were measured.", "Both regions were measured."),
    ("DEMO-01", "Activity doubled.", "Activity doubled."),
]


def verify(sources, source_id, quote):
    """Check literal text only. Interpretation always requires a reviewer."""
    if source_id not in sources:
        return "HOLD", "unknown_source"
    if not isinstance(quote, str) or not quote.strip():
        return "HOLD", "empty_quote"
    text = sources[source_id]
    start = text.find(quote)
    if start == -1:
        return "HOLD", "quote_missing"
    if text.find(quote, start + 1) != -1:
        return "HOLD", "ambiguous_span"
    return "REVIEW", f"span=[{start},{start + len(quote)})"


if __name__ == "__main__":
    for number, (source_id, claim, quote) in enumerate(CASES, 1):
        status, reason = verify(SOURCES, source_id, quote)
        print(f"C{number} {source_id} {status} {reason}")
        print(f"  Claim: {claim} | Quote: {quote}")
