"""Profile loader/validator tests (US2) + the separation gate (US1/US8)."""

import re
from pathlib import Path

import pytest

from distil.profiles import ProfileError, load_profile

DISTIL_DIR = Path(__file__).resolve().parents[1]
APP_DIR = DISTIL_DIR.parents[1]

# The boundary gate mirrored in Python. Assembled from pieces so this test
# file does not itself contain the consumer identifiers it greps for.
FORBIDDEN = re.compile(
    "software" + ".factory"
    + "|" + "survival" + ".infrastructure"
    + "|" + "work" + "stream"
    + "|" + "relevance_" + "to"
    + "|" + "relevant" + "-to",
    re.IGNORECASE,
)


def _valid_questions(question=None):
    return {
        "version": "v1",
        "questions": [question or {
            "id": "form",
            "kind": "choice",
            "instructions": "Form?",
            "criteria": {"research": "r", "other": "escape"},
            "escalation": {"mode": "confidence", "threshold": 0.7},
        }],
    }


def _manifest(**overrides):
    manifest = {
        "apiVersion": "distil/v1",
        "id": "fixture",
        "version": 1,
        "stages": [{"id": "coarse", "provider": "jev", "questions": "questions/coarse.yaml"}],
    }
    manifest.update(overrides)
    return manifest


def test_default_profile_loads_and_validates(default_profile):
    assert default_profile.id == "default"
    assert default_profile.version == 1
    assert [s.id for s in default_profile.stages] == ["coarse", "value"]
    # value is routed to substantive rows only
    assert default_profile.stage("value").when == {"substance": [True]}
    assert default_profile.hash


def test_unknown_api_version_is_rejected(write_profile):
    path = write_profile(_manifest(apiVersion="distil/v9"),
                         {"questions/coarse.yaml": _valid_questions()})
    with pytest.raises(ProfileError):
        load_profile(path)


def test_duplicate_stage_ids_are_rejected(write_profile):
    manifest = _manifest(stages=[
        {"id": "coarse", "provider": "jev", "questions": "questions/coarse.yaml"},
        {"id": "coarse", "provider": "jev", "questions": "questions/coarse.yaml"},
    ])
    path = write_profile(manifest, {"questions/coarse.yaml": _valid_questions()})
    with pytest.raises(ProfileError, match="duplicate stage id"):
        load_profile(path)


def test_unknown_provider_is_rejected(write_profile):
    manifest = _manifest(stages=[
        {"id": "coarse", "provider": "magic", "questions": "questions/coarse.yaml"}])
    path = write_profile(manifest, {"questions/coarse.yaml": _valid_questions()})
    with pytest.raises(ProfileError, match="unknown provider"):
        load_profile(path)


def test_choice_without_escape_is_rejected(write_profile):
    question = {
        "id": "form",
        "kind": "choice",
        "instructions": "Form?",
        "criteria": {"research": "r", "resource": "rr"},  # no escape option
        "escalation": {"mode": "confidence", "threshold": 0.7},
    }
    path = write_profile(_manifest(), {"questions/coarse.yaml": _valid_questions(question)})
    with pytest.raises(ProfileError, match="escape option"):
        load_profile(path)


def test_unbound_companion_check_is_rejected(write_profile):
    questions = _valid_questions()
    questions["companion_checks"] = [{"id": "fits_form_list", "binds_to": "missing"}]
    path = write_profile(_manifest(), {"questions/coarse.yaml": questions})
    with pytest.raises(ProfileError, match="binds to missing"):
        load_profile(path)


def test_missing_questions_file_is_rejected(write_profile):
    path = write_profile(_manifest(), {})
    with pytest.raises(ProfileError, match="not found"):
        load_profile(path)


def test_profile_hash_changes_when_content_changes(write_profile):
    first = write_profile(_manifest(), {"questions/coarse.yaml": _valid_questions()}, name="a")
    changed = _valid_questions()
    changed["questions"][0]["instructions"] = "Different instructions"
    second = write_profile(_manifest(), {"questions/coarse.yaml": changed}, name="b")
    assert load_profile(first).hash != load_profile(second).hash


# --- separation gate -------------------------------------------------------

def test_separation_gate_finds_no_consumer_identifiers():
    """Mirror of the boundary gate: no consumer-only names in the product."""
    targets = [p for p in DISTIL_DIR.rglob("*")
               if p.is_file() and p.suffix in {".py", ".yaml", ".yml", ".md"}]
    targets.append(APP_DIR / "capture" / "README.md")
    offenders = []
    for path in targets:
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="ignore")
                                      .splitlines(), 1):
            if FORBIDDEN.search(line):
                offenders.append(f"{path.relative_to(APP_DIR)}:{lineno}: {line.strip()}")
    assert offenders == [], "consumer identifiers leaked into the product:\n" + "\n".join(offenders)