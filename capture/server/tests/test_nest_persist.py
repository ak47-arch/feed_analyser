"""API tests for nest-ref persist and sticky merge on the live write paths.

G1 PRD-2 stories: US3 (server persist), US4 (revisit enrich merge), US5
(creators API stays usable). Hermetic: a temp CAPTURE_DATA dir, no network and
no live X.

Run from capture/server/:
    python -m pytest tests/test_nest_persist.py -q
"""

import json

import pytest
from fastapi.testclient import TestClient

import server as server_mod
from server import app

client = TestClient(app)

ROOT = "https://x.com/alice/status/1001"
QUOTE_A = "https://x.com/bob/status/2002"
QUOTE_B = "https://x.com/dave/status/4004"


@pytest.fixture
def data_file(tmp_path, monkeypatch):
    out = tmp_path / "artefacts.jsonl"
    monkeypatch.setattr(server_mod, "data_path", lambda: out)
    monkeypatch.setattr(server_mod, "reindex_best_effort", lambda: None)
    return out


def _read(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().split("\n") if line.strip()]


def _nest(url, **extra):
    return {"tweet_url": url, "nests": [], "children": [], **extra}


# --- US3: accept and store nest refs --------------------------------------


def test_capture_stores_nest_ref_with_body_and_author(data_file):
    payload = {
        "tweet_url": ROOT,
        "author": "@alice",
        "tweet_text": "Outer tweet text",
        "links": ["https://github.com/owner/repo"],
        "nests": [_nest(QUOTE_A, author="@bob", tweet_text="Quoted body")],
        "children": [],
    }
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 200
    row = _read(data_file)[0]
    assert row["nests"][0]["tweet_url"] == QUOTE_A
    assert row["nests"][0]["tweet_text"] == "Quoted body"
    assert row["nests"][0]["author"] == "@bob"
    # The quote status URL is not duplicated into links.
    assert QUOTE_A not in row["links"]


def test_capture_accepts_incomplete_nest(data_file):
    # A nest ref without a body is legal; the server never invents a body.
    payload = {"tweet_url": ROOT, "nests": [{"tweet_url": QUOTE_A}], "children": []}
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 200
    row = _read(data_file)[0]
    assert row["nests"][0]["tweet_url"] == QUOTE_A
    assert "tweet_text" not in row["nests"][0]


def test_capture_rejects_nest_without_status_identity(data_file):
    payload = {"tweet_url": ROOT, "nests": [{"author": "@bob"}], "children": []}
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 400
    assert _read(data_file) == []


def test_capture_rejects_quote_status_url_only_in_links(data_file):
    payload = {"tweet_url": ROOT, "links": [QUOTE_A], "children": []}
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 400
    assert "nest" in resp.json()["error"]


def test_capture_allows_non_status_anchor_like_before(data_file):
    # The permissive anchor is preserved: a non-status tweet_url is still
    # storable (existing decode-failure contract).
    resp = client.post("/api/capture", json={"tweet_url": "https://example.com/not-a-status"})
    assert resp.status_code == 200
    assert _read(data_file)[0]["captured_at"] is None


def test_capture_rejects_non_status_curated_child(data_file):
    # The permissive root anchor must not relax curated-child identity: a child
    # with a non-status tweet_url is rejected even under a legacy root.
    payload = {
        "tweet_url": "https://example.com/not-a-status",
        "children": [{"tweet_url": "https://example.com/not-a-status-child"}],
    }
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 400
    assert "status identity" in resp.json()["error"]
    assert _read(data_file) == []


# --- US3/US4: upsert merges nests, keeps sticky fields --------------------


def test_capture_revisit_merges_nests_without_clobbering_sticky(data_file):
    first = {
        "tweet_url": ROOT,
        "author": "@alice",
        "tweet_text": "Outer text",
        "notes": "keep me",
        "agent": {"sessionId": "s1", "sessionFile": "sessions/s1/session.jsonl"},
        "children": [{"tweet_url": "https://x.com/carol/status/3003", "children": []}],
        "nests": [{"tweet_url": QUOTE_A}],  # incomplete on the first pass
        "links": [],
    }
    assert client.post("/api/capture", json=first).status_code == 200

    # Revisit: the quote body is now known and a second nest appears. No notes.
    revisit = {
        "tweet_url": ROOT,
        "author": "@alice",
        "tweet_text": "Outer text",
        "nests": [
            _nest(QUOTE_A, author="@bob", tweet_text="Now known body"),
            _nest(QUOTE_B, author="@dave"),
        ],
        "links": [],
    }
    resp = client.post("/api/capture", json=revisit)
    assert resp.status_code == 200
    assert resp.json()["status"] == "merged"

    rows = _read(data_file)
    assert len(rows) == 1  # one artefact per status id
    row = rows[0]
    assert row["notes"] == "keep me"  # sticky
    assert row["agent"] == first["agent"]  # sticky
    assert row["children"] == first["children"]  # curated tree sticky
    nest_by_id = {n["tweet_url"]: n for n in row["nests"]}
    assert set(nest_by_id) == {QUOTE_A, QUOTE_B}  # prior kept, new appended
    assert nest_by_id[QUOTE_A]["tweet_text"] == "Now known body"  # missing filled
    assert nest_by_id[QUOTE_A]["author"] == "@bob"


def test_capture_revisit_with_fresh_defaults_keeps_sticky_fields(data_file):
    # B2: the Capture Save client always sends notes/children, and a fresh
    # scrape defaults both to empty. A failed or partial stored lookup must
    # not let those defaults erase stored notes, agent, or curated children.
    first = {
        "tweet_url": ROOT,
        "author": "@alice",
        "tweet_text": "Outer text",
        "notes": "keep me",
        "agent": {"sessionId": "s1", "sessionFile": "sessions/s1/session.jsonl"},
        "children": [{"tweet_url": "https://x.com/carol/status/3003", "children": []}],
        "nests": [{"tweet_url": QUOTE_A}],  # incomplete on the first pass
        "links": [],
    }
    assert client.post("/api/capture", json=first).status_code == 200

    # Fresh-extract revisit: notes/children are present but at their defaults;
    # no agent. Only the nest data is enriched.
    revisit = {
        "tweet_url": ROOT,
        "author": "@alice",
        "tweet_text": "Outer text",
        "notes": "",
        "children": [],
        "nests": [_nest(QUOTE_A, tweet_text="Now known body")],
        "links": [],
    }
    resp = client.post("/api/capture", json=revisit)
    assert resp.status_code == 200
    assert resp.json()["status"] == "merged"
    row = _read(data_file)[0]
    assert row["notes"] == "keep me"  # empty default must not erase
    assert row["agent"] == first["agent"]  # sticky
    assert row["children"] == first["children"]  # curated tree sticky
    assert row["nests"][0]["tweet_text"] == "Now known body"  # enrich still lands


def test_capture_explicit_clear_writes_empty_sticky_fields(data_file):
    # B1: an untouched fresh-extract default preserves stored fields, but a
    # deliberate user clear (the panel names the field in `sticky_explicit`)
    # must write the empty value. Otherwise a note could never be cleared.
    first = {
        "tweet_url": ROOT,
        "author": "@alice",
        "notes": "clear me",
        "agent": {"sessionId": "s1", "sessionFile": "sessions/s1/session.jsonl"},
        "children": [{"tweet_url": "https://x.com/carol/status/3003", "children": []}],
        "links": [],
    }
    assert client.post("/api/capture", json=first).status_code == 200

    clear = {
        "tweet_url": ROOT,
        "author": "@alice",
        "notes": "",
        "children": [],
        "sticky_explicit": ["notes", "children"],
        "children_complete": True,  # successful stored lookup -> trusted clear
        "links": [],
    }
    resp = client.post("/api/capture", json=clear)
    assert resp.status_code == 200
    assert resp.json()["status"] == "merged"
    row = _read(data_file)[0]
    assert row["notes"] == ""  # deliberate clear persisted
    assert row["children"] == []  # all curated children removed
    assert row["agent"] == first["agent"]  # not named -> still sticky
    # The request-only hint is never stored as node data.
    assert "sticky_explicit" not in row


def test_capture_incomplete_lookup_does_not_clear_children(data_file):
    # B1 (this round): if the stored-capture lookup fails, the panel has an
    # incomplete child tree. Adding then removing a current-session child sends
    # an empty list with the explicit marker; the server must still preserve
    # the stored curated children.
    child_a = {"tweet_url": "https://x.com/carol/status/3003", "children": []}
    client.post("/api/capture", json={"tweet_url": ROOT, "children": [child_a], "links": []})
    resp = client.post(
        "/api/capture",
        json={
            "tweet_url": ROOT,
            "children": [],
            "sticky_explicit": ["children"],
            "children_complete": False,  # failed/never-completed stored lookup
            "links": [],
        },
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "merged"
    assert _read(data_file)[0]["children"] == [child_a]


def test_capture_revisit_adding_child_keeps_stored_children(data_file):
    # B1 (this round): a revisit's live content tree holds only the comments
    # added in that page session. Curated children are sticky, so adding child
    # B must not drop stored child A. (The client also re-merges the stored
    # children; this pins the server contract as the backstop.)
    child_a = {"tweet_url": "https://x.com/carol/status/3003", "author": "@carol", "children": []}
    child_b = {"tweet_url": "https://x.com/dave/status/4004", "author": "@dave", "children": []}
    first = {"tweet_url": ROOT, "author": "@alice", "children": [child_a], "links": []}
    assert client.post("/api/capture", json=first).status_code == 200

    revisit = {
        "tweet_url": ROOT,
        "author": "@alice",
        "children": [child_b],  # current-session tree only
        "sticky_explicit": ["children"],
        "links": [],
    }
    resp = client.post("/api/capture", json=revisit)
    assert resp.status_code == 200
    assert resp.json()["status"] == "merged"
    children = _read(data_file)[0]["children"]
    assert [c["tweet_url"] for c in children] == [child_a["tweet_url"], child_b["tweet_url"]]


def test_capture_revisit_nonempty_edit_still_wins(data_file):
    # Boundary: the B2 no-clobber rule only guards *default* values. A real
    # user edit (non-empty notes) is still authoritative on a capture merge.
    client.post("/api/capture", json={"tweet_url": ROOT, "notes": "old", "children": [], "links": []})
    resp = client.post("/api/capture", json={"tweet_url": ROOT, "notes": "new", "children": [], "links": []})
    assert resp.status_code == 200
    assert _read(data_file)[0]["notes"] == "new"


def test_capture_revisit_never_replaces_known_nest_body(data_file):
    client.post(
        "/api/capture",
        json={"tweet_url": ROOT, "nests": [_nest(QUOTE_A, tweet_text="stored body")], "children": []},
    )
    client.post(
        "/api/capture",
        json={"tweet_url": ROOT, "nests": [_nest(QUOTE_A, tweet_text="replacement")], "children": []},
    )
    row = _read(data_file)[0]
    assert len(row["nests"]) == 1
    assert row["nests"][0]["tweet_text"] == "stored body"


# --- US3: ingest stores and merges nests ----------------------------------


def test_ingest_stores_and_merges_nests(data_file):
    resp = client.post(
        "/api/ingest",
        json={"items": [{"tweet_url": ROOT, "nests": [_nest(QUOTE_A)]}], "provenance": "repost"},
    )
    assert resp.json() == {"saved": 1, "updated": 0, "skipped": 0}
    assert _read(data_file)[0]["nests"][0]["tweet_url"] == QUOTE_A

    resp = client.post(
        "/api/ingest",
        json={"items": [{"tweet_url": ROOT, "nests": [_nest(QUOTE_B)]}], "provenance": "repost"},
    )
    assert resp.json() == {"saved": 0, "updated": 1, "skipped": 0}
    ids = [n["tweet_url"] for n in _read(data_file)[0]["nests"]]
    assert ids == [QUOTE_A, QUOTE_B]  # prior ref kept


# --- US5: creators API stays usable after a nest write --------------------


def test_creators_lists_author_after_nest_write(data_file):
    client.post(
        "/api/capture",
        json={
            "tweet_url": ROOT,
            "author": "@alice",
            "nests": [_nest(QUOTE_A, author="@bob")],
            "children": [],
        },
    )
    body = client.get("/api/creators").json()
    assert "alice" in {c["id"] for c in body["creators"]}
