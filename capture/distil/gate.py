"""Accept / escalate policy for the distillation pass.

v1 policy (thresholds live in the question file — tuning is a version bump):

- ``noul``  — accept if the probability is outside the band (>= high or
  <= low), else escalate.
- ``choice`` — accept at confidence >= threshold, else escalate.
- ``score`` — always accepted (continuous; revisit after the full run).
"""

from __future__ import annotations

ACCEPT = "accept"
ESCALATE = "escalate"


def decision(question: dict, answer: dict | None) -> str:
    """Return ``ACCEPT`` or ``ESCALATE`` for one question's first-pass answer."""
    if answer is None:
        return ESCALATE
    policy = question.get("escalation") or {}
    mode = policy.get("mode", "none")
    if mode == "none":
        return ACCEPT
    if mode == "band":
        value = answer.get("value")
        if value is None:
            return ESCALATE
        return ACCEPT if (value >= policy["high"] or value <= policy["low"]) else ESCALATE
    if mode == "confidence":
        confidence = answer.get("confidence")
        if confidence is None:
            return ESCALATE
        return ACCEPT if confidence >= policy["threshold"] else ESCALATE
    return ESCALATE


def escalations(answers: dict, questions: dict) -> list[str]:
    """Question ids whose first-pass answer must be escalated, in order."""
    return [
        q["id"] for q in questions["questions"]
        if decision(q, answers.get(q["id"])) == ESCALATE
    ]
