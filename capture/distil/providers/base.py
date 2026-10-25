"""One provider seam for the distillation pass.

Every provider implements::

    answer(state, questions) -> {"answers": {qid: typed_answer}, "usage": {...}, "model": str}

``questions`` is a loaded stage question set (a profile's question file);
answers are in the canonical shape::

    {"kind": "noul",   "value": 0.87}
    {"kind": "choice", "value": "agents", "probabilities": {...}, "confidence": 0.91}
    {"kind": "score",  "value": 2.0,   "probabilities": {...}, "confidence": 0.6}

Failures raise ``ProviderError`` and are classified retryable (429/5xx/
timeout/connection) vs non-retryable (4xx validation).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

# 408/409 (transient), 429 (rate limit), and all 5xx are worth a retry;
# other 4xx are validation failures and are not.
RETRYABLE_STATUS = frozenset({408, 409, 429})


class ProviderError(Exception):
    """A provider call failure, classified for retry policy."""

    def __init__(self, message, retryable=False, status=None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status


def classify_status(status) -> bool:
    """Return True if an HTTP status should be retried."""
    if status is None:
        return False
    return status in RETRYABLE_STATUS or status >= 500


def coerce_noul(value):
    """Normalise a noul answer to a probability, or ``None`` if unparseable.

    Models return booleans, ``"true"``/``"false"`` strings, or numeric strings
    instead of probabilities; the gate and companion checks assume a number.
    ``None`` is safe — the gate already escalates a missing value.
    """
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "true":
            return 1.0
        if text == "false":
            return 0.0
        try:
            return float(text)
        except ValueError:
            return None
    return None


def load_api_key(env=None, auth_path=None) -> str | None:
    """OpenRouter key from ``OPENROUTER_API_KEY`` or pi's auth store.

    Same fallback order as the capture agent service: environment first, then
    ``~/.pi/agent/auth.json`` (``{"openrouter": {"key": ...}}``).
    """
    env = os.environ if env is None else env
    key = env.get("OPENROUTER_API_KEY")
    if key:
        return key
    path = Path(auth_path or os.path.expanduser("~/.pi/agent/auth.json"))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entry = data.get("openrouter") if isinstance(data, dict) else None
    return entry.get("key") if isinstance(entry, dict) else None


def call_with_retries(fn, attempts=3, sleep=time.sleep, base_delay=0.5):
    """Call ``fn`` with exponential backoff on retryable ProviderErrors.

    Non-retryable errors and the final attempt raise.
    """
    last = None
    for attempt in range(attempts):
        try:
            return fn()
        except ProviderError as exc:
            last = exc
            if not exc.retryable or attempt == attempts - 1:
                raise
            sleep(base_delay * (2 ** attempt))
    raise last  # unreachable, kept for type checkers


def usage_cost(usage) -> float:
    """Best-effort float cost from a provider usage dict."""
    if not isinstance(usage, dict):
        return 0.0
    for key in ("cost", "total_cost"):
        value = usage.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0
    return 0.0
