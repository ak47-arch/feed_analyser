"""Tests for the derived URL-resolve sidecar, worker, read API, and CLI.

Run from capture/server/:
    .venv/bin/python -m pytest tests/ -q -k url_resolve

All network behaviour is a local redirect fixture server. The one GitHub case
uses an injected fetch so no live GitHub request is made. Every store lives in
a temporary directory; the real data directory is never touched.
"""

import importlib.util
import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import server as server_mod
import url_resolve
from server import app

client = TestClient(app)
SERVER_DIR = Path(__file__).resolve().parent.parent


# --- local redirect fixture -------------------------------------------------


class _RedirectHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (stdlib handler name)
        path = self.path.split("?", 1)[0]
        if path == "/short":
            self.send_response(302)
            self.send_header("Location", "/hop")
            self.end_headers()
        elif path == "/hop":
            self.send_response(301)
            self.send_header("Location", "/final?q=1#frag")
            self.end_headers()
        elif path == "/final":
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
        elif path == "/loop":
            self.send_response(302)
            self.send_header("Location", "/loop")
            self.end_headers()
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def log_message(self, *args):  # silence the test run
        pass


@pytest.fixture
def redirect_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


@pytest.fixture
def store(tmp_path):
    return tmp_path / "derived" / "url-resolve.jsonl"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """Point the server's data_path at a temp artefact file."""
    out = tmp_path / "artefacts.jsonl"
    monkeypatch.setattr(server_mod, "data_path", lambda: out)
    return tmp_path


# --- US1: schema, normalization, upsert, recovery --------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("  HTTPS://GitHub.COM:443/Owner/Repo/#frag  ", "https://github.com/Owner/Repo/"),
        ("http://Example.COM:80/a%2Fb?X=1#f", "http://example.com/a%2Fb?X=1"),
        ("https://example.com:8443/Path", "https://example.com:8443/Path"),
        ("https://example.com", "https://example.com"),
    ],
)
def test_normalize_url(raw, expected):
    assert url_resolve.normalize_url(raw) == expected


@pytest.mark.parametrize("raw", ["ftp://example.com/x", "javascript:alert(1)", "", "not a url"])
def test_normalize_rejects_non_http(raw):
    with pytest.raises(ValueError):
        url_resolve.normalize_url(raw)


def test_upsert_is_idempotent_and_keeps_first_timestamp(store):
    first = url_resolve.upsert(
        store,
        {
            "url_as_captured": "https://t.co/ABC",
            "resolved_url": "https://example.com/a",
            "kind": "other",
            "owner": None,
            "name": None,
            "error": None,
        },
        now="2026-01-01T00:00:00+00:00",
    )
    second = url_resolve.upsert(
        store,
        {
            "url_as_captured": "https://T.CO/ABC#x",
            "resolved_url": "https://github.com/Owner/Repo.git",
            "kind": "github_repo",
            "owner": "Owner",
            "name": "Repo",
            "error": None,
        },
        now="2026-02-01T00:00:00+00:00",
    )
    assert first["first_resolved_at"] == "2026-01-01T00:00:00+00:00"
    assert second["first_resolved_at"] == "2026-01-01T00:00:00+00:00"
    assert second["last_resolved_at"] == "2026-02-01T00:00:00+00:00"
    rows = url_resolve.load(store)
    assert len(rows) == 1
    assert rows[0]["schema_version"] == url_resolve.SCHEMA_VERSION
    assert rows[0]["kind"] == "github_repo"


def test_corrupt_file_recovers(store):
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text('{"url_as_captured": "https://a.example/x"}\n{truncated', encoding="utf-8")
    # Load keeps the good line and ignores the truncated one.
    assert [r["url_as_captured"] for r in url_resolve.load(store)] == ["https://a.example/x"]
    # An upsert rewrites a clean, complete store.
    url_resolve.upsert(
        store,
        {
            "url_as_captured": "https://b.example/y",
            "resolved_url": "https://b.example/y",
            "kind": "other",
            "owner": None,
            "name": None,
            "error": None,
        },
        now="2026-01-01T00:00:00+00:00",
    )
    assert len(url_resolve.load(store)) == 2
    assert not (store.parent / (store.name + ".tmp")).exists()
    # A corrupt non-JSON store reads as empty (rebuild by next write).
    store.write_text("not json at all\n", encoding="utf-8")
    assert url_resolve.load(store) == []


def test_read_oserror_fails_loudly_and_keeps_original(store, monkeypatch):
    url_resolve.upsert(
        store,
        {
            "url_as_captured": "https://t.co/keep",
            "resolved_url": "https://example.com/keep",
            "kind": "other",
            "owner": None,
            "name": None,
            "error": None,
        },
        now="2026-01-01T00:00:00+00:00",
    )
    original = store.read_bytes()
    real_read_text = Path.read_text

    def fail_store_read(self, *args, **kwargs):
        if self == store:
            raise OSError("simulated store read failure")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_store_read)

    with pytest.raises(OSError, match="simulated store read failure"):
        url_resolve.load(store)
    with pytest.raises(OSError, match="simulated store read failure"):
        url_resolve.upsert(
            store,
            {
                "url_as_captured": "https://t.co/new",
                "resolved_url": "https://example.com/new",
                "kind": "other",
                "owner": None,
                "name": None,
                "error": None,
            },
            now="2026-02-01T00:00:00+00:00",
        )
    assert store.read_bytes() == original


# --- US2: resolve worker ----------------------------------------------------


def test_resolve_follows_fixture_redirect_to_other(redirect_server):
    row = url_resolve.resolve_url(f"{redirect_server}/short")
    assert row["kind"] == "other"
    assert row["resolved_url"] == f"{redirect_server}/final?q=1#frag"
    assert row["owner"] is None and row["name"] is None
    assert row["error"] is None


def test_resolve_classifies_github_repo():
    # Injected fetch: a redirect would end at this GitHub URL. No network.
    def fake_fetch(url, timeout, max_redirects):
        return "https://github.com/Owner/Repo.git?tab=readme#top"

    row = url_resolve.resolve_url("https://t.co/short", fetch=fake_fetch)
    assert row["kind"] == "github_repo"
    assert row["owner"] == "Owner"
    assert row["name"] == "Repo"
    assert row["resolved_url"] == "https://github.com/Owner/Repo.git?tab=readme#top"


@pytest.mark.parametrize(
    "url, kind, owner, name",
    [
        ("https://github.com/Owner/Repo", "github_repo", "Owner", "Repo"),
        ("https://github.com/Owner/Repo.git", "github_repo", "Owner", "Repo"),
        ("https://github.com/Owner/Repo/", "github_repo", "Owner", "Repo"),
        ("https://github.com/Owner/Repo/tree/main?x=1", "github_repo", "Owner", "Repo"),
        ("https://github.com/Owner", "github_non_repo", None, None),
        ("https://github.com/", "github_non_repo", None, None),
        ("https://example.com/Owner/Repo", "other", None, None),
    ],
)
def test_classify(url, kind, owner, name):
    assert url_resolve.classify(url) == (kind, owner, name)


def test_resolve_http_failure_is_failed_with_error(redirect_server):
    row = url_resolve.resolve_url(f"{redirect_server}/missing")
    assert row["kind"] == "failed"
    assert row["resolved_url"] is None
    assert "404" in row["error"]


def test_resolve_redirect_cap_is_failed(redirect_server):
    row = url_resolve.resolve_url(f"{redirect_server}/loop")
    assert row["kind"] == "failed"
    assert row["error"]


# --- US3: read surface ------------------------------------------------------


def _seed(store, url, kind="other", **kwargs):
    payload = {
        "url_as_captured": url,
        "resolved_url": kwargs.get("resolved_url", "https://example.com/final"),
        "kind": kind,
        "owner": kwargs.get("owner"),
        "name": kwargs.get("name"),
        "error": kwargs.get("error"),
    }
    return url_resolve.upsert(store, payload, now=kwargs.get("now"))


def _assert_row_shape(row, url):
    assert row["url_as_captured"] == url
    for field in (
        "schema_version",
        "resolved_url",
        "kind",
        "owner",
        "name",
        "first_resolved_at",
        "last_resolved_at",
        "error",
    ):
        assert field in row


def test_read_single_stored_row(data_dir):
    path = url_resolve.store_path(data_dir / "artefacts.jsonl")
    _seed(path, "https://t.co/a", resolved_url="https://example.com/a")
    resp = client.get("/api/url-resolve", params={"url": "https://t.co/a"})
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"record"}
    _assert_row_shape(body["record"], "https://t.co/a")
    assert body["record"]["resolved_url"] == "https://example.com/a"


def test_read_missing_row_is_null(data_dir):
    resp = client.get("/api/url-resolve", params={"url": "https://t.co/missing"})
    assert resp.status_code == 200
    assert resp.json() == {"record": None}


def test_api_read_oserror_is_not_false_missing(data_dir, monkeypatch):
    path = url_resolve.store_path(data_dir / "artefacts.jsonl")
    _seed(path, "https://t.co/keep")
    original = path.read_bytes()
    real_read_text = Path.read_text

    def fail_store_read(self, *args, **kwargs):
        if self == path:
            raise OSError("simulated store read failure")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_store_read)
    resp = client.get("/api/url-resolve", params={"url": "https://t.co/keep"})
    assert resp.status_code == 500
    assert "record" not in resp.json()
    assert "resolve store read failed" in resp.json()["error"]
    assert path.read_bytes() == original


def test_batch_preserves_request_order(data_dir):
    path = url_resolve.store_path(data_dir / "artefacts.jsonl")
    _seed(path, "https://t.co/a")
    _seed(path, "https://t.co/c")
    resp = client.get(
        "/api/url-resolve",
        params=[("url", "https://t.co/c"), ("url", "https://t.co/missing"), ("url", "https://t.co/a")],
    )
    body = resp.json()
    assert [r["url"] for r in body["records"]] == [
        "https://t.co/c",
        "https://t.co/missing",
        "https://t.co/a",
    ]
    assert body["records"][0]["record"]["url_as_captured"] == "https://t.co/c"
    assert body["records"][1]["record"] is None
    assert body["records"][2]["record"]["url_as_captured"] == "https://t.co/a"


def test_read_does_not_resolve(data_dir, monkeypatch):
    path = url_resolve.store_path(data_dir / "artefacts.jsonl")
    _seed(path, "https://t.co/a")

    def boom(*args, **kwargs):
        raise AssertionError("read must not resolve")

    monkeypatch.setattr(url_resolve, "resolve_url", boom)
    resp = client.get("/api/url-resolve", params={"url": "https://t.co/a"})
    assert resp.status_code == 200
    assert resp.json()["record"]["kind"] == "other"


def test_explicit_refresh_resolves_and_writes_temp_sidecar(data_dir, monkeypatch):
    def fake_resolve(url, **kwargs):
        return {
            "url_as_captured": url_resolve.normalize_url(url),
            "resolved_url": "https://github.com/New/Project",
            "kind": "github_repo",
            "owner": "New",
            "name": "Project",
            "error": None,
        }

    monkeypatch.setattr(url_resolve, "resolve_url", fake_resolve)
    resp = client.get("/api/url-resolve", params={"url": "https://t.co/fresh", "refresh": "1"})
    assert resp.status_code == 200
    record = resp.json()["record"]
    assert record["kind"] == "github_repo"
    assert record["owner"] == "New"
    sidecar = data_dir / "derived" / "url-resolve.jsonl"
    assert sidecar.exists()
    assert url_resolve.find(sidecar, "https://t.co/fresh") is not None


# --- US4: batch freshness and CLI ------------------------------------------


def _batch_fixture(store, now):
    old = (now - timedelta(days=31)).isoformat()
    fresh = (now - timedelta(days=1)).isoformat()
    _seed(store, "https://t.co/fresh", kind="other", now=fresh)
    _seed(store, "https://t.co/stale", kind="other", now=old)
    _seed(store, "https://t.co/failed", kind="failed", error="boom", now=old)


def test_batch_without_refresh_only_resolves_missing(store, monkeypatch):
    now = datetime(2026, 10, 19, tzinfo=timezone.utc)
    _batch_fixture(store, now)
    calls = []

    def fake_resolve(url, **kwargs):
        calls.append(url)
        return {
            "url_as_captured": url_resolve.normalize_url(url),
            "resolved_url": "https://example.com/x",
            "kind": "other",
            "owner": None,
            "name": None,
            "error": None,
        }

    monkeypatch.setattr(url_resolve, "resolve_url", fake_resolve)
    urls = ["https://t.co/fresh", "https://t.co/stale", "https://t.co/failed", "https://t.co/missing"]
    results = url_resolve.resolve_batch(urls, store, now=now, delay=0)
    assert calls == ["https://t.co/missing"]
    assert [r["skipped"] for r in results] == [True, True, True, False]


def test_batch_refresh_resolves_even_fresh_rows(store, monkeypatch):
    now = datetime(2026, 10, 19, tzinfo=timezone.utc)
    _batch_fixture(store, now)
    calls = []

    def fake_resolve(url, **kwargs):
        calls.append(url)
        return {
            "url_as_captured": url_resolve.normalize_url(url),
            "resolved_url": "https://example.com/x",
            "kind": "other",
            "owner": None,
            "name": None,
            "error": None,
        }

    monkeypatch.setattr(url_resolve, "resolve_url", fake_resolve)
    urls = ["https://t.co/fresh", "https://t.co/stale", "https://t.co/failed"]
    results = url_resolve.resolve_batch(urls, store, refresh=True, now=now, delay=0)
    assert calls == urls
    assert all(not r["skipped"] for r in results)


def test_cli_over_fixture_artefacts(tmp_path, monkeypatch):
    data = tmp_path / "artefacts.jsonl"
    data.write_text(
        "\n".join(
            json.dumps(
                {
                    "tweet_url": f"https://x.com/u/status/{i}",
                    "author": "@u",
                    "links": [url],
                }
            )
            for i, url in enumerate(
                ["https://t.co/fresh", "https://t.co/stale", "https://t.co/failed", "https://t.co/new"],
                1,
            )
        )
        + "\n",
        encoding="utf-8",
    )
    now = datetime(2026, 10, 19, tzinfo=timezone.utc)
    store = url_resolve.store_path(data)
    _batch_fixture(store, now)
    calls = []

    def fake_resolve(url, **kwargs):
        calls.append(url)
        return {
            "url_as_captured": url_resolve.normalize_url(url),
            "resolved_url": "https://example.com/x",
            "kind": "other",
            "owner": None,
            "name": None,
            "error": None,
        }

    monkeypatch.setattr(url_resolve, "resolve_url", fake_resolve)
    spec = importlib.util.spec_from_file_location("resolve_urls_cli", SERVER_DIR / "bin" / "resolve-urls.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)

    assert cli.main(["--data", str(data), "--delay", "0"]) == 0
    assert calls == ["https://t.co/new"]

    calls.clear()
    assert cli.main(["--data", str(data), "--delay", "0", "--refresh", "--json"]) == 0
    assert sorted(calls) == [
        "https://t.co/failed",
        "https://t.co/fresh",
        "https://t.co/new",
        "https://t.co/stale",
    ]


def test_cli_resolves_dict_form_links(tmp_path, monkeypatch):
    # Captures may store a link as an object with a url key; resolve it.
    data = tmp_path / "artefacts.jsonl"
    data.write_text(
        json.dumps(
            {
                "tweet_url": "https://x.com/u/status/1",
                "author": "@u",
                "links": [{"url": "https://t.co/dict", "text": "essay"}],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    before = data.read_text(encoding="utf-8")
    calls = []

    def fake_resolve(url, **kwargs):
        calls.append(url)
        return {
            "url_as_captured": url_resolve.normalize_url(url),
            "resolved_url": "https://example.com/dict",
            "kind": "other",
            "owner": None,
            "name": None,
            "error": None,
        }

    monkeypatch.setattr(url_resolve, "resolve_url", fake_resolve)
    spec = importlib.util.spec_from_file_location(
        "resolve_urls_cli_dict", SERVER_DIR / "bin" / "resolve-urls.py"
    )
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)

    assert cli.main(["--data", str(data), "--delay", "0"]) == 0
    assert calls == ["https://t.co/dict"]
    row = url_resolve.find(url_resolve.store_path(data), "https://t.co/dict")
    assert row is not None and row["kind"] == "other"
    assert data.read_text(encoding="utf-8") == before


def test_cli_scopes_by_people_list(tmp_path, monkeypatch):
    data = tmp_path / "artefacts.jsonl"
    data.write_text(
        "\n".join(
            json.dumps(
                {
                    "tweet_url": f"https://x.com/{handle}/status/{i}",
                    "author": f"@{handle}",
                    "author_handle": handle,
                    "links": [f"https://t.co/{handle}"],
                }
            )
            for i, handle in enumerate(("alice", "bob"), 1)
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "people-lists.json").write_text(
        json.dumps(
            {
                "version": 1,
                "lists": [{"id": "core", "name": "Core", "creator_ids": ["alice"]}],
            }
        ),
        encoding="utf-8",
    )
    calls = []

    def fake_resolve(url, **kwargs):
        calls.append(url)
        return {
            "url_as_captured": url_resolve.normalize_url(url),
            "resolved_url": "https://example.com/member",
            "kind": "other",
            "owner": None,
            "name": None,
            "error": None,
        }

    monkeypatch.setattr(url_resolve, "resolve_url", fake_resolve)
    spec = importlib.util.spec_from_file_location(
        "resolve_urls_cli_list", SERVER_DIR / "bin" / "resolve-urls.py"
    )
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)

    assert cli.main(["--data", str(data), "--list", "core", "--delay", "0"]) == 0
    assert calls == ["https://t.co/alice"]
