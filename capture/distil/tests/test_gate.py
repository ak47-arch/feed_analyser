"""Gate boundary tests (US3)."""

from distil import gate

NOUL = {"id": "q", "kind": "noul", "escalation": {"mode": "band", "low": 0.25, "high": 0.75}}
CHOICE = {"id": "q", "kind": "choice", "escalation": {"mode": "confidence", "threshold": 0.7}}
SCORE = {"id": "q", "kind": "score", "escalation": {"mode": "none"}}


def test_noul_band_boundaries():
    assert gate.decision(NOUL, {"value": 0.25}) == gate.ACCEPT
    assert gate.decision(NOUL, {"value": 0.75}) == gate.ACCEPT
    assert gate.decision(NOUL, {"value": 0.26}) == gate.ESCALATE
    assert gate.decision(NOUL, {"value": 0.74}) == gate.ESCALATE
    assert gate.decision(NOUL, {"value": 0.5}) == gate.ESCALATE


def test_choice_confidence_boundary():
    assert gate.decision(CHOICE, {"value": "a", "confidence": 0.7}) == gate.ACCEPT
    assert gate.decision(CHOICE, {"value": "a", "confidence": 0.69}) == gate.ESCALATE
    assert gate.decision(CHOICE, {"value": "a", "confidence": None}) == gate.ESCALATE


def test_score_is_always_accepted():
    assert gate.decision(SCORE, {"value": 0.0}) == gate.ACCEPT
    assert gate.decision(SCORE, {"value": 4.0}) == gate.ACCEPT


def test_missing_answer_escalates():
    assert gate.decision(NOUL, None) == gate.ESCALATE


def test_escalations_lists_only_uncertain_questions(questions):
    answers = {q["id"]: {"value": 0.9 if q["kind"] == "noul" else 2.0, "confidence": 0.9}
               for q in questions["questions"]}
    answers["form"] = {"value": "research", "confidence": 0.4}
    assert gate.escalations(answers, questions) == ["form"]
