"""Profile loader + validator — the versioned data contract for distillation.

A profile is a self-contained directory:

    profile.yaml          # manifest: apiVersion, id, version, stages, routing
    questions/*.yaml      # one versioned question file per stage

The engine contains no classification content: questions, option lists,
routing, and thresholds all load from the profile. ``python -m distil.profiles
lint PATH`` reports structural problems without running anything.
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import yaml

API_VERSIONS = frozenset({"distil/v1"})
PROVIDERS = frozenset({"jev", "llm"})
KINDS = frozenset({"noul", "choice", "score"})


class ProfileError(Exception):
    """A profile is structurally invalid and cannot be run."""


# --------------------------------------------------------------------------
# question-file validation
# --------------------------------------------------------------------------

def validate_questions(questions: dict, source: str = "") -> list[str]:
    """Return structural problems with one stage's question file ([] when valid).

    Enforces the audit contract: a versioned set, well-formed per-question
    escalation thresholds, an escape option on every choice list, and every
    companion check bound to a choice question it validates.
    """
    errors: list[str] = []
    where = f"{source}: " if source else ""
    if not (questions or {}).get("version"):
        errors.append(f"{where}missing version")
    qs = (questions or {}).get("questions") or []
    if not qs:
        errors.append(f"{where}no questions")
    seen: set[str] = set()
    for q in qs:
        qid = q.get("id")
        if not qid:
            errors.append(f"{where}question without id")
            continue
        if qid in seen:
            errors.append(f"{where}duplicate question id: {qid}")
        seen.add(qid)
        kind = q.get("kind")
        if kind not in KINDS:
            errors.append(f"{where}{qid}: unknown kind {kind!r}")
        if not q.get("instructions"):
            errors.append(f"{where}{qid}: missing instructions")
        esc = q.get("escalation")
        if not isinstance(esc, dict) or "mode" not in esc:
            errors.append(f"{where}{qid}: missing escalation policy")
        else:
            mode = esc["mode"]
            if mode == "band":
                lo, hi = esc.get("low"), esc.get("high")
                if not (isinstance(lo, (int, float)) and isinstance(hi, (int, float))
                        and 0 <= lo < hi <= 1):
                    errors.append(f"{where}{qid}: malformed band escalation")
            elif mode == "confidence":
                threshold = esc.get("threshold")
                if not (isinstance(threshold, (int, float)) and 0 < threshold < 1):
                    errors.append(f"{where}{qid}: malformed confidence escalation")
            elif mode != "none":
                errors.append(f"{where}{qid}: unknown escalation mode {mode!r}")
        if kind == "choice" and "other" not in (q.get("criteria") or {}):
            errors.append(f"{where}{qid}: choice question has no escape option 'other'")
    by_id = {q.get("id"): q for q in qs}
    for cc in (questions or {}).get("companion_checks") or []:
        cid, binds = cc.get("id"), cc.get("binds_to")
        if cid not in seen:
            errors.append(f"{where}companion check {cid!r} is not a question")
        if binds not in by_id:
            errors.append(f"{where}companion check {cid!r} binds to missing question {binds!r}")
        elif by_id[binds].get("kind") != "choice":
            errors.append(f"{where}companion check {cid!r} binds to non-choice question {binds!r}")
    return errors


# --------------------------------------------------------------------------
# profile loading
# --------------------------------------------------------------------------

def _sha(*chunks: bytes) -> str:
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(chunk)
        digest.update(b"\0")
    return digest.hexdigest()[:16]


class Stage:
    """One resolved funnel stage: routing predicate + question file + provider."""

    def __init__(self, id, when, provider, model, questions, questions_path,
                 questions_hash, base):
        self.id = id
        self.when = when or None
        self.provider = provider
        self.model = model
        self.questions = questions
        self.questions_path = questions_path
        self.questions_hash = questions_hash
        self.questionset = questions.get("version", "")
        self.base = base

    @property
    def escalation_model(self):
        return self.questions.get("escalation_model")


class Profile:
    def __init__(self, path, api_version, id, version, description, stages, hash):
        self.path = Path(path)
        self.api_version = api_version
        self.id = id
        self.version = version
        self.description = description
        self.stages = stages
        self.hash = hash

    def stage(self, stage_id):
        for stage in self.stages:
            if stage.id == stage_id:
                return stage
        return None


def _load_yaml(path: Path, errors: list[str]):
    try:
        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh)
    except OSError as exc:
        errors.append(f"cannot read {path}: {exc}")
    except yaml.YAMLError as exc:
        errors.append(f"cannot parse {path}: {exc}")
    return None


def validate_profile(manifest: dict, base: Path) -> list[str]:
    """Return structural problems with a profile manifest ([] when valid)."""
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return ["profile manifest is not a mapping"]
    api_version = manifest.get("apiVersion")
    if api_version not in API_VERSIONS:
        errors.append(f"unknown apiVersion {api_version!r}")
    if not manifest.get("id"):
        errors.append("missing profile id")
    if manifest.get("version") is None:
        errors.append("missing profile version")
    stages = manifest.get("stages") or []
    if not stages:
        errors.append("no stages")
    seen: set[str] = set()
    for index, stage in enumerate(stages):
        if not isinstance(stage, dict):
            errors.append(f"stage {index} is not a mapping")
            continue
        sid = stage.get("id")
        if not sid:
            errors.append(f"stage {index} has no id")
            continue
        if sid in seen:
            errors.append(f"duplicate stage id: {sid}")
        seen.add(sid)
        provider = stage.get("provider")
        if provider not in PROVIDERS:
            errors.append(f"stage {sid}: unknown provider {provider!r}")
        rel = stage.get("questions")
        if not rel:
            errors.append(f"stage {sid}: missing questions file")
            continue
        qpath = (base / rel)
        if not qpath.is_file():
            errors.append(f"stage {sid}: questions file not found: {rel}")
            continue
        questions = _load_yaml(qpath, errors)
        if questions is not None:
            errors.extend(validate_questions(questions, source=f"stage {sid}"))
    return errors


def load_profile(path) -> Profile:
    """Load and validate a profile directory (or a profile.yaml path).

    Raises :class:`ProfileError` with every problem when the profile is
    structurally invalid.
    """
    path = Path(path)
    base = path.parent if path.is_file() else path
    manifest_path = path if path.is_file() else path / "profile.yaml"
    errors: list[str] = []
    manifest = _load_yaml(manifest_path, errors)
    if errors:
        raise ProfileError("; ".join(errors))
    errors = validate_profile(manifest, base)
    if errors:
        raise ProfileError("; ".join(errors))

    stages = []
    file_bytes = [manifest_path.name.encode(), manifest_path.read_bytes()]
    for spec in manifest["stages"]:
        qpath = base / spec["questions"]
        questions = _load_yaml(qpath, errors)
        questions_hash = _sha(qpath.read_bytes())
        file_bytes.append(str(spec["questions"]).encode())
        file_bytes.append(qpath.read_bytes())
        stages.append(Stage(
            id=spec["id"],
            when=spec.get("when"),
            provider=spec["provider"],
            model=spec.get("model") or questions.get("model"),
            questions=questions,
            questions_path=qpath,
            questions_hash=questions_hash,
            base=base,
        ))
    return Profile(
        path=base,
        api_version=manifest["apiVersion"],
        id=manifest["id"],
        version=manifest["version"],
        description=manifest.get("description", ""),
        stages=stages,
        hash=_sha(*file_bytes),
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m distil.profiles")
    parser.add_argument("command", choices=["lint"])
    parser.add_argument("path", help="profile directory or profile.yaml")
    args = parser.parse_args(argv)
    try:
        profile = load_profile(args.path)
    except ProfileError as exc:
        print(f"invalid profile: {exc}")
        return 2
    print(f"ok: {profile.id}@{profile.version} "
          f"({len(profile.stages)} stage(s), hash {profile.hash})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())