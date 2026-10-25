"""Contract tests for the list-scoped Projects strip API (US1–US3).

The API joins member artefacts' links to the derived url-resolve sidecar.
Only ``kind=github_repo`` rows become projects; reads never resolve live.

Run from capture/server/:
    .venv/bin/python -m pytest tests/ -q -k project
"""

import json

import pytest
from fastapi.testclient import TestClient

import server as server_mod
import url_resolve
from server import app

client = TestClient(app)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    out = tmp_path / "artefacts.jsonl"
    monkeypatch.setattr(server_mod, "data_path", lambda: out)
    return tmp_path


def _write_artefacts(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )


def _row(author, tweet_id, links):
    return {
        "tweet_url": f"https://x.com/{author}/status/{tweet_id}",
        "author": f"@{author}",
        "author_handle": author,
        "links": links,
        "captured_at": "2026-10-01T00:00:00+00:00",
    }


def _seed(path, url, *, kind, resolved_url=None, owner=None, name=None):
    url_resolve.upsert(
        path,
        {
            "url_as_captured": url,
            "resolved_url": resolved_url,
            "kind": kind,
            "owner": owner,
            "name": name,
            "error": None if kind != "failed" else "boom",
        },
        now="2026-10-01T00:00:00+00:00",
    )


def _list_with(name, members):
    created = client.post("/api/people-lists", json={"name": name}).json()
    for member in members:
        resp = client.put(
            f"/api/people-lists/{created['id']}/members",
            json={"creator_id": member, "member": True},
        )
        assert resp.status_code == 200, resp.text
    return created


def _projects(list_id):
    resp = client.get(f"/api/people-lists/{list_id}/projects")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_empty_resolve_store_yields_explicit_empty_projects(data_dir):
    created = _list_with("core", ["alice"])
    _write_artefacts(
        data_dir / "artefacts.jsonl",
        [_row("alice", 1, ["https://t.co/unresolved"])],
    )

    body = _projects(created["id"])
    assert body["projects"] == []
    assert body["unresolved"] == 1


def test_two_authors_same_repo_increments_sightings_and_author_count(data_dir):
    store = url_resolve.store_path(data_dir / "artefacts.jsonl")
    _seed(
        store,
        "https://t.co/alice",
        kind="github_repo",
        resolved_url="https://github.com/Org/Repo",
        owner="Org",
        name="Repo",
    )
    _seed(
        store,
        "https://t.co/bob",
        kind="github_repo",
        resolved_url="https://github.com/Org/Repo",
        owner="Org",
        name="Repo",
    )
    _write_artefacts(
        data_dir / "artefacts.jsonl",
        [
            _row("alice", 1, ["https://t.co/alice"]),
            _row("bob", 2, [{"url": "https://t.co/bob", "text": "repo"}]),
        ],
    )
    created = _list_with("core", ["alice", "bob"])

    body = _projects(created["id"])
    assert len(body["projects"]) == 1
    project = body["projects"][0]
    assert project["full_name"] == "Org/Repo"
    assert project["resolved_url"] == "https://github.com/Org/Repo"
    assert project["sightings"] == 2
    assert project["author_count"] == 2


def test_non_member_and_duplicate_links_do_not_inflate_counts(data_dir):
    store = url_resolve.store_path(data_dir / "artefacts.jsonl")
    _seed(
        store,
        "https://t.co/alice",
        kind="github_repo",
        resolved_url="https://github.com/Org/Repo",
        owner="Org",
        name="Repo",
    )
    _seed(
        store,
        "https://t.co/alice2",
        kind="github_repo",
        resolved_url="https://github.com/Org/Repo",
        owner="Org",
        name="Repo",
    )
    _seed(
        store,
        "https://t.co/carol",
        kind="github_repo",
        resolved_url="https://github.com/Other/Project",
        owner="Other",
        name="Project",
    )
    _write_artefacts(
        data_dir / "artefacts.jsonl",
        [
            _row("alice", 1, ["https://t.co/alice", "https://t.co/alice2"]),
            _row("carol", 2, ["https://t.co/carol"]),
        ],
    )
    created = _list_with("core", ["alice"])

    body = _projects(created["id"])
    assert [p["full_name"] for p in body["projects"]] == ["Org/Repo"]
    assert body["projects"][0]["sightings"] == 1
    assert body["projects"][0]["author_count"] == 1


def test_only_github_repo_kinds_are_listed(data_dir):
    store = url_resolve.store_path(data_dir / "artefacts.jsonl")
    _seed(
        store,
        "https://t.co/repo",
        kind="github_repo",
        resolved_url="https://github.com/Org/Repo",
        owner="Org",
        name="Repo",
    )
    _seed(
        store,
        "https://t.co/other",
        kind="other",
        resolved_url="https://example.com/essay",
    )
    _seed(
        store,
        "https://t.co/org",
        kind="github_non_repo",
        resolved_url="https://github.com/Org",
    )
    _seed(store, "https://t.co/failed", kind="failed")
    _write_artefacts(
        data_dir / "artefacts.jsonl",
        [
            _row(
                "alice",
                1,
                [
                    "https://t.co/repo",
                    "https://t.co/other",
                    "https://t.co/org",
                    "https://t.co/failed",
                ],
            )
        ],
    )
    created = _list_with("core", ["alice"])

    body = _projects(created["id"])
    assert [p["full_name"] for p in body["projects"]] == ["Org/Repo"]
    assert body["unresolved"] == 0


def test_read_never_resolves_live(data_dir, monkeypatch):
    store = url_resolve.store_path(data_dir / "artefacts.jsonl")
    _seed(
        store,
        "https://t.co/repo",
        kind="github_repo",
        resolved_url="https://github.com/Org/Repo",
        owner="Org",
        name="Repo",
    )
    _write_artefacts(
        data_dir / "artefacts.jsonl", [_row("alice", 1, ["https://t.co/repo"])]
    )
    created = _list_with("core", ["alice"])

    def boom(*args, **kwargs):
        raise AssertionError("projects read must not resolve")

    monkeypatch.setattr(url_resolve, "resolve_url", boom)
    body = _projects(created["id"])
    assert body["projects"][0]["full_name"] == "Org/Repo"


def test_unknown_list_is_404(data_dir):
    resp = client.get("/api/people-lists/nope/projects")
    assert resp.status_code == 404
    assert resp.json()["status"] == "error"


def test_sidecar_read_error_is_loud(data_dir, monkeypatch):
    created = _list_with("core", ["alice"])

    def boom(path):
        raise OSError("simulated store read failure")

    monkeypatch.setattr(url_resolve, "load", boom)
    resp = client.get(f"/api/people-lists/{created['id']}/projects")
    assert resp.status_code == 500
    assert "resolve store read failed" in resp.json()["error"]
    assert "projects" not in resp.json()
