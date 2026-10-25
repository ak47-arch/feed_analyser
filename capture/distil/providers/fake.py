"""Deterministic fake provider for tests — no network.

Produces canonical answers for whatever questions it is given. Tests can
supply explicit ``answers``, a ``responder`` callable, or a queue of
``errors`` to inject (retryable or not).
"""

from __future__ import annotations


class FakeProvider:
    def __init__(self, answers=None, responder=None, model="typesafe/jev-fake-1",
                 usage=None, errors=None, default_noul=0.9,
                 default_choice_confidence=0.9, default_score=2.0):
        self.answers = answers
        self.responder = responder
        self.model = model
        self.usage = usage if usage is not None else {"input_tokens": 100, "cost": 0.0001}
        self._errors = list(errors or [])
        self.default_noul = default_noul
        self.default_choice_confidence = default_choice_confidence
        self.default_score = default_score
        self.calls = []

    def _default_answers(self, questions):
        out = {}
        for q in questions["questions"]:
            kind = q["kind"]
            if kind == "noul":
                out[q["id"]] = {"kind": "noul", "value": self.default_noul}
            elif kind == "choice":
                options = list((q.get("criteria") or {}).keys()) or ["other"]
                pick = next((o for o in options if o != "other"), options[0])
                out[q["id"]] = {
                    "kind": "choice",
                    "value": pick,
                    "probabilities": {pick: 1.0},
                    "confidence": self.default_choice_confidence,
                }
            elif kind == "score":
                out[q["id"]] = {
                    "kind": "score",
                    "value": self.default_score,
                    "confidence": 0.6,
                }
        return out

    def answer(self, state, questions):
        self.calls.append({"state": state, "questions": questions})
        if self._errors:
            err = self._errors.pop(0)
            if err:
                raise err
        if self.responder is not None:
            return self.responder(state, questions)
        if callable(self.answers):
            answers = self.answers(state, questions)
        else:
            answers = self.answers if self.answers is not None else self._default_answers(questions)
        return {"answers": dict(answers), "usage": self.usage, "model": self.model}
