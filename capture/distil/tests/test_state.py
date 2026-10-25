"""Unit tests for the state builder (US1/US2 seams)."""

from distil.state import build_state, is_fixture, normalize_links


def test_normalize_links_handles_string_and_dict_forms():
    assert normalize_links(["https://a", {"url": "https://b", "text": "t"}]) == [
        "https://a",
        "https://b",
    ]


def test_normalize_links_accepts_a_bare_string_and_drops_blanks():
    assert normalize_links("https://a") == ["https://a"]
    assert normalize_links([None, "", {"text": "no url"}]) == []


def test_normalize_links_deduplicates_preserving_order():
    assert normalize_links(["https://a", "https://a", "https://b"]) == [
        "https://a",
        "https://b",
    ]


def test_fixture_row_is_excluded_by_explicit_constant():
    fixture = {
        "tweet_url": "https://x.com/dev/status/9999",
        "links": [{"url": "https://example.com/local-first", "text": "essay"}],
    }
    assert is_fixture(fixture) is True
    assert build_state(fixture) is None


def test_empty_text_gets_minimal_state_author_and_links_only():
    state = build_state(
        {
            "tweet_url": "https://x.com/carol/status/1003",
            "author": "@carol",
            "tweet_text": "",
            "links": ["https://example.org/tool"],
        }
    )
    assert state == {
        "url": "https://x.com/carol/status/1003",
        "author": "@carol",
        "links": ["https://example.org/tool"],
        "state_quality": "minimal",
    }


def test_full_text_state_carries_text_and_quality():
    state = build_state(
        {
            "tweet_url": "https://x.com/a/status/1",
            "author": "@a",
            "tweet_text": "  hello agents  ",
            "captured_at": "2026-09-01T00:00:00Z",
        }
    )
    assert state["text"] == "hello agents"
    assert state["state_quality"] == "full"
    assert state["captured_at"] == "2026-09-01T00:00:00Z"
