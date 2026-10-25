# feed_analyser — Vision

## Why This Exists

Insight worth keeping arrives while browsing — and evaporates. Bookmarks and
likes preserve the pointer, not the thinking. The original feed_analyser tried
to fix this with a dashboard you had to visit; it went unused because the
interface you already live in is the feed itself. The product that survived is
built on one principle: **the place you already browse is the only interface.**

But capture alone is not the destination. What grows out of months of faithful
capture is a **knowledge base** — a local, private, structured record of what
you found worth keeping, enriched with curated comments, links, and your own
notes. feed_analyser's identity is therefore bigger than its capture UI: it is
a **tool for creating and curating knowledge bases that applications can plug
into**.

## Core Intent

1. **Independent product.** feed_analyser is a standalone, local-first,
   open-source tool. It is built *using* the software factory — the factory is
   its development workshop — but it is not part of the factory and depends on
   nothing factory-side.
2. **The artefact is a pluggable knowledge base.** The append-only store and
   its derived indexes are the product's output. Applications — the factory's
   knowledge layer today, anything else tomorrow — plug in and consume what it
   holds. The KB contract belongs to this repo; consumers adapt to it.
3. **Capture in place, faithfully.** Saving happens inside the browsing
   experience, in a couple of clicks, exactly as found. Notes keep your
   thinking alongside the content. Nothing you choose to keep is ever lost.
4. **Curation is derived, versioned, auditable.** At capture time, capture is
   the whole job. Understanding happens later, as a derived layer — labels
   (topic, learning value, relevance), dashboards, search — always derived
   from the store, versioned, with audit records, never mutating what was
   captured.
5. **Twitter/X only, for now.** The instrument is built for X/Twitter today.
   Whether it extends to other platforms is a later question, decided by
   technicalities (platform constraints, capture ergonomics) when they are
   worth concerning ourselves with — not promised or designed in advance.
6. **Personal-first, public as a working example.** It is the owner's daily
   instrument first. It is open-sourced as a working example of a local-first
   knowledge-base tool, not as a community product with support promises.

## Architecture

```
 you on x.com (tweet detail page)
   │  hover → Capture pill
   ▼
 Chrome MV3 extension ──▶ Capture side panel (tree + notes + Ask + Save)
   │
   ▼
 Capture server (FastAPI · 127.0.0.1:8765)          ◀── applications plug in
   │  append-only data/artefacts.jsonl                (search API, index.db,
   ▼                                                   derived INDEX.md, labels)
 data/index.db (SQLite FTS5) · distil label layer · INDEX.md
   │
 agent service (Node + pi SDK · ws://127.0.0.1:8766) — optional curation aid
```

Everything lives on one machine under `capture/server/data/` — gitignored,
never published. The only outbound traffic is agent inference. Deep detail:
[`capture/README.md`](../../capture/README.md), the artefact schema, and the
capture instrument's user-facing philosophy in
[`capture/docs/vision/VISION.md`](../../capture/docs/vision/VISION.md).

## What This Is Not

- **Not part of the software factory.** Built with it, not of it — no
  factory-side dependency runs in either direction at runtime.
- **Not a dashboard you browse.** Capture happens where you browse; the
  Library view serves curation and management, not feed replacement.
- **Not a general feed analyser.** The name is historical; the original web
  app is retired under [`archive/`](../../archive/).
- **Not multi-platform.** Twitter/X only today; extension to other sources is
  deliberately deferred, not designed.
- **Not a community product.** Personal tool, public example — no support
  promises.

## Where It's Headed

- **Deepen curation as real use proves value** — labels, dashboards, search
  quality; grow only when genuine use shows something is worth adding.
- **Formalise the pluggable-KB contract when a second consumer arrives** —
  today the derived index and search API are the de facto interface; it
  becomes a stable, documented contract when there is more than one consumer
  to satisfy.
- **Possibly beyond Twitter** — when the technicalities say so, not before.

## A Living Vision

This document frames the project and its direction; it evolves as real usage
reveals what makes the knowledge base genuinely worth building into and what
would only add complexity. The capture instrument's own user-facing philosophy
lives in
[`capture/docs/vision/VISION.md`](../../capture/docs/vision/VISION.md) —
this document is the project-level view that contains it.