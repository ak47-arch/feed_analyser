#!/usr/bin/env python3
"""One-off US2 tool: diagnose handle-less rows and backfill derivable handles.

The People aggregation (server.py /api/creators) keys on the canonical
``author_handle``. Legacy rows and scrape-fallback rows may carry a raw author
string from which no handle can be derived (e.g. "Maran"); those form a
*visible* fallback bucket rather than being silently merged or dropped.

This tool:

  1. reads the canonical store (data/artefacts.jsonl),
  2. classifies every row that lacks a usable handle —
       - ``derivable``     : ``normalize_author_handle`` recovers a handle
       - ``not-derivable`` : no @handle in the raw author string
     and tags the provenance family (``legacy`` vs ``scrape-fallback``),
  3. writes ``author_handle`` back into the JSONL for the derivable rows
     (idempotent; rows that already carry one are untouched), and
  4. writes a per-row report so every decision is named, never silent.

Usage (from capture/server/):
    .venv/bin/python bin/backfill-handles.py            # apply (default)
    .venv/bin/python bin/backfill-handles.py --dry-run  # report only
    .venv/bin/python bin/backfill-handles.py --artefacts PATH --report PATH
"""

import argparse
import json
import sys
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER_DIR))

from index import normalize_author_handle  # noqa: E402

DEFAULT_DATA_DIR = SERVER_DIR / "data"


def read_rows(path: Path) -> list:
    rows = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def write_rows(rows: list, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def provenance_family(row: dict) -> str:
    return "legacy" if row.get("provenance") == "legacy-import" else "scrape-fallback"


def classify_row(row: dict) -> tuple[str, str | None]:
    """Return (class, handle). ``already`` rows already carry author_handle."""
    if row.get("author_handle"):
        return "already", row["author_handle"]
    handle = normalize_author_handle(row.get("author"))
    if handle:
        return "derivable", handle
    return "not-derivable", None


def run(artefacts: Path, report: Path | None, apply: bool) -> dict:
    rows = read_rows(artefacts)
    counts = {"already": 0, "derivable": 0, "not-derivable": 0}
    report_lines = [
        "# Handle backfill report (US2)",
        "",
        f"Store: {artefacts}",
        f"Rows: {len(rows)}",
        "",
        "| # | status id | family | class | raw author | handle |",
        "|---|---|---|---|---|---|",
    ]
    backfilled = 0
    for i, row in enumerate(rows):
        cls, handle = classify_row(row)
        counts[cls] += 1
        raw = (row.get("author") or "").replace("|", "\\|").replace("\n", " ")
        sid = ""
        url = str(row.get("tweet_url", ""))
        if "/status/" in url:
            sid = url.rsplit("/status/", 1)[1].split("?")[0]
        report_lines.append(
            f"| {i} | {sid} | {provenance_family(row)} | {cls} | {raw} | {handle or ''} |"
        )
        if cls == "derivable":
            if apply:
                row["author_handle"] = handle
            backfilled += 1
    if apply and backfilled:
        write_rows(rows, artefacts)
    report_lines += [
        "",
        "## Summary",
        "",
        f"- already had a handle: {counts['already']}",
        f"- derivable (backfilled): {backfilled if apply else counts['derivable']}",
        f"- not-derivable (visible fallback bucket): {counts['not-derivable']}",
        "",
    ]
    text = "\n".join(report_lines) + "\n"
    if report is not None:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(text, encoding="utf-8")
    else:
        print(text)
    return {
        "counts": counts,
        "backfilled": backfilled if apply else counts["derivable"],
        "applied": apply and backfilled > 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Diagnose + backfill artefact author handles (US2)")
    parser.add_argument("--artefacts", default=None, help="path to artefacts.jsonl")
    parser.add_argument("--report", default=None, help="write the per-row report here (default: stdout)")
    parser.add_argument("--dry-run", action="store_true", help="report only, do not write handles")
    args = parser.parse_args()

    artefacts = Path(args.artefacts) if args.artefacts else DEFAULT_DATA_DIR / "artefacts.jsonl"
    report = Path(args.report) if args.report else None
    result = run(artefacts, report, apply=not args.dry_run)
    verb = "backfilled" if result["applied"] else "to backfill"
    print(f"{result['backfilled']} row(s) {verb}; {result['counts']['not-derivable']} not-derivable.")


if __name__ == "__main__":
    main()
