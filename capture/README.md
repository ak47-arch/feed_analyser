# Capture Instrument

A thin Chrome extension paired with a local server to save X/Twitter posts
(text + links + curated comments) you care about, add notes, and keep them
durably. While a capture is pending you can ask a **local pi agent** (the
capture agent service) to reason over it — summarise, find the core claim,
fetch and read the urls inside it — and on Save the capture persists with an
`agent` envelope linking the full conversation as evidence. Saved captures are
searchable through a derived SQLite FTS5 index exposed by the server.

See `docs/vision/VISION.md` for the product vision. The normative shape of a
saved tweet is [docs/tweet-node.md](docs/tweet-node.md) — identity, external
links, `nests` (embedded/quote tweets), `children`, and the sticky upsert
rules. The PRD that drives this implementation lives in the workspace under
`docs/prd-queue/2026-08-08-extension-inline-agent.md`.

## Layout

```
capture/
├── extension/       # Chrome MV3 extension (unpacked, Brave/Chromium)
│   ├── manifest.json
│   ├── extract.js     # shared DOM → tweet-node extract (links + nests + body/author);
│   │                  #   used by BOTH the Capture Save and Library ingest paths
│   ├── content.js     # on x.com: single Capture pill (hover), recursive node scraper,
│   │                  #   open-capture state (root + curated comments), on-page highlight,
│   │                  #   + repost-page scrape module (Library ingest)
│   ├── sidepanel.html # panel UI: live tree view + notes + Ask (agent) + Save,
│   │                  #   + Library mode (Timeline / People / Ingest reposts)
│   ├── sidepanel.js   # capture rendering + agent client; Library views + ingest runner
│   ├── agent-client.js# thin WebSocket client for the agent service (reconnect/backoff)
│   └── background.js  # service worker: capture state + Library scrape relay across nav
├── agent-service/   # local Node + pi SDK reasoning service (ws://127.0.0.1:8766)
│   ├── server.js      # WebSocket routes ask / follow_up / abort; persists evidence
│   ├── agent.js       # createAgentSession (in-memory, tools=[fetch_url]), streams events
│   ├── serialize.js   # capture tree -> text injected into the first prompt
│   ├── persist.js     # write sessions/<uuid>/session.jsonl (pi-native v3) + envelope
│   ├── models.mjs     # OpenRouter model stack (deepseek/deepseek-v4-flash, key from env)
│   └── tools/fetch_url.js # the one custom tool (size/time caps; server-side fetch)
└── server/          # local FastAPI server
    ├── server.py          # POST /api/capture, POST /api/ingest, GET /search, /api/timeline,
    │                      #   /api/url-resolve, /api/creators, /api/creators/{id}/posts
    │                      #   -> data/artefacts.jsonl
    ├── index.py           # SQLite + FTS5 (BM25) schema + insert/query helpers (people/provenance)
    ├── url_resolve.py     # derived HTTP-redirect resolve sidecar (schema v1)
    ├── bin/migrate-legacy.py # one-time import of the legacy SQLite + repost exports
    ├── bin/rebuild-index.py # rebuild data/index.db from data/artefacts.jsonl
    ├── bin/resolve-urls.py  # batch resolve links -> data/derived/url-resolve.jsonl
    ├── data/              # artefacts.jsonl, sessions/<uuid>/session.jsonl, index.db (all gitignored)
    ├── requirements.txt
    └── tests/             # test_capture.py (capture/search/agent) + test_ingest.py (dedup/creators)
```

## Architecture

```
User on x.com (detail page) → hover tweet → Capture pill (root)
    → content.js scrapes root node, side panel opens, capture stays in progress
    → comments below show the same pill; click to add (nested by DOM parent) / remove
    → sidepanel.js shows the live indented tree
    → [optional] Ask → agent-service reasons over the tree + urls (fetch_url),
      streams the answer; on settle returns { sessionId, sessionFile, model, cost }
    → sidepanel.js stashes the agent envelope on the pending capture
    → Save → POST /api/capture { root node with nested children, maybe { agent } }
    → server.py validates recursively + envelope, stamps captured_at, appends a line
      to data/artefacts.jsonl, and the agent service has already written the full
      conversation to data/sessions/<uuid>/session.jsonl (evidence)
    → bin/rebuild-index.py derives data/index.db (FTS5) → GET /search?q=… → ranked
      results, each linking to its session evidence
```

## Running

### Capture server (Python, port 8765)

```bash
cd capture/server
python -m venv .venv && .venv/bin/pip install -r requirements.txt   # once
.venv/bin/python -m uvicorn server:app --host 127.0.0.1 --port 8765
```

Defaults: `127.0.0.1:8765`, data at `capture/server/data/artefacts.jsonl`.
Each is overridable by one env var (`CAPTURE_PORT`, `CAPTURE_DATA`,
`CAPTURE_INDEX`). No config file, no CLI flags.

### Agent service (Node, port 8766) — optional but powers Ask

```bash
cd capture/agent-service
npm install
OPENROUTER_API_KEY=… node server.js        # ws://127.0.0.1:8766
```

The key lives only in the service's environment — never in the browser. If
it is not set, or the service is not running, the side panel shows an
"agent unavailable" state and saving still works exactly as before.

> **Note:** a running server does not pick up changes to `server.py`. If you
> edit the server, **restart it**. If the extension saves but the JSONL doesn't
> reflect new fields, a stale server process is the usual cause.

Test the capture endpoint directly:

```bash
curl -X POST http://127.0.0.1:8765/api/capture \
  -H "Content-Type: application/json" \
  -d '{"tweet_url":"https://x.com/user/status/123","tweet_text":"hello","notes":"n"}'
```

Test search (rebuild the index first, or let /search build it on first use):

```bash
cd capture/server && .venv/bin/python bin/rebuild-index.py --verbose
curl "http://127.0.0.1:8765/search?q=arxiv"
```

### URL-resolve sidecar (derived)

Captured links are resolved through HTTP redirects (no Twitter/X API) into a
derived, auditable sidecar at `data/derived/url-resolve.jsonl`. Captured
`links` are never rewritten. See [docs/url-resolve.md](docs/url-resolve.md) for
the schema and rules.

```bash
cd capture/server
.venv/bin/python bin/resolve-urls.py                 # missing URLs only
.venv/bin/python bin/resolve-urls.py --refresh       # re-resolve all
curl "http://127.0.0.1:8765/api/url-resolve?url=https://t.co/abc"
```

### Distillation layer (Python, batch — derived)

A batch pass over the raw store produces a **derived**, rebuildable structural
layer using a **profile**: a data directory that owns the questions, option
lists, routing, and thresholds. The engine ships a generic default profile; a
consumer supplies its own profile by path. Jev answers typed questions in
staged rounds (coarse facts first, then value facts only on rows the coarse
stage routed), and an LLM escalation pass re-asks uncertain answers. The raw
store is read-only; output lands in `capture/server/data/derived/` and is
regenerated by deleting it and re-running.

Profiles are plain YAML and self-contained (no inheritance):

- `profile.yaml` — manifest (`apiVersion`, `id`, `version`, `stages`); each
  stage names a `provider` and a question file, and may declare a `when`
  predicate over earlier answers (e.g. `{substance: [true]}`).
- `questions/*.yaml` — a versioned question file: option lists, an explicit
  escape option on every choice, companion validity checks, and thresholds.
- Consumers copy-and-edit the default. The engine contains no classification
  content: the default profile's domain list is a generic starter marked
  *replace me*.

Default profile: `capture/distil/profiles/default/`.

```bash
cd capture
server/.venv/bin/python -m distil.profiles lint distil/profiles/default  # validate a profile
server/.venv/bin/python -m distil.run --profile distil/profiles/default --limit 15
server/.venv/bin/python -m distil.query --domain ai_agents --form release --min-learning-value 2
server/.venv/bin/python -m distil.query --review-sheet /tmp/review.md --sample 25
server/.venv/bin/python -m distil.discover --sample 200   # authoring aid: proposes taxonomy revisions
```

**Boundary rule.** The product must not name any consumer's project or
taxonomy, and must not depend on it: the default profile carries no
project-specific question. A separation gate greps `capture/distil/` and this
README for consumer identifiers and is regression-tested from the suite.

Set `OPENROUTER_API_KEY`, or rely on pi's `~/.pi/agent/auth.json`. Live smoke
test: `DISTIL_LIVE=1 server/.venv/bin/python -m pytest distil/tests/test_live_smoke.py -q`.

## Loading the extension (Brave / Chrome)

1. Open `brave://extensions` (or `chrome://extensions`).
2. Enable **Developer mode**.
3. **Load unpacked** → select `capture/extension/`.
4. Navigate to x.com. On a tweet's page, hover a tweet → the **Capture** pill
   appears; click it to start a capture (the side panel opens and stays open).
   Scroll the comments — each shows the same pill; click to add it (it nests
   under its parent and is highlighted on the page), click again to remove.
   Add notes and click **Save**.

If the server isn't running when you Save, the panel shows **"Server offline —
restart and try again"** and keeps your data so you can retry after starting it.
If the agent service isn't running (or OpenRouter is unavailable), the **Ask**
panel shows "agent unavailable" and Save still works.

### Nest extract (G1 PRD-2)

Embedded and quote tweets become first-class `nests` refs. The extract lives
in one module, `extension/extract.js`, and both write paths call it:
`content.js`'s `scrapeNode` (the Capture Save path and the Library
`Ingest reposts` path). `links` keeps external URLs only; a status URL never
lands in `links`. A nest ref carries the status id and `tweet_url`, plus the
nested body and author when the DOM already shows them — an incomplete nest is
legal and the server never invents a body.

A status anchor becomes a nest only when it sits inside a quote card
(`role="link"` within the tweet). The timeline/repost row's outer clickable
`role="link"` (the whole-cell wrapper) is not a quote card — treating it as
one emptied `tweet_url` and broke Library ingest. A status link elsewhere in
the article — a reply, a mention, or a linked tweet in the body — is not a
quote relation and must not become a nest.

**Known fragility.** X's DOM is not a stable API. The extract prefers resilient
shapes (`[data-testid="tweetText"]`, `[data-testid="User-Name"]`, status
anchors, `role="link"` quote cards) and degrades to an incomplete node on a
selector miss — it never fabricates a value. When the quote card exists but its
body or author is not rendered yet, the ref is stored incomplete.

The extract is covered by hermetic DOM fixtures (no network, no live X):

```bash
node capture/extension/test/extract.test.mjs   # nest present / absent / links-only + parity
```

**Dogfood check (US5).** After a change lands, load the unpacked extension,
open a tweet whose page shows a quote, and Save it. Confirm the new
`artefacts.jsonl` line carries a `nests` entry with a status id, and that
`GET /api/creators` still lists the author. The fixture-page test above is the
scripted form of the same check. There is no corpus backfill and no server-side
Twitter fetch.

### Library mode (revival)

The side panel now has a **Capture | Library** toggle. Library is read-only over
the knowledge base (no write path downstream):

- **Timeline** — all artefacts newest-first with a provenance badge
  (capture / repost / legacy-import). The search box exercises `/search`.
- **People** — creators derived from the KB (identity, item count, last seen);
  selecting a creator shows their items chronologically.
- **Lists** — the Library dashboard (`dashboard.html`) Lists tab is the watch
  surface for people lists. The index shows one card per list: members in the
  library, posts, last seen, and up to eight handles. A list detail shows the
  sidecar roster (Everyone + each member with post counts) and merged recent
  local activity, newest first, with domain chips. A `nest gap` marker marks
  an item when nests are missing or empty and its links or text point at a
  non-self status URL. The marker is informational only; the dashboard never
  fetches X. Add-to-lists from Top people still uses the same
  `/api/people-lists` mutations.
- **Ingest reposts** — a manual, scroll-driven bulk-ingest runner. Open x.com's
  **reposts** page, click <em>Ingest visible reposts</em>: the active tab's
  content script scrapes the currently-visible repost nodes and POSTs them to
  `/api/ingest` (provenance `repost`) as one batch. Each run reports
  saved/updated/skipped; stopping mid-way loses nothing. Auth never leaves the
  browser.

### One-time legacy migration (US1/US2)

Import the frozen legacy store (1,439 bookmarks in `archive/backend/data.db`
and 587 repost exports in `archive/backend/archive/twitter_reposts_*.json`)
into the unified `artefacts.jsonl`, each tagged `provenance: legacy-import`:

```bash
cd capture/server
python bin/migrate-legacy.py --dry-run       # report counts, POST nothing
python bin/migrate-legacy.py                 # POST to a running server on 8765
# paths overridable: --db <data.db> --reposts-dir <dir> --url <base>
```

Run `--dry-run` against a **copy** of `data.db` first. The SQLite file is never
modified. Re-running is a no-op on data (the server dedups by tweet id).

## API contract

- `POST /api/capture`
  - Body: a **recursive node tree** — the root tweet with optional `children`
    (curated comments, which may themselves have `children`), plus an optional
    root-level `agent` envelope:
    ```json
    {
      "tweet_url": "https://x.com/user/status/123456",
      "author": "@user",
      "tweet_text": "…",
      "links": ["https://github.com/owner/repo"],
      "parent_url": null,
      "notes": "…",
      "children": [ … ],
      "agent": {
        "sessionId": "<uuid>",
        "sessionFile": "sessions/<uuid>/session.jsonl",
        "prompt": "…",
        "model": "deepseek/deepseek-v4-flash",
        "capturedAt": "…",
        "cost": 0.042
      }
    }
    ```
  - Every node needs `tweet_url` (the anchor); the rest may be empty. The
    server validates **recursively** — every nested `children` node must have
    a `tweet_url`.
  - Each node's `links` carries external URLs only (resolved out of `t.co`).
    A status URL — an embedded or quote tweet — belongs in `nests`, never in
    `links`. See [`docs/tweet-node.md`](docs/tweet-node.md). A node's own URL
    is its anchor, never duplicated into its links.
  - When `agent` is present it must carry `sessionId` + `sessionFile`
    (`400` otherwise). The server does **not** verify the session file exists
    at save time — session persistence is the agent service's contract.
  - Success: `200` + `{ "status": "saved", "captured_at": "…" }`
  - Invalid/missing required field: `400`
- `captured_at` is stamped by the **server** on the root on receipt.
- Every artefact carries a `provenance` field: `capture` for manual captures,
  and (via `/api/ingest`) `repost` for scraped reposts and `legacy-import` for
  migrated legacy data.
- Nodes whose text contains `@mentions` carry a distinct `people` array (the
  server extracts it; `@`-urls never appear in `links`).

- `POST /api/ingest` (bulk write path — repost scrape + legacy migration)
  - Body: `{ "items": [flat node, …], "provenance": "repost" | "legacy-import" }`
  - Each flat node needs `tweet_url` (validated, `400` otherwise); it maps
    `content`/`tweet_text` → the artefact text, plus `author`, `links`, and
    optional legacy extras (`notes`, `tldr`, `intent`, `tags`).
  - The server **upserts by Twitter status id** (dedup across all provenances;
    re-ingesting is a no-op on data). Content fields refresh; user-context
    fields (`notes`, `agent`, `children`, legacy extras) are **sticky** — never
    clobbered, fillable only when empty. `provenance` is last-wins.
  - `captured_at`: from the status-id snowflake in `tweet_url` (the tweet's
    own creation time); fallback = legacy batch `legacy_timestamp` for
    `legacy-import` rows, else server receipt time.
  - Returns `{ "saved": n, "updated": n, "skipped": n }`.

- `GET /api/timeline?limit=&offset=` — newest-first artefact paging (UUID in
  extension Timeline view). Returns `{ items, total, offset, limit }`.
- `GET /api/creators?sort=count|recency&limit=` — derived per-creator
  aggregation keyed on the **author string as-is**: `{ id, count, first_seen,
  last_seen }`. Identity resolution across display-name/handle is out of scope.
- `GET /api/creators/{id}/posts?limit=` — that creator's artefacts in
  chronological (oldest→newest) order.

- `GET /api/url-resolve?url=…[&url=…][&refresh=1]` — sidecar-only read
  (single `{record}` or batch `{records}`); `refresh=1` resolves first.
- `GET /search` (read API over the derived index)
  - Params: `q` (keyword query; supports AND/OR/NOT, phrases, `author:`,
    `people:`, `provenance:` qualifiers, prefix `*`), `author` (exact author
    filter), `since` (ISO timestamp), `limit` (default 50).
  - Returns `{ "items": [ { id, tweet_url, author, tweet_text, links,
    timestamp, agent, provenance, people } ], "total": n, "rank": true }`,
    relevance-ranked by FTS5 BM25.
  - The index is derived from `data/artefacts.jsonl` by
    `bin/rebuild-index.py` (or built on first `/search` if missing).

## Testing

```bash
cd capture && server/.venv/bin/python -m pytest distil/tests/ -q   # distillation layer (no network)
cd capture/server && .venv/bin/python -m pytest tests/ -q
cd capture/agent-service && AGENT_MOCK=1 npm run smoke   # protocol smoke (no key needed)
node capture/extension/test/extract.test.mjs   # shared extract, hermetic DOM fixtures
```

Manual extension verification: load unpacked, capture a tweet, ask the agent
(stream), Save, confirm the artefact line lands in `data/artefacts.jsonl` with
the `agent` envelope and `data/sessions/<uuid>/session.jsonl` exists, then
search it with `/search`. Personal tool — no automated browser tests.

## Scope

- **Text-only.** Images/screenshots/binary are explicitly out of scope for v1.
- Manual capture only. No auto-capture. No engagement (like/reply/retweet).
- Single user, single machine. Chrome (Brave) only, loaded unpacked.
- The captured data is immutable; downstream apps read and process it.
- Agent evidence (session.jsonl) is saved verbatim and never edited.
- No browser control by the agent (deferred to a follow-on phase).
