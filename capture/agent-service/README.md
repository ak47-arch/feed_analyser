# Capture Agent Service

A local Node service that embeds the **pi SDK** to reason over a pending
capture (tweet tree + its urls) and save the conversation as evidence.

- Exposes a WebSocket on `ws://127.0.0.1:8766`.
- Inference via **OpenRouter** (pi `ModelRuntime`), default model
  `deepseek/deepseek-v4-flash` (thinking on). The API key lives **only** in
  this service's environment (`OPENROUTER_API_KEY`) — never in the browser
  extension.
- Exactly one custom tool: `fetch_url` (server-side fetch, ~1 MB body / 30 s
  caps). No bash, no coding tools, no web search (v1).
- On settle, writes the full conversation to
  `../server/data/sessions/<uuid>/session.jsonl` in pi's native v3 session
  format and returns `{ sessionId, sessionFile, model, cost }` so the side
  panel can stash an `agent` envelope on the capture before Save.

## Run

```bash
npm install
OPENROUTER_API_KEY=… node server.js     # -> ws://127.0.0.1:8766
```

Env:
- `AGENT_PORT` — WebSocket port (default `8766`)
- `AGENT_DATA_DIR` — evidence root (default `../server/data` under the repo)
- `AGENT_MODEL` — model id (default `deepseek/deepseek-v4-flash`)
- `OPENROUTER_API_KEY` — required for real inference
- `AGENT_MOCK=1` — stub mode: returns a deterministic streamed answer and a
  `settled` event without calling OpenRouter (for tests / offline).

## Protocol (JSON messages)

Panel → service:
- `{ "type": "ask", "captureId", "tree", "messages?", "prompt" }`
- `{ "type": "follow_up", "captureId", "prompt" }`
- `{ "type": "abort", "captureId" }`

Service → panel:
- `{ "type": "ready" }`
- `{ "type": "delta", "captureId", "text" }`
- `{ "type": "tool", "captureId", "tool": "fetch_url", "arg" }`
- `{ "type": "settled", "captureId", "sessionId", "sessionFile", "model", "cost" }`
- `{ "type": "error", "captureId", "message" }`

A `captureId` keys a per-capture in-memory session, so follow-up questions on
the same capture reuse the same agent conversation (context retained across
turns).

## Test

Smoke test (mock mode — no OpenRouter key needed):

```bash
AGENT_MOCK=1 node server.js &     # start in one terminal
node test/smoke.mjs               # asks, streams deltas, settles, verifies evidence file
```
