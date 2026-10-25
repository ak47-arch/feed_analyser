"""Contract tests for the People-lists sidecar API.

All tests point the server at a temporary artefact store so list operations
never touch the real corpus. They prove the sidecar is independent of the
canonical artefact JSONL and the derived index (list ops leave the artefact
bytes byte-identical), that memberships are many-to-many and idempotent, and
that the optional ``list_id`` filter on /api/creators intersects with search
*before* sort/limit.

Run from capture/server/:
    .venv/bin/python -m pytest tests/ -q
"""

import json

import pytest
from fastapi.testclient import TestClient

import people_lists
import server as server_mod
from server import app

client = TestClient(app)


def _write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )


def _row(author, captured_at="2026-01-01T00:00:00+00:00", text=""):
    return {
        "tweet_url": f"https://x.com/{author.lstrip('@') or 'anon'}/status/{abs(hash((author, captured_at, text))) }",
        "author": author,
        "tweet_text": text,
        "captured_at": captured_at,
    }


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """Point data_path at a temp file so both the artefact store and the
    sibling lists sidecar live in an isolated directory."""
    out = tmp_path / "artefacts.jsonl"
    monkeypatch.setattr(server_mod, "data_path", lambda: out)
    return tmp_path


def _create(name):
    resp = client.post("/api/people-lists", json={"name": name})
    assert resp.status_code == 201, resp.text
    return resp.json()


# --- US1: create / read / validate ---------------------------------------


def test_missing_store_reads_as_empty(data_dir):
    assert not (data_dir / "people-lists.json").exists()
    resp = client.get("/api/people-lists")
    assert resp.status_code == 200
    assert resp.json() == {"lists": []}


def test_create_persists_across_fresh_load(data_dir):
    created = _create("Core")
    assert created["name"] == "Core"
    assert created["creator_ids"] == []
    assert created["id"]

    # A fresh read from disk (as a restarted server would do) sees it.
    doc = people_lists.load(people_lists.store_path(data_dir / "artefacts.jsonl"))
    assert [l["name"] for l in doc["lists"]] == ["Core"]
    assert doc["version"] == 1

    assert client.get("/api/people-lists").json()["lists"] == [created]


def test_name_is_trimmed(data_dir):
    created = _create("  Core  ")
    assert created["name"] == "Core"


def test_blank_name_rejected_400(data_dir):
    for bad in ["", "   ", None]:
        resp = client.post("/api/people-lists", json={"name": bad})
        assert resp.status_code == 400, bad
        assert "error" in resp.json()
    assert client.get("/api/people-lists").json()["lists"] == []


def test_overlong_name_rejected_400(data_dir):
    resp = client.post("/api/people-lists", json={"name": "x" * 61})
    assert resp.status_code == 400


def test_duplicate_name_case_insensitive_409(data_dir):
    _create("Core")
    resp = client.post("/api/people-lists", json={"name": "core"})
    assert resp.status_code == 409
    assert len(client.get("/api/people-lists").json()["lists"]) == 1


def test_rename_preserves_id_and_members(data_dir):
    first = _create("Core")
    client.put(
        f"/api/people-lists/{first['id']}/members",
        json={"creator_id": "alice", "member": True},
    )
    resp = client.patch(f"/api/people-lists/{first['id']}", json={"name": "Inner circle"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == first["id"]
    assert body["name"] == "Inner circle"
    assert body["creator_ids"] == ["alice"]


def test_rename_collision_409_and_unknown_404(data_dir):
    a = _create("Core")
    b = _create("Periphery")
    assert client.patch(f"/api/people-lists/{b['id']}", json={"name": "core"}).status_code == 409
    assert client.patch("/api/people-lists/nope", json={"name": "x"}).status_code == 404
    assert client.get("/api/people-lists").json()["lists"] == [a, b]


def test_delete_only_affects_its_list(data_dir):
    a = _create("Core")
    b = _create("Periphery")
    client.put(f"/api/people-lists/{a['id']}/members", json={"creator_id": "alice", "member": True})
    resp = client.delete(f"/api/people-lists/{a['id']}")
    assert resp.status_code == 200
    remaining = client.get("/api/people-lists").json()["lists"]
    assert [l["id"] for l in remaining] == [b["id"]]
    # The other list is untouched, and its empty membership list intact.
    assert remaining[0]["creator_ids"] == []


# --- US2: many-to-many, idempotent memberships ----------------------------


def test_membership_idempotent_and_scoped(data_dir):
    a = _create("Core")
    b = _create("Periphery")
    url = f"/api/people-lists/{a['id']}/members"
    assert client.put(url, json={"creator_id": "alice", "member": True}).json()["creator_ids"] == ["alice"]
    # Repeating the identical request is safe.
    assert client.put(url, json={"creator_id": "alice", "member": True}).json()["creator_ids"] == ["alice"]
    # Removing is idempotent too.
    assert client.put(url, json={"creator_id": "alice", "member": False}).json()["creator_ids"] == []
    assert client.put(url, json={"creator_id": "alice", "member": False}).json()["creator_ids"] == []
    assert client.get("/api/people-lists").json()["lists"][1]["creator_ids"] == []


def test_one_creator_in_two_lists_independent_removal(data_dir):
    a = _create("Core")
    b = _create("Periphery")
    for lid in (a["id"], b["id"]):
        client.put(f"/api/people-lists/{lid}/members", json={"creator_id": "alice", "member": True})
    client.put(f"/api/people-lists/{a['id']}/members", json={"creator_id": "alice", "member": False})
    lists = {l["id"]: l for l in client.get("/api/people-lists").json()["lists"]}
    assert lists[a["id"]]["creator_ids"] == []
    assert lists[b["id"]]["creator_ids"] == ["alice"]


def test_membership_unknown_list_404_and_bad_member_400(data_dir):
    a = _create("Core")
    assert client.put("/api/people-lists/nope/members", json={"creator_id": "x", "member": True}).status_code == 404
    resp = client.put(f"/api/people-lists/{a['id']}/members", json={"creator_id": "x", "member": "yes"})
    assert resp.status_code == 400


# --- US3/US4: list filter on /api/creators --------------------------------


def test_creators_unknown_list_404(data_dir):
    assert client.get("/api/creators?list_id=nope").status_code == 404


def test_omitting_list_id_preserves_shape_and_order(data_dir):
    _write_rows(
        data_dir / "artefacts.jsonl",
        [_row("@alice"), _row("@alice"), _row("@bob"), _row("unknown")],
    )
    resp = client.get("/api/creators")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"creators", "total", "fallback_buckets"}
    # count desc; ties keep aggregation (insertion) order: bob before unknown.
    assert [c["id"] for c in body["creators"]] == ["alice", "bob", "unknown"]
    assert body["total"] == 3
    assert body["fallback_buckets"] == 1
    assert body["creators"][0] == {
        "id": "alice",
        "display": "@alice",
        "count": 2,
        "first_seen": "2026-01-01T00:00:00+00:00",
        "last_seen": "2026-01-01T00:00:00+00:00",
    }
    assert body["creators"][2].get("fallback") is True


def test_list_filter_and_search_intersect_before_limit(data_dir):
    # 200 two-count creators would fill the default 200 cap; the one-count
    # "low" creator is guaranteed to fall outside the unfiltered top 200.
    rows = []
    for i in range(200):
        rows += [_row(f"@team{i}", text="x"), _row(f"@team{i}", text="y")]
    rows.append(_row("@low", text="needle"))
    _write_rows(data_dir / "artefacts.jsonl", rows)

    # Baseline: low is not in the unfiltered top 200.
    ids = [c["id"] for c in client.get("/api/creators").json()["creators"]]
    assert "low" not in ids

    created = _create("Low only")
    client.put(
        f"/api/people-lists/{created['id']}/members",
        json={"creator_id": "low", "member": True},
    )
    filtered = client.get(f"/api/creators?list_id={created['id']}").json()
    assert [c["id"] for c in filtered["creators"]] == ["low"]
    assert filtered["total"] == 1

    # Search composes with the list filter (intersection) before the cap.
    assert client.get(f"/api/creators?list_id={created['id']}&q=zzz").json()["creators"] == []
    assert [c["id"] for c in client.get(f"/api/creators?list_id={created['id']}&q=lo").json()["creators"]] == ["low"]


def test_filtered_total_and_fallback_before_limit(data_dir):
    _write_rows(
        data_dir / "artefacts.jsonl",
        [_row("@alice"), _row("@alice"), _row("@bob"), _row("unknown"), _row("unknown")],
    )
    created = _create("Some")
    for cid in ("alice", "bob", "unknown"):
        client.put(
            f"/api/people-lists/{created['id']}/members",
            json={"creator_id": cid, "member": True},
        )
    body = client.get(f"/api/creators?list_id={created['id']}&limit=1").json()
    assert len(body["creators"]) == 1
    assert body["total"] == 3
    assert body["fallback_buckets"] == 1


def test_unresolved_member_retained_but_omitted(data_dir):
    _write_rows(data_dir / "artefacts.jsonl", [_row("@alice")])
    created = _create("Future")
    client.put(
        f"/api/people-lists/{created['id']}/members",
        json={"creator_id": "ghost", "member": True},
    )
    # Not in the current aggregation …
    body = client.get(f"/api/creators?list_id={created['id']}").json()
    assert [c["id"] for c in body["creators"]] == []
    # … but retained in the sidecar for when that creator appears again.
    stored = {l["id"]: l for l in client.get("/api/people-lists").json()["lists"]}[created["id"]]
    assert stored["creator_ids"] == ["ghost"]


# --- US4: list ops never touch the canonical store / derived index --------


def test_list_operations_leave_artefact_bytes_identical(data_dir):
    rows = [_row("@alice"), _row("@bob")]
    store = data_dir / "artefacts.jsonl"
    _write_rows(store, rows)
    before = store.read_bytes()

    a = _create("Core")
    b = _create("Periphery")
    client.put(f"/api/people-lists/{a['id']}/members", json={"creator_id": "alice", "member": True})
    client.put(f"/api/people-lists/{b['id']}/members", json={"creator_id": "bob", "member": True})
    client.patch(f"/api/people-lists/{a['id']}", json={"name": "Inner"})
    client.delete(f"/api/people-lists/{b['id']}")
    client.get(f"/api/creators?list_id={a['id']}")

    assert store.read_bytes() == before
    assert not (data_dir / "index.db").exists()
    # The sidecar was actually written, and lives beside the store.
    assert (data_dir / "people-lists.json").exists()
