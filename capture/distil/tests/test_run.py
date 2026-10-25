"""Runner tests: staging, resume/idempotency, schema v2, coexistence,
escalation, failure containment (US1, US3, US5, US7, US8). No network."""

import hashlib
import json
import shutil
from pathlib import Path

from distil.profiles import load_profile
from distil.providers.base import ProviderError
from distil.providers.fake import FakeProvider
from distil.providers.llm import LLMProvider
from distil.run import distill
from distil.store import load_records, record_key

DISTIL_DIR = Path(__file__).resolve().parents[1]


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(artefacts, derived, profile, jev=None, llm=None, **kwargs):
    providers = {"jev": jev or FakeProvider(), "llm": llm or FakeProvider()}
    return distill(artefacts, derived, profile, providers=providers,
                   retry_sleep=lambda _s: None, **kwargs)


def _records(derived):
    return load_records(Path(derived) / "distilled.jsonl")


# --- US1 / US3: staged run + idempotency -----------------------------------

def test_staged_run_is_idempotent_and_fixture_is_excluded(
        tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", rows)
    derived = tmp_path / "derived"

    first = run(store, derived, default_profile)
    stats = first["stats"]
    assert stats["fixtures"] == 1                      # smoke-test row skipped
    assert stats["stages"]["coarse"]["processed"] == 3
    assert stats["stages"]["value"]["processed"] == 3  # all substantive
    assert stats["processed"] == 6
    snapshot = (derived / "distilled.jsonl").read_bytes()

    second = run(store, derived, default_profile)
    assert second["stats"]["processed"] == 0
    assert second["stats"]["skipped"] == 6
    assert (derived / "distilled.jsonl").read_bytes() == snapshot

    keys = [record_key(r) for r in _records(derived)]
    assert len(keys) == len(set(keys)) == 6


def test_value_stage_only_runs_on_substantive_rows(
        tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", rows)
    # every substance answer is settled false -> the value stage selects nobody
    result = run(store, tmp_path / "derived", default_profile,
                 jev=FakeProvider(default_noul=0.1))
    assert result["stats"]["stages"]["coarse"]["processed"] == 3
    assert result["stats"]["stages"]["value"]["selected"] == 0
    assert result["stats"]["processed"] == 3


def test_limit_caps_total_processed_rows(tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", rows)
    result = run(store, tmp_path / "derived", default_profile, limit=2)
    assert result["stats"]["processed"] == 2


def test_duplicate_url_in_raw_store_yields_one_record_per_stage(
        tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", [rows[0], dict(rows[0])])
    result = run(store, tmp_path / "derived", default_profile)
    assert result["stats"]["stages"]["coarse"]["processed"] == 1
    assert result["stats"]["stages"]["coarse"]["skipped"] == 1
    assert result["stats"]["stages"]["value"]["processed"] == 1


# --- US2 / US5: schema v2 + provenance -------------------------------------

def test_record_schema_v2_pins_profile_stage_and_question_set(
        tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", rows)
    derived = tmp_path / "derived"
    run(store, derived, default_profile)

    records = _records(derived)
    coarse = next(r for r in records if r["stage"] == "coarse")
    for key in ("url", "profile", "stage", "questionset", "questionset_hash",
                "run_id", "ts", "state_quality", "model_requested",
                "model_answered", "answers", "usage", "duration_ms"):
        assert key in coarse, key
    assert coarse["profile"]["id"] == "default"
    assert coarse["profile"]["version"] == 1
    assert coarse["profile"]["hash"] == default_profile.hash
    assert coarse["questionset_hash"] == default_profile.stage("coarse").questions_hash
    assert coarse["model_answered"] == "typesafe/jev-fake-1"
    assert set(coarse["answers"]) == {q["id"] for q in default_profile.stage("coarse").questions["questions"]}

    value = next(r for r in records if r["stage"] == "value")
    assert value["profile"]["id"] == "default"
    assert value["answers"]["learning_value"]["kind"] == "score"


def test_two_profiles_coexist_in_one_store(tmp_path, write_store, rows,
                                           default_profile, write_profile):
    alt = write_profile(
        {"apiVersion": "distil/v1", "id": "alt", "version": 1,
         "stages": [{"id": "coarse", "provider": "jev", "questions": "questions/q.yaml"}]},
        {"questions/q.yaml": {
            "version": "v1",
            "questions": [{"id": "quality", "kind": "noul", "instructions": "Quality?",
                           "criteria": {"true": "y", "false": "n"},
                           "escalation": {"mode": "band", "low": 0.25, "high": 0.75}}],
        }},
    )
    alt_profile = load_profile(alt)
    store = write_store(tmp_path / "artefacts.jsonl", rows)
    derived = tmp_path / "derived"

    run(store, derived, default_profile)
    run(store, derived, alt_profile)

    records = _records(derived)
    assert {r["profile"]["id"] for r in records} == {"default", "alt"}
    # re-running neither profile duplicates nor overwrites
    again = run(store, derived, default_profile)
    assert again["stats"]["processed"] == 0
    assert again["stats"]["skipped"] == 6
    assert len([r for r in _records(derived) if r["profile"]["id"] == "default"]) == 6


def test_question_set_hash_drift_warns_without_version_bump(
        tmp_path, write_store, rows):
    profile_dir = tmp_path / "profile"
    shutil.copytree(DISTIL_DIR / "profiles" / "default", profile_dir)
    store = write_store(tmp_path / "artefacts.jsonl", rows)
    derived = tmp_path / "derived"
    run(store, derived, load_profile(profile_dir))

    # edit a question file but keep its `version: v1` -> same resume key, new hash
    value_file = profile_dir / "questions" / "value.yaml"
    value_file.write_text(value_file.read_text().replace(
        "How much would the owner learn", "How much, really, would the owner learn"),
        encoding="utf-8")
    result = run(store, derived, load_profile(profile_dir))

    assert result["stats"]["processed"] == 0
    assert result["stats"]["skipped"] == 6
    assert result["stats"]["warnings"]
    assert "without a version bump" in result["stats"]["warnings"][0]


# --- US3: escalation -------------------------------------------------------

def test_uncertain_answers_escalate_and_keep_both_passes(
        tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", rows[:1])
    derived = tmp_path / "derived"
    jev = FakeProvider(default_noul=0.9, default_choice_confidence=0.4)
    llm = FakeProvider(default_noul=0.9, default_choice_confidence=0.95,
                       model="deepseek/deepseek-v4-flash")

    result = run(store, derived, default_profile, jev, llm)
    assert result["stats"]["escalated"] > 0

    coarse = next(r for r in _records(derived) if r["stage"] == "coarse")
    form = coarse["answers"]["form"]
    assert form["escalated"] is True
    assert form["used"] == "escalated"
    assert form["confidence"] == 0.95
    assert form["first_pass"]["value"] == "research"  # first pass retained
    assert form["first_pass"]["escalated"] is False

    value = next(r for r in _records(derived) if r["stage"] == "value")
    settled = value["answers"]["learning_value"]  # score never escalates
    assert settled["escalated"] is False
    assert "first_pass" not in settled


def test_companion_check_flags_a_missing_form_bucket(
        tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", rows[:1])
    derived = tmp_path / "derived"
    base = FakeProvider()

    def responder(state, questions_):
        answers = base._default_answers(questions_)
        answers["form"] = {"kind": "choice", "value": "research",
                           "probabilities": {"research": 1.0}, "confidence": 0.95}
        answers["fits_form_list"] = {"kind": "noul", "value": 0.1}  # settled false
        return {"answers": answers, "usage": {}, "model": "typesafe/jev-fake-1"}

    run(store, derived, default_profile, FakeProvider(responder=responder))
    coarse = next(r for r in _records(derived) if r["stage"] == "coarse")
    assert coarse["flags"] == ["form_list_missing"]


def test_per_stage_providers_are_used(tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", rows)
    derived = tmp_path / "derived"
    coarse_provider = FakeProvider(model="coarse-model")
    value_provider = FakeProvider(model="value-model")
    providers = {"coarse": coarse_provider, "value": value_provider,
                 "llm": FakeProvider(model="llm-model")}
    result = distill(store, derived, default_profile, providers=providers,
                     retry_sleep=lambda _s: None)
    assert result["stats"]["processed"] == 6
    records = _records(derived)
    assert {r["model_answered"] for r in records if r["stage"] == "coarse"} == {"coarse-model"}
    assert {r["model_answered"] for r in records if r["stage"] == "value"} == {"value-model"}


# --- US5: derived layer ----------------------------------------------------

def test_raw_store_is_byte_identical_before_and_after(
        tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", rows)
    before = sha256(store)
    run(store, tmp_path / "derived", default_profile)
    assert sha256(store) == before


def test_deleting_derived_and_rerunning_regenerates_the_layer(
        tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", rows)
    derived = tmp_path / "derived"
    run(store, derived, default_profile)
    shutil.rmtree(derived)
    result = run(store, derived, default_profile)
    assert result["stats"]["processed"] == 6
    assert len(_records(derived)) == 6


# --- US7: failure containment ----------------------------------------------

def test_retryable_error_is_retried_then_succeeds(
        tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", rows[:1])
    jev = FakeProvider(errors=[ProviderError("429 rate limited", retryable=True)])
    result = run(store, tmp_path / "derived", default_profile, jev)
    assert result["stats"]["stages"]["coarse"]["processed"] == 1
    assert result["stats"]["failed"] == 0


def test_provider_failures_are_contained_and_reported(
        tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", rows)
    derived = tmp_path / "derived"

    def boom(state, questions_):
        raise ProviderError("400 bad request", retryable=False)

    result = run(store, derived, default_profile, FakeProvider(responder=boom))
    stats = result["stats"]
    assert stats["processed"] == 0
    assert stats["failed"] == 3
    assert len(stats["failures"]) == 3
    assert stats["failures"][0]["retryable"] is False

    meta = json.loads((derived / "runs" / stats["run_id"] / "meta.json").read_text())
    assert meta["failed"] == 3

    # the next run picks the failed rows up
    retry = run(store, derived, default_profile)
    assert retry["stats"]["processed"] == 6
    assert retry["stats"]["failed"] == 0


def test_run_metadata_records_per_stage_stats(tmp_path, write_store, rows, default_profile):
    store = write_store(tmp_path / "artefacts.jsonl", rows)
    derived = tmp_path / "derived"
    result = run(store, derived, default_profile)
    stats = result["stats"]
    meta = json.loads((derived / "runs" / stats["run_id"] / "meta.json").read_text())
    for key in ("run_id", "profile", "processed", "skipped", "fixtures", "failed",
                "escalated", "cost", "stages", "warnings", "failures", "wall_time_s"):
        assert key in meta, key
    assert meta["profile"]["id"] == "default"
    assert set(meta["stages"]) == {"coarse", "value"}
    assert meta["stages"]["coarse"]["questionset"] == "v1"


# --- US8: F1/F3 guarantees survive the refactor ----------------------------

def test_malformed_companion_answer_does_not_abort_run(
        tmp_path, write_store, rows, default_profile):
    # F1/F3 regression: the escalation model answered the noul companion with
    # the string "true" (the exact live shape), which used to crash
    # companion_flags mid-batch. Normalisation happens at the LLMProvider
    # boundary, so drive the real provider with a stubbed chat reply.
    store = write_store(tmp_path / "artefacts.jsonl", rows)  # 3 eligible rows
    derived = tmp_path / "derived"
    llm = LLMProvider(api_key="k")
    llm.chat = lambda prompt, system=None, json_mode=True: {
        "content": json.dumps({"fits_form_list": "true"}),
        "usage": {}, "model": "m",
    }

    jev = FakeProvider(default_noul=0.5)  # every noul escalates
    result = run(store, derived, default_profile, jev, llm)

    assert result["stats"]["failed"] == 0
    assert result["stats"]["processed"] == 6
    coarse = next(r for r in _records(derived) if r["stage"] == "coarse")
    assert coarse["answers"]["fits_form_list"]["value"] == 1.0
    assert "form_list_missing" not in coarse.get("flags", [])


def test_unexpected_row_body_error_is_contained_and_reported(
        tmp_path, write_store, rows, default_profile, monkeypatch):
    # F2 regression: an exception outside the provider calls must not kill the
    # batch — the row is failed, the run completes, the failure is reported.
    import distil.run as run_mod

    store = write_store(tmp_path / "artefacts.jsonl", rows)
    derived = tmp_path / "derived"

    def boom(answers, questions_):
        raise RuntimeError("assembly blew up")

    monkeypatch.setattr(run_mod, "companion_flags", boom)
    result = run_mod.distill(store, derived, default_profile,
                             providers={"jev": FakeProvider(), "llm": FakeProvider()},
                             retry_sleep=lambda _s: None)
    stats = result["stats"]
    assert stats["processed"] == 0
    assert stats["failed"] == 3
    assert "assembly blew up" in stats["failures"][0]["error"]
    meta = json.loads((derived / "runs" / stats["run_id"] / "meta.json").read_text())
    assert meta["failed"] == 3