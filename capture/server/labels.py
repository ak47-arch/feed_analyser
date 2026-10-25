"""Read-only derived-label index for the capture server.

Projects ``capture/server/data/derived/distilled.jsonl`` into the pinned
``labels`` payload (one entry per URL, highest profile version wins) and the
``/api/viz/{summary,timeseries,composition}`` aggregates. The parsed index is
cached in-process and revalidated by the file's mtime on every request; a
missing/unreadable file is "empty mode" (no labels, empty aggregates) rather
than an error.

This module never writes: it reads the derived file and hands the existing
raw-store rows to the summary join. The raw store and derived store are
byte-identical before and after any read here.
"""

from __future__ import annotations

import os
import re
import sys
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

# Server-relative layout: capture/server/labels.py → capture/ is the import
# root for the distil package. No new dependencies — reuse distil.store.
_SERVER_DIR = Path(__file__).resolve().parent
_CAPTURE_DIR = _SERVER_DIR.parent
if str(_CAPTURE_DIR) not in sys.path:
    sys.path.insert(0, str(_CAPTURE_DIR))

from distil.store import composite_view, load_records  # noqa: E402

DEFAULT_DERIVED_PATH = _SERVER_DIR / "data" / "derived" / "distilled.jsonl"
_STATUS_ID_RE = re.compile(r"/status/(\d+)")


def derived_path() -> Path:
    """The derived store file (env override CAPTURE_DERIVED, else beside this
    file under data/derived/)."""
    return Path(os.environ.get("CAPTURE_DERIVED", DEFAULT_DERIVED_PATH))


def _profile_key(record) -> tuple[str, int]:
    """Highest-wins sort key: (profile.id lexicographic, profile.version numeric)."""
    profile = record.get("profile") or {}
    try:
        version = int(profile.get("version"))
    except (TypeError, ValueError):
        version = 0
    return (str(profile.get("id") or ""), version)


def highest_profile(records) -> dict | None:
    """The store's highest (profile.id, profile.version), or None when empty."""
    if not records:
        return None
    best = max(records, key=_profile_key).get("profile") or {}
    return {"id": best.get("id"), "version": best.get("version")}


def _project_answers(merged_answers) -> dict:
    """Pinned label shape: per answer {value, confidence} (noul → null)."""
    answers = {}
    for qid, answer in (merged_answers or {}).items():
        if not isinstance(answer, dict):
            answer = {"value": answer}
        answers[qid] = {
            "value": answer.get("value"),
            "confidence": answer.get("confidence"),
        }
    return answers


def build_labels(records) -> dict[str, dict]:
    """Project derived records into ``url -> labels``.

    For each URL, records from the highest ``(profile.id, profile.version)``
    win; that profile's answers are merged across stages (latest wins) via
    ``distil.store.composite_view``. Unknown answer ids pass through as-is.
    """
    grouped: dict[str, list] = {}
    for record in records:
        url = record.get("url")
        if not url:
            continue
        grouped.setdefault(url, []).append(record)

    labels_by_url = {}
    for url, records_for_url in grouped.items():
        best_key = max(_profile_key(r) for r in records_for_url)
        chosen = [r for r in records_for_url if _profile_key(r) == best_key]
        merged = composite_view(chosen)
        if not merged:
            continue
        entry = merged[0]
        profile = entry.get("profile") or (chosen[0].get("profile") or {})
        labels_by_url[url] = {
            "profile": {"id": profile.get("id"), "version": profile.get("version")},
            "answers": _project_answers(entry.get("answers")),
        }
    return labels_by_url


def _raw_index(rows) -> tuple[dict, dict]:
    """Index raw rows by exact tweet_url and by status id (for the join)."""
    by_url, by_sid = {}, {}
    for row in rows or []:
        url = row.get("tweet_url")
        if not url:
            continue
        by_url.setdefault(str(url), row)
        match = _STATUS_ID_RE.search(str(url))
        if match:
            by_sid.setdefault(match.group(1), row)
    return by_url, by_sid


def _raw_row(url, by_url, by_sid):
    row = by_url.get(str(url))
    if row is not None:
        return row
    match = _STATUS_ID_RE.search(str(url))
    return by_sid.get(match.group(1)) if match else None


def _clamp_bucket(value) -> int:
    return min(max(int(value // 1), 0), 4)


def _week_start(value) -> str | None:
    """ISO date (Monday) of a ``captured_at`` timestamp, or None when absent
    or unparseable. Weeks are the chart's time axis (US1)."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    day = moment.date()
    return (day - timedelta(days=day.weekday())).isoformat()


def _domain_of(labels) -> str:
    """The URL's coarse domain, or ``(unlabelled)`` when it has no label
    (missing labels or a record without a domain answer)."""
    domain = ((labels or {}).get("answers", {}).get("domain") or {}).get("value")
    return str(domain) if domain is not None else "(unlabelled)"


def build_summary(labels_by_url, raw_rows=None) -> dict:
    """Server-side aggregates over the label index (US5 contract).

    - ``domains``: unique URLs per coarse ``domain`` value (including ``other``).
    - ``learning_value_histogram``: buckets floor(value) over URLs with a
      ``learning_value`` answer, always keys "0".."4".
    - ``top``: up to 10 unique URLs with a ``learning_value`` answer, sorted desc
      (ties by raw-store recency, else stable by url); author joined from the
      raw store for display.
    """
    by_url, by_sid = _raw_index(raw_rows)
    domains: dict[str, int] = {}
    histogram = {str(i): 0 for i in range(5)}
    qualifying = []
    for url, labels in labels_by_url.items():
        answers = labels.get("answers") or {}
        domain = (answers.get("domain") or {}).get("value")
        if domain is not None:
            domains[str(domain)] = domains.get(str(domain), 0) + 1
        value = (answers.get("learning_value") or {}).get("value")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            histogram[str(_clamp_bucket(value))] += 1
            qualifying.append((str(url), float(value), domain))

    # Stable multi-pass sort: url asc as the base, then recency desc, then
    # learning_value desc — so ties fall back to recency, then url.
    qualifying.sort(key=lambda t: t[0])
    qualifying.sort(
        key=lambda t: (_raw_row(t[0], by_url, by_sid) or {}).get("captured_at") or "",
        reverse=True,
    )
    qualifying.sort(key=lambda t: t[1], reverse=True)

    top = []
    for url, value, domain in qualifying[:10]:
        row = _raw_row(url, by_url, by_sid) or {}
        top.append({
            "url": url,
            "author": row.get("author", ""),
            "learning_value": value,
            "domain": domain,
        })
    return {"domains": domains, "learning_value_histogram": histogram, "top": top}


def build_timeseries(labels_by_url, raw_rows=None) -> dict:
    """Weekly capture rhythm (US1): captures per ISO week (Monday), stacked by
    the domain of the current label index; URLs with no domain label land in
    ``(unlabelled)``. Weeks run continuously from the first to the last capture
    so the chart has no silent gaps. Pure projection; reads only.
    """
    weekly: dict[str, dict[str, int]] = {}
    for row in raw_rows or []:
        url = row.get("tweet_url")
        if not url:
            continue
        week = _week_start(row.get("captured_at"))
        if week is None:
            continue
        key = _domain_of(labels_by_url.get(str(url)))
        bucket = weekly.setdefault(week, {})
        bucket[key] = bucket.get(key, 0) + 1

    if not weekly:
        return {"interval": "week", "buckets": []}

    buckets = []
    cursor = date.fromisoformat(min(weekly))
    last = date.fromisoformat(max(weekly))
    while cursor <= last:
        week_start = cursor.isoformat()
        domains = weekly.get(week_start, {})
        buckets.append({
            "week_start": week_start,
            "total": sum(domains.values()),
            "domains": dict(domains),
        })
        cursor += timedelta(days=7)
    return {"interval": "week", "buckets": buckets}


# Sub-area answers that count as display sub-areas (US4 whitelist, server-side
# half of the same contract). Anything else is not a sub-area.
SUBAREA_IDS = ("ai_area", "software_area", "research_method")


def build_composition(labels_by_url) -> dict:
    """Domain x form matrix and per-domain sub-area breakdowns (US2).

    Counts unique labelled URLs: each URL with a domain lands in exactly one
    matrix cell, so a matrix row's sum equals that domain's total in
    ``/api/viz/summary``. URLs with a domain but no form answer use the
    ``(unlabelled)`` form key rather than being dropped.
    """
    matrix: dict[str, dict[str, int]] = {}
    subareas: dict[str, dict[str, int]] = {}
    for labels in labels_by_url.values():
        answers = (labels or {}).get("answers") or {}
        domain = (answers.get("domain") or {}).get("value")
        if domain is None:
            continue
        domain = str(domain)
        row = matrix.setdefault(domain, {})
        form = (answers.get("form") or {}).get("value")
        form_key = str(form) if form is not None else "(unlabelled)"
        row[form_key] = row.get(form_key, 0) + 1
        for area_id in SUBAREA_IDS:
            value = (answers.get(area_id) or {}).get("value")
            if value is not None:
                area = subareas.setdefault(domain, {})
                area[str(value)] = area.get(str(value), 0) + 1
    return {"matrix": matrix, "subareas": subareas}


class LabelsIndex:
    """mtime-revalidated, in-process cache over the derived store.

    A single ``stat`` per request decides whether to reparse. Read-only.
    """

    def __init__(self, path):
        self.path = Path(path)
        self._mtime = object()  # sentinel → first request always loads
        self._labels: dict[str, dict] = {}
        self._records: list = []

    def snapshot(self) -> tuple[dict, list]:
        with _LOCK:
            try:
                mtime = self.path.stat().st_mtime
            except OSError:
                mtime = None
            if mtime != self._mtime:
                self._records = load_records(self.path)
                self._labels = build_labels(self._records)
                self._mtime = mtime
            return self._labels, self._records

    def get(self, url):
        return self.snapshot()[0].get(str(url))

    def labels(self) -> dict:
        return self.snapshot()[0]

    def records(self) -> list:
        return self.snapshot()[1]


_LOCK = threading.RLock()
_index: LabelsIndex | None = None


def labels_index() -> LabelsIndex:
    """Process-wide index for the configured derived path, re-created when the
    configured path changes (tests/theming point CAPTURE_DERIVED elsewhere)."""
    global _index
    path = derived_path()
    if _index is None or _index.path != path:
        with _LOCK:
            if _index is None or _index.path != path:
                _index = LabelsIndex(path)
    return _index
