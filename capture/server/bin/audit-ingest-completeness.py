#!/usr/bin/env python3
"""US4 tool: measure ingest completeness against the user's X data archive.

Ground truth is the user's X data archive ``tweet.js`` (the complete retweet
history with timestamps). This tool:

  1. parses the archive and extracts the repost list (status ids + urls),
  2. loads the capture store's stored status ids,
  3. diffs archive vs store and names every missing post with a reason class,
  4. emits a report plus a backfill candidate list for the posts the audit
     proves missing *and* still live (fed to the existing profile-scrape
     ingest flow — this tool never writes the store itself).

Reason classes
--------------
  never-ingested      missing from the store; with --probe and a 2xx it is
                      still live and is a backfill candidate (without --probe
                      all cleanly-parsed missing rows get this class)
  deleted             --probe saw HTTP 404/410, or the id is listed in
                      --unavailable-file
  no-longer-available --probe failed for another reason (blocked/timeout/…),
                      so liveness is unknown
  parse-failure       an archive repost entry whose status id could not be read

Usage (from capture/server/):
    .venv/bin/python bin/audit-ingest-completeness.py --archive /path/to/tweet.js
    .venv/bin/python bin/audit-ingest-completeness.py --archive tweet.js \
        --artefacts data/artefacts.jsonl --report data/ingest-audit.md \
        --backfill-out data/backfill-candidates.txt --probe
"""

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER_DIR))

DEFAULT_DATA_DIR = SERVER_DIR / "data"

REASONS = ("never-ingested", "deleted", "no-longer-available", "parse-failure")


def parse_tweet_js(path: Path) -> list:
    """Parse an X data-archive tweet.js into its list of tweet objects.

    The file is JavaScript (``window.YTD.tweet.part0 = [ … ];``); the JSON
    payload is the outermost [...] array. An empty archive yields [].
    """
    text = path.read_text(encoding="utf-8")
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1 or end < start:
        return []
    data = json.loads(text[start : end + 1])
    return [d.get("tweet", d) for d in data if isinstance(d, dict)]


def reposts_from_archive(tweets: list) -> tuple[list, list]:
    """Return (reposts, parse_failures) from archive tweet objects.

    A repost is a ``retweeted`` entry; its status id is
    ``retweeted_status_id_str`` (fallback ``retweeted_status_id``). A repost
    entry without a readable id is a parse-failure.
    """
    reposts = []
    failures = []
    for t in tweets:
        if not (t.get("retweeted") or t.get("retweeted_status_id_str")):
            continue
        sid = t.get("retweeted_status_id_str") or t.get("retweeted_status_id")
        if not sid:
            failures.append(t)
            continue
        sid = str(sid)
        screen = t.get("retweeted_status_user_screen_name") or "i"
        reposts.append({"id": sid, "url": f"https://x.com/{screen}/status/{sid}"})
    return reposts, failures


def stored_status_ids(artefacts: Path) -> set:
    ids = set()
    if not artefacts.exists():
        return ids
    for line in artefacts.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        url = str(row.get("tweet_url", ""))
        if "/status/" in url:
            ids.add(url.rsplit("/status/", 1)[1].split("?")[0])
    return ids


def probe_live(url: str, timeout: float = 8.0) -> str:
    """Return the reason class implied by a live HTTP probe of a tweet url."""
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "capture-audit/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout):
            return "never-ingested"
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            return "deleted"
        return "no-longer-available"
    except Exception:
        return "no-longer-available"


def load_unavailable(path: Path | None) -> set:
    if path is None or not path.exists():
        return set()
    return {ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()}


def run(archive: Path, artefacts: Path, report: Path | None, backfill_out: Path | None,
        probe: bool, unavailable: Path | None) -> dict:
    tweets = parse_tweet_js(archive)
    reposts, parse_failures = reposts_from_archive(tweets)
    stored = stored_status_ids(artefacts)
    gone = load_unavailable(unavailable)

    by_id = {}
    for r in reposts:
        by_id.setdefault(r["id"], r)

    missing = []
    for sid, r in by_id.items():
        if sid in stored:
            continue
        if sid in gone:
            reason = "deleted"
        elif probe:
            reason = probe_live(r["url"])
        else:
            reason = "never-ingested"
        missing.append({"id": sid, "url": r["url"], "reason": reason})

    counts = {reason: 0 for reason in REASONS}
    for m in missing:
        counts[m["reason"]] += 1
    counts["parse-failure"] += len(parse_failures)

    backfill = [m["url"] for m in missing if m["reason"] == "never-ingested"]
    if backfill_out is not None:
        backfill_out.parent.mkdir(parents=True, exist_ok=True)
        backfill_out.write_text("\n".join(backfill) + ("\n" if backfill else ""), encoding="utf-8")

    lines = [
        "# Ingest completeness audit (US4)",
        "",
        f"Archive: {archive}",
        f"Store: {artefacts}",
        "",
        f"- reposts in archive: {len(by_id)}",
        f"- stored status ids: {len(stored)}",
        f"- missing: {len(missing)}",
        "",
        "## Missing posts",
        "",
        "| status id | reason | url |",
        "|---|---|---|",
    ]
    for m in missing:
        lines.append(f"| {m['id']} | {m['reason']} | {m['url']} |")
    lines += [
        "",
        "## Reason totals",
        "",
    ]
    for reason in REASONS:
        lines.append(f"- {reason}: {counts[reason]}")
    lines += [
        "",
        f"Backfill candidates (still live): {len(backfill)}"
        + (f" -> {backfill_out}" if backfill_out is not None else ""),
        "",
    ]
    text = "\n".join(lines) + "\n"
    if report is not None:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(text, encoding="utf-8")
    else:
        print(text)

    return {
        "reposts": len(by_id),
        "stored": len(stored),
        "missing": len(missing),
        "counts": counts,
        "backfill": len(backfill),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Diff the X archive repost list against the store (US4)")
    parser.add_argument("--archive", required=True, help="path to the X data archive tweet.js")
    parser.add_argument("--artefacts", default=None, help="path to artefacts.jsonl")
    parser.add_argument("--report", default=None, help="write the audit report here (default: stdout)")
    parser.add_argument("--backfill-out", default=None, help="write still-live missing urls here")
    parser.add_argument("--unavailable-file", default=None, help="file of status ids known to be deleted")
    parser.add_argument("--probe", action="store_true", help="live-probe each missing url (network)")
    args = parser.parse_args()

    archive = Path(args.archive)
    artefacts = Path(args.artefacts) if args.artefacts else DEFAULT_DATA_DIR / "artefacts.jsonl"
    report = Path(args.report) if args.report else None
    backfill_out = Path(args.backfill_out) if args.backfill_out else None
    unavailable = Path(args.unavailable_file) if args.unavailable_file else None

    result = run(archive, artefacts, report, backfill_out, args.probe, unavailable)
    print(
        f"archive reposts {result['reposts']}, stored {result['stored']}, "
        f"missing {result['missing']}, backfill candidates {result['backfill']}"
    )
    print("reason classes: " + ", ".join(f"{k}={v}" for k, v in result["counts"].items()))


if __name__ == "__main__":
    main()
