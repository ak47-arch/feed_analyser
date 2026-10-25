"""Unit tests for the capture server's single POST endpoint.

Run from capture/server/:
    python -m pytest tests/ -q
"""

import json

import pytest
import sqlite3
from fastapi.testclient import TestClient

import index as index_mod
from index import CaptureIndex
import server as server_mod
from server import app

client = TestClient(app)

VALID = {
    "tweet_url": "https://x.com/user/status/123456789",
    "author": "@user",
    "tweet_text": "Example tweet text",
    "links": ["https://github.com/owner/repo", "https://arxiv.org/abs/1234"],
    "parent_url": None,
    "notes": "my own context",
    "children": [],
}

NESTED = {
    "tweet_url": "https://x.com/user/status/123456789",
    "author": "@user",
    "tweet_text": "Root tweet",
    "links": ["https://github.com/owner/repo"],
    "parent_url": None,
    "notes": "",
    "children": [
        {
            "tweet_url": "https://x.com/commenter/status/789",
            "author": "@commenter",
            "tweet_text": "A curated comment",
            "links": ["https://arxiv.org/abs/1234"],
            "parent_url": "https://x.com/user/status/123456789",
            "notes": "",
            "children": [
                {
                    "tweet_url": "https://x.com/reply/status/790",
                    "author": "@reply",
                    "tweet_text": "A curated reply",
                    "links": [],
                    "parent_url": "https://x.com/commenter/status/789",
                    "notes": "",
                    "children": [],
                }
            ],
        }
    ],
}


def _read(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


@pytest.fixture
def data_file(tmp_path, monkeypatch):
    """Point the server's data path at a temp file so endpoint tests don't
    pollute the real artefacts.jsonl."""
    out = tmp_path / "artefacts.jsonl"
    monkeypatch.setattr(server_mod, "data_path", lambda: out)
    return out


def test_valid_artefact_appends_and_returns_200(data_file):
    resp = client.post("/api/capture", json=VALID)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "saved"
    assert "captured_at" in body

    lines = _read(data_file)
    assert len(lines) == 1
    assert lines[0]["tweet_url"] == VALID["tweet_url"]
    assert lines[0]["captured_at"] == body["captured_at"]
    assert lines[0]["author"] == "@user"


def test_nested_tree_preserved_and_returns_200(data_file):
    resp = client.post("/api/capture", json=NESTED)
    assert resp.status_code == 200
    lines = _read(data_file)
    assert len(lines) == 1
    saved = lines[0]
    assert saved["tweet_url"] == NESTED["tweet_url"]
    # nested children preserved, exact structure
    assert len(saved["children"]) == 1
    node = saved["children"][0]
    assert node["tweet_url"] == "https://x.com/commenter/status/789"
    assert node["parent_url"] == NESTED["tweet_url"]
    assert node["links"] == ["https://arxiv.org/abs/1234"]
    # grandchild
    assert len(node["children"]) == 1
    assert node["children"][0]["tweet_url"] == "https://x.com/reply/status/790"
    assert node["children"][0]["parent_url"] == "https://x.com/commenter/status/789"


def test_child_missing_tweet_url_returns_400(data_file):
    bad = dict(NESTED)
    bad["children"] = [{"author": "@x", "tweet_text": "no url"}]
    resp = client.post("/api/capture", json=bad)
    assert resp.status_code == 400
    assert resp.json()["status"] == "error"
    assert _read(data_file) == []


def test_non_list_children_returns_400(data_file):
    bad = dict(NESTED, children="not-a-list")
    resp = client.post("/api/capture", json=bad)
    assert resp.status_code == 400
    assert _read(data_file) == []



def test_missing_tweet_url_returns_400(data_file):
    payload = dict(VALID)
    del payload["tweet_url"]
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 400
    assert resp.json()["status"] == "error"
    assert _read(data_file) == []


def test_empty_tweet_url_returns_400(data_file):
    payload = dict(VALID, tweet_url="")
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 400


def test_empty_tweet_text_is_allowed(data_file):
    # tweet_text is optional; only tweet_url is the anchor
    payload = dict(VALID, tweet_text="")
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 200


def test_invalid_json_returns_400(data_file):
    resp = client.post(
        "/api/capture",
        content="{not json",
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 400


def test_non_object_payload_returns_400(data_file):
    resp = client.post("/api/capture", json=["a", "b"])
    assert resp.status_code == 400


def test_multiple_captures_merge_by_status_id(data_file):
    # US6 prerequisite: capture POST is upsert-merge by status id — one line
    # per tweet across all write paths (supersedes the old append contract).
    resp1 = client.post("/api/capture", json=VALID)
    assert resp1.status_code == 200
    assert resp1.json()["status"] == "saved"
    first = _read(data_file)
    assert len(first) == 1
    saved_at = first[0]["saved_at"]
    captured_at = first[0]["captured_at"]

    resp2 = client.post("/api/capture", json=dict(VALID, notes="a second pass"))
    assert resp2.status_code == 200
    assert resp2.json()["status"] == "merged"
    lines = _read(data_file)
    # still exactly one artefact for the tweet id
    assert len(lines) == 1
    # content refreshed, saved_at immutable, updated_at moved
    assert lines[0]["notes"] == "a second pass"
    assert lines[0]["saved_at"] == saved_at
    assert lines[0]["captured_at"] == captured_at
    assert lines[0]["updated_at"] >= saved_at
    assert resp2.json()["updated_at"] == lines[0]["updated_at"]
    assert resp2.json()["captured_at"] == captured_at


def test_capture_edit_persists_notes_and_children(data_file):
    # interact-mode save: user-authored fields win over the stored value
    client.post("/api/capture", json=VALID)
    edited = dict(NESTED, notes="my resumed note")
    client.post("/api/capture", json=edited)
    line = _read(data_file)[0]
    assert line["notes"] == "my resumed note"
    assert len(line["children"]) == 1


def test_new_capture_stamps_saved_and_updated_at(data_file):
    resp = client.post("/api/capture", json=VALID)
    assert resp.status_code == 200
    body = resp.json()
    assert body["saved_at"]
    assert body["updated_at"] == body["saved_at"]
    line = _read(data_file)[0]
    assert line["saved_at"] == body["saved_at"]
    assert line["updated_at"] == body["saved_at"]


def test_capture_decode_failure_leaves_captured_at_null(data_file):
    # US3 guard: a snowflake-decode failure must never rewrite post-time to
    # now() — the row keeps an honest NULL captured_at, with saved_at set.
    payload = dict(VALID, tweet_url="https://example.com/not-a-status")
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 200
    assert resp.json()["captured_at"] is None
    line = _read(data_file)[0]
    assert line["captured_at"] is None
    assert line["saved_at"]


def test_capture_lookup_unknown_returns_not_found(data_file):
    resp = client.get("/api/capture", params={"url": "https://x.com/nobody/status/1"})
    assert resp.status_code == 200
    assert resp.json() == {"found": False, "artefact": None}


def test_capture_lookup_returns_stored_artefact(data_file):
    # seed curated fields via ingest, then look the tweet up by url
    client.post(
        "/api/ingest",
        json={
            "items": [
                {
                    "tweet_url": VALID["tweet_url"],
                    "author": VALID["author"],
                    "tweet_text": "stored text",
                    "notes": "my note",
                    "intent": "Archive",
                    "tldr": "one-line summary",
                }
            ],
            "provenance": "legacy-import",
        },
    )
    body = client.get("/api/capture", params={"url": VALID["tweet_url"]}).json()
    assert body["found"] is True
    a = body["artefact"]
    assert a["notes"] == "my note"
    assert a["intent"] == "Archive"
    assert a["tldr"] == "one-line summary"
    assert a["tweet_url"] == VALID["tweet_url"]

# --------------------------------------------------------------------------
# agent envelope validation (/api/capture)
# --------------------------------------------------------------------------


def test_agent_envelope_valid_is_saved(data_file):
    agent = {
        "sessionId": "8f1c-9aa2",
        "sessionFile": "sessions/8f1c-9aa2/session.jsonl",
        "model": "deepseek/deepseek-v4-flash",
        "capturedAt": "2026-08-08T22:00:00Z",
        "cost": 0.042,
    }
    payload = dict(VALID, agent=agent)
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 200
    lines = _read(data_file)
    assert len(lines) == 1
    assert lines[0]["agent"] == agent


def test_agent_envelope_missing_session_id_returns_400(data_file):
    payload = dict(VALID, agent={"sessionFile": "sessions/x/session.jsonl"})
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 400
    assert resp.json()["status"] == "error"
    assert _read(data_file) == []


def _confined_agent(session_file):
    return {
        "sessionId": "s",
        "sessionFile": session_file,
        "model": "deepseek/deepseek-v4-flash",
        "capturedAt": "2026-08-08T22:00:00Z",
        "cost": 0.01,
    }


def test_agent_session_file_absolute_path_is_confined(data_file, tmp_path):
    """An absolute sessionFile must never be read or written outside the
    data root (review finding: arbitrary file read/write via sessionFile)."""
    secret = tmp_path / "secret.jsonl"
    secret.write_text('{"question": "q", "answer": "leaked"}\n', encoding="utf-8")
    payload = dict(VALID, agent=_confined_agent(str(secret)))
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 200
    lines = _read(data_file)
    assert len(lines) == 1
    # no record may be derived from a file outside the data root
    assert "artefact" not in lines[0]
    # and no artefact.md may be written outside the data root
    assert not (tmp_path / "artefact.md").exists()


def test_agent_session_file_traversal_is_confined(data_file, tmp_path):
    """'..' components must not escape the data root for read or write."""
    payload = dict(VALID, agent=_confined_agent("sessions/../../escape"))
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 200
    # escape target sits beside the data root (outside the data dir)
    assert not (data_file.parent.parent / "sessions").exists()


def test_agent_session_file_backslash_form_is_confined(data_file):
    """Backslash separators must not smuggle traversal past the check."""
    payload = dict(VALID, agent=_confined_agent("sessions\\..\\..\\escape"))
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 200
    assert not (data_file.parent.parent / "escape").exists()


def test_agent_session_file_inside_data_root_still_derives(data_file, tmp_path):
    """The confinement fix must not break the legitimate in-root flow."""
    session_dir = data_file.parent / "sessions" / "s1"
    session_dir.mkdir(parents=True)
    fixture = Path(__file__).parent / "fixtures" / "session.jsonl"
    (session_dir / "session.jsonl").write_text(fixture.read_text(), encoding="utf-8")
    payload = dict(VALID, agent=_confined_agent("sessions/s1/session.jsonl"))
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 200
    lines = _read(data_file)
    assert lines[0]["artefact"]["answer"]  # derived from the fixture session
    assert (session_dir / "artefact.md").exists()


def test_agent_envelope_missing_session_file_returns_400(data_file):
    payload = dict(VALID, agent={"sessionId": "abc"})
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 400
    assert _read(data_file) == []


def test_agent_envelope_non_object_returns_400(data_file):
    payload = dict(VALID, agent="not-an-object")
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 400
    assert _read(data_file) == []


def test_save_creates_missing_data_dir(monkeypatch, tmp_path):
    # US5 regression: a plain save on a fresh checkout (no data/ dir exists yet)
    # must create the parent dir and succeed — not raise FileNotFoundError/500.
    target = tmp_path / "data" / "artefacts.jsonl"
    monkeypatch.setattr(server_mod, "data_path", lambda: target)
    resp = client.post("/api/capture", json=VALID)
    assert resp.status_code == 200
    assert target.parent.is_dir()
    lines = _read(target)
    assert len(lines) == 1
    assert lines[0]["tweet_url"] == VALID["tweet_url"]


# --------------------------------------------------------------------------
# search read API (/search) over the derived FTS5 index
# --------------------------------------------------------------------------


@pytest.fixture
def artefacts(tmp_path):
    rows = [
        {
            "tweet_url": "https://x.com/u1/status/1",
            "author": "@alice",
            "tweet_text": "paper on retrieval augmented generation arxiv",
            "links": ["https://arxiv.org/abs/2312.10997"],
            "parent_url": None,
            "notes": "",
            "children": [],
            "captured_at": "2026-08-01T10:00:00+00:00",
            "agent": {
                "sessionId": "s1",
                "sessionFile": "sessions/s1/session.jsonl",
                "model": "deepseek/deepseek-v4-flash",
            },
        },
        {
            "tweet_url": "https://x.com/u2/status/2",
            "author": "@bob",
            "tweet_text": "open source library for CLIs",
            "links": ["https://github.com/owner/repo"],
            "parent_url": None,
            "notes": "",
            "children": [],
            "captured_at": "2026-08-02T10:00:00+00:00",
        },
        {
            "tweet_url": "https://x.com/u3/status/3",
            "author": "@carol",
            "tweet_text": "weather forecast for the weekend",
            "links": [],
            "parent_url": None,
            "notes": "",
            "children": [],
            "captured_at": "2026-08-03T10:00:00+00:00",
        },
    ]
    p = tmp_path / "artefacts.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return p


@pytest.fixture
def index_db(tmp_path, artefacts, monkeypatch):
    db = tmp_path / "index.db"
    idx = CaptureIndex(db)
    idx.rebuild(artefacts)
    monkeypatch.setattr(server_mod, "index_path", lambda: db)
    return idx


@pytest.fixture
def auto_index(data_file, tmp_path, monkeypatch):
    """Isolated index.db for save-path tests (auto-index on save)."""
    db = tmp_path / "index.db"
    monkeypatch.setattr(server_mod, "index_path", lambda: db)
    return db


def test_search_by_keyword_returns_ranked_hits(index_db):
    resp = client.get("/search", params={"q": "arxiv"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["rank"] is True
    assert body["total"] >= 1
    matched = [i for i in body["items"] if "arxiv" in i["tweet_text"]]
    assert len(matched) >= 1
    assert matched[0]["tweet_url"] == "https://x.com/u1/status/1"
    # agent envelope (if present in the artefact) is returned and links to evidence
    assert matched[0]["agent"]["sessionFile"] == "sessions/s1/session.jsonl"


def test_search_results_carry_intent_and_tldr(tmp_path):
    # US7: the search path must carry the curated fields too, so the timeline
    # intent filter coexists with search.
    rows = [
        {
            "tweet_url": "https://x.com/u1/status/1",
            "author": "@alice",
            "tweet_text": "kernel tricks",
            "links": [],
            "parent_url": None,
            "notes": "",
            "children": [],
            "captured_at": "2026-08-01T10:00:00+00:00",
            "intent": "Archive",
            "tldr": "a short summary",
        }
    ]
    p = tmp_path / "artefacts.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    idx = CaptureIndex(tmp_path / "index.db")
    idx.rebuild(p)
    items, total = idx.search(q="kernel")
    assert total == 1
    assert items[0]["intent"] == "Archive"
    assert items[0]["tldr"] == "a short summary"


def test_search_by_author_filter(index_db):
    resp = client.get("/search", params={"q": "arxiv", "author": "@alice"})
    body = resp.json()
    assert body["total"] >= 1
    assert all(i["author"] == "@alice" for i in body["items"])


def test_search_by_url_component(index_db):
    resp = client.get("/search", params={"q": "github"})
    body = resp.json()
    assert any("github.com/owner/repo" in " ".join(i["links"]) for i in body["items"])


def test_search_since_filter_excludes_older(index_db):
    # the only "paper" row is dated 08-01; since=08-02 must exclude it
    resp = client.get("/search", params={"q": "paper", "since": "2026-08-02T00:00:00+00:00"})
    body = resp.json()
    assert body["total"] == 0


def test_search_rank_orders_best_match_first(index_db):
    # "arxiv" appears in both tweet_text and links of row1; still just one hit
    resp = client.get("/search", params={"q": "arxiv", "limit": 50})
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] is not None


def test_search_limit_respected(index_db):
    resp = client.get("/search", params={"q": "a", "limit": 1})
    body = resp.json()
    assert len(body["items"]) <= 1


# --------------------------------------------------------------------------
# author_handle normalization + author filter (loose end)
# --------------------------------------------------------------------------


def test_normalize_author_handle_messy_strings():
    from index import normalize_author_handle

    assert normalize_author_handle("@caspar_br · Caspar\n@caspar_br") == "caspar_br"
    assert normalize_author_handle("@hwchase17 · Harrison Chase\n@hwchase17\n·\nAug 13") == "hwchase17"
    assert normalize_author_handle("@User") == "user"  # lowercased
    assert normalize_author_handle("") == ""
    assert normalize_author_handle("no handle here") == ""


def test_author_handle_filter_matches_bare_handle(index_db):
    # author=alice (no @) must hit the capture whose scraped author is "@alice"
    resp = client.get("/search", params={"q": "arxiv", "author": "alice"})
    body = resp.json()
    assert body["total"] >= 1
    assert all(i["author_handle"] == "alice" for i in body["items"])


def test_links_dict_flattened_into_fts(tmp_path):
    # old-style links entries may be {url, text} dicts; the FTS index must
    # contain the url, never a Python dict repr ("{'url': ...}").
    idx = CaptureIndex(tmp_path / "index.db")
    p = tmp_path / "artefacts.jsonl"
    p.write_text(
        json.dumps(
            {
                "tweet_url": "https://x.com/a/status/1",
                "author": "@a",
                "tweet_text": "t",
                "links": [{"url": "https://example.com/local-first", "text": "essay"}],
                "parent_url": None,
                "notes": "",
                "children": [],
                "captured_at": "2026-08-01T00:00:00Z",
            }
        )
        + "\n"
    )
    idx.rebuild(p)
    conn = idx.connect()
    # FTS5 shadow content table stores the indexed columns as c0..cN; links is c3.
    fts_links = conn.execute("SELECT c3 FROM captures_fts_content WHERE id = 1").fetchone()[0]
    conn.close()
    assert "local-first" in fts_links
    assert "'url'" not in fts_links
    items, total = idx.search(q="local-first")
    assert total == 1
    assert items[0]["links"] == [{"url": "https://example.com/local-first", "text": "essay"}]


# --------------------------------------------------------------------------
# incremental add() + schema drift + auto-index on save (loose end)
# --------------------------------------------------------------------------


def test_add_incremental_indexes_new_artefact(tmp_path):
    p = tmp_path / "artefacts.jsonl"
    p.write_text(
        json.dumps(
            {
                "tweet_url": "https://x.com/a/status/1",
                "author": "@alice",
                "tweet_text": "hello world",
                "links": [],
                "parent_url": None,
                "notes": "",
                "children": [],
                "captured_at": "2026-08-01T00:00:00Z",
            }
        )
        + "\n"
    )
    idx = CaptureIndex(tmp_path / "index.db")
    idx.rebuild(p)
    idx.add(
        {
            "tweet_url": "https://x.com/b/status/2",
            "author": "@bob",
            "tweet_text": "second capture here",
            "links": [],
            "parent_url": None,
            "notes": "",
            "children": [],
            "captured_at": "2026-08-02T00:00:00Z",
        }
    )
    items, total = idx.search(q="second")
    assert total == 1
    assert items[0]["author_handle"] == "bob"
    # original rows survive an incremental add
    items, total = idx.search(q="hello")
    assert total == 1


def test_schema_current_false_for_old_schema(tmp_path):
    db = tmp_path / "index.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE captures (id INTEGER PRIMARY KEY AUTOINCREMENT, tweet_url TEXT NOT NULL, "
        "author TEXT, tweet_text TEXT, links TEXT, timestamp TEXT, agent TEXT)"
    )
    conn.execute(
        "CREATE VIRTUAL TABLE captures_fts USING fts5(tweet_url, author, tweet_text, links, "
        "tokenize='unicode61 remove_diacritics 2')"
    )
    conn.commit()
    conn.close()
    idx = CaptureIndex(db)
    assert idx.schema_current() is False
    idx.rebuild(tmp_path / "missing.jsonl")  # rebuilds schema
    assert idx.schema_current() is True


def test_save_autoindexes_new_artefact(auto_index):
    # loose end: a save must be immediately searchable without a manual
    # rebuild-index.py step.
    resp = client.post("/api/capture", json=VALID)
    assert resp.status_code == 200
    resp = client.get("/search", params={"q": "Example"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] >= 1
    assert body["items"][0]["author_handle"] == "user"


# --------------------------------------------------------------------------
# /stats read endpoint (loose end)
# --------------------------------------------------------------------------


def test_stats_endpoint(data_file):
    a = dict(VALID, author="@alice")
    b = dict(
        VALID,
        tweet_url="https://x.com/user/status/2",
        author="@alice · Alice\n@alice",
        agent={"sessionId": "s", "sessionFile": "sessions/s/session.jsonl"},
    )
    client.post("/api/capture", json=a)
    client.post("/api/capture", json=b)
    resp = client.get("/stats")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 2
    assert body["with_agent"] == 1
    assert body["by_author"]["alice"] == 2
    assert body["latest"][-1]["has_agent"] is True


def test_stats_endpoint_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "data_path", lambda: tmp_path / "nope.jsonl")
    resp = client.get("/stats")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 0
    assert body["by_author"] == {}


# --------------------------------------------------------------------------
# artefact record — derivation (fallback), markdown, save, search-by-conclusion
# --------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from artefact import derive_artefact, render_markdown  # noqa: E402

FIXTURE_SESSION = Path(__file__).parent / "fixtures" / "session.jsonl"


def test_derive_artefact_multi_turn_tool_call():
    # multi-turn fixture: assitant fetches a url then answers; usage summed.
    rec = derive_artefact(FIXTURE_SESSION)
    assert "traces vs threads" in rec["question"]
    assert rec["answer"].startswith("The post concludes")
    assert rec["sources"] == ["https://langch.in/mda"]
    assert abs(rec["cost"] - 0.000165) < 1e-9  # 0.00007 + 0.000095
    assert rec["answers"] == 1  # only the second assistant turn carries text


def test_derive_artefact_missing_file_returns_empty(tmp_path):
    rec = derive_artefact(tmp_path / "nope.jsonl")
    assert rec == {"question": "", "answer": "", "sources": [], "cost": 0.0, "answers": 0}


def test_derive_artefact_single_turn_no_agent(tmp_path):
    # single user turn, no assistant reply -> question but no answer/answers.
    p = tmp_path / "s.jsonl"
    p.write_text(
        "{\"type\":\"message\",\"message\":{\"role\":\"user\","
        "\"content\":[{\"type\":\"text\",\"text\":\"what is this?\"}]}}\n",
        encoding="utf-8",
    )
    rec = derive_artefact(p)
    assert rec["question"] == "what is this?"
    assert rec["answer"] == ""
    assert rec["answers"] == 0
    assert rec["sources"] == []
    assert rec["cost"] == 0.0


def test_derive_artefact_handles_bad_json_lines(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_text("not json\n\n", encoding="utf-8")
    rec = derive_artefact(p)
    assert rec["question"] == ""
    assert rec["answer"] == ""


def test_render_markdown_all_sections_and_empty_keypoints():
    rec = {
        "question": "what is this post about?",
        "answer": "A distilled conclusion here.",
        "key_points": [],
        "sources": ["https://langch.in/mda", "https://x.com/x/status/1"],
        "cost": 0.000165,
        "answers": 1,
    }
    meta = {
        "subject": "Some tweet",
        "tweet_url": "https://x.com/x/status/1",
        "author": "@x",
        "captured_at": "2026-08-20T10:00:00Z",
        "model": "deepseek/deepseek-v4-flash",
        "session": "sessions/s1/session.jsonl",
        "notes": "my note",
    }
    md = render_markdown(rec, meta)
    for section in ["## Question", "## Answer", "## Key points", "## Sources",
                    "## Notes", "## Revision triggers"]:
        assert section in md
    assert "https://langch.in/mda" in md
    assert "_none_" in md  # empty key_points renders cleanly
    assert "my note" in md
    assert "$0.000165" in md


def test_render_markdown_renders_key_points_when_present():
    rec = {"answer": "a", "question": "q", "key_points": ["p1", "p2"],
           "sources": [], "cost": 0.0, "answers": 1}
    md = render_markdown(rec, {"subject": "s", "tweet_url": "u", "author": "a",
                               "captured_at": "t", "model": "m",
                               "session": "sessions/s1/session.jsonl", "notes": ""})
    # key_points bulleted; the (empty) sources section still renders cleanly.
    assert "## Key points\n\n- p1\n- p2" in md
    assert "## Sources\n\n_none_\n\n" in md


def test_save_with_agent_writes_record_and_markdown(data_file, tmp_path):
    # arrange a session file where the record will be derived from / md written next to.
    sess = tmp_path / "sessions" / "s1" / "session.jsonl"
    sess.parent.mkdir(parents=True, exist_ok=True)
    sess.write_bytes(FIXTURE_SESSION.read_bytes())
    agent = {"sessionId": "s1", "sessionFile": "sessions/s1/session.jsonl",
             "model": "deepseek/deepseek-v4-flash"}
    payload = dict(VALID, tweet_text="Some tweet about traces vs threads.", agent=agent)
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 200
    line = _read(data_file)[0]
    assert line["agent"]["sessionId"] == "s1"
    rec = line["artefact"]
    assert rec["answer"].startswith("The post concludes")
    assert "traces vs threads" in rec["question"]
    assert rec["sources"] == ["https://langch.in/mda"]
    assert rec["key_points"] == []
    assert abs(rec["cost"] - 0.000165) < 1e-9
    md = (tmp_path / "sessions" / "s1" / "artefact.md").read_text(encoding="utf-8")
    assert "## Answer" in md
    assert "## Key points" in md
    assert "_none_" in md


def test_save_with_agent_missing_session_file_still_saves(data_file):
    # record derivation is soft: a missing session must not fail the capture.
    agent = {"sessionId": "ghost", "sessionFile": "sessions/ghost/session.jsonl"}
    payload = dict(VALID, agent=agent)
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 200
    line = _read(data_file)[0]
    assert line["agent"]["sessionId"] == "ghost"
    assert "artefact" not in line  # no session -> no record


def test_save_without_agent_stays_byte_compatible(data_file):
    # no agent envelope -> no artefact field, no agent field (strictly additive).
    # The PRD revival adds `provenance` (default "capture"); `people` only
    # appears when the text carries @-mentions (US5), so it stays absent here.
    resp = client.post("/api/capture", json=VALID)
    assert resp.status_code == 200
    line = _read(data_file)[0]
    assert "agent" not in line
    assert "artefact" not in line
    assert set(line) == {"tweet_url", "author", "tweet_text", "links",
                         "parent_url", "notes", "children", "captured_at",
                         "provenance", "saved_at", "updated_at"}
    assert line["provenance"] == "capture"


def test_capture_extracts_people_from_text(data_file):
    payload = dict(VALID, tweet_text="shoutout @alice and @bob and @ALICE!")
    resp = client.post("/api/capture", json=payload)
    assert resp.status_code == 200
    line = _read(data_file)[0]
    # distinct, case-folded mentions; never duplicated
    assert sorted(line["people"]) == ["@alice", "@bob"]


def test_search_retrieves_conclusion_from_answer_not_tweet_text(tmp_path):
    # the tweet_text does NOT contain the phrase, but the record's answer does:
    # search must return the capture (conclusion layer, story 3).
    rows = [{
        "tweet_url": "https://x.com/u1/status/1", "author": "@alice",
        "tweet_text": "langchain post about agents", "links": [],
        "parent_url": None, "notes": "", "children": [],
        "captured_at": "2026-08-01T10:00:00+00:00",
        "agent": {"sessionId": "s1", "sessionFile": "sessions/s1/session.jsonl"},
        "artefact": {
            "question": "what does this conclude about traces vs threads",
            "answer": "concluded that langsmith traces are threads at their core",
            "key_points": [], "sources": [], "cost": 0.0, "answers": 1,
        },
    }]
    p = tmp_path / "artefacts.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    idx = CaptureIndex(tmp_path / "index.db")
    idx.rebuild(p)

    # phrase present only in the answer
    items, total = idx.search(q='"traces are threads"')
    assert total == 1
    assert items[0]["answer"].startswith("concluded")
    assert items[0]["question"].startswith("what does this conclude")
    assert items[0]["key_points"] == []
    # tweet_text still searchable (metadata layer coexists)
    items, total = idx.search(q="langchain")
    assert total == 1
    assert items[0]["tweet_url"] == "https://x.com/u1/status/1"


def test_add_indexes_record_fields_incrementally(tmp_path):
    p = tmp_path / "artefacts.jsonl"
    p.write_text("\n", encoding="utf-8")
    idx = CaptureIndex(tmp_path / "index.db")
    idx.rebuild(p)
    artifact = {
        "tweet_url": "https://x.com/b/status/2", "author": "@bob",
        "tweet_text": "boring tweet", "links": [], "parent_url": None,
        "notes": "", "children": [], "captured_at": "2026-08-02T10:00:00+00:00",
        "agent": {"sessionId": "s2", "sessionFile": "sessions/s2/session.jsonl"},
        "artefact": {"question": "what next", "answer": "the real conclusion here",
                      "key_points": ["kp alpha"], "sources": [], "cost": 0.001, "answers": 2},
    }
    idx.add(artifact)
    items, total = idx.search(q="conclusion")
    assert total == 1
    assert items[0]["answer"] == "the real conclusion here"
    items, total = idx.search(q="alpha")  # key_points searchable too
    assert total == 1
    assert items[0]["key_points"] == ["kp alpha"]


def test_derive_skips_non_object_json_lines(tmp_path):
    """Malformed-line tolerance covers valid JSON that is not an object
    (null, list, string, number) — derivation must skip, not crash."""
    session = tmp_path / "session.jsonl"
    fixture = Path(__file__).parent / "fixtures" / "session.jsonl"
    session.write_text(
        "null\n[1, 2]\n\"a string\"\n42\n" + fixture.read_text(), encoding="utf-8"
    )
    derived = derive_artefact(session)
    assert derived["answer"]  # fixture's assistant turn still derived
