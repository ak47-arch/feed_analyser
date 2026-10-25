"""Contract tests for the derived-label read surfaces (US1/US5/US6).

Run from capture/server/:
    python -m pytest tests/ -q

Every test points the raw store and derived store at tmp files: the real
stores are never opened for write, and the suite proves the read paths leave
both stores byte-identical.
"""

import hashlib
import json

import pytest
from fastapi.testclient import TestClient

import server as server_mod
from server import app

client = TestClient(app)

URL_A = "https://x.com/alice/status/1001"
URL_B = "https://x.com/bob/status/1002"
URL_C = "https://x.com/carol/status/1003"


def _write_raw(path, rows):
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )
    return path


def _write_derived(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )
    return path


def _noul(value):
    return {"kind": "noul", "escalated": False, "used": "first_pass", "value": value}


def _choice(value, confidence):
    return {"kind": "choice", "escalated": False, "used": "first_pass",
            "value": value, "confidence": confidence}


def _rec(url, answers, profile=("factory", 2), stage="coarse"):
    return {
        "url": url,
        "profile": {"id": profile[0], "version": profile[1], "hash": "h"},
        "stage": stage,
        "questionset": "v2",
        "answers": answers,
    }


@pytest.fixture
def stores(tmp_path, monkeypatch):
    """Point the server raw store and the labels derived store at tmp files."""
    raw = tmp_path / "artefacts.jsonl"
    derived = tmp_path / "derived" / "distilled.jsonl"
    monkeypatch.setattr(server_mod, "data_path", lambda: raw)
    monkeypatch.setenv("CAPTURE_DERIVED", str(derived))
    return raw, derived


def _sha(path):
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- US1: per-post labels -------------------------------------------------

def test_post_with_labels_serves_pinned_shape(stores):
    raw, derived = stores
    _write_raw(raw, [{"tweet_url": URL_A, "author": "@alice", "tweet_text": "t"}])
    _write_derived(derived, [
        _rec(URL_A, {
            "substance": _noul(0.84),
            "form": _choice("tutorial", 0.85),
            "domain": _choice("ai_agents", 0.99),
            "ai_area": _choice("training_finetuning", 0.58),
            "learning_value": _choice(3.03, None),
            "what_it_offers": _choice("to_study", 0.94),
            "reference_worth_fetching": _noul(0.79),
        }),
    ])
    body = client.get("/api/timeline").json()
    item = next(i for i in body["items"] if i["tweet_url"] == URL_A)
    assert item["labels"]["profile"] == {"id": "factory", "version": 2}
    answers = item["labels"]["answers"]
    assert answers["domain"] == {"value": "ai_agents", "confidence": 0.99}
    assert answers["substance"] == {"value": 0.84, "confidence": None}
    assert answers["reference_worth_fetching"] == {"value": 0.79, "confidence": None}
    assert answers["learning_value"]["value"] == 3.03


def test_post_without_labels_serves_no_field(stores):
    raw, derived = stores
    _write_raw(raw, [{"tweet_url": URL_B, "author": "@bob", "tweet_text": "t"}])
    _write_derived(derived, [_rec(URL_A, {"domain": _choice("software", 0.9)})])
    body = client.get("/api/timeline").json()
    item = next(i for i in body["items"] if i["tweet_url"] == URL_B)
    assert "labels" not in item


def test_creator_posts_attach_labels(stores):
    raw, derived = stores
    _write_raw(raw, [{"tweet_url": URL_A, "author": "@alice", "tweet_text": "t"}])
    _write_derived(derived, [_rec(URL_A, {"domain": _choice("ai_agents", 0.9)})])
    body = client.get("/api/creators/alice/posts").json()
    item = next(i for i in body["items"] if i["tweet_url"] == URL_A)
    assert item["labels"]["answers"]["domain"]["value"] == "ai_agents"


def test_search_results_attach_labels(stores, tmp_path, monkeypatch):
    raw, derived = stores
    _write_raw(raw, [{"tweet_url": URL_A, "author": "@alice",
                      "tweet_text": "autonomous agents", "links": []}])
    _write_derived(derived, [_rec(URL_A, {"domain": _choice("ai_agents", 0.9)})])
    monkeypatch.setattr(server_mod, "index_path", lambda: tmp_path / "index.db")
    body = client.get("/search?q=autonomous").json()
    item = body["items"][0]
    assert item["labels"]["answers"]["domain"]["value"] == "ai_agents"


def test_highest_profile_version_wins(stores):
    raw, derived = stores
    _write_raw(raw, [{"tweet_url": URL_A, "author": "@alice", "tweet_text": "t"}])
    _write_derived(derived, [
        _rec(URL_A, {"domain": _choice("software", 0.9)}, profile=("factory", 1)),
        _rec(URL_A, {"domain": _choice("ai_agents", 0.9)}, profile=("factory", 2)),
    ])
    body = client.get("/api/timeline").json()
    item = next(i for i in body["items"] if i["tweet_url"] == URL_A)
    assert item["labels"]["profile"] == {"id": "factory", "version": 2}
    assert item["labels"]["answers"]["domain"]["value"] == "ai_agents"


# --- US5: /api/viz/summary ------------------------------------------------

def test_summary_contract(stores):
    raw, derived = stores
    _write_raw(raw, [
        {"tweet_url": URL_A, "author": "@alice", "tweet_text": "a", "captured_at": "2026-09-01T00:00:00Z"},
        {"tweet_url": URL_B, "author": "@bob", "tweet_text": "b", "captured_at": "2026-09-02T00:00:00Z"},
        {"tweet_url": URL_C, "author": "@carol", "tweet_text": "c", "captured_at": "2026-09-03T00:00:00Z"},
    ])
    _write_derived(derived, [
        _rec(URL_A, {"domain": _choice("ai_agents", 0.9), "learning_value": _choice(3.03, None)}),
        _rec(URL_B, {"domain": _choice("ai_agents", 0.9), "learning_value": _choice(1.47, None)}),
        _rec(URL_C, {"domain": _choice("other", 0.5), "learning_value": _choice(3.9, None)}),
    ])
    body = client.get("/api/viz/summary").json()
    assert body["profile"] == {"id": "factory", "version": 2}
    assert body["total_labelled"] == 3
    assert body["domains"] == {"ai_agents": 2, "other": 1}
    assert body["learning_value_histogram"] == {"0": 0, "1": 1, "2": 0, "3": 2, "4": 0}
    top = body["top"]
    assert [t["url"] for t in top] == [URL_C, URL_A, URL_B]
    assert top[0] == {"url": URL_C, "author": "@carol", "learning_value": 3.9, "domain": "other"}
    assert len(top) <= 10


def test_summary_top_ties_break_by_recency(stores):
    raw, derived = stores
    _write_raw(raw, [
        {"tweet_url": URL_A, "author": "@alice", "tweet_text": "a", "captured_at": "2026-09-01T00:00:00Z"},
        {"tweet_url": URL_B, "author": "@bob", "tweet_text": "b", "captured_at": "2026-09-05T00:00:00Z"},
    ])
    _write_derived(derived, [
        _rec(URL_A, {"domain": _choice("ai_agents", 0.9), "learning_value": _choice(3.0, None)}),
        _rec(URL_B, {"domain": _choice("ai_agents", 0.9), "learning_value": _choice(3.0, None)}),
    ])
    body = client.get("/api/viz/summary").json()
    assert [t["url"] for t in body["top"]] == [URL_B, URL_A]


def test_summary_histogram_ignores_urls_without_learning_value(stores):
    raw, derived = stores
    _write_raw(raw, [{"tweet_url": URL_A, "author": "@alice", "tweet_text": "a"}])
    _write_derived(derived, [_rec(URL_A, {"domain": _choice("ai_agents", 0.9)})])
    body = client.get("/api/viz/summary").json()
    assert body["total_labelled"] == 1
    assert body["domains"] == {"ai_agents": 1}
    assert body["learning_value_histogram"] == {"0": 0, "1": 0, "2": 0, "3": 0, "4": 0}
    assert body["top"] == []


# --- US1: /api/viz/timeseries --------------------------------------------

def test_timeseries_contract(stores):
    raw, derived = stores
    _write_raw(raw, [
        {"tweet_url": URL_A, "captured_at": "2026-09-01T00:00:00Z"},
        {"tweet_url": URL_B, "captured_at": "2026-09-02T00:00:00Z"},
        {"tweet_url": URL_C, "captured_at": "2026-09-09T00:00:00Z"},
        {"tweet_url": "https://x.com/dave/status/1004", "captured_at": "2026-09-10T00:00:00Z"},
        {"tweet_url": URL_B + "x", "captured_at": None},
    ])
    _write_derived(derived, [
        _rec(URL_A, {"domain": _choice("ai_agents", 0.9)}),
        _rec(URL_B, {"domain": _choice("software", 0.9)}),
        _rec(URL_C, {"domain": _choice("ai_agents", 0.9)}),
    ])
    body = client.get("/api/viz/timeseries").json()
    assert body["interval"] == "week"
    buckets = {b["week_start"]: b for b in body["buckets"]}
    # ISO weeks run continuously from the first to the last capture (Monday).
    assert [b["week_start"] for b in body["buckets"]] == ["2026-08-31", "2026-09-07"]
    assert buckets["2026-08-31"] == {
        "week_start": "2026-08-31", "total": 2,
        "domains": {"ai_agents": 1, "software": 1},
    }
    assert buckets["2026-09-07"] == {
        "week_start": "2026-09-07", "total": 2,
        "domains": {"ai_agents": 1, "(unlabelled)": 1},
    }
    # Totals match an independent count of timestamped rows.
    assert sum(b["total"] for b in body["buckets"]) == 4


def test_timeseries_unlabelled_when_derived_missing(stores):
    raw, _derived = stores
    _write_raw(raw, [
        {"tweet_url": URL_A, "captured_at": "2026-09-01T00:00:00Z"},
        {"tweet_url": URL_B, "captured_at": "2026-09-08T00:00:00Z"},
    ])
    body = client.get("/api/viz/timeseries").json()
    assert [b["domains"] for b in body["buckets"]] == [
        {"(unlabelled)": 1}, {"(unlabelled)": 1},
    ]
    assert body["buckets"][0]["total"] == 1


def test_timeseries_empty_without_captures(stores):
    raw, derived = stores
    _write_raw(raw, [{"tweet_url": URL_A}])
    _write_derived(derived, [_rec(URL_A, {"domain": _choice("ai_agents", 0.9)})])
    assert client.get("/api/viz/timeseries").json() == {"interval": "week", "buckets": []}


# --- US2: /api/viz/composition -------------------------------------------

def test_composition_contract(stores):
    raw, derived = stores
    _write_raw(raw, [{"tweet_url": u} for u in (URL_A, URL_B, URL_C)])
    _write_derived(derived, [
        _rec(URL_A, {"domain": _choice("ai_agents", 0.9), "form": _choice("tutorial", 0.9),
                     "ai_area": _choice("agents_orchestration", 0.8)}),
        _rec(URL_B, {"domain": _choice("ai_agents", 0.9), "form": _choice("opinion", 0.9)}),
        _rec(URL_C, {"domain": _choice("software", 0.9),
                     "software_area": _choice("frontend", 0.8)}),
    ])
    body = client.get("/api/viz/composition").json()
    assert body["matrix"] == {
        "ai_agents": {"tutorial": 1, "opinion": 1},
        "software": {"(unlabelled)": 1},
    }
    assert body["subareas"] == {
        "ai_agents": {"agents_orchestration": 1},
        "software": {"frontend": 1},
    }
    # Matrix row sums equal the summary's domain totals.
    summary = client.get("/api/viz/summary").json()
    for domain, row in body["matrix"].items():
        assert sum(row.values()) == summary["domains"][domain]


def test_composition_empty_when_derived_missing(stores):
    raw, _derived = stores
    _write_raw(raw, [{"tweet_url": URL_A}])
    assert client.get("/api/viz/composition").json() == {"matrix": {}, "subareas": {}}


# --- US6: degradation + read-only invariance ------------------------------

def test_summary_empty_when_derived_missing(stores):
    raw, _derived = stores
    _write_raw(raw, [{"tweet_url": URL_A, "author": "@alice", "tweet_text": "a"}])
    body = client.get("/api/viz/summary").json()
    assert body == {
        "profile": None,
        "total_labelled": 0,
        "domains": {},
        "learning_value_histogram": {"0": 0, "1": 0, "2": 0, "3": 0, "4": 0},
        "top": [],
    }


def test_corrupt_and_unknown_records_are_tolerated(stores):
    raw, derived = stores
    _write_raw(raw, [{"tweet_url": URL_A, "author": "@alice", "tweet_text": "a"}])
    derived.parent.mkdir(parents=True, exist_ok=True)
    derived.write_text(
        "not json at all\n"
        + json.dumps(_rec(URL_A, {"mystery_answer": _noul(0.4)},
                          profile=("unknown-profile", 7))) + "\n",
        encoding="utf-8",
    )
    timeline = client.get("/api/timeline").json()
    item = timeline["items"][0]
    assert item["labels"]["profile"] == {"id": "unknown-profile", "version": 7}
    assert item["labels"]["answers"]["mystery_answer"] == {"value": 0.4, "confidence": None}
    summary = client.get("/api/viz/summary").json()
    assert summary["total_labelled"] == 1
    assert summary["profile"] == {"id": "unknown-profile", "version": 7}


def test_reads_leave_both_stores_byte_identical(stores):
    raw, derived = stores
    _write_raw(raw, [
        {"tweet_url": URL_A, "author": "@alice", "tweet_text": "a", "captured_at": "2026-09-01T00:00:00Z"},
        {"tweet_url": URL_B, "author": "@bob", "tweet_text": "b", "captured_at": "2026-09-02T00:00:00Z"},
    ])
    _write_derived(derived, [
        _rec(URL_A, {"domain": _choice("ai_agents", 0.9), "learning_value": _choice(2.5, None)}),
    ])
    raw_before, derived_before = _sha(raw), _sha(derived)
    client.get("/api/timeline")
    client.get("/api/creators/alice/posts")
    client.get("/api/viz/summary")
    client.get("/api/viz/timeseries")
    client.get("/api/viz/composition")
    assert _sha(raw) == raw_before
    assert _sha(derived) == derived_before
