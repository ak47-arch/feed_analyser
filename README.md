# feed_analyser

A local-first **capture instrument for X/Twitter**: save posts (with curated
comments, links, and your notes) while you browse, reason over them with a
**local AI agent**, and search everything offline.

What lives here is **Capture** — a Chrome extension + local server + agent service.

## How it works

```
 you on x.com (tweet detail page)
   │  hover → Capture pill
   ▼
 Chrome MV3 extension          Capture side panel (tree + notes + Ask + Save)
   │  scrapes root node,          ▲  optional Ask → streams agent answer
   │  curated comment pills        │  over WebSocket
   ▼                               │
 Capture server  (FastAPI · 127.0.0.1:8765)
   │  POST /api/capture · POST /api/ingest
   ▼
 data/artefacts.jsonl  ──derived──▶  data/index.db (SQLite FTS5)
   │                                     │
 agent-service  (Node + pi SDK · ws://127.0.0.1:8766)      GET /search
   writes data/sessions/<uuid>/session.jsonl as evidence
```

- **Extension** (`capture/extension/`) — MV3, loaded unpacked. Hover any tweet
  to start a capture; each comment shows the same pill to add it as a nested
  child. Side panel has a **Library** view (timeline, people, and a
  scroll-driven repost bulk-ingest runner). Self-heals "Receiving end does not
  exist" errors by re-injecting its content script instead of asking you to
  refresh.
- **Server** (`capture/server/`) — FastAPI, append-only
  `artefacts.jsonl` store, dedup/upsert by tweet id, search via a derived
  SQLite FTS5 index.
- **Agent service** (`capture/agent-service/`) — local Node service embedding
  the [pi SDK](https://github.com/earendil-works/pi-coding-agent). One custom
  tool (`fetch_url`), OpenRouter inference, key lives only in the service's
  env — never in the browser. Optional: without it, capture and Save work
  exactly the same.

## Quickstart

```bash
# 1. Capture server (creates .venv + installs deps on first run)
./capture/run-server.sh                        # http://127.0.0.1:8765
#    env overrides: CAPTURE_PORT, CAPTURE_DATA

# 2. Agent service (optional — powers the "Ask" panel)
cd capture/agent-service
npm install
OPENROUTER_API_KEY=sk-or-… node server.js      # ws://127.0.0.1:8766
#    offline/testing: AGENT_MOCK=1 node server.js

# 3. Extension
#    brave://extensions (or chrome://extensions) → Developer mode →
#    Load unpacked → select capture/extension/
#    Then: open a tweet on x.com, hover → Capture pill.
```

One-time legacy import (1,439 old bookmarks + 587 repost exports):

```bash
cd capture/server
python bin/migrate-legacy.py --dry-run         # report only, POSTs nothing
python bin/migrate-legacy.py                   # POST to a running server
```

## Repo layout

| Path | What it is |
|---|---|
| `capture/extension/` | Chrome MV3 extension (content script, side panel, service worker) |
| `capture/server/` | FastAPI store + search index (`server.py`, `index.py`, `bin/` helpers, `tests/`) |
| `capture/agent-service/` | Node + pi SDK reasoning service (WebSocket, session evidence) |
| `capture/docs/` | artefact schema + capture vision |
| `docs/vision/` | product vision |

## Data & privacy

Everything captured lives under `capture/server/data/` — **gitignored,
single-machine, never published**:

- `artefacts.jsonl` — the store; one JSON object per line, append-only
- `index.db` — derived SQLite FTS5 index (rebuild with `bin/rebuild-index.py`)
- `sessions/<uuid>/session.jsonl` — verbatim agent conversations (evidence)
- `INDEX.md` — generated, navigable index of the KB (`bin/build-index-md.py`)

The only outbound traffic is agent inference to OpenRouter; post content and
auth never leave the browser otherwise.

## Development

```bash
cd capture/server && .venv/bin/python -m pytest tests/ -q        # server suite
cd capture/agent-service && AGENT_MOCK=1 npm run smoke           # WS protocol smoke
```

Gotcha: the server doesn't hot-reload — restart `run-server.sh` after editing
`server.py`. Personal tool: no automated browser tests; verify extension
changes manually.

## Docs

- [`capture/README.md`](capture/README.md) — deep dive: API contract, capture
  tree shape, agent envelope, ingest/dedup semantics, Library mode
- [`capture/docs/artefact-schema.md`](capture/docs/artefact-schema.md) — the
  artefact record format
- [`capture/docs/vision/VISION.md`](capture/docs/vision/VISION.md) — capture
  instrument vision
- [`docs/vision/VISION.md`](docs/vision/VISION.md) — product vision
