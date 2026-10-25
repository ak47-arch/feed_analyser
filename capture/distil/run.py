"""Resumable staged distillation runner + CLI.

    python -m distil.run [--profile PATH] [--limit N] [--concurrency 4]

Reads the raw store read-only, runs the profile's stages in order (each stage
routed by a declarative ``when`` predicate over prior answers), asks the
stage's provider, escalates uncertain answers to the LLM, and appends one audit
record per ``(url, profile.id, profile.version, stage, questionset)`` to
``data/derived/distilled.jsonl``. Re-running skips rows already distilled for
the same key; an interrupted run resumes without duplicating records.
"""

from __future__ import annotations

import argparse
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from . import gate
from .profiles import load_profile
from .providers import (JevProvider, LLMProvider, ProviderError, call_with_retries,
                        usage_cost)
from .stages import resolve_provider, select_rows
from .state import build_state, is_fixture
from .store import DistilledStore, composite_view

DISTIL_DIR = Path(__file__).resolve().parent
CAPTURE_DIR = DISTIL_DIR.parent
DEFAULT_ARTEFACTS = CAPTURE_DIR / "server" / "data" / "artefacts.jsonl"
DEFAULT_DERIVED = CAPTURE_DIR / "server" / "data" / "derived"
DEFAULT_PROFILE = DISTIL_DIR / "profiles" / "default"
DEFAULT_JEV_MODEL = "~typesafe/jev-latest"

MAX_CONCURRENCY = 4  # modest by design: within TypeSafe's published rate limit


# --------------------------------------------------------------------------
# record building
# --------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def to_record_answer(kind, answer, escalated, used, first_pass=None) -> dict:
    """Canonical provider answer -> the audit record's answer shape."""
    record = {"kind": kind, "escalated": bool(escalated), "used": used}
    if answer is None:
        record["value"] = None
    elif kind == "noul":
        record["value"] = answer.get("value")
        if answer.get("confidence") is not None:
            record["confidence"] = answer["confidence"]
    else:  # choice, score
        record["value"] = answer.get("value")
        record["probabilities"] = answer.get("probabilities")
        record["confidence"] = answer.get("confidence")
    if first_pass is not None:
        record["first_pass"] = first_pass
    return record


def companion_flags(answers: dict, questions: dict) -> list[str]:
    """Flag list/validity contradictions (a confident wrong pick, per the
    magnetism lesson) rather than silently resolving them."""
    flags = []
    for cc in questions.get("companion_checks") or []:
        bound = answers.get(cc.get("binds_to"))
        check = answers.get(cc.get("id"))
        if not bound or not check:
            continue
        value = check.get("value")
        if bound.get("value") != "other" and (value is None or value < 0.5):
            flags.append(f"{cc['binds_to']}_list_missing")
    return flags


def _tokens(usage) -> int:
    if not isinstance(usage, dict):
        return 0
    value = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _failed(url, error, retryable=False) -> dict:
    return {"status": "failed", "url": url,
            "failure": {"url": url, "error": str(error), "retryable": bool(retryable)}}


def _distil_row(row, stage, profile, providers, run_id, retry_sleep=time.sleep) -> dict:
    """Distil one raw row through one stage, containing any failure."""
    try:
        return _distil_row_impl(row, stage, profile, providers, run_id, retry_sleep)
    except Exception as exc:  # an unexpected row-body error must not kill the batch
        return _failed(row.get("tweet_url", ""), exc)


def _distil_row_impl(row, stage, profile, providers, run_id, retry_sleep=time.sleep) -> dict:
    """Distil one raw row: stage provider first pass, gate, escalation, record."""
    url = row.get("tweet_url", "")
    state = build_state(row)
    if state is None:
        return {"status": "fixture", "url": url}
    questions = stage.questions
    provider = resolve_provider(stage, providers)
    escalation = providers.get("llm") or provider
    started = time.time()
    try:
        first = call_with_retries(lambda: provider.answer(state, questions), sleep=retry_sleep)
    except ProviderError as exc:
        return _failed(url, exc, exc.retryable)
    except Exception as exc:  # contain any per-row failure; never abort the run
        return _failed(url, exc)

    canonical = first.get("answers") or {}
    escalated_ids = gate.escalations(canonical, questions)
    cost = usage_cost(first.get("usage"))
    tokens = _tokens(first.get("usage"))
    escalated_answers: dict = {}
    if escalated_ids:
        subset = {
            "version": questions["version"],
            "questions": [q for q in questions["questions"] if q["id"] in escalated_ids],
        }
        try:
            second = call_with_retries(lambda: escalation.answer(state, subset),
                                       sleep=retry_sleep)
        except ProviderError as exc:
            return _failed(url, exc, exc.retryable)
        except Exception as exc:
            return _failed(url, exc)
        escalated_answers = second.get("answers") or {}
        cost += usage_cost(second.get("usage"))
        tokens += _tokens(second.get("usage"))

    answers = {}
    escalated_count = 0
    for q in questions["questions"]:
        qid, kind = q["id"], q["kind"]
        first_pass = canonical.get(qid)
        if qid in escalated_answers:
            answers[qid] = to_record_answer(
                kind, escalated_answers[qid], escalated=True, used="escalated",
                first_pass=to_record_answer(kind, first_pass, escalated=False, used="first_pass"),
            )
            escalated_count += 1
        else:
            answers[qid] = to_record_answer(kind, first_pass, escalated=False, used="first_pass")

    record = {
        "url": url,
        "profile": {"id": profile.id, "version": profile.version, "hash": profile.hash},
        "stage": stage.id,
        "questionset": stage.questionset,
        "questionset_hash": stage.questions_hash,
        "run_id": run_id,
        "ts": _now(),
        "state_quality": state["state_quality"],
        "model_requested": getattr(provider, "model", None),
        "model_answered": first.get("model"),
        "answers": answers,
        "usage": {"input_tokens": tokens, "cost": round(cost, 8)},
        "duration_ms": int((time.time() - started) * 1000),
    }
    flags = companion_flags(answers, questions)
    if flags:
        record["flags"] = flags
    return {"status": "ok", "url": url, "record": record,
            "escalated": escalated_count, "cost": cost}


# --------------------------------------------------------------------------
# runner
# --------------------------------------------------------------------------

def read_rows(path) -> list[dict]:
    rows = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _merge_answers(answers_by_url, records) -> None:
    """Latest answer per (url, question) wins — the running composite view."""
    for record in records:
        row_answers = answers_by_url.setdefault(record.get("url", ""), {})
        for qid, answer in (record.get("answers") or {}).items():
            row_answers[qid] = answer


def _run_stage(stage, profile, pending, providers, run_id, concurrency, retry_sleep):
    if not pending:
        return []
    workers = max(1, min(int(concurrency or 1), MAX_CONCURRENCY))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        return list(executor.map(
            lambda row: _distil_row(row, stage, profile, providers, run_id, retry_sleep),
            pending))


def distill(artefacts, derived_dir, profile, providers=None, concurrency=4, limit=None,
            retry_sleep=time.sleep, run_id=None) -> dict:
    """Run every stage of ``profile``. Returns ``{"stats": ..., "records": ...}``."""
    if providers is None:
        providers = default_providers(profile)
    run_id = run_id or uuid.uuid4().hex[:12]
    started_at = _now()
    started = time.time()
    store = DistilledStore(derived_dir)
    rows = read_rows(artefacts)
    eligible = [row for row in rows if not is_fixture(row)]
    fixtures = len(rows) - len(eligible)

    answers_by_url = {entry["url"]: entry["answers"]
                      for entry in composite_view(store.records(), profile=profile.id)}
    existing = store.existing_keys()
    existing_hashes = store.existing_questionset_hashes()

    records: list[dict] = []
    failures: list[dict] = []
    warnings: list[str] = []
    stage_stats: dict[str, dict] = {}
    escalated = 0
    cost = 0.0

    for stage in profile.stages:
        selected = select_rows(eligible, stage, answers_by_url)
        pending = []
        seen = set()
        skipped = 0
        for row in selected:
            if limit is not None and len(records) + len(pending) >= limit:
                break
            key = (row.get("tweet_url", ""), str(profile.id), str(profile.version),
                   stage.id, stage.questionset)
            if key in existing or key in seen:
                skipped += 1
                stored_hash = existing_hashes.get(key)
                if stored_hash and stored_hash != stage.questions_hash:
                    warnings.append(
                        f"{stage.id}: {key[0]} stored question-set hash {stored_hash} "
                        f"differs from {stage.questions_hash} without a version bump")
                continue
            seen.add(key)
            pending.append(row)

        results = _run_stage(stage, profile, pending, providers, run_id,
                             concurrency, retry_sleep)
        stage_records = [r["record"] for r in results if r["status"] == "ok"]
        stage_failures = [r["failure"] for r in results if r["status"] == "failed"]
        store.append(stage_records)
        _merge_answers(answers_by_url, stage_records)
        records.extend(stage_records)
        failures.extend(stage_failures)
        escalated += sum(r.get("escalated", 0) for r in results)
        cost += sum(r.get("cost", 0.0) for r in results)
        stage_stats[stage.id] = {
            "selected": len(selected),
            "processed": len(stage_records),
            "skipped": skipped,
            "failed": len(stage_failures),
            "escalated": sum(r.get("escalated", 0) for r in results),
            "cost": round(sum(r.get("cost", 0.0) for r in results), 8),
            "questionset": stage.questionset,
            "question_set_hash": stage.questions_hash,
            "provider": stage.provider,
            "model_requested": getattr(resolve_provider(stage, providers), "model", None),
            "failures": stage_failures,
        }

    stats = {
        "run_id": run_id,
        "profile": {"id": profile.id, "version": profile.version, "hash": profile.hash},
        "started_at": started_at,
        "finished_at": _now(),
        "wall_time_s": round(time.time() - started, 3),
        "artefacts": str(artefacts),
        "derived": str(store.path),
        "total_rows": len(rows),
        "processed": len(records),
        "skipped": sum(s["skipped"] for s in stage_stats.values()),
        "fixtures": fixtures,
        "failed": len(failures),
        "escalated": escalated,
        "cost": round(cost, 8),
        "stages": stage_stats,
        "warnings": warnings,
        "failures": failures,
    }
    if records:
        stats["model_answered"] = records[-1].get("model_answered")
    store.write_run_meta(run_id, stats)
    return {"stats": stats, "records": records}


def default_providers(profile) -> dict:
    """Build provider instances for a profile: one per stage id + escalation."""
    providers: dict = {}
    for stage in profile.stages:
        if stage.provider == "jev":
            providers[stage.id] = JevProvider(model=stage.model or DEFAULT_JEV_MODEL)
        elif stage.provider == "llm":
            providers[stage.id] = LLMProvider(model=stage.model)
    providers.setdefault("llm", LLMProvider())
    return providers


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m distil.run")
    parser.add_argument("--artefacts", default=str(DEFAULT_ARTEFACTS))
    parser.add_argument("--derived-dir", default=str(DEFAULT_DERIVED))
    parser.add_argument("--profile", default=str(DEFAULT_PROFILE))
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args(argv)

    try:
        profile = load_profile(args.profile)
    except Exception as exc:  # invalid profile: fail loudly, no partial run
        print(f"invalid profile: {exc}")
        return 2

    result = distill(args.artefacts, args.derived_dir, profile,
                     concurrency=args.concurrency, limit=args.limit, run_id=args.run_id)
    stats = result["stats"]
    print(
        f"run {stats['run_id']} [{profile.id}@{profile.version}] "
        f"processed={stats['processed']} skipped={stats['skipped']} "
        f"fixtures={stats['fixtures']} failed={stats['failed']} "
        f"escalated={stats['escalated']} "
        f"cost=${stats['cost']:.6f} wall={stats['wall_time_s']}s"
    )
    for stage_id, stage_stat in stats["stages"].items():
        print(f"  {stage_id}: selected={stage_stat['selected']} "
              f"processed={stage_stat['processed']} skipped={stage_stat['skipped']} "
              f"failed={stage_stat['failed']}")
    for warning in stats["warnings"][:10]:
        print(f"  warning: {warning}")
    for failure in stats["failures"][:10]:
        print(f"  failed: {failure['url']}: {failure['error']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())