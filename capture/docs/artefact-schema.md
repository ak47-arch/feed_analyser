# Capture Artefact Schema — the curated medium layer

**Status**: proposed (design doc — not yet implemented)
**Project**: feed_analyser / capture instrument
**Date**: 2026-08-17

## 1. Why this exists

The capture instrument already stores two of the three progressive-disclosure
layers the factory knowledge base uses:

| Layer | Factory KB | Capture KB (today) |
|---|---|---|
| Shallow | `docs/knowledge/index.md` — cheap pointers | `artefacts.jsonl` line + FTS5 index (`tweet_url, author, tweet_text, links, timestamp`) |
| **Medium** | `decisions/<n>-<slug>.md` — **curated interpretation** | ❌ **missing** — the `agent` envelope is a *pointer* to evidence, not a record |
| Deep | `session.jsonl` — raw evidence | `sessions/<uuid>/session.jsonl` — raw evidence ✅ |

The middle layer is what makes the factory KB answerable without opening raw
sessions: a small, structured, skimmable record of *what was concluded*. Today
the capture KB can find tweets that *mention* a topic, but cannot answer
"what did I conclude about X?" — the agent's synthesis is buried in the
session transcript and never indexed.

This document defines that missing layer: the **artefact record**.

## 2. Design principles (inherited from the factory paradigm)

1. **Plain files are truth** — the record lives as a readable, diffable file;
   the index is derived and rebuildable.
2. **Curated interpretation above raw evidence** — the record is the distilled
   meaning; `session.jsonl` stays verbatim and immutable (never edited).
3. **Structured, not freeform** — freeform summaries flatten reasoning; fixed
   fields preserve it and stay machine-parseable.
4. **Revision triggers** — each record self-describes when to stop trusting it.
5. **User-gated, machine-produced** — the user's save-click is the significance
   gate; the agent produces the synthesis at save time (unlike the factory's
   hand-curated decisions, captures are high-volume and must auto-derive).
6. **Token-efficient** — the record must be skimmable in one read (~1–2 KB),
   never as heavy as the raw session.

## 3. The record — markdown form

One file per capture: `data/sessions/<uuid>/artefact.md`, co-located with the
evidence it summarizes (mirrors the factory's session-grouped layout).

```markdown
# Capture: <one-line subject of the tweet>

**tweet_url**: https://x.com/<handle>/status/<id>
**author**: @<handle>
**captured_at**: <ISO timestamp>
**model**: <provider/model id>
**session**: sessions/<uuid>/session.jsonl   <!-- evidence pointer -->
**answers**: <n>                              <!-- number of Q/A turns -->
**cost**: $<total>                            <!-- USD, summed across turns -->

## Question
<The user's question(s) — what they wanted to know about this capture.>

## Answer
<The agent's final synthesis — the distilled conclusion, verbatim from the
last assistant turn. This is the core of the record.>

## Key points
- <bullet 1>
- <bullet 2>
- <bullet 3>

## Sources
- <url> — <what it says / why it was fetched> [cited]
- <url> — <fetched but not cited>

## Tool trace
- fetch_url × <n> (of <m> urls in the capture)
- <any failures: timeout / 404 / too large — with the url>

## Notes
<user's own notes field from the capture, if any>

## Revision triggers
- <re-fetch condition 1, e.g. "the page content is likely stale — re-fetch
  sources and re-run the agent before trusting this answer">
- <re-ask condition 2, e.g. "user follow-up questions change the conclusion">
```

## 4. The compact form — JSON in the artefact line

For scan/search/portability, the same record rides on the `artefacts.jsonl`
line in a new `artefact` field (next to the existing `agent` envelope).
Markdown is the human form; this is the machine form.

```json
"artefact": {
  "question": "what is this tweet about",
  "answer": "The tweet explains LangChain's managed deep agents…",
  "key_points": ["…", "…"],
  "sources": [
    {"url": "https://langch.in/mda", "cited": true},
    {"url": "https://x.com/caspar_br/status/…", "cited": false}
  ],
  "tool_span": {"fetch_url": 1},
  "cost": 0.00079,
  "revision_trigger": "re-fetch sources before trusting this answer"
}
```

Rules:
- `answer` is the last assistant text message, **verbatim** (evidence rule).
- `key_points` is optional structured extraction (agent-produced; server may
  fall back to `[]`).
- `sources` marks which fetched urls were actually cited in the answer
  (agent-produced; server fallback: all fetched).
- The field is optional — a capture saved without an agent session has no
  `artefact` field, only the tweet metadata.

## 5. Production path (how the record gets written)

**Primary — agent-structured turn.** The capture agent emits the record as its
final step (a `save_artefact` tool result or a final JSON block), shaped for
indexing at the moment of meaning-making. Pros: stable, parseable, and the
agent's own synthesis is what gets captured. Cost: a small extra output per
conversation.

**Fallback — server-side derivation.** When the user saves without asking the
agent (or the agent turn is missing), the server derives the record from the
persisted `session.jsonl`: `answer` = last assistant text, `question` = first
user text, `sources` = fetch_url args, `cost` = summed usage. Verbatim,
zero model cost, but not shaped (no key_points).

Both paths write the same `artefact.md` + `artefact` JSON field.

## 6. Indexing (the point of the whole exercise)

The FTS5 index gains the record's text so search retrieves **conclusions**,
not just tweet text:

- New `captures` columns: `answer`, `key_points`, `question`
- New FTS5 columns (indexed): `answer`, `key_points`, `question`
- `tweet_text` stays (metadata layer) — both are searchable
- `/search` response items gain the record fields alongside `author_handle`

Target queries that become possible:

```
?q="concluded that langsmith traces are threads"   → semantic-ish keyword hit on Answer
?q=deepagents&author=caspar_br                      → conclusion + metadata combined
```

Future embeddings (per decision 05 revision trigger) should embed the
`answer`/`key_points` of this record — the distilled meaning, ~100× cheaper
to embed than raw sessions.

## 7. What stays the same

- `sessions/<uuid>/session.jsonl` remains verbatim, immutable evidence.
- `artefacts.jsonl` remains the canonical truth; the index stays derived +
  rebuildable + auto-updated on save.
- The `agent` envelope (sessionId/sessionFile/prompt/model/cost) is retained;
  the record *complements* it, it does not replace it.

## 8. Open questions (for the decision record)

1. Should `key_points` be agent-extracted (structured, more tokens) or
   server-extracted heuristically (sentences from the answer, cheaper)?
2. Should the markdown form live in the session dir (`artefact.md`) or in a
   separate `data/artefacts/` dir keyed by id? (Session dir mirrors the factory;
   separate dir keeps session dirs pure evidence.)
3. When a capture is re-asked later (follow-up after save), does the record
   get a `revised` revision or stay immutable? (Factory precedent: decisions
   are superseded, never edited — suggests a `superseded_by` pointer.)
4. Do we index `question` at FTS weight above or below `answer`? (Likely
   `answer` highest — it's the conclusion.)
