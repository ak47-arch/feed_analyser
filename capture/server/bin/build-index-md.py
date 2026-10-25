#!/usr/bin/env python3
"""Render the capture knowledge base's navigable markdown index (data/INDEX.md).

The capture KB is read through APIs (/search over the FTS5 index) — but the
factory's own knowledge base starts from a skimmable markdown file you open
and click through. This script gives the capture KB the same entry layer:

    INDEX.md (skim) -> artefact.md (curated answer) -> session.jsonl (evidence)

The output is DERIVED — like data/index.db it is throwaway, rebuilt any time
from the canonical source (data/artefacts.jsonl). One line per capture:
tweet_url · author · answer/tweet-text summary · link to the co-located
artefact.md when one exists, grouped by capture date.

Usage (from capture/server/):
    .venv/bin/python bin/build-index-md.py

Options:
    --artefacts PATH   alternative artefacts.jsonl (default: data/artefacts.jsonl)
    --output PATH      alternative INDEX.md path (default: data/INDEX.md)
    --verbose          print the capture count
"""

import html
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

# Make server/ importable when run as a script from anywhere.
SERVER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER_DIR))

DEFAULT_DATA_DIR = SERVER_DIR / "data"


def parse_capture_line(raw: str):
    """Parse one artefacts.jsonl line into a capture dict, or None.

    Mirrors the server's tolerance (see artefact derivation, PR #3): malformed
    JSON and non-object lines (e.g. a stray plain-text line) are skipped, never
    fatal — the canonical file may hold anything history put in it.
    """
    try:
        record = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(record, dict):
        return None
    return record


def capture_date(record) -> str:
    """Extract the YYYY-MM-DD capture date (server-stamped `captured_at`)."""
    stamp = record.get("captured_at") or ""
    return stamp[:10] if stamp else "unknown date"


def author_display(record) -> str:
    """Human author for the index line: first non-empty line of `author`."""
    author = (record.get("author") or "").strip()
    return author.splitlines()[0].strip() if author else "unknown author"


def summary_display(record, max_len: int = 100) -> str:
    """One-line summary: first line of the artefact answer, else tweet text.

    Agent-enriched captures surface *what was concluded* (the medium layer);
    plain captures fall back to the tweet's own text; empty text is said so.
    Markdown bold and the answer's wrapping are trimmed for skimmability.
    """
    artefact = record.get("artefact") or {}
    source = ""
    if isinstance(artefact, dict):
        source = artefact.get("answer") or ""
    if not source:
        source = record.get("tweet_text") or ""
    for line in source.splitlines():
        line = line.replace("**", "").strip()
        if line:
            break
    else:
        return "(no text)"
    if len(line) > max_len:
        line = line[: max_len - 1].rstrip() + "…"
    return line


def artefact_link(record) -> str:
    """Markdown link to the capture's artefact.md, relative to data/.

    Only agent-enriched captures have a session; the link is emitted only
    when the file actually exists on disk (older agent captures pre-date the
    artefact record and have no artefact.md).
    """
    agent = record.get("agent") or {}
    session_file = agent.get("sessionFile") if isinstance(agent, dict) else None
    if not session_file:
        return ""
    relative = Path(session_file).parent / "artefact.md"
    if not (DEFAULT_DATA_DIR / relative).exists():
        return ""
    return f" → [answer]({html.escape(relative.as_posix())})"


def render_index(captures: list, generated_at: str) -> str:
    """Render the full INDEX.md text: grouped by date, newest date first."""
    by_date = defaultdict(list)
    for record in captures:
        by_date[capture_date(record)].append(record)

    lines = [
        "# Capture Knowledge Base — Index",
        "",
        f"Derived from `artefacts.jsonl` · {len(captures)} capture(s) · generated {generated_at}",
        "",
        "Skim here, open an [answer] for the curated conclusion, dive into the",
        "linked `session.jsonl` for the verbatim evidence. Rebuild:",
        "`bin/build-index-md.py`.",
        "",
    ]
    for date in sorted(by_date, reverse=True):
        lines.append(f"## {date}")
        lines.append("")
        for record in by_date[date]:
            url = html.escape(record.get("tweet_url") or "(missing url)")
            lines.append(
                f"- [{author_display(record)}]({url})"
                f" — {summary_display(record)}"
                f"{artefact_link(record)}"
            )
        lines.append("")
    return "\n".join(lines)


def build_index_md(artefacts_path: Path) -> str:
    """Read artefacts.jsonl and return the rendered INDEX.md text."""
    captures = []
    with artefacts_path.open(encoding="utf-8") as fh:
        for raw in fh:
            record = parse_capture_line(raw)
            if record is not None:
                captures.append(record)
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return render_index(captures, generated)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Render the capture KB's navigable INDEX.md")
    parser.add_argument("--artefacts", default=None, help="path to artefacts.jsonl")
    parser.add_argument("--output", default=None, help="output INDEX.md path")
    parser.add_argument("--verbose", action="store_true", help="print the capture count")
    args = parser.parse_args()

    artefacts = Path(args.artefacts) if args.artefacts else DEFAULT_DATA_DIR / "artefacts.jsonl"
    output = Path(args.output) if args.output else DEFAULT_DATA_DIR / "INDEX.md"

    text = build_index_md(artefacts)
    output.write_text(text, encoding="utf-8")

    count = sum(1 for line in text.splitlines() if line.startswith("- ["))
    if args.verbose:
        print(f"Wrote {output} ({count} capture(s) from {artefacts})")
    else:
        print(f"Wrote {output}")


if __name__ == "__main__":
    main()
