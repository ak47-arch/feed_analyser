# Tweet-node shape contract

**Status**: normative (G1 PRD-1)
**Project**: feed_analyser / capture instrument
**Date**: 2026-10-15

This document defines the **tweet node**. A tweet node is the wrap around one
X/Twitter post in the capture store. The store keeps the same recursive node
family as today. This contract clarifies the fields. It does not add a second
store.

A tweet node can contain other tweet nodes. Three relations exist, and each has
one home:

| Relation | Key | Meaning |
|---|---|---|
| External URLs | `links` | URLs inside the post that point outside X/Twitter |
| Embedded / quote tweets | `nests` | First-class refs to other tweets |
| Curated comments | `children` | The comment tree that the user picks |

`nests` is the one nest-ref key. Use it everywhere. Do not use `links` or
`children` for an embedded or quote tweet.

## Fields

| Field | Type | Required | Rule |
|---|---|---|---|
| `tweet_url` | string | yes | Canonical status URL. It carries the status id. It is the identity anchor. |
| `author` | string | no | `@handle` of the post author. |
| `tweet_text` | string | no | The body text. The server never invents it. |
| `captured_at` | string | no | Content time. The server decodes it from the status id. |
| `saved_at` | string | no | Save time. Set once. The server sets it. |
| `updated_at` | string | no | Last touch time. The server refreshes it. |
| `links` | list | no | External URLs only. Each item is a URL string or an object with a `url` key. |
| `nests` | list | no | Tweet nodes for embedded / quote tweets. See below. |
| `children` | list | no | Tweet nodes for curated comments. Each child obeys this contract. |
| `parent_url` | string | no | Status URL of the parent node in a curated tree. |
| `people` | list | no | `@handle` strings. A union over re-ingest. |
| `notes` | string | no | User notes. Sticky. |
| `agent` | object | no | Agent envelope. Sticky. |
| `provenance` | string | no | Write path: `capture`, `repost`, or `legacy-import`. |
| `artefact` | object | no | Derived medium-layer record. The server derives it. |

### Identity

The status id is the identity. Read it from `tweet_url` on an **X/Twitter
host** (`x.com` or `twitter.com`, with or without a subdomain). The path must
be `/<user>/status/<digits>` (optional trailing slash; query and fragment are
allowed). Two nodes with the same status id are the same tweet, whether the
URL uses `x.com` or `twitter.com`, and whatever the query string. A URL on any
other host never carries status identity, even if its path looks like
`/status/<digits>`. A node without a status id has no identity.

### URL rules

1. `links` carries **external** URLs only. An external URL is not on X/Twitter.
2. Do **not** put the node's own `tweet_url` in `links`.
3. Do **not** put any status URL in `links`. A status URL is an embedded or
   quote tweet. It belongs in `nests`. This rule is the structural fix for the
   dogfood gap where status URLs almost never appear in the store.

### Nest refs

`nests` is a list of tweet nodes. A nest ref obeys the same node type as its
parent. That rule holds when the browser already shows the nested body.

A nest ref must carry status identity. That means a `tweet_url` with a status
id. `status_id` is optional when it repeats the value in `tweet_url`.

Inlined body and author are optional. Add them when the DOM already shows them.
A nest ref without a body is legal. An incomplete nest is honest; the server
never invents a body.

The nested status can also exist as its own artefact. The same status id links
the two records.

### Curated children

`children` is a list of tweet nodes. It is the comment tree that the user picks.
A child obeys this contract. A child must not be a nest ref. An embed or a
quote goes in `nests`.

## Upsert and sticky rules

All write paths upsert by status id. One status id gives one artefact.

| Field group | Fields | Re-ingest rule |
|---|---|---|
| Content | `author`, `tweet_text`, `links` | Refresh only when the incoming node carries a value. |
| Sticky | `notes`, `agent`, `children` | Keep the stored value. Fill it only when it is empty. |
| Nests | `nests` | Merge by status id. Never drop a prior nest ref. |
| People | `people` | Union. |

Rules:

1. Body text is never invented. An incoming node without `tweet_text` keeps the
   stored body.
2. A partial re-ingest that adds a nest ref keeps the stored `notes`, `agent`,
   and `children`.
3. A nest ref for a status id that is already stored fills a missing body and
   a missing author. It never replaces a known body or author, and it never
   replaces the stored ref.
4. `saved_at` is set once. `updated_at` refreshes on every touch.

The helper module `capture/server/tweet_node.py` implements these rules. Its
tests are in `capture/server/tests/test_tweet_node_shape.py`.

### Server anchor permissiveness

The live write paths (`/api/capture`, `/api/ingest`) keep the historical
permissive anchor: a node whose `tweet_url` has no status id is still stored
(the pre-existing decode-failure contract, e.g. a `captured_at` is left null
rather than fabricated). Nest refs are always strict: a `nests` entry without
status identity is rejected. `validate_tweet_node(node, require_identity=False)`
implements this split; the browser extract emits canonical `x.com` status URLs
and never relies on the permissive path.

## Examples

### (a) Flat node with external links only

```json
{
  "tweet_url": "https://x.com/alice/status/1001",
  "author": "@alice",
  "tweet_text": "A post with two outside links.",
  "links": ["https://github.com/owner/repo", "https://arxiv.org/abs/1234"],
  "nests": [],
  "children": [],
  "notes": ""
}
```

### (b) Quote nest ref with an inlined body

```json
{
  "tweet_url": "https://x.com/alice/status/1001",
  "author": "@alice",
  "tweet_text": "This quoted post is the point.",
  "links": [],
  "nests": [
    {
      "tweet_url": "https://x.com/bob/status/2002",
      "status_id": "2002",
      "author": "@bob",
      "tweet_text": "The quoted body.",
      "nests": [],
      "children": []
    }
  ],
  "children": []
}
```

### (c) Curated child

```json
{
  "tweet_url": "https://x.com/alice/status/1001",
  "author": "@alice",
  "tweet_text": "The root post.",
  "links": [],
  "nests": [],
  "children": [
    {
      "tweet_url": "https://x.com/carol/status/3003",
      "author": "@carol",
      "tweet_text": "The comment that the user picked.",
      "parent_url": "https://x.com/alice/status/1001",
      "links": [],
      "nests": [],
      "children": []
    }
  ]
}
```
