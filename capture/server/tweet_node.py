"""Tweet-node shape contract helpers for the capture store.

This module is the machine-checkable half of `capture/docs/tweet-node.md`.
It defines two shared helpers:

- `validate_tweet_node` — accept a legal tweet node, reject an illegal one.
- `merge_tweet_node` — apply the upsert-by-status-id / sticky merge rules.

The capture server (`/api/capture`, `/api/ingest`) can import these helpers.
PRD-2 wires the browser extract into this shape; this module changes no
scrape behaviour and makes no network calls.
"""

import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

# Nest refs (embedded / quote tweets) use one dedicated key, `nests`, distinct
# from curated `children` and from external `links`.
NEST_REF_KEY = "nests"

# User-context fields that a re-ingest must never clobber.
STICKY_FIELDS = ("notes", "agent", "children")

# Content fields that a re-ingest refreshes when the incoming node carries a
# value. Body text (`tweet_text`) is only ever copied, never invented.
CONTENT_FIELDS = ("author", "tweet_text", "links")

# A canonical status URL on an X/Twitter host. The status id is the identity;
# such URLs belong in `nests`, not `links`. The host and the status path are
# checked as one parser contract, so a malformed id is not partial-matched.
_STATUS_HOST_RE = re.compile(r"^([^/]+\.)?(x|twitter)\.com$", re.IGNORECASE)
_STATUS_PATH_RE = re.compile(r"^/[^/]+/status/(\d+)/?$")


class TweetNodeError(ValueError):
    """An illegal tweet node. Carries a descriptive message."""


def _url_parts(url):
    """Return (scheme, host) for a URL string, or (None, None) on failure."""
    if not url:
        return None, None
    try:
        parts = urlsplit(str(url))
        host = parts.hostname or ""
    except ValueError:
        return None, None
    return parts.scheme, host


def is_x_twitter_url(url) -> bool:
    """True when a URL is on an X/Twitter host (profile, status, or other path).

    External `links` must not include these; status URLs belong in `nests`.
    """
    scheme, host = _url_parts(url)
    if scheme not in ("http", "https"):
        return False
    return bool(_STATUS_HOST_RE.match(host or ""))


def status_id_from_url(url) -> str | None:
    """Return the numeric status id of an X/Twitter status URL, or None.

    A string only carries identity when the whole URL is a canonical status
    shape: an http(s) URL on an X/Twitter host whose path is
    `/<user>/status/<digits>` (an optional trailing slash and an optional
    query or fragment are allowed). Anything else, including a non-X host, a
    non-numeric id, or extra path text after the id, is not a tweet identity.
    """
    if not url:
        return None
    try:
        parts = urlsplit(str(url))
        host = parts.hostname or ""
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    if not _STATUS_HOST_RE.match(host):
        return None
    m = _STATUS_PATH_RE.match(parts.path)
    return m.group(1) if m else None


def is_status_url(url) -> bool:
    """True when a URL points at a tweet status (any X/Twitter host)."""
    return status_id_from_url(url) is not None


def _link_url(link) -> str | None:
    """Extract the URL from a link entry. Links are a URL string or an object
    with a `url` key; anything else yields None."""
    if isinstance(link, str):
        return link
    if isinstance(link, dict):
        url = link.get("url")
        return str(url) if url else None
    return None


def _require_external_link_url(link, path_i: str) -> str:
    """Return a validated http(s) URL from a `links` entry, or raise.

    Contract: each item is a URL string or an object with a non-empty `url`
    key. Entries that are not that shape, or that are not http(s), are illegal.
    """
    if isinstance(link, str):
        url = link.strip()
        if not url:
            raise TweetNodeError(f"{path_i} must be a non-empty URL string")
    elif isinstance(link, dict):
        raw = link.get("url")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            raise TweetNodeError(f"{path_i} must be an object with a non-empty 'url' key")
        url = str(raw).strip()
    else:
        raise TweetNodeError(
            f"{path_i} must be a URL string or an object with a 'url' key"
        )
    scheme, host = _url_parts(url)
    if scheme not in ("http", "https") or not host:
        raise TweetNodeError(f"{path_i} must be an http(s) URL with a host: {url!r}")
    return url


def validate_tweet_node(node, path: str = "root", require_identity: bool = True) -> None:
    """Validate one tweet node and its nested nodes recursively.

    Raises `TweetNodeError` on the first problem found. Legal nodes return
    None. Rules (contract `capture/docs/tweet-node.md`):

    - every node is an object with a `tweet_url`;
    - when `require_identity` is true, `tweet_url` must carry a status id.
      The server write paths pass false for the root anchor so a legacy row
      with a non-status `tweet_url` stays storable (existing behaviour). That
      compatibility exception applies to the anchor only: curated `children`
      and nest refs always require status identity;
    - `links` carry external URLs only — never the node's own URL, never any
      X/Twitter host URL, and never a status URL (status URLs belong in
      `nests`);
    - `nests` is a list of tweet nodes (nest refs) with status identity;
    - `children` is a list of tweet nodes.
    """
    if not isinstance(node, dict):
        raise TweetNodeError(f"{path} must be an object")
    if not node.get("tweet_url"):
        raise TweetNodeError(f"{path} is missing required field 'tweet_url'")
    own_id = status_id_from_url(node["tweet_url"])
    if require_identity and not own_id:
        raise TweetNodeError(f"{path}.tweet_url has no status identity: {node['tweet_url']!r}")

    links = node.get("links")
    if links is None:
        links = []
    if not isinstance(links, list):
        raise TweetNodeError(f"{path}.links must be a list")
    for i, link in enumerate(links):
        url = _require_external_link_url(link, f"{path}.links[{i}]")
        link_id = status_id_from_url(url)
        if link_id and link_id == own_id:
            raise TweetNodeError(f"{path}.links[{i}] duplicates the node's own URL into links")
        if is_status_url(url):
            raise TweetNodeError(
                f"{path}.links[{i}] is a status URL; a nested/quote tweet "
                "requires a nest ref in 'nests', not only an external link"
            )
        if is_x_twitter_url(url):
            raise TweetNodeError(
                f"{path}.links[{i}] is an X/Twitter URL; links carry "
                "external URLs only (not on X/Twitter)"
            )

    nests = node.get(NEST_REF_KEY)
    if nests is None:
        nests = []
    if not isinstance(nests, list):
        raise TweetNodeError(f"{path}.{NEST_REF_KEY} must be a list")
    for i, nest in enumerate(nests):
        nest_path = f"{path}.{NEST_REF_KEY}[{i}]"
        if not isinstance(nest, dict):
            raise TweetNodeError(f"{nest_path} must be an object")
        if not nest.get("tweet_url"):
            raise TweetNodeError(f"{nest_path} is missing required field 'tweet_url'")
        if not status_id_from_url(nest["tweet_url"]):
            raise TweetNodeError(
                f"{nest_path}.tweet_url has no status identity: {nest['tweet_url']!r}"
            )
        validate_tweet_node(nest, nest_path)

    children = node.get("children")
    if children is None:
        children = []
    if not isinstance(children, list):
        raise TweetNodeError(f"{path}.children must be a list")
    for i, child in enumerate(children):
        # A curated child is never a legacy anchor: status identity is required
        # even when the root is validated with the permissive exception.
        validate_tweet_node(child, f"{path}.children[{i}]", True)


def _merge_nests(existing: list, incoming: list) -> list:
    """Union two nest-ref lists by status id.

    Prior nest refs are never dropped. An incoming ref for an existing status
    id fills its missing body/author; a new status id is appended.
    """
    merged = [dict(n) for n in existing if isinstance(n, dict)]
    by_id = {}
    for i, nest in enumerate(merged):
        sid = status_id_from_url(nest.get("tweet_url"))
        if sid:
            by_id[sid] = i
    for nest in incoming:
        if not isinstance(nest, dict):
            continue
        sid = status_id_from_url(nest.get("tweet_url"))
        if sid and sid in by_id:
            prior = merged[by_id[sid]]
            # Fill only missing values. A known author/body is never replaced
            # by a partial re-ingest (contract §Upsert rule 3).
            for field in ("author", "tweet_text"):
                if not prior.get(field) and nest.get(field):
                    prior[field] = nest[field]
            prior["nests"] = _merge_nests(prior.get("nests") or [], nest.get("nests") or [])
        else:
            merged.append(dict(nest))
            if sid:
                by_id[sid] = len(merged) - 1
    return merged


def merge_nests(existing: list, incoming: list) -> list:
    """Public wrapper for the nest-ref union used by the server write paths.

    Merges by status id: a prior nest ref is never dropped, and an incoming ref
    for a known status id fills only its missing body/author. See
    `merge_tweet_node` for the full node merge.
    """
    return _merge_nests(existing or [], incoming or [])


def merge_tweet_node(existing: dict, incoming: dict) -> dict:
    """Merge an incoming node into a stored node with the same status id.

    Rules (contract `capture/docs/tweet-node.md`, §Upsert):

    - content fields (`author`, `tweet_text`, `links`) refresh only when the
      incoming node carries a value — body text is never invented;
    - `notes`, `agent`, and curated `children` are sticky: a stored value
      survives a partial re-ingest;
    - nest refs merge by status id without dropping prior nest refs;
    - `people` is a union;
    - `saved_at` is set once (kept from the stored node); `updated_at`
      refreshes on every touch (incoming value when present, else now).
    """
    merged = dict(existing)
    for field in CONTENT_FIELDS:
        if incoming.get(field):
            merged[field] = incoming[field]
    for field in STICKY_FIELDS:
        if merged.get(field):
            continue
        if incoming.get(field) is not None:
            merged[field] = incoming[field]
    merged[NEST_REF_KEY] = _merge_nests(
        existing.get(NEST_REF_KEY) or [], incoming.get(NEST_REF_KEY) or []
    )
    if incoming.get("people"):
        people = list(existing.get("people") or [])
        for p in incoming["people"]:
            if p not in people:
                people.append(p)
        merged["people"] = people
    # Timestamps: `saved_at` is set once; `updated_at` refreshes on every touch.
    if not merged.get("saved_at") and incoming.get("saved_at"):
        merged["saved_at"] = incoming["saved_at"]
    if incoming.get("updated_at"):
        merged["updated_at"] = incoming["updated_at"]
    else:
        merged["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return merged
