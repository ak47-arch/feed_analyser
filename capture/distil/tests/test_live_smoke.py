"""Opt-in live smoke (env-gated; never in CI).

    DISTIL_LIVE=1 OPENROUTER_API_KEY=... python -m pytest distil/tests/test_live_smoke.py -q

Hits the real decisions endpoint for five rows across the default profile's
stages and asserts schema + the versioned answered model id. Never asserts
label content.
"""

import os
from pathlib import Path

import pytest

from distil.profiles import load_profile
from distil.providers import JevProvider, LLMProvider, load_api_key
from distil.run import distill
from distil.store import load_records

DISTIL_DIR = Path(__file__).resolve().parents[1]

LIVE = os.environ.get("DISTIL_LIVE") == "1" and bool(load_api_key())


def _rows():
    return [
        {
            "tweet_url": f"https://x.com/live/status/{2000 + i}",
            "author": f"@live{i}",
            "tweet_text": text,
            "links": ["https://github.com/example/repo"] if i % 2 else [],
            "provenance": "repost",
            "captured_at": "2026-09-01T00:00:00Z",
        }
        for i, text in enumerate([
            "A new open-source agent framework for autonomous coding.",
            "Report: deploying an LLM pipeline in production at a small startup.",
            "A foundational paper on retrieval-augmented generation.",
            "How to run a local-first notebook server.",
            "A physics post about magnetism and phase transitions.",
        ])
    ]


@pytest.mark.skipif(not LIVE, reason="set DISTIL_LIVE=1 with an OpenRouter key")
def test_live_five_row_smoke(tmp_path, write_store):
    profile = load_profile(DISTIL_DIR / "profiles" / "default")
    store = write_store(tmp_path / "artefacts.jsonl", _rows())
    providers = {"jev": JevProvider(), "llm": LLMProvider()}
    result = distill(store, tmp_path / "derived", profile, providers=providers,
                     concurrency=1)

    stats = result["stats"]
    assert stats["stages"]["coarse"]["processed"] == 5
    assert stats["failed"] == 0
    assert stats["cost"] > 0

    records = load_records(tmp_path / "derived" / "distilled.jsonl")
    for record in records:
        assert record["profile"]["id"] == "default"
        assert record["stage"] in {"coarse", "value"}
        assert record["model_answered"], "must store the versioned answered model id"
        assert "-" in record["model_answered"]  # e.g. typesafe/jev-1.13-20260917
    coarse = [r for r in records if r["stage"] == "coarse"]
    assert all(r["answers"]["form"]["kind"] == "choice" for r in coarse)