"""Tests for the revival ingest/lookup surface: /api/ingest (upsert + sticky
guard + provenance + people), /api/timeline, /api/creators, and
/api/creators/{id}/posts.

Run from capture/server/:
    python -m pytest tests/ -q
"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import server as server_mod
from server import app, status_id_from_url, snowflake_to_iso

client = TestClient(app)

FIXTURE = Path(__file__).parent / "fixtures" / "reposts_sample.json"


def _read(path):
    if not path.exists():
        return []
    # split on \n only, mirroring the server store (rows may embed U+2028).
    return [json.loads(line) for line in path.read_text().split("\n") if line.strip()]


def _load_reposts():
    with open(FIXTURE, encoding="utf-8") as f:
        data = json.load(f)
    return [
        {
            "tweet_url": it["url"],
            "author": it["author"],
            "tweet_text": it["content"],
            "links": it.get("links") or [],
        }
        for it in data
    ]


@pytest.fixture
def data_file(tmp_path, monkeypatch):
    out = tmp_path / "artefacts.jsonl"
    monkeypatch.setattr(server_mod, "data_path", lambda: out)
    monkeypatch.setattr(server_mod, "reindex_best_effort", lambda: None)
    return out


# --------------------------------------------------------------------------
# /api/ingest validation + basic save (US1/US2/US3 seam)
# --------------------------------------------------------------------------


def test_ingest_requires_provenance(data_file):
    resp = client.post("/api/ingest", json={"items": _load_reposts()})
    assert resp.status_code == 400


def test_ingest_rejects_unknown_provenance(data_file):
    resp = client.post(
        "/api/ingest", json={"items": _load_reposts(), "provenance": "hacked"}
    )
    assert resp.status_code == 400


def test_ingest_requires_items_list(data_file):
    resp = client.post("/api/ingest", json={"items": "nope", "provenance": "repost"})
    assert resp.status_code == 400


def test_ingest_missing_tweet_url_returns_400(data_file):
    items = _load_reposts()
    items[0] = {"author": "x", "tweet_text": "no url"}
    resp = client.post("/api/ingest", json={"items": items, "provenance": "repost"})
    assert resp.status_code == 400
    assert resp.json()["status"] == "error"
    assert _read(data_file) == []


def test_ingest_saves_all_and_stamps_provenance_and_timeline(data_file):
    resp = client.post(
        "/api/ingest", json={"items": _load_reposts(), "provenance": "repost"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"saved": 3, "updated": 0, "skipped": 0}

    rows = _read(data_file)
    assert len(rows) == 3
    for r in rows:
        assert r["provenance"] == "repost"
        # captured_at decoded from the status-id snowflake, not receipt time (US3)
        assert r["captured_at"] == snowflake_to_iso(status_id_from_url(r["tweet_url"]))
    # people extracted from @-mentions (US5), distinct
    by_url = {r["tweet_url"]: r for r in rows}
    assert sorted(by_url["https://x.com/levelsio/status/2034336534833369562"]["people"]) == ["@claude"]
    assert "@levelsio" not in by_url["https://x.com/levelsio/status/2034336534833369562"]["links"]


# --------------------------------------------------------------------------
# dedup + sticky guard (US4)
# --------------------------------------------------------------------------


def test_ingest_dedup_no_duplicate_rows_across_provenances(data_file):
    reposts = _load_reposts()
    base = client.post("/api/ingest", json={"items": reposts, "provenance": "repost"})
    assert base.status_code == 200
    # re-ingest the same batch: all updated, no new rows
    resp = client.post("/api/ingest", json={"items": reposts, "provenance": "repost"})
    assert resp.json() == {"saved": 0, "updated": 3, "skipped": 0}
    assert len(_read(data_file)) == 3

    # now re-ingest one as legacy-import: provenance last-wins, still 3 rows
    one = [reposts[0]]
    resp = client.post(
        "/api/ingest", json={"items": one, "provenance": "legacy-import"}
    )
    assert resp.json() == {"saved": 0, "updated": 1, "skipped": 0}
    rows = _read(data_file)
    assert len(rows) == 3
    row_of_interest = records_with_url(rows, reposts[0]["tweet_url"])
    assert row_of_interest["provenance"] == "legacy-import"


def test_ingest_sticky_guard_preserves_user_context(data_file):
    # a manual capture first establishes user context for a tweet
    manual = {
        "tweet_url": "https://x.com/levelsio/status/2034336534833369562",
        "author": "@levelsio",
        "tweet_text": "Are you guys aware I am coding mostly on my phone now via @claude",
        "links": [],
        "parent_url": None,
        "notes": "my curated reasoning about this",
        "children": [
            {"tweet_url": "https://x.com/me/status/9999", "author": "@me",
             "tweet_text": "a comment", "links": [], "parent_url": None,
             "notes": "", "children": []}
        ],
    }
    resp = client.post("/api/capture", json=manual)
    assert resp.status_code == 200

    # bulk ingestion of the same tweet must NOT clobber notes/children
    repost = {
        "tweet_url": "https://x.com/levelsio/status/2034336534833369562",
        "author": "@levelsio",
        "tweet_text": "updated text from repost",
        "links": ["https://github.com/x/y"],
    }
    resp = client.post("/api/ingest", json={"items": [repost], "provenance": "repost"})
    assert resp.json() == {"saved": 0, "updated": 1, "skipped": 0}
    rows = _read(data_file)
    assert len(rows) == 1
    kept = rows[0]
    # content fields refreshed
    assert kept["tweet_text"] == "updated text from repost"
    assert kept["links"] == ["https://github.com/x/y"]
    # user-context fields sticky
    assert kept["notes"] == "my curated reasoning about this"
    assert kept["children"][0]["tweet_url"] == "https://x.com/me/status/9999"
    # provenance last-wins
    assert kept["provenance"] == "repost"


def test_ingest_fills_sticky_fields_only_when_empty(data_file):
    # legacy extras are filled by migration only when the existing row is empty
    row = {
        "tweet_url": "https://x.com/maran/status/2034642842786869406",
        "author": "Maran",
        "tweet_text": "existing text",
        "links": [],
        "parent_url": None,
        "notes": "",
        "children": [],
    }
    resp = client.post("/api/capture", json=row)
    assert resp.status_code == 200

    legacy = {
        "tweet_url": "https://x.com/maran/status/2034642842786869406",
        "author": "Maran",
        "tweet_text": "this Indian startup lets you own a mango tree; credit @gardener",
        "links": [],
        "notes": "",
        "tldr": "agg legacy tldr",
        "intent": "Archive",
        "tags": "india,startup",
    }
    resp = client.post("/api/ingest", json={"items": [legacy], "provenance": "legacy-import"})
    assert resp.json() == {"saved": 0, "updated": 1, "skipped": 0}
    kept = _read(data_file)[0]
    assert kept["tldr"] == "agg legacy tldr"  # filled (was empty)
    assert kept["intent"] == "Archive"
    assert kept["tags"] == "india,startup"
    assert kept["provenance"] == "legacy-import"


def test_ingest_idempotent_second_run_preserves_data(data_file):
    items = _load_reposts()
    client.post("/api/ingest", json={"items": items, "provenance": "repost"})
    first = _read(data_file)
    client.post("/api/ingest", json={"items": items, "provenance": "repost"})
    second = _read(data_file)
    # no new rows, content unchanged; only the touch-stamp `updated_at` moves
    assert len(second) == len(first) == 3
    for before, after in zip(first, second):
        assert after["tweet_url"] == before["tweet_url"]
        assert after["saved_at"] == before["saved_at"]
        assert after["updated_at"] >= before["updated_at"]
        stripped_before = {k: v for k, v in before.items() if k != "updated_at"}
        stripped_after = {k: v for k, v in after.items() if k != "updated_at"}
        assert stripped_after == stripped_before


def test_ingest_skips_nodes_without_status_id(data_file):
    bad = {
        "tweet_url": "https://example.com/not-a-status",
        "author": "x",
        "tweet_text": "won't key",
    }
    resp = client.post("/api/ingest", json={"items": [bad], "provenance": "repost"})
    assert resp.status_code == 200
    assert resp.json() == {"saved": 0, "updated": 0, "skipped": 1}
    assert _read(data_file) == []


def test_capture_time_for_decode_failure_returns_none():
    # US3 guard: a decode failure yields None (never now()), and the legacy
    # fallback fires only for legacy-import provenance.
    from server import capture_time_for

    assert capture_time_for({"tweet_url": "https://example.com/x"}, "repost") is None
    assert capture_time_for({"tweet_url": "https://example.com/x"}, "capture") is None
    assert capture_time_for({"tweet_url": "x", "legacy_timestamp": "2020-01-01"}, "repost") is None
    assert (
        capture_time_for(
            {"tweet_url": "x", "legacy_timestamp": "2020-01-01"}, "legacy-import"
        )
        == "2020-01-01"
    )


def test_ingest_roundtrip_survives_u2028_line_separator(data_file):
    # Regression: scraped X posts may embed U+2028 (LINE SEPARATOR) in the text.
    # The store must load such rows back intact (NOT via .splitlines(), which
    # treats U+2028 as a row boundary and corrupts the JSON line).
    item = {
        "tweet_url": "https://x.com/bryan_johnson/status/2071990699222860231",
        "author": "@bryan_johnson",
        "tweet_text": "Breaking news \u2028\u2028 A few years ago, two college dropouts told me \u2028",
        "links": [],
    }
    resp = client.post("/api/ingest", json={"items": [item], "provenance": "repost"})
    assert resp.json() == {"saved": 1, "updated": 0, "skipped": 0}
    # reload sees the full row (not a truncated unterminated string)
    rows = _read(data_file)
    assert len(rows) == 1
    assert "two college dropouts" in rows[0]["tweet_text"]
    assert rows[0]["tweet_text"].count("\u2028") == 3
    # timeline counts it, and re-ingest dedups (idempotent)
    resp = client.post("/api/ingest", json={"items": [item], "provenance": "repost"})
    assert resp.json() == {"saved": 0, "updated": 1, "skipped": 0}
    assert len(_read(data_file)) == 1
    body = client.get("/api/timeline").json()
    assert body["total"] == 1


# --------------------------------------------------------------------------
# timeline + creators (US6 / US7 server side)
# --------------------------------------------------------------------------


def records_with_url(rows, url):
    return rows[0] if len(rows) == 1 else {r["tweet_url"]: r for r in rows}.get(url)


def _seed_mixed(data_file):
    """Mixed fixture: two @handle captures + one legacy display-name import,
    deliberately out of temporal order to prove ordering is server-derived."""
    rows = [
        {
            "tweet_url": "https://x.com/levelsio/status/2034336534833369562",
            "author": "@levelsio", "tweet_text": "phone coding",
            "links": [], "parent_url": None, "notes": "", "children": [],
            "captured_at": snowflake_to_iso("2034336534833369562"),
            "provenance": "repost",
        },
        {
            "tweet_url": "https://x.com/maran/status/2034642842786869406",
            "author": "Maran", "tweet_text": "mango tree",
            "links": [], "parent_url": None, "notes": "", "children": [],
            "captured_at": snowflake_to_iso("2034642842786869406"),
            "provenance": "legacy-import",
        },
        {
            "tweet_url": "https://x.com/NainsiDwiv50980/status/2033607004787478863",
            "author": "@nainsi", "tweet_text": "bitnet",
            "links": [], "parent_url": None, "notes": "", "children": [],
            "captured_at": snowflake_to_iso("2033607004787478863"),
            "provenance": "capture",
        },
    ]
    import json as _json
    data_file.write_text(
        "\n".join(_json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )
    return rows


def test_timeline_newest_first(data_file):
    _seed_mixed(data_file)
    resp = client.get("/api/timeline")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 3
    urls = [it["tweet_url"] for it in body["items"]]
    # newest snowflake timestamp first (maran 18:30 > levelsio > nainsi)
    assert urls[0] == "https://x.com/maran/status/2034642842786869406"


def test_timeline_paging(data_file):
    _seed_mixed(data_file)
    resp = client.get("/api/timeline", params={"limit": 1, "offset": 0})
    body = resp.json()
    assert len(body["items"]) == 1
    assert body["total"] == 3
    resp2 = client.get("/api/timeline", params={"limit": 1, "offset": 1})
    assert resp2.json()["items"][0]["tweet_url"] != body["items"][0]["tweet_url"]


def test_creators_derived_from_mixed_fixture(data_file):
    _seed_mixed(data_file)
    resp = client.get("/api/creators")
    assert resp.status_code == 200
    body = resp.json()
    ids = {c["id"] for c in body["creators"]}
    # canonical handle ids; handle-less rows keep their raw author as a
    # fallback bucket (US1 + US2 identity rule)
    assert ids == {"levelsio", "Maran", "nainsi"}
    maran = [c for c in body["creators"] if c["id"] == "Maran"][0]
    assert maran["count"] == 1
    assert maran["first_seen"] == maran["last_seen"]
    assert maran["last_seen"] == snowflake_to_iso("2034642842786869406")
    assert maran["fallback"] is True
    levelsio = [c for c in body["creators"] if c["id"] == "levelsio"][0]
    assert "fallback" not in levelsio
    assert levelsio["display"] == "@levelsio"


def test_creators_hybrid_handle_variants_merge(data_file):
    """US1: many raw scraped variants of one person collapse to one entry
    with a summed count, the newest display name, and no fallback flag."""
    import json as _json
    rows = [
        {"tweet_url": "https://x.com/mattpocockuk/status/2034336534833369562",
         "author": "@mattpocockuk · Matt Pocock\n@mattpocockuk",
         "tweet_text": "t1", "links": [], "parent_url": None, "notes": "",
         "children": [], "captured_at": "2026-01-01T00:00:00+00:00",
         "provenance": "repost"},
        {"tweet_url": "https://x.com/mattpocockuk/status/2034336534833369563",
         "author": "@MattPocockUK · Matt Pocock",
         "tweet_text": "t2", "links": [], "parent_url": None, "notes": "",
         "children": [], "captured_at": "2026-02-01T00:00:00+00:00",
         "provenance": "repost"},
    ]
    data_file.write_text("\n".join(_json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    body = client.get("/api/creators").json()
    assert body["total"] == 1
    entry = body["creators"][0]
    assert entry["id"] == "mattpocockuk"
    assert entry["count"] == 2
    # newest variant (the second row) is the display name
    assert entry["display"] == "@MattPocockUK · Matt Pocock"


def test_creators_sorted_by_count(data_file):
    _seed_mixed(data_file)
    # add a second artefact for one creator to prove count sorting
    r = _read(data_file)
    extra = dict(r[0], tweet_url="https://x.com/levelsio/status/2034336534833369563",
                 captured_at=snowflake_to_iso("2034336534833369563"))
    r.append(extra)
    data_file.write_text("\n".join(json.dumps(x) for x in r) + "\n", encoding="utf-8")
    body = client.get("/api/creators").json()
    assert body["creators"][0]["id"] == "levelsio"
    assert body["creators"][0]["count"] == 2


_PEOPLE_SEARCH_ROWS = [
    {
        "tweet_url": "https://x.com/alice/status/2034336534833369562",
        "author": "@alice", "tweet_text": "a1",
        "links": [], "parent_url": None, "notes": "", "children": [],
        "captured_at": "2026-01-02T00:00:00+00:00", "provenance": "repost",
    },
    {
        "tweet_url": "https://x.com/alice/status/2034336534833369563",
        "author": "@alice", "tweet_text": "a2",
        "links": [], "parent_url": None, "notes": "", "children": [],
        "captured_at": "2026-01-01T00:00:00+00:00", "provenance": "repost",
    },
    {
        "tweet_url": "https://x.com/Alina/status/2034336534833369564",
        "author": "@Alina", "tweet_text": "b1",
        "links": [], "parent_url": None, "notes": "", "children": [],
        "captured_at": "2026-01-03T00:00:00+00:00", "provenance": "repost",
    },
    {
        "tweet_url": "https://x.com/bob/status/2034336534833369565",
        "author": "@bob", "tweet_text": "c1",
        "links": [], "parent_url": None, "notes": "", "children": [],
        "captured_at": "2026-01-04T00:00:00+00:00", "provenance": "repost",
    },
]


@pytest.fixture
def people_search_seed(data_file):
    import json as _json
    data_file.write_text(
        "\n".join(_json.dumps(r) for r in _PEOPLE_SEARCH_ROWS) + "\n",
        encoding="utf-8",
    )
    return data_file


def test_creators_q_matches_id_and_display_case_insensitive(people_search_seed):
    # `ali` matches @alice (id) and @Alina (display), not @bob
    body = client.get("/api/creators", params={"q": "ali"}).json()
    assert {c["id"] for c in body["creators"]} == {"alice", "alina"}
    assert body["total"] == 2
    # case-insensitive against the lowercase canonical id
    upper = client.get("/api/creators", params={"q": "ALICE"}).json()
    assert {c["id"] for c in upper["creators"]} == {"alice"}
    assert upper["creators"][0]["display"] == "@alice"


def test_creators_absent_q_is_backward_compatible(people_search_seed):
    base = client.get("/api/creators").json()
    empty = client.get("/api/creators", params={"q": ""}).json()
    blank = client.get("/api/creators", params={"q": "   "}).json()
    assert base == empty == blank
    assert base["total"] == 3
    assert [c["id"] for c in base["creators"]] == ["alice", "bob", "alina"]


def test_creators_q_applies_sort_and_limit_after_filter(people_search_seed):
    body = client.get("/api/creators", params={"q": "ali", "sort": "count"}).json()
    assert [c["id"] for c in body["creators"]] == ["alice", "alina"]
    rec = client.get("/api/creators", params={"q": "ali", "sort": "recency"}).json()
    assert [c["id"] for c in rec["creators"]] == ["alina", "alice"]
    limited = client.get("/api/creators", params={"q": "ali", "limit": 1}).json()
    assert len(limited["creators"]) == 1
    assert limited["total"] == 2


def test_creator_posts_chronological(data_file):
    _seed_mixed(data_file)
    r = _read(data_file)
    # add an older + newer tweet for @levelsio
    prev = next(x for x in r if x["author"] == "@levelsio")
    old = dict(prev, tweet_url="https://x.com/levelsio/status/2034336534833369500",
               captured_at=snowflake_to_iso("2034336534833369500"))
    new = dict(prev, tweet_url="https://x.com/levelsio/status/2034336534833369600",
               captured_at=snowflake_to_iso("2034336534833369600"))
    r.extend([old, new])
    data_file.write_text("\n".join(json.dumps(x) for x in r) + "\n", encoding="utf-8")

    resp = client.get("/api/creators/levelsio/posts")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 3
    times = [it["captured_at"] for it in body["items"]]
    assert times == sorted(times, reverse=True)  # newest -> oldest (recency-first reading order)
    # legacy @-prefixed caller still matches the bare handle
    assert client.get("/api/creators/@levelsio/posts").json()["total"] == 3


def test_creator_posts_unknown_creator_empty(data_file):
    _seed_mixed(data_file)
    body = client.get("/api/creators/@nobody/posts").json()
    assert body == {"creator_id": "@nobody", "items": [], "total": 0}


def test_index_indexes_people_and_provenance(tmp_path):
    # US5/US7: the derived FTS index must make `people` and `provenance`
    # searchable via the `people:` / `provenance:` qualifiers.
    from index import CaptureIndex
    p = tmp_path / "artefacts.jsonl"
    p.write_text(
        json.dumps({
            "tweet_url": "https://x.com/a/status/2034642842786869406",
            "author": "@a", "tweet_text": "shoutout @alice and @bob",
            "links": [], "parent_url": None, "notes": "", "children": [],
            "captured_at": snowflake_to_iso("2034642842786869406"),
            "provenance": "repost", "people": ["@alice", "@bob"],
        }) + "\n"
    )
    idx = CaptureIndex(tmp_path / "index.db")
    idx.rebuild(p)
    items, total = idx.search(q="people:alice")
    assert total == 1
    assert items[0]["people"] == ["@alice", "@bob"]
    items, total = idx.search(q="provenance:repost")
    assert total == 1
    assert items[0]["provenance"] == "repost"
    # the @-mention never leaks into links
    items, total = idx.search(q="links:alice")
    assert total == 0
