"""Provider error classification + Jev normalisation (US7, no network)."""

import json
import urllib.error

from distil.providers.base import ProviderError, classify_status, coerce_noul, load_api_key
from distil.providers.jev import JevProvider, normalize_answer, questions_payload
from distil.providers.llm import LLMProvider


def test_retryable_status_classification():
    for status in (429, 500, 502, 503, 504, 408):
        assert classify_status(status) is True, status
    for status in (400, 401, 403, 404, 422):
        assert classify_status(status) is False, status


def test_coerce_noul_normalises_live_model_shapes():
    # F1 regression: the escalation model returns booleans / strings, not
    # probabilities; a bare "true" used to crash companion_flags.
    assert coerce_noul(True) == 1.0
    assert coerce_noul(False) == 0.0
    assert coerce_noul("true") == 1.0
    assert coerce_noul("TRUE") == 1.0
    assert coerce_noul("False") == 0.0
    assert coerce_noul("0.8") == 0.8
    assert coerce_noul(0.3) == 0.3
    assert coerce_noul("maybe") is None  # unparseable -> gate escalates
    assert coerce_noul([1]) is None
    assert coerce_noul(None) is None


def test_jev_normalises_noul_strings_to_probabilities():
    assert normalize_answer("noul", {"noul": "true"})["value"] == 1.0
    assert normalize_answer("noul", {"noul": "0.4"})["value"] == 0.4
    assert normalize_answer("noul", {"noul": "garbage"})["value"] is None


def test_jev_normalizes_all_answer_kinds():
    assert normalize_answer("noul", {"type": "noul", "noul": 0.34}) == {
        "kind": "noul", "value": 0.34,
    }
    assert normalize_answer("choice", {"choice": "agents", "probabilities": {"agents": 1.0},
                                       "confidence": 0.91}) == {
        "kind": "choice", "value": "agents",
        "probabilities": {"agents": 1.0}, "confidence": 0.91,
    }
    assert normalize_answer("score", {"score": 1.5, "confidence": 0.4}) == {
        "kind": "score", "value": 1.5, "probabilities": None, "confidence": 0.4,
    }


def test_questions_payload_maps_kind_to_type(questions, value_questions):
    payload = questions_payload(questions)
    assert payload["form"]["type"] == "choice"
    assert payload["substance"]["type"] == "noul"
    assert value_questions["questions"][0]["id"] == "learning_value"
    assert questions_payload(value_questions)["learning_value"]["type"] == "score"
    assert "criteria" in payload["form"]


def test_score_criteria_is_sent_as_ordered_array(value_questions):
    # Regression for B1: the decisions route rejects object-shaped score
    # criteria with HTTP 400; it requires an ordered array of anchors.
    payload = questions_payload(value_questions)
    criteria = payload["learning_value"]["criteria"]
    assert isinstance(criteria, list)
    expected = next(q for q in value_questions["questions"]
                    if q["id"] == "learning_value")["criteria"]
    assert criteria == [expected[str(level)] for level in range(len(expected))]
    # choice/noul criteria stay object-shaped
    assert isinstance(payload["what_it_offers"]["criteria"], dict)


class _FakeResponse:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    def read(self):
        return json.dumps(self._body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_error(code):
    return urllib.error.HTTPError("http://x", code, "err", {}, None)


def test_jev_classifies_http_errors(questions):
    def opener_429(request, timeout=None):
        raise _http_error(429)

    provider = JevProvider(api_key="k", opener=opener_429)
    try:
        provider.answer({"url": "u"}, questions)
        assert False, "expected ProviderError"
    except ProviderError as exc:
        assert exc.retryable is True and exc.status == 429

    def opener_400(request, timeout=None):
        raise _http_error(400)

    provider = JevProvider(api_key="k", opener=opener_400)
    try:
        provider.answer({"url": "u"}, questions)
        assert False, "expected ProviderError"
    except ProviderError as exc:
        assert exc.retryable is False and exc.status == 400


def test_jev_returns_canonical_answers(questions):
    body = {"model": "typesafe/jev-1.13-20260917",
            "usage": {"input_tokens": 10, "cost": 0.00003},
            "answers": {"form": {"type": "choice", "choice": "research",
                                  "probabilities": {"research": 0.8}, "confidence": 0.9}}}
    provider = JevProvider(api_key="k", opener=lambda req, timeout=None: _FakeResponse(200, body))
    result = provider.answer({"url": "u"}, questions)
    assert result["model"] == "typesafe/jev-1.13-20260917"
    assert result["answers"]["form"]["value"] == "research"


def test_llm_provider_normalises_noul_answers_at_boundary(questions):
    provider = LLMProvider(api_key="k")
    provider.chat = lambda prompt, system=None, json_mode=True: {
        "content": json.dumps({"fits_form_list": "true", "form": "research"}),
        "usage": {}, "model": "m",
    }
    answers = provider.answer({"url": "u"}, questions)["answers"]
    assert answers["fits_form_list"]["value"] == 1.0
    assert answers["form"]["value"] == "research"  # choice untouched


def test_load_api_key_prefers_env(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "env-key")
    assert load_api_key() == "env-key"


def test_load_api_key_falls_back_to_auth_file(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"openrouter": {"key": "file-key"}}))
    assert load_api_key(auth_path=auth) == "file-key"
    assert load_api_key(auth_path=tmp_path / "missing.json") is None
