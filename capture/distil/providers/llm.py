"""Escalation provider — the LLM second pass for uncertain answers.

Pinned to ``deepseek/deepseek-v4-flash`` via OpenRouter chat completions
(``DISTIL_ESCALATION_MODEL`` overrides) so the escalation pass is as
reproducible as the Jev pass. The model answers the *same* question shape as
Jev; the answer is normalised into the canonical provider form.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from .base import ProviderError, classify_status, coerce_noul, load_api_key

ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "deepseek/deepseek-v4-flash"

SYSTEM = (
    "You are the escalation pass of a batch distillation pipeline. The "
    "decision model returned uncertain answers for the questions below. "
    "Answer each question yourself using the same options. Reply with ONLY a "
    "JSON object mapping each question id to its answer; no prose, no fences."
)


def build_prompt(state, questions) -> str:
    lines = ["POST STATE:", json.dumps(state, ensure_ascii=False, indent=2), "", "QUESTIONS:"]
    for q in questions["questions"]:
        lines.append(f"- {q['id']} ({q['kind']}): {q['instructions']}")
        if q.get("criteria"):
            lines.append(f"  options: {json.dumps(q['criteria'], ensure_ascii=False)}")
    lines += [
        "",
        "Reply with a JSON object like:",
        '  {"<qid>": {"kind": "noul", "value": 0.8},',
        '   "<qid>": {"kind": "choice", "value": "<option>", "confidence": 0.8},',
        '   "<qid>": {"kind": "score", "value": 2.0, "confidence": 0.5}}',
    ]
    return "\n".join(lines)


def parse_content(content: str) -> dict:
    """Parse the model's JSON answer map, tolerating ```json fences."""
    text = (content or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"escalation model returned non-JSON: {exc}", retryable=True) from exc
    if not isinstance(data, dict):
        raise ProviderError("escalation model returned a non-object", retryable=True)
    return data


class LLMProvider:
    def __init__(self, model=None, api_key=None, endpoint=ENDPOINT, timeout=120, opener=None):
        self.model = model or os.environ.get("DISTIL_ESCALATION_MODEL") or DEFAULT_MODEL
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

    def chat(self, prompt, system=SYSTEM, json_mode=True):
        """One chat completion; returns ``{content, usage, model}``."""
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._key()}",
                "Content-Type": "application/json",
            },
        )
        raw = self._post(request)
        try:
            content = raw["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            content = ""
        usage = raw.get("usage") or {}
        return {
            "content": content,
            "usage": {"input_tokens": usage.get("prompt_tokens"), "cost": usage.get("cost")},
            "model": raw.get("model") or self.model,
        }

    def answer(self, state, questions):
        reply = self.chat(build_prompt(state, questions))
        parsed = parse_content(reply["content"])
        by_id = {q["id"]: q for q in questions["questions"]}
        answers = {}
        for qid, ans in parsed.items():
            question = by_id.get(qid)
            if question is None:
                continue
            ans = ans if isinstance(ans, dict) else {"value": ans}
            kind = question["kind"]
            value = ans.get("value", ans.get("choice", ans.get("score", ans.get("noul"))))
            if kind == "noul":
                value = coerce_noul(value)
            answers[qid] = {
                "kind": kind,
                "value": value,
                "probabilities": ans.get("distribution") or ans.get("probabilities"),
                "confidence": ans.get("confidence"),
            }
        return {
            "answers": answers,
            "usage": reply["usage"],
            "model": reply["model"],
        }

    def _post(self, request):
        try:
            with self._opener(request, timeout=self.timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            raise ProviderError(
                f"escalation HTTP {exc.code}: {exc.reason}",
                retryable=classify_status(exc.code),
                status=exc.code,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"escalation connection error: {exc}", retryable=True) from exc
        except json.JSONDecodeError as exc:
            raise ProviderError(f"escalation returned non-JSON response: {exc}", retryable=True) from exc
