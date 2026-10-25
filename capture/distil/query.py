"""Minimal label-based query CLI over the derived store.

    python -m distil.query --profile default --domain ai_agents --form release \
        --min-learning-value 2 --sort learning_value

Queries read the **composite view**: the latest accepted answer per
(url, question) merged across stages. Also writes the owner's fixed-seed
stratified review sheet (``--review-sheet PATH --sample 25``) — the calibration
artifact for a full run, rendered from the same composite view. This is
deliberately minimal: the reading surface is a later PRD.
"""

from __future__ import annotations

import argparse
import random
from pathlib import Path

from .run import DEFAULT_DERIVED, read_rows
from .stages import answer_value
from .store import composite_view, load_records


def _normalise_choice(value):
    """Accept ``ai-agents`` or ``ai_agents`` for a choice filter value."""
    return str(value).strip().lower().replace("-", "_")


def matches_filters(entry, filters=None, min_learning_value=None) -> bool:
    if min_learning_value is not None:
        value = answer_value((entry.get("answers") or {}).get("learning_value"))
        if not isinstance(value, (int, float)) or value < min_learning_value:
            return False
    for qid, wanted in (filters or {}).items():
        value = answer_value((entry.get("answers") or {}).get(qid))
        if value is None:
            return False
        if isinstance(wanted, str) and isinstance(value, str):
            if _normalise_choice(value) != _normalise_choice(wanted):
                return False
        elif value != wanted:
            return False
    return True


def filter_records(records, profile=None, stage=None, filters=None,
                   min_learning_value=None, sort=None, limit=None) -> list[dict]:
    """Filter the composite view; records are merged before filtering."""
    selected = list(records)
    if profile is not None:
        selected = [r for r in selected if (r.get("profile") or {}).get("id") == profile]
    if stage is not None:
        selected = [r for r in selected if r.get("stage") == stage]
    out = [entry for entry in composite_view(selected)
           if matches_filters(entry, filters, min_learning_value)]
    if sort == "learning_value":
        out.sort(key=lambda e: answer_value(e["answers"].get("learning_value")) or 0,
                 reverse=True)
    elif sort == "domain":
        out.sort(key=lambda e: str(answer_value(e["answers"].get("domain")) or ""))
    elif sort == "url":
        out.sort(key=lambda e: e.get("url", ""))
    if limit is not None:
        out = out[:limit]
    return out


def format_record(entry) -> str:
    lines = [entry.get("url", "")]
    for qid, answer in (entry.get("answers") or {}).items():
        value = answer.get("value")
        if isinstance(value, float):
            value = f"{value:.2f}"
        marker = " *escalated" if answer.get("escalated") else ""
        stage = answer.get("stage")
        stage_marker = f" @{stage}" if stage else ""
        if answer.get("kind") == "choice" and isinstance(answer.get("confidence"), float):
            lines.append(f"  {qid}: {value} (conf {answer['confidence']:.2f})"
                         f"{marker}{stage_marker}")
            continue
        lines.append(f"  {qid}: {value}{marker}{stage_marker}")
    return "\n".join(lines)


def stratified_sample(view, sample, seed=0, key_fn=None):
    """Fixed-seed stratified sample: shuffle within each stratum (seeded) and
    take round-robin across strata until ``sample`` records are picked."""
    key_fn = key_fn or (lambda e: str(answer_value(e["answers"].get("domain")) or "unknown"))
    groups: dict[str, list] = {}
    for entry in view:
        groups.setdefault(key_fn(entry), []).append(entry)
    rng = random.Random(seed)
    for group in groups.values():
        rng.shuffle(group)
    order = sorted(groups)
    picked = []
    while len(picked) < sample and any(groups[k] for k in order):
        for key in order:
            if groups[key] and len(picked) < sample:
                picked.append(groups[key].pop())
    return picked


def build_review_sheet(records, rows_by_url=None, sample=25, seed=0,
                       profile=None, stage=None) -> str:
    rows_by_url = rows_by_url or {}
    view = composite_view(records, profile=profile, stage=stage)
    picked = stratified_sample(view, sample, seed=seed)
    lines = [
        "# Owner review sheet — distillation labels (fixed-seed stratified sample)",
        "",
        f"{len(picked)} of {len(view)} records; seed={seed}.",
        "For each post: read the source, then tick agree/disagree and note.",
        "",
    ]
    for index, entry in enumerate(picked, 1):
        url = entry.get("url", "")
        row = rows_by_url.get(url) or {}
        source = (row.get("tweet_text") or "").strip() or "(no source text)"
        if len(source) > 300:
            source = source[:300] + "…"
        lines += [f"## {index}. {url}", f"- source: {source}", "- labels:"]
        for qid, answer in (entry.get("answers") or {}).items():
            value = answer.get("value")
            if isinstance(value, float):
                value = f"{value:.2f}"
            detail = f"{value}"
            if answer.get("kind") == "choice" and isinstance(answer.get("confidence"), float):
                detail += f" (conf {answer['confidence']:.2f})"
            if answer.get("escalated") and answer.get("first_pass") is not None:
                first = answer["first_pass"].get("value")
                if isinstance(first, float):
                    first = f"{first:.2f}"
                detail += f" [escalated ← {first}]"
            else:
                detail += f" [{answer.get('used', 'first_pass')}]"
            if answer.get("stage"):
                detail += f" @{answer['stage']}"
            lines.append(f"  - {qid}: {detail}")
        lines += ["- owner: [ ] agree  [ ] disagree  note: ______________", ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m distil.query")
    parser.add_argument("--store", default=str(Path(DEFAULT_DERIVED) / "distilled.jsonl"))
    parser.add_argument("--profile")
    parser.add_argument("--stage")
    parser.add_argument("--domain")
    parser.add_argument("--form")
    parser.add_argument("--substance", choices=["true", "false"])
    parser.add_argument("--min-learning-value", type=float, default=None)
    parser.add_argument("--sort", choices=["learning_value", "domain", "url"])
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--review-sheet", default=None)
    parser.add_argument("--sample", type=int, default=25)
    parser.add_argument("--artefacts", default=None, help="raw store, for review-sheet source text")
    args = parser.parse_args(argv)

    records = load_records(args.store)
    if args.review_sheet:
        rows_by_url = {}
        if args.artefacts:
            rows_by_url = {r.get("tweet_url", ""): r for r in read_rows(args.artefacts)}
        sheet = build_review_sheet(records, rows_by_url, sample=args.sample,
                                   profile=args.profile, stage=args.stage)
        Path(args.review_sheet).write_text(sheet, encoding="utf-8")
        print(f"review sheet -> {args.review_sheet} ({args.sample} rows)")
        return 0

    filters = {}
    if args.domain:
        filters["domain"] = args.domain
    if args.form:
        filters["form"] = args.form
    if args.substance is not None:
        filters["substance"] = args.substance == "true"
    matches = filter_records(records, profile=args.profile, stage=args.stage,
                             filters=filters,
                             min_learning_value=args.min_learning_value,
                             sort=args.sort, limit=args.limit)
    print(f"{len(matches)} match(es)")
    for entry in matches:
        print(format_record(entry))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())