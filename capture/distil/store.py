"""Append-only derived store + run metadata.

``data/derived/distilled.jsonl`` — one record per
``(url, profile.id, profile.version, stage, questionset)``.
``data/derived/runs/<run_id>/meta.json`` — per-run stats and failures.

Derived output only: deleting ``data/derived/`` and re-running regenerates the
layer; the raw store is never written.
"""

from __future__ import annotations

import json
from pathlib import Path


def load_records(path) -> list[dict]:
    """Read all well-formed records from a distilled.jsonl file."""
    records = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return records
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def record_key(record) -> tuple[str, str, str, str, str]:
    """The canonical record/resume key: (url, profile.id, profile.version,
    stage, questionset). Hashes are provenance, not part of the key."""
    profile = record.get("profile") or {}
    return (
        str(record.get("url", "")),
        str(profile.get("id", "")),
        str(profile.get("version", "")),
        str(record.get("stage", "")),
        str(record.get("questionset", "")),
    )


def composite_view(records, profile=None, stage=None) -> list[dict]:
    """Merge the latest answer per (url, question) across stages.

    Records are merged in file order, so a later record replaces an earlier
    answer for the same question. Each merged answer carries the ``stage``
    that produced it. ``profile``/``stage`` restrict the records considered.
    """
    view: dict[str, dict] = {}
    for record in records:
        record_profile = (record.get("profile") or {}).get("id")
        if profile is not None and record_profile != profile:
            continue
        if stage is not None and record.get("stage") != stage:
            continue
        url = record.get("url", "")
        entry = view.setdefault(url, {
            "url": url,
            "profile": record.get("profile"),
            "stages": [],
            "answers": {},
        })
        record_stage = record.get("stage")
        if record_stage and record_stage not in entry["stages"]:
            entry["stages"].append(record_stage)
        for qid, answer in (record.get("answers") or {}).items():
            merged = dict(answer) if isinstance(answer, dict) else {"value": answer}
            if record_stage:
                merged["stage"] = record_stage
            entry["answers"][qid] = merged
    return list(view.values())


class DistilledStore:
    def __init__(self, derived_dir):
        self.derived_dir = Path(derived_dir)
        self.path = self.derived_dir / "distilled.jsonl"

    def records(self) -> list[dict]:
        return load_records(self.path)

    def existing_keys(self) -> set[tuple[str, str, str, str, str]]:
        """Canonical keys already distilled — the resume set."""
        return {record_key(record) for record in self.records()}

    def existing_questionset_hashes(self) -> dict[tuple, str]:
        """Canonical key -> stored question-set hash (for hash/version drift)."""
        return {
            record_key(record): record.get("questionset_hash", "")
            for record in self.records()
        }

    def append(self, records) -> None:
        records = [r for r in records if r]
        if not records:
            return
        self.derived_dir.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            for record in records:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def write_run_meta(self, run_id, meta) -> Path:
        run_dir = self.derived_dir / "runs" / str(run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        path = run_dir / "meta.json"
        path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path