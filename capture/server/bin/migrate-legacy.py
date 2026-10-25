#!/usr/bin/env python3
"""migrate-legacy.py — one-time import of the legacy capture store into the
unified knowledge base (artefacts.jsonl).

Two sources, both mapped onto the instrument's flat node contract and POSTed to
`POST /api/ingest` with provenance ``legacy-import`` (the server applies the
dedup + sticky-guard upsert, so re-running this script is a no-op on data):

  1. the legacy SQLite (archive/backend/data.db, table ``ideas``) — 1,439
     bookmarks. Mapping: url→tweet_url, author derived from the url's handle,
     original_content→tweet_text, notes, and tldr/intent/tags/category carried
     as legacy extras. The legacy batch `timestamp` is carried as
     `legacy_timestamp` (used as the captured_at fallback when a node's status
     id does not decode).
  2. the legacy repost JSON exports (archive/backend/archive/twitter_reposts_*.json)
     — 587 reposts. Mapping: url→tweet_url, author, content→tweet_text, links.
     These carry no per-item timestamps (captured_at falls back to ingestion
     time when the snowflake does not decode).

The SQLite file is never modified (read-only). Rows without a /status/<id>
tweet_url cannot be keyed or timed by the server and are skipped and reported.

Usage:
    python bin/migrate-legacy.py                 # POST to a running server
    python bin/migrate-legacy.py --dry-run       # print counts, POST nothing
    python bin/migrate-legacy.py --db <path> --reposts-dir <dir> --url <base>

Paths default to the repo archive; each is overridable. Run against a copy of
data.db first (--dry-run + --db) to verify counts before the real import.
"""

import argparse
import glob
import json
import re
import sqlite3
import sys
from pathlib import Path

# Repo root = capture/server/bin/../../
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB = REPO_ROOT / "archive" / "backend" / "data.db"
DEFAULT_REPOSTS_DIR = REPO_ROOT / "archive" / "backend" / "archive"
DEFAULT_URL = "http://127.0.0.1:8765"

_STATUS_HANDLE_RE = re.compile(r"^https?://[^/]+/([^/]+)/status/(\d+)$")


def author_from_url(url) -> str:
    """Derive a @handle author from a status url (legacy ideas rows carry no
    author column; the handle is encoded in the url path)."""
    m = _STATUS_HANDLE_RE.match(url or "")
    if not m:
        return ""
    return "@" + m.group(1)


def read_ideas(db_path: Path) -> list:
    """Read legacy bookmark rows as flat ingest nodes. The DB is opened
    read-only and never modified."""
    nodes = []
    skipped = 0
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT url, original_content, notes, tldr, intent, tags, category, timestamp "
            "FROM ideas"
        ).fetchall()
    finally:
        con.close()
    for r in rows:
        url = r["url"] or ""
        node = {
            "tweet_url": url,
            "author": author_from_url(url),
            "tweet_text": r["original_content"] or "",
            "links": [],
            "parent_url": None,
        }
        if r["notes"]:
            node["notes"] = r["notes"]
        if r["tldr"]:
            node["tldr"] = r["tldr"]
        if r["intent"]:
            node["intent"] = r["intent"]
        if r["tags"]:
            node["tags"] = r["tags"]
        if r["category"]:
            node["category"] = r["category"]
        if r["timestamp"]:
            node["legacy_timestamp"] = r["timestamp"]
        if _STATUS_HANDLE_RE.match(url):
            nodes.append(node)
        else:
            skipped += 1
    return nodes, skipped


def read_reposts(reposts_dir: Path) -> list:
    """Read all legacy repost JSON exports as flat ingest nodes."""
    nodes = []
    skipped = 0
    pattern = str(reposts_dir / "twitter_reposts_*.json")
    for path in sorted(glob.glob(pattern)):
        with open(path, encoding="utf-8") as f:
            items = json.load(f)
        for it in items:
            url = it.get("url") or ""
            node = {
                "tweet_url": url,
                "author": it.get("author") or "",
                "tweet_text": it.get("content") or "",
                "links": it.get("links") or [],
                "parent_url": None,
            }
            if _STATUS_HANDLE_RE.match(url):
                nodes.append(node)
            else:
                skipped += 1
    return nodes, skipped


def post_ingest(nodes: list, base_url: str) -> dict | None:
    """POST a batch to /api/ingest. Returns the server counts or None on
    connection failure so the caller can report it clearly."""
    import urllib.request

    payload = json.dumps({"items": nodes, "provenance": "legacy-import"}).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/api/ingest",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # connection refused / http error
        print(f"  ! ingest POST failed: {exc}", file=sys.stderr)
        return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=str(DEFAULT_DB), help="path to legacy data.db")
    ap.add_argument(
        "--reposts-dir",
        default=str(DEFAULT_REPOSTS_DIR),
        help="directory holding twitter_reposts_*.json",
    )
    ap.add_argument("--url", default=DEFAULT_URL, help="capture server base URL")
    ap.add_argument("--dry-run", action="store_true", help="report counts, POST nothing")
    ap.add_argument(
        "--limit",
        type=int,
        default=0,
        help="only import the first N nodes (0 = no limit); useful for dry-runs",
    )
    args = ap.parse_args()

    db_path = Path(args.db)
    reposts_dir = Path(args.reposts_dir)

    ideas, ideas_skipped = read_ideas(db_path)
    reposts, reposts_skipped = read_reposts(reposts_dir)
    all_nodes = ideas + reposts
    if args.limit and args.limit > 0:
        all_nodes = all_nodes[: args.limit]

    print(f"legacy ideas  : {len(ideas)} valid, {ideas_skipped} skipped (no /status/<id>)")
    print(f"legacy reposts: {len(reposts)} valid, {reposts_skipped} skipped")
    print(f"total to import: {len(all_nodes)}")

    if args.dry_run:
        print("dry-run — nothing sent to the server.")
        return

    print(f"POSTing to {args.url}/api/ingest (provenance=legacy-import) …")
    result = post_ingest(all_nodes, args.url)
    if result is None:
        print("FAILED — is the capture server running on the target URL?", file=sys.stderr)
        sys.exit(1)
    print(f"server result: saved={result.get('saved')} "
          f"updated={result.get('updated')} skipped={result.get('skipped')}")
    print("done. (Re-run is a no-op: the server dedups by tweet id.)")


if __name__ == "__main__":
    main()