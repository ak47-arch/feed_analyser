"""Jev provider — TypeSafe's decision model via OpenRouter's alpha route.

``POST https://openrouter.ai/api/alpha/decisions`` with ``{model, state,
questions}``. The response reports the versioned model id (e.g.
``typesafe/jev-1.13-20260917``) which the runner stores per record: thresholds
pinned to a version should pin that id, not the alias.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from .base import ProviderError, classify_status, coerce_noul, load_api_key

ENDPOINT = "https://openrouter.ai/api/alpha/decisions"
DEFAULT_MODEL = "~typesafe/jev-latest"

ROLE = (
    "You are labelling a single saved social-media post for the owner's "
    "personal knowledge base. Sort the post into the supplied options and rate "
    "it honestly; choose the escape option when none of the named options fit."
)


def questions_payload(questions: dict) -> dict:
    """Convert the yaml question set to the decisions-route ``questions`` map.

    The route takes object-shaped criteria for ``choice``/``noul`` but requires
    ``score`` criteria to be an ordered array of the level anchors, low to high.
    """
    payload = {}
    for q in questions["questions"]:
        item = {"type": q["kind"], "instructions": q["instructions"]}
        criteria = q.get("criteria")
        if criteria:
            if q["kind"] == "score" and isinstance(criteria, dict):
                criteria = [criteria[k] for k in sorted(criteria, key=int)]
            item["criteria"] = criteria
        payload[q["id"]] = item
    return payload


def normalize_answer(kind: str, raw: dict) -> dict:
    """Map one raw decisions-route answer to the canonical provider shape."""
    if kind == "noul":
        out = {"kind": "noul", "value": coerce_noul(raw.get("noul"))}
        if raw.get("confidence") is not None:
            out["confidence"] = raw["confidence"]
        return out
    if kind == "choice":
        return {
            "kind": "choice",
            "value": raw.get("choice"),
            "probabilities": raw.get("probabilities"),
            "confidence": raw.get("confidence"),
        }
    if kind == "score":
        return {
            "kind": "score",
            "value": raw.get("score"),
            "probabilities": raw.get("distribution") or raw.get("probabilities"),
            "confidence": raw.get("confidence"),
        }
    return {"kind": kind, "value": raw.get("value")}


class JevProvider:
    def __init__(self, model=DEFAULT_MODEL, api_key=None, endpoint=ENDPOINT,
                 timeout=120, opener=None):
        self.model = model
        self.endpoint = endpoint
        self.timeout = timeout
        self._api_key = api_key
        self._opener = opener or urllib.request.urlopen

    def _key(self) -> str:
        key = self._api_key or load_api_key()
        if not key:
            raise ProviderError(
                "no OpenRouter key (set OPENROUTER_API_KEY or ~/.pi/agent/auth.json)",
                retryable=False,
            )
        return key

    def answer(self, state, questions):
        body = {
            "model": self.model,
            "state": {"role": ROLE, "post": state},
            "questions": questions_payload(questions),
        }
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._key()}",
                "Content-Type": "application/json",
            },
        )
        raw = self._post(request)
        by_id = {q["id"]: q for q in questions["questions"]}
        answers = {}
        for qid, ans in (raw.get("answers") or {}).items():
            question = by_id.get(qid)
            if question is not None:
                answers[qid] = normalize_answer(question["kind"], ans)
        return {
            "answers": answers,
            "usage": raw.get("usage") or {},
            "model": raw.get("model"),
        }

    def _post(self, request):
        try:
            with self._opener(request, timeout=self.timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            retryable = classify_status(exc.code)
            raise ProviderError(
                f"Jev HTTP {exc.code}: {exc.reason}", retryable=retryable, status=exc.code
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Jev connection error: {exc}", retryable=True) from exc
        except json.JSONDecodeError as exc:
            raise ProviderError(f"Jev returned non-JSON: {exc}", retryable=True) from exc
