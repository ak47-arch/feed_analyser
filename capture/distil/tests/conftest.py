import json
import sys
from pathlib import Path

import pytest
import yaml

CAPTURE_DIR = Path(__file__).resolve().parents[2]
DISTIL_DIR = CAPTURE_DIR / "distil"
if str(CAPTURE_DIR) not in sys.path:
    sys.path.insert(0, str(CAPTURE_DIR))

from distil.profiles import load_profile  # noqa: E402


@pytest.fixture
def default_profile():
    return load_profile(DISTIL_DIR / "profiles" / "default")


@pytest.fixture
def questions(default_profile):
    """The default profile's coarse-stage question file."""
    return default_profile.stage("coarse").questions


@pytest.fixture
def value_questions(default_profile):
    """The default profile's value-stage question file."""
    return default_profile.stage("value").questions


@pytest.fixture
def write_store():
    def _make(path, rows):
        path = Path(path)
        path.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
            encoding="utf-8",
        )
        return path

    return _make


@pytest.fixture
def write_profile(tmp_path):
    """Write a synthetic profile directory from a manifest + question files."""
    counter = {"n": 0}

    def _make(manifest, question_files, name=None):
        counter["n"] += 1
        base = tmp_path / (name or f"profile{counter['n']}")
        (base / "questions").mkdir(parents=True, exist_ok=True)
        (base / "profile.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
        for rel, content in question_files.items():
            path = base / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, (dict, list)):
                path.write_text(yaml.safe_dump(content), encoding="utf-8")
            else:
                path.write_text(content, encoding="utf-8")
        return base

    return _make


@pytest.fixture
def rows():
    """A small fixture corpus across archive strata.

    - full text + string link (repost)
    - full text + dict-form link (legacy/old shape)
    - empty text (minimal state)
    - the development smoke-test fixture row (fake snowflake, example.com dict link)
    """
    return [
        {
            "tweet_url": "https://x.com/alice/status/1001",
            "author": "@alice",
            "tweet_text": "A new framework for building autonomous agent workforces.",
            "links": ["https://github.com/example/agents"],
            "provenance": "repost",
            "captured_at": "2026-09-01T00:00:00Z",
        },
        {
            "tweet_url": "https://x.com/bob/status/1002",
            "author": "@bob",
            "tweet_text": "A surprising result in quantum magnetism.",
            "links": [{"url": "https://arxiv.org/abs/2401.00002", "text": "paper"}],
            "provenance": "legacy",
            "captured_at": "2026-09-02T00:00:00Z",
        },
        {
            "tweet_url": "https://x.com/carol/status/1003",
            "author": "@carol",
            "tweet_text": "",
            "links": ["https://example.org/tool"],
            "provenance": "repost",
            "captured_at": "2026-09-03T00:00:00Z",
        },
        {
            "tweet_url": "https://x.com/dev/status/9999",
            "author": "@dev",
            "tweet_text": "smoke test",
            "links": [{"url": "https://example.com/local-first", "text": "essay"}],
            "provenance": "capture",
            "captured_at": "2026-09-04T00:00:00Z",
        },
    ]