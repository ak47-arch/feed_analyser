"""Integration: fixture-corpus multi-stage run + composite query (US3, US6)."""

from distil.profiles import load_profile
from distil.providers.fake import FakeProvider
from distil.query import filter_records
from distil.run import distill
from distil.store import composite_view, load_records

MANIFEST = {
    "apiVersion": "distil/v1",
    "id": "fixture",
    "version": 1,
    "stages": [
        {"id": "coarse", "provider": "jev", "questions": "questions/coarse.yaml"},
        # R2 conditional refinement: profile content, not shipped by default
        {"id": "refine", "provider": "jev", "when": {"form": ["research"]},
         "questions": "questions/refine.yaml"},
        {"id": "value", "provider": "jev", "when": {"substance": [True]},
         "questions": "questions/value.yaml"},
    ],
}

COARSE = {
    "version": "v1",
    "questions": [
        {"id": "substance", "kind": "noul", "instructions": "Substantive?",
         "criteria": {"true": "y", "false": "n"},
         "escalation": {"mode": "band", "low": 0.25, "high": 0.75}},
        {"id": "form", "kind": "choice", "instructions": "Form?",
         "criteria": {"research": "r", "resource": "rr", "other": "escape"},
         "escalation": {"mode": "confidence", "threshold": 0.7}},
        {"id": "fits_form_list", "kind": "noul", "instructions": "Fits?",
         "criteria": {"true": "y", "false": "n"},
         "escalation": {"mode": "band", "low": 0.25, "high": 0.75}},
    ],
    "companion_checks": [{"id": "fits_form_list", "binds_to": "form", "rule": "x"}],
}

REFINE = {
    "version": "v1",
    "questions": [
        {"id": "field", "kind": "choice", "instructions": "Field?",
         "criteria": {"physics": "p", "biology": "b", "other": "escape"},
         "escalation": {"mode": "confidence", "threshold": 0.7}},
    ],
}

VALUE = {
    "version": "v1",
    "questions": [
        {"id": "learning_value", "kind": "score", "instructions": "Value?",
         "criteria": {"0": "none", "1": "low", "2": "mid", "3": "high", "4": "top"},
         "escalation": {"mode": "none"}},
    ],
}


def _responder(state, questions):
    base = FakeProvider()
    answers = base._default_answers(questions)
    if "form" in answers:
        pick = "research" if "alice" in state.get("url", "") else "resource"
        answers["form"] = {"kind": "choice", "value": pick,
                           "probabilities": {pick: 1.0}, "confidence": 0.95}
        answers["fits_form_list"] = {"kind": "noul", "value": 1.0}
    return {"answers": answers, "usage": base.usage, "model": "typesafe/jev-fake-1"}


def test_fixture_corpus_multi_stage_run_then_composite_query(
        tmp_path, write_store, rows, write_profile):
    profile = load_profile(write_profile(MANIFEST, {
        "questions/coarse.yaml": COARSE,
        "questions/refine.yaml": REFINE,
        "questions/value.yaml": VALUE,
    }))
    store = write_store(tmp_path / "artefacts.jsonl", rows)  # 3 eligible rows
    derived = tmp_path / "derived"
    providers = {"jev": FakeProvider(responder=_responder), "llm": FakeProvider()}
    result = distill(store, derived, profile, providers=providers,
                     retry_sleep=lambda _s: None)

    stats = result["stats"]
    assert stats["stages"]["coarse"]["processed"] == 3
    assert stats["stages"]["refine"]["selected"] == 1     # only research rows routed
    assert stats["stages"]["refine"]["processed"] == 1
    assert stats["stages"]["value"]["selected"] == 3       # all substantive
    assert stats["processed"] == 7

    records = load_records(derived / "distilled.jsonl")
    alice = "https://x.com/alice/status/1001"
    composite = {entry["url"]: entry["answers"] for entry in composite_view(records)}
    assert composite[alice]["field"]["value"] in {"physics", "biology"}  # refinement merged in
    assert composite[alice]["form"]["value"] == "research"

    resources = filter_records(records, filters={"form": "resource"})
    assert len(resources) == 2
    refined = filter_records(records, stage="refine")
    assert [entry["url"] for entry in refined] == [alice]