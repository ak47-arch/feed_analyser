"""Row -> state for the distillation pass.

The raw store is read-only: this module only *derives* a compact state dict
from a stored capture row. It normalises the two historical link shapes
(plain url string / ``{url, text}`` dict), excludes the development
smoke-test row via an explicit constant, and flags empty-text rows as
minimal state.
"""

from __future__ import annotations

from urllib.parse import urlparse

# The capture-endpoint smoke-test row written during development carries a
# fake snowflake id and the store's only dict-form link to example.com.
# Excluded explicitly (never inferred) so it never receives labels.
FIXTURE_HOSTS = frozenset({"example.com", "www.example.com"})


def normalize_links(links) -> list[str]:
    """Return a de-duplicated, order-preserving list of url strings.

    Accepts the store's two link shapes: a plain url string and the older
    ``{"url": ..., "text": ...}`` dict. Dicts flatten to their url; anything
    else is stringified. Blank/None entries are dropped.
    """
    if links is None:
        return []
    if not isinstance(links, list):
        links = [links]
    out: list[str] = []
    seen: set[str] = set()
    for entry in links:
        url = entry.get("url") if isinstance(entry, dict) else entry
        if not url:
            continue
        url = str(url).strip()
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _host(value) -> str:
    return (urlparse(str(value or "")).hostname or "").lower()


def is_fixture(row) -> bool:
    """True for the development smoke-test row.

    Either its links include a fixture host (the dict-form example.com link),
    or its own ``tweet_url`` is on a fixture host.
    """
    if any(_host(entry.get("url") if isinstance(entry, dict) else entry) in FIXTURE_HOSTS
           for entry in (row.get("links") or [])):
        return True
    return _host(row.get("tweet_url")) in FIXTURE_HOSTS


def build_state(row) -> dict | None:
    """Build the state dict Jev reasons over from a raw capture row.

    Returns ``None`` for fixture rows (the caller skips them). Empty-text rows
    get minimal state — author + links only — flagged ``state_quality``
    ``"minimal"``; text-bearing rows are ``"full"``.
    """
    if is_fixture(row):
        return None
    text = (row.get("tweet_text") or "").strip()
    links = normalize_links(row.get("links"))
    state = {
        "url": row.get("tweet_url", ""),
        "author": row.get("author", ""),
        "links": links,
    }
    if text:
        state["text"] = text
        state["state_quality"] = "full"
        captured = row.get("captured_at")
        if captured:
            state["captured_at"] = captured
        notes = (row.get("notes") or "").strip()
        if notes:
            state["notes"] = notes
    else:
        state["state_quality"] = "minimal"
    return state
