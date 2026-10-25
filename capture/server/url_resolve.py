"""Derived URL-resolve sidecar for the capture server.

Captured links often arrive as shorteners (`t.co`, …) or hosts that redirect
to a project page. This module keeps a **derived** resolve layer beside the
artefact store: it follows HTTP redirects only, classifies the final URL, and
upserts one row per normalized captured URL into
``<data parent>/derived/url-resolve.jsonl``. It never mutates
``artefacts.jsonl`` or its ``links``.

Schema version 1 — one JSON object per line::

    {
      "schema_version": 1,
      "url_as_captured": "https://t.co/abc",   # normalized upsert key
      "resolved_url": "https://github.com/owner/repo" | null,
      "kind": "github_repo" | "github_non_repo" | "other" | "failed",
      "owner": "owner" | null,
      "name": "repo" | null,
      "first_resolved_at": "2026-10-19T12:00:00+00:00",
      "last_resolved_at": "2026-10-19T12:00:00+00:00",
      "error": null | "HTTP Error 404: Not Found"
    }

Writes replace the file atomically (temp file + ``os.replace``), so a crash
can never leave a truncated store. A missing or corrupt line is ignored; the
next upsert rewrites a clean store.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

SCHEMA_VERSION = 1
STORE_NAME = "url-resolve.jsonl"
USER_AGENT = "capture-url-resolve/1 (+local; http redirects only)"
MAX_REDIRECTS = 10
TIMEOUT_SECONDS = 10
DEFAULT_PORTS = {"http": 80, "https": 443}


def store_path(data_file: Path | None = None) -> Path:
    """Sidecar beside the configured artefact store, under ``derived/``."""
    if data_file is None:
        default = Path(__file__).resolve().parent / "data" / "artefacts.jsonl"
        data_file = Path(os.environ.get("CAPTURE_DATA", default))
    return Path(data_file).parent / "derived" / STORE_NAME


def normalize_url(url) -> str:
    """Return the upsert key for a captured URL.

    Trim whitespace; lowercase scheme and host; remove the scheme's default
    port and the fragment. Preserve path case, a trailing slash, the query
    string, and percent-encoding. Reject anything that is not http(s).
    """
    raw = "" if url is None else str(url).strip()
    if not raw:
        raise ValueError("url is required")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"invalid url {raw!r}") from exc
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise ValueError(f"url must be http(s): {raw!r}")
    host = (parts.hostname or "").lower()
    if not host:
        raise ValueError(f"url must carry a host: {raw!r}")
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = host
    if parts.username is not None:
        userinfo = parts.username
        if parts.password is not None:
            userinfo += ":" + parts.password
        netloc = f"{userinfo}@{netloc}"
    if port is not None and port != DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{port}"
    return urlunsplit((scheme, netloc, parts.path, parts.query, ""))


def classify(url) -> tuple[str, str | None, str | None]:
    """Classify a final URL as github_repo / github_non_repo / other.

    Identity ignores query, fragment, and a trailing ``.git``. Any two
    non-empty path segments on github.com form a repo; fewer are org-only.
    """
    parts = urlsplit(str(url))
    host = (parts.hostname or "").lower()
    if host == "www.github.com":
        host = "github.com"
    if host != "github.com":
        return "other", None, None
    segments = [s for s in parts.path.split("/") if s]
    if len(segments) < 2:
        return "github_non_repo", None, None
    owner, name = segments[0], segments[1]
    if name.lower().endswith(".git"):
        name = name[:-4]
    if not name:
        return "github_non_repo", None, None
    return "github_repo", owner, name


def _http_fetch(url: str, timeout: float, max_redirects: int) -> str:
    """Follow HTTP redirects and return the final URL. GET, no body read."""
    handler = HTTPRedirectHandler()
    handler.max_redirections = max_redirects
    opener = build_opener(handler)
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with opener.open(request, timeout=timeout) as response:
        return response.geturl()


def resolve_url(
    url,
    *,
    timeout: float = TIMEOUT_SECONDS,
    max_redirects: int = MAX_REDIRECTS,
    fetch=None,
) -> dict:
    """Resolve one URL through HTTP redirects and classify the final URL.

    Failures never raise: they return ``kind="failed"`` with error text, so a
    batch fails one entry and not the process. A non-http(s) input is a
    programming/user error and raises ``ValueError`` at normalization time.
    """
    capture_key = normalize_url(url)
    timeout = min(float(timeout), TIMEOUT_SECONDS)
    max_redirects = min(int(max_redirects), MAX_REDIRECTS)
    use_fetch = fetch or _http_fetch
    try:
        resolved_url = use_fetch(capture_key, timeout, max_redirects)
        kind, owner, name = classify(resolved_url)
        return {
            "url_as_captured": capture_key,
            "resolved_url": resolved_url,
            "kind": kind,
            "owner": owner,
            "name": name,
            "error": None,
        }
    except (HTTPError, URLError, OSError, ValueError) as exc:
        return {
            "url_as_captured": capture_key,
            "resolved_url": None,
            "kind": "failed",
            "owner": None,
            "name": None,
            "error": str(exc) or exc.__class__.__name__,
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {
            "url_as_captured": capture_key,
            "resolved_url": None,
            "kind": "failed",
            "owner": None,
            "name": None,
            "error": str(exc) or exc.__class__.__name__,
        }


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load(path: Path) -> list[dict]:
    """Read well-formed rows. A missing or corrupt file reads as empty."""
    target = Path(path)
    if not target.exists():
        return []
    # A read I/O error must propagate: treating it as empty would let an
    # upsert replace the existing store from that false empty state.
    text = target.read_text(encoding="utf-8")
    rows: list[dict] = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and row.get("url_as_captured"):
            rows.append(row)
    return rows


def _atomic_write(path: Path, rows: list[dict]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def find(path: Path, url) -> dict | None:
    """Return the stored row for a captured URL (normalized lookup)."""
    key = normalize_url(url)
    for row in load(path):
        if row.get("url_as_captured") == key:
            return row
    return None


def upsert(path: Path, result: dict, now: str | None = None) -> dict:
    """Upsert one resolve result by normalized captured URL.

    Idempotent: the first ``first_resolved_at`` is kept and
    ``last_resolved_at`` refreshes. Writes the whole store atomically.
    """
    stamp = now or now_iso()
    key = normalize_url(result.get("url_as_captured"))
    row = {
        "schema_version": SCHEMA_VERSION,
        "url_as_captured": key,
        "resolved_url": result.get("resolved_url"),
        "kind": result.get("kind"),
        "owner": result.get("owner"),
        "name": result.get("name"),
        "first_resolved_at": result.get("first_resolved_at") or stamp,
        "last_resolved_at": stamp,
        "error": result.get("error"),
    }
    rows = load(path)
    replaced = False
    for i, existing in enumerate(rows):
        if existing.get("url_as_captured") == key:
            row["first_resolved_at"] = existing.get("first_resolved_at") or stamp
            rows[i] = row
            replaced = True
            break
    if not replaced:
        rows.append(row)
    _atomic_write(path, rows)
    return row


def resolve_and_store(
    path: Path,
    url,
    *,
    fetch=None,
    now: str | None = None,
    timeout: float = TIMEOUT_SECONDS,
    max_redirects: int = MAX_REDIRECTS,
) -> dict:
    """Resolve one URL and upsert the result. Returns the stored row."""
    result = resolve_url(url, timeout=timeout, max_redirects=max_redirects, fetch=fetch)
    return upsert(path, result, now=now)


def resolve_batch(
    urls,
    path: Path,
    *,
    refresh: bool = False,
    fetch=None,
    now: datetime | None = None,
    delay: float = 0.0,
) -> list[dict]:
    """Resolve a batch from the sidecar's freshness rules.

    Without ``refresh``, only URLs with no row are resolved: fresh successful
    rows are skipped, and stale or failed rows wait for an explicit refresh.
    With ``refresh``, every URL is resolved again, even when fresh.

    Returns ``[{"url": requested, "record": row|None, "skipped": bool}, …]``
    in request order. One URL failure is a failed row, never an exception.
    """
    stamp = now or datetime.now(timezone.utc)
    results = []
    for i, url in enumerate(urls):
        key = normalize_url(url)  # invalid input is a caller error
        existing = find(path, key)
        if existing is not None and not refresh:
            results.append({"url": key, "record": existing, "skipped": True})
            continue
        if delay and i:
            time.sleep(delay)
        row = resolve_and_store(path, key, fetch=fetch, now=stamp.isoformat())
        results.append({"url": key, "record": row, "skipped": False})
    return results
