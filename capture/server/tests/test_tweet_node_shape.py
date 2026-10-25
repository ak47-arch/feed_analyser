"""Hermetic shape / upsert tests for the tweet-node contract.

Fixtures only: no network and no live X. They cover the accept and reject
paths for nest refs, external links, and the sticky upsert merge. The shape
contract itself is `capture/docs/tweet-node.md`.

Run from capture/server/:
    python -m pytest tests/test_tweet_node_shape.py -q
"""

import pytest

from tweet_node import (
    TweetNodeError,
    merge_tweet_node,
    status_id_from_url,
    validate_tweet_node,
)

ROOT = "https://x.com/alice/status/1001"
QUOTE = "https://x.com/bob/status/2002"

# A full legal node: external links, one quote nest ref with an inlined body,
# and one curated child.
LEGAL = {
    "tweet_url": ROOT,
    "author": "@alice",
    "tweet_text": "Root body text",
    "links": ["https://github.com/owner/repo", {"url": "https://arxiv.org/abs/1234"}],
    "parent_url": None,
    "notes": "my own context",
    "nests": [
        {
            "tweet_url": QUOTE,
            "status_id": "2002",
            "author": "@bob",
            "tweet_text": "Quoted tweet body",
            "links": [],
            "nests": [],
            "children": [],
        }
    ],
    "children": [
        {
            "tweet_url": "https://x.com/carol/status/3003",
            "author": "@carol",
            "tweet_text": "A curated comment",
            "links": [],
            "nests": [],
            "children": [],
        }
    ],
}


def test_accepts_legal_node_with_nest_and_curated_child():
    validate_tweet_node(LEGAL)  # does not raise


def test_rejects_missing_tweet_url():
    node = {k: v for k, v in LEGAL.items() if k != "tweet_url"}
    with pytest.raises(TweetNodeError, match="missing required field 'tweet_url'"):
        validate_tweet_node(node)


def test_rejects_nest_ref_without_status_identity():
    node = {**LEGAL, "nests": [{"author": "@bob"}]}
    with pytest.raises(TweetNodeError, match=r"nests\[0\] is missing required field 'tweet_url'"):
        validate_tweet_node(node)


def test_rejects_nest_ref_with_non_status_url():
    node = {**LEGAL, "nests": [{"tweet_url": "https://x.com/bob"}]}
    with pytest.raises(TweetNodeError, match=r"nests\[0\].tweet_url has no status identity"):
        validate_tweet_node(node)


def test_rejects_own_url_duplicated_into_links():
    node = {**LEGAL, "links": [ROOT]}
    with pytest.raises(TweetNodeError, match="duplicates the node's own URL"):
        validate_tweet_node(node)


def test_rejects_nest_status_url_classified_only_as_external_link():
    # The quote status URL appears in links but not as a nest ref.
    node = {**LEGAL, "links": [QUOTE], "nests": []}
    with pytest.raises(TweetNodeError, match="requires a nest ref in 'nests'"):
        validate_tweet_node(node)


def test_rejects_x_twitter_profile_url_in_links():
    # Contract: links are external only — any X/Twitter host is illegal here.
    node = {**LEGAL, "links": ["https://x.com/alice"]}
    with pytest.raises(TweetNodeError, match="is an X/Twitter URL"):
        validate_tweet_node(node)


@pytest.mark.parametrize(
    "bad_link, match",
    [
        ("not a url", "must be an http\\(s\\) URL with a host"),
        ("https://", "must be an http\\(s\\) URL with a host"),
        ("http://", "must be an http\\(s\\) URL with a host"),
        (None, "must be a URL string"),
        (42, "must be a URL string"),
        ({}, "non-empty 'url' key"),
        ({"url": ""}, "non-empty 'url' key"),
        ("", "non-empty URL string"),
    ],
)
def test_rejects_malformed_links_entries(bad_link, match):
    node = {**LEGAL, "links": [bad_link]}
    with pytest.raises(TweetNodeError, match=match):
        validate_tweet_node(node)


def test_rejects_nested_child_without_identity():
    node = {**LEGAL, "children": [{"author": "@carol"}]}
    with pytest.raises(TweetNodeError, match=r"children\[0\] is missing required field 'tweet_url'"):
        validate_tweet_node(node)


def test_permissive_root_does_not_permit_non_status_children():
    # The legacy-anchor exception applies to the root alone. A curated child
    # must still carry status identity, even when the root does not.
    node = {
        "tweet_url": "https://example.com/not-a-status",
        "children": [{"tweet_url": "https://example.com/not-a-status-child"}],
    }
    with pytest.raises(
        TweetNodeError, match=r"children\[0\]\.tweet_url has no status identity"
    ):
        validate_tweet_node(node, require_identity=False)


def test_sticky_upsert_keeps_notes_and_prior_nests_on_partial_reingest():
    existing = {
        "tweet_url": ROOT,
        "author": "@alice",
        "tweet_text": "Root body text",
        "notes": "keep me",
        "agent": {"sessionId": "s1", "sessionFile": "sessions/s1/session.jsonl"},
        "links": ["https://github.com/owner/repo"],
        "nests": [{"tweet_url": QUOTE, "author": "@bob", "tweet_text": "Quoted body"}],
        "children": [{"tweet_url": "https://x.com/carol/status/3003", "children": []}],
    }
    # Partial re-ingest: headers only, a new nest ref, no notes, no body.
    incoming = {
        "tweet_url": ROOT,
        "author": "@alice",
        "links": ["https://github.com/owner/repo"],
        "nests": [{"tweet_url": "https://x.com/dave/status/4004", "author": "@dave"}],
    }

    merged = merge_tweet_node(existing, incoming)

    assert merged["notes"] == "keep me"  # sticky
    assert merged["agent"] == existing["agent"]  # sticky
    assert merged["children"] == existing["children"]  # curated tree sticky
    assert merged["tweet_text"] == "Root body text"  # body never invented
    nest_ids = [n["tweet_url"] for n in merged["nests"]]
    assert nest_ids == [QUOTE, "https://x.com/dave/status/4004"]  # prior kept, new appended


def test_rejects_non_x_url_with_status_path():
    # Contract identity: only X/Twitter hosts carry status id. Same digits on
    # a mirror host are not the same tweet identity.
    assert status_id_from_url("https://mirror.example/user/status/1001") is None
    assert status_id_from_url("https://x.com/alice/status/1001") == "1001"
    assert status_id_from_url("https://twitter.com/alice/status/1001") == "1001"
    node = {**LEGAL, "tweet_url": "https://example.org/status/1001"}
    with pytest.raises(TweetNodeError, match="tweet_url has no status identity"):
        validate_tweet_node(node)


def test_upsert_merge_preserves_known_nest_body_and_author():
    existing = {
        "tweet_url": ROOT,
        "nests": [{"tweet_url": QUOTE, "author": "@old", "tweet_text": "stored body"}],
    }
    incoming = {
        "tweet_url": ROOT,
        "nests": [{"tweet_url": QUOTE, "author": "@new", "tweet_text": "replacement body"}],
    }

    merged = merge_tweet_node(existing, incoming)

    assert len(merged["nests"]) == 1
    assert merged["nests"][0]["author"] == "@old"  # known value kept
    assert merged["nests"][0]["tweet_text"] == "stored body"  # known value kept


def test_rejects_status_url_with_non_digit_suffix():
    # The id must be numeric and end the path (query/fragment allowed).
    assert status_id_from_url("https://x.com/alice/status/1001junk") is None
    assert status_id_from_url("https://x.com/alice/status/1001/extra") is None
    assert status_id_from_url("https://x.com/alice/status/1001/?ref=x") == "1001"
    node = {**LEGAL, "tweet_url": "https://x.com/alice/status/1001junk"}
    with pytest.raises(TweetNodeError, match="tweet_url has no status identity"):
        validate_tweet_node(node)


def test_upsert_merge_keeps_saved_at_and_refreshes_updated_at():
    existing = {
        "tweet_url": ROOT,
        "saved_at": "2026-01-01",
        "updated_at": "2026-01-01",
    }
    incoming = {
        "tweet_url": ROOT,
        "saved_at": "2026-02-01",
        "updated_at": "2026-02-01",
    }

    merged = merge_tweet_node(existing, incoming)

    assert merged["saved_at"] == "2026-01-01"  # set once, never replaced
    assert merged["updated_at"] == "2026-02-01"  # refreshed on touch


def test_upsert_merge_refreshes_updated_at_when_incoming_omits_it():
    existing = {
        "tweet_url": ROOT,
        "saved_at": "2026-01-01",
        "updated_at": "2026-01-01",
    }
    incoming = {"tweet_url": ROOT}

    merged = merge_tweet_node(existing, incoming)

    assert merged["saved_at"] == "2026-01-01"
    assert merged["updated_at"] != "2026-01-01"
    assert merged["updated_at"].endswith("Z")


def test_upsert_merge_fills_missing_body_on_existing_nest_ref():
    existing = {
        "tweet_url": ROOT,
        "nests": [{"tweet_url": QUOTE}],
    }
    incoming = {
        "tweet_url": ROOT,
        "nests": [{"tweet_url": QUOTE, "author": "@bob", "tweet_text": "Now known"}],
    }

    merged = merge_tweet_node(existing, incoming)

    assert len(merged["nests"]) == 1
    assert merged["nests"][0]["author"] == "@bob"
    assert merged["nests"][0]["tweet_text"] == "Now known"
