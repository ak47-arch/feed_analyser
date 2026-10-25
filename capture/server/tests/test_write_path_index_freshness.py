"""US5 regression: both write paths regenerate the derived INDEX.md.

Fails on pre-fix code (only the ingest path touched the FTS index and NEITHER
path re-rendered ``data/INDEX.md``); passes once the shared write-path hook
refreshes the index plus ``bin/build-index-md.py`` output on save.

Run from capture/server/:
    .venv/bin/python -m pytest tests/ -q
"""

import pytest
from fastapi.testclient import TestClient

import server as server_mod
from server import app

client = TestClient(app)

VALID = {
    "tweet_url": "https://x.com/user/status/123456789",
    "author": "@user",
    "tweet_text": "Example tweet text",
    "links": ["https://example.com/one"],
    "parent_url": None,
    "notes": "",
    "children": [],
}


@pytest.fixture
def store(tmp_path, monkeypatch):
    out = tmp_path / "data" / "artefacts.jsonl"
    monkeypatch.setattr(server_mod, "data_path", lambda: out)
    monkeypatch.setattr(server_mod, "index_path", lambda: tmp_path / "data" / "index.db")
    return out


def _index_md(store):
    return store.parent / "INDEX.md"


def test_capture_post_regenerates_index_md(store):
    # pre-fix: the capture POST path wrote no INDEX.md at all
    resp = client.post("/api/capture", json=VALID)
    assert resp.status_code == 200
    md = _index_md(store)
    assert md.exists(), "POST /api/capture did not regenerate INDEX.md"
    assert VALID["tweet_url"] in md.read_text(encoding="utf-8")


def test_ingest_regenerates_index_md(store):
    # pre-fix: ingest refreshed the FTS index but never re-rendered INDEX.md
    item = {
        "tweet_url": "https://x.com/levelsio/status/2034336534833369562",
        "author": "@levelsio",
        "tweet_text": "phone coding with @claude",
        "links": [],
    }
    resp = client.post("/api/ingest", json={"items": [item], "provenance": "repost"})
    assert resp.status_code == 200
    md = _index_md(store)
    assert md.exists(), "POST /api/ingest did not regenerate INDEX.md"
    assert item["tweet_url"] in md.read_text(encoding="utf-8")
