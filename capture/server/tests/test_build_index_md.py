"""Unit tests for the capture KB's markdown index renderer (bin/build-index-md.py).

Run from capture/server/:
    python -m pytest tests/ -q
"""

import importlib.util
import json
import sys
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent.parent

# bin scripts use dashes (rebuild-index.py, build-index-md.py), so load by path.
_spec = importlib.util.spec_from_file_location(
    "build_index_md", SERVER_DIR / "bin" / "build-index-md.py"
)
renderer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(renderer)


CAPTURE = {
    "tweet_url": "https://x.com/user/status/123",
    "author": "@user · User\n@user",
    "tweet_text": "",
    "children": [],
    "captured_at": "2026-09-04T19:23:36.846451+00:00",
    "agent": {"sessionId": "abc", "sessionFile": "sessions/abc/session.jsonl"},
    "artefact": {
        "question": "q",
        "answer": "**Bold claim** — rest of the answer\nsecond line",
        "key_points": [],
        "sources": [],
        "cost": 0.01,
        "answers": 1,
    },
}

PLAIN = {
    "tweet_url": "https://x.com/plain/status/456",
    "author": "@plain",
    "tweet_text": "Just a plain tweet",
    "children": [],
    "captured_at": "2026-09-01T10:00:00+00:00",
}


def test_skips_malformed_and_non_object_lines():
    assert renderer.parse_capture_line("not json") is None
    assert renderer.parse_capture_line("[1, 2, 3]") is None
    assert renderer.parse_capture_line('{"tweet_url": "https://x.com/x/status/1"}') == {
        "tweet_url": "https://x.com/x/status/1"
    }


def test_summary_prefers_answer_then_tweet_text():
    assert "Bold claim" in renderer.summary_display(CAPTURE)
    assert renderer.summary_display(PLAIN) == "Just a plain tweet"
    assert renderer.summary_display({}) == "(no text)"


def test_summary_truncates_long_answers():
    long = {"tweet_text": "x" * 200}
    out = renderer.summary_display(long, max_len=100)
    assert len(out) == 100 and out.endswith("…")


def test_artefact_link_only_when_file_exists(tmp_path, monkeypatch):
    monkeypatch.setattr(renderer, "DEFAULT_DATA_DIR", tmp_path)
    # No session file on disk -> no link.
    assert renderer.artefact_link(CAPTURE) == ""
    # Session dir with artefact.md -> relative link.
    session_dir = tmp_path / "sessions" / "abc"
    session_dir.mkdir(parents=True)
    (session_dir / "artefact.md").write_text("# artefact")
    link = renderer.artefact_link(CAPTURE)
    assert link == " → [answer](sessions/abc/artefact.md)"
    # Plain capture has no agent envelope at all.
    assert renderer.artefact_link(PLAIN) == ""


def test_render_groups_by_date_newest_first():
    text = renderer.render_index([PLAIN, CAPTURE], "2026-09-05 01:00 UTC")
    assert "# Capture Knowledge Base — Index" in text
    assert "2 capture(s)" in text
    assert text.index("## 2026-09-04") < text.index("## 2026-09-01")
    assert "unknown author" not in text  # @plain resolves, agent capture resolves


def test_render_links_are_html_escaped():
    tricky = dict(CAPTURE, tweet_url="https://x.com/a/status/1?x=1&y=2")
    text = renderer.render_index([tricky], "now")
    assert "?x=1&amp;y=2" in text  # & escaped


def test_build_index_md_reads_real_file(tmp_path):
    artefacts = tmp_path / "artefacts.jsonl"
    artefacts.write_text(
        "\n".join([json.dumps(CAPTURE), "stray line", json.dumps(PLAIN)]) + "\n",
        encoding="utf-8",
    )
    text = renderer.build_index_md(artefacts)
    assert "2 capture(s)" in text  # stray line skipped
