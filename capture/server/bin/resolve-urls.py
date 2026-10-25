#!/usr/bin/env python3
"""Resolve URLs seen in the capture store into the derived url-resolve sidecar.

The canonical store is read-only here: this tool collects http(s) links from
artefacts (and their curated children), optionally keeps only links from
creators in one people list, resolves them through HTTP redirects, and upserts
rows into ``<data parent>/derived/url-resolve.jsonl``.

Default batch behaviour: only URLs with no stored row are resolved. Fresh
successful rows are skipped; stale and failed rows wait for ``--refresh``,
which re-resolves every collected URL, even fresh ones.

Usage (from capture/server/):
    .venv/bin/python bin/resolve-urls.py
    .venv/bin/python bin/resolve-urls.py --list <list-id>
    .venv/bin/python bin/resolve-urls.py --refresh --limit 50
    .venv/bin/python bin/resolve-urls.py --data /tmp/artefacts.jsonl --json
"""

import argparse
import json
import os
import sys
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER_DIR))

import people_lists  # noqa: E402
import url_resolve  # noqa: E402
from index import creator_identity_key  # noqa: E402


def read_rows(path: Path) -> list:
    rows = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def collect_links(rows: list) -> list:
    """Distinct http(s) links from rows and their curated children, in order."""
    out = []
    seen = set()

    def visit(node):
        if not isinstance(node, dict):
            return
        for link in node.get("links") or []:
            # Captured links may be strings or old-style {url, text} objects.
            if isinstance(link, dict):
                link = link.get("url")
            try:
                key = url_resolve.normalize_url(link)
            except ValueError:
                continue
            if key not in seen:
                seen.add(key)
                out.append(key)
        for child in node.get("children") or []:
            visit(child)

    for row in rows:
        visit(row)
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", help="artefact JSONL file (default: CAPTURE_DATA or server data path)")
    parser.add_argument("--list", dest="list_id", help="only links from creators in this people list")
    parser.add_argument("--refresh", action="store_true", help="re-resolve every URL, including fresh rows")
    parser.add_argument("--limit", type=int, default=0, help="resolve at most N URLs")
    parser.add_argument("--delay", type=float, default=0.2, help="seconds between requests (default 0.2)")
    parser.add_argument("--json", action="store_true", help="print the result rows as JSON")
    args = parser.parse_args(argv)

    data_file = Path(args.data) if args.data else Path(
        os.environ.get("CAPTURE_DATA", SERVER_DIR / "data" / "artefacts.jsonl")
    )
    rows = read_rows(data_file)

    if args.list_id:
        store = people_lists.store_path(data_file)
        try:
            members = set(people_lists.get(store, args.list_id)["creator_ids"])
        except people_lists.ListError as exc:
            print(f"error: {exc.message}", file=sys.stderr)
            return 2
        rows = [row for row in rows if creator_identity_key(row)[0] in members]

    urls = collect_links(rows)
    if args.limit and args.limit > 0:
        urls = urls[: args.limit]

    store = url_resolve.store_path(data_file)
    results = url_resolve.resolve_batch(
        urls, store, refresh=args.refresh, delay=max(args.delay, 0.0)
    )
    resolved = [r for r in results if not r["skipped"]]
    failed = [r for r in resolved if (r["record"] or {}).get("kind") == "failed"]

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        print(f"collected={len(urls)} resolved={len(resolved)} skipped={len(urls) - len(resolved)} failed={len(failed)}")
        print(f"store={store}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
