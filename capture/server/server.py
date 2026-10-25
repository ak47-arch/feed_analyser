"""Capture Server — dumb receiver for the X capture instrument.

Accepts a single POST /api/capture, validates a recursive node tree (a tweet
together with curated comments, each of which is itself a node with the same
shape), and upserts one artefact per tweet (keyed on the status id) into
`artefacts.jsonl`. `captured_at` carries content-time (the tweet's snowflake
time; NULL when it cannot be decoded — never fabricated from `now()`), while
`saved_at`/`updated_at` model the save moment. It does nothing else — no
enrichment, no analysis.

Optionally the root may carry an `agent` envelope (produced by the capture
agent service) pointing at the saved conversation evidence; if present it must
carry `sessionId` + `sessionFile`. The server does not verify the session file
exists at save time — session persistence is the agent service's contract.

It also exposes GET /search — a thin read API over the derived SQLite FTS5
index (see index.py / bin/rebuild-index.py).

Fixed defaults:
  - data file: data/artefacts.jsonl beside this file
  - port: 8765
Each may be overridden by a single env var (CAPTURE_DATA, CAPTURE_PORT,
CAPTURE_INDEX). No config file, no CLI flags.
"""

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import people_lists
import url_resolve
from artefact import derive_artefact, render_markdown
from index import CaptureIndex, creator_identity_key, normalize_author_handle, _norm_ts
from labels import build_composition, build_summary, build_timeseries, highest_profile, labels_index
from tweet_node import merge_nests, validate_tweet_node

DEFAULT_PORT = 8765
DEFAULT_DATA_PATH = Path(__file__).resolve().parent / "data" / "artefacts.jsonl"
DEFAULT_INDEX_PATH = Path(__file__).resolve().parent / "data" / "index.db"

# tweet_url is the anchor and the only required field on every node; the rest
# (including children) is optional and may be empty.
REQUIRED_FIELDS = ("tweet_url",)

app = FastAPI(title="Capture Server")

# --- helpers: store load/upsert, provenance timing, people extraction ---

# Bulk-ingest provenance kinds (the only two /api/ingest accepts). Manual
# captures always carry provenance "capture".
INGEST_PROVENANCES = ("repost", "legacy-import")

# Fields that bulk sources may fill, but which are rich with user context and
# must never be clobbered by a later ingestion of the same tweet. A re-ingest
# updates content fields only, and fills a sticky field only when it is empty.
STICKY_FIELDS = ("notes", "agent", "children", "tldr", "intent", "tags")
# Fields refreshed on every successful re-ingest (US4).
CONTENT_FIELDS = ("author", "tweet_text", "links")

# Twitter Snowflake epoch (2010-11-04, in ms) — every tweet status id embeds a
# creation timestamp: (id >> 22) + epoch.
TWITTER_EPOCH_MS = 1288834974657

_PEOPLE_RE = re.compile(r"@([A-Za-z0-9_]+)")
_STATUS_ID_RE = re.compile(r"/status/(\d+)")


def data_path() -> Path:
    return Path(os.environ.get("CAPTURE_DATA", DEFAULT_DATA_PATH))


def index_path() -> Path:
    return Path(os.environ.get("CAPTURE_INDEX", DEFAULT_INDEX_PATH))


def _index() -> CaptureIndex:
    return CaptureIndex(index_path())


def people_lists_path() -> Path:
    """Sidecar beside the configured artefact store (CAPTURE_DATA) — curation
    stays separate from the canonical store and the derived index."""
    return people_lists.store_path(data_path())


def _list_error(exc: people_lists.ListError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"status": "error", "error": exc.message})


def captured_link_urls(artefact: dict) -> list:
    """Distinct normalized http(s) links on one artefact row.

    Captured links may be plain strings or old-style ``{url, text}`` objects.
    Invalid or non-http entries are ignored.
    """
    urls = []
    seen = set()
    for link in artefact.get("links") or []:
        raw = link.get("url") if isinstance(link, dict) else link
        try:
            key = url_resolve.normalize_url(raw)
        except ValueError:
            continue
        if key not in seen:
            seen.add(key)
            urls.append(key)
    return urls


def append_artefact(artefact: dict, path: Path | None = None) -> None:
    """Append one artefact as a JSON line, write + flush. Returns None."""
    target = path if path is not None else data_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as f:
        f.write(json.dumps(artefact, ensure_ascii=False) + "\n")
        f.flush()


def load_artefacts(path: Path | None = None) -> list:
    """Read every artefact line from the store (source of truth)."""
    target = path if path is not None else data_path()
    rows = []
    if target.exists():
        # split on \n only (NOT .splitlines()): JSONL rows may legitimately
        # embed U+2028/U+2029 (line/paragraph separators) inside a tweet string,
        # and .splitlines() would treat them as row boundaries and corrupt the
        # row (unterminated string on reload).
        for line in target.read_text(encoding="utf-8").split("\n"):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def write_artefacts(rows: list, path: Path | None = None) -> None:
    """Rewrite the whole store from a list of artefact dicts (upsert path)."""
    target = path if path is not None else data_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        f.flush()


def status_id_from_url(url) -> str | None:
    """Extract the numeric Twitter status id from a tweet_url, or None."""
    if not url:
        return None
    m = _STATUS_ID_RE.search(str(url))
    return m.group(1) if m else None


def snowflake_to_iso(status_id: str) -> str:
    """Decode a Twitter snowflake status id to an ISO-8601 UTC timestamp."""
    ts_ms = (int(status_id) >> 22) + TWITTER_EPOCH_MS
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).isoformat()


def now_iso() -> str:
    """Current UTC time as an ISO-8601 string (save receipt / touch stamp)."""
    return datetime.now(timezone.utc).isoformat()


def capture_time_for(item: dict, provenance: str) -> str | None:
    """The temporal axis for an ingested artefact (US4 captured_at rule).

    repost / legacy-import / capture: the tweet's own creation time, decoded
    from the status-id snowflake in tweet_url. Fallback when decoding fails:
    legacy rows use the legacy batch timestamp (`legacy_timestamp`, if
    carried); otherwise return None — `now()` is NEVER written over a
    post-time. NULL rows sort last on the timeline and drop out of creators
    recency, which is honest absence beats a fabricated timestamp (US3).
    """
    sid = status_id_from_url(item.get("tweet_url"))
    if sid:
        try:
            return snowflake_to_iso(sid)
        except (ValueError, TypeError):
            pass
    if provenance == "legacy-import" and item.get("legacy_timestamp"):
        return str(item["legacy_timestamp"])
    return None


def extract_people(text) -> list:
    """Distinct @-mentions from text, as ["@handle", …]. Never duplicates."""
    if not text:
        return []
    seen = set()
    out = []
    for m in _PEOPLE_RE.finditer(str(text)):
        h = m.group(1)
        if h.lower() not in seen:
            seen.add(h.lower())
            out.append("@" + h)
    return out


def build_flat_node(item: dict) -> dict:
    """Normalise one ingest item into a flat node with a stable anchor.

    The ingest contract accepts repost-export field names (`content`, `links`)
    and migration field names (`tweet_text`, `tldr`/`intent`/`tags` …).
    """
    node = {
        "tweet_url": str(item.get("tweet_url", "")),
        "author": item.get("author", ""),
        "tweet_text": item.get("content", item.get("tweet_text", "")),
        "links": item.get("links") or [],
        "parent_url": item.get("parent_url"),
    }
    for k in STICKY_FIELDS:
        if item.get(k) is not None:
            node[k] = item[k]
    # Nest refs (embedded/quote tweets) are first-class; store them only when
    # the source carries some, so a node without nests stays byte-compatible.
    if item.get("nests"):
        node["nests"] = item["nests"]
    if item.get("legacy_timestamp"):
        node["legacy_timestamp"] = item["legacy_timestamp"]
    return node


def reindex_best_effort() -> None:
    """Keep the derived FTS index current after a store rewrite. Non-fatal:
    the canonical file is already written and /search rebuilds on drift."""
    try:
        idx = _index()
        idx.rebuild(data_path())
    except Exception:
        pass


def regenerate_index_md_best_effort() -> None:
    """Re-render data/INDEX.md from the canonical store (US5). Non-fatal:
    index freshness must never block or lose a save. Reuses the existing
    bin/build-index-md.py builder rather than reimplementing it."""
    try:
        import importlib.util

        script = Path(__file__).resolve().parent / "bin" / "build-index-md.py"
        spec = importlib.util.spec_from_file_location("capture_build_index_md", script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        target = data_path()
        text = mod.build_index_md(target)
        (target.parent / "INDEX.md").write_text(text, encoding="utf-8")
    except Exception:
        pass


def write_path_best_effort() -> None:
    """Shared post-write hook for BOTH write paths (manual capture POST and
    ingest): refresh the derived FTS index and re-render INDEX.md, best-effort.
    A derived-artifact failure must never lose the canonical capture."""
    reindex_best_effort()
    regenerate_index_md_best_effort()


def _merge_children(existing, incoming) -> list:
    """Union curated children by status URL.

    A revisit that adds or removes a current-session comment must never drop a
    stored curated child. An incoming child that matches a stored `tweet_url`
    keeps the stored node (curated content is sticky).
    """
    merged = [dict(c) for c in (existing or []) if isinstance(c, dict)]
    seen = {c.get("tweet_url") for c in merged if c.get("tweet_url")}
    for child in incoming or []:
        if not isinstance(child, dict):
            continue
        url = child.get("tweet_url")
        if url and url in seen:
            continue
        merged.append(dict(child))
        if url:
            seen.add(url)
    return merged


def _merge_record(
    existing: dict,
    incoming: dict,
    provenance: str,
    captured_at: str | None,
    explicit_sticky=None,
    children_complete: bool = False,
) -> dict:
    """Merge an incoming capture/ingest node into an existing artefact.

    Rules (US3 + US6):
      - content fields refresh when the incoming node carries a value;
      - `saved_at` is immutable (set once, on first write);
      - `updated_at` refreshes on every touch;
      - an existing `captured_at` is never clobbered (fill only when absent),
        so a no-op pass never rewrites post-time;
      - provenance is last-wins;
      - user-authored fields from an explicit capture (notes) win over the
        stored value so interact-mode edits persist, but a fresh-extract
        default (empty notes) never erases a stored field: it only fills an
        empty slot (B2 revisit no-clobber); bulk ingest stays sticky (fill-only)
        so it can never clobber user context either;
      - curated `children` are sticky unions: a non-empty incoming set is merged
        by status URL into the stored set, so a revisit that adds or removes a
        current-session comment never drops stored curated children;
      - `explicit_sticky` names the sticky fields the user deliberately
        changed in this capture session. A named field is authoritative even
        when empty, so an intentional clear (note emptied) still writes the
        empty value. An empty `children` clears only when the client also
        reports a complete stored lookup (`children_complete`); an incomplete
        tree (failed lookup) cannot erase stored curated children.
    """
    merged = dict(existing)
    explicit = set(explicit_sticky or ())
    for cf in CONTENT_FIELDS:
        if incoming.get(cf):
            merged[cf] = incoming[cf]
    for sf in STICKY_FIELDS:
        if sf not in incoming:
            continue
        if provenance == "capture":
            val = incoming.get(sf)
            if sf == "children":
                # Curated children are sticky: union a non-empty incoming set
                # with the stored children so a revisit that adds/removes a
                # current-session comment never drops stored ones. Only an
                # explicit empty set clears them.
                if val:
                    merged[sf] = _merge_children(merged.get(sf) or [], val)
                elif sf in explicit and children_complete:
                    # A deliberate clear is only trusted when the client had a
                    # complete stored lookup; otherwise an incomplete tree must
                    # not erase stored curated children.
                    merged[sf] = []
                elif not merged.get(sf):
                    merged[sf] = []
            elif sf in explicit or sf == "agent":
                # Explicit user action (or an agent envelope, which is present
                # only when the user ran an agent): the value wins, including
                # an empty value that clears a stored field.
                if val is not None:
                    merged[sf] = val
            elif val or not merged.get(sf):
                # A fresh-extract default (empty notes) must not erase a stored
                # user field on a failed/partial revisit: it only fills an
                # empty slot. A non-empty value is an explicit edit and wins.
                merged[sf] = val
        elif not merged.get(sf) and incoming.get(sf):
            merged[sf] = incoming[sf]
    if incoming.get("parent_url") is not None:
        merged["parent_url"] = incoming["parent_url"]
    # Nest refs merge by status id: a partial re-ingest adds refs but never
    # drops a prior ref, and never invents a body (PRD-1 contract §Upsert).
    if existing.get("nests") or incoming.get("nests"):
        merged["nests"] = merge_nests(existing.get("nests") or [], incoming.get("nests") or [])
    if incoming.get("people"):
        merged["people"] = incoming["people"]
    if captured_at and not merged.get("captured_at"):
        merged["captured_at"] = captured_at
    merged["provenance"] = provenance
    merged["saved_at"] = merged.get("saved_at") or now_iso()
    merged["updated_at"] = now_iso()
    return merged


def _confined_session_path(user_path: str | None) -> Path | None:
    """Confine an agent-supplied sessionFile to the capture data root.

    Rejects absolute paths, backslash forms, and any '..' component; the
    joined path must additionally resolve inside the data root (symlink-safe).
    Returns the resolved Path, or None when the path escapes confinement —
    callers treat None as 'no session available' and never touch the
    filesystem. This bounds both the session read (derive_artefact) and the
    sibling artefact.md write to the data directory.
    """
    if not user_path:
        return None
    p = PurePosixPath(str(user_path).replace("\\", "/"))
    if p.is_absolute() or any(part == ".." for part in p.parts):
        return None
    root = data_path().parent.resolve()
    resolved = (root / p).resolve()
    if root != resolved and root not in resolved.parents:
        return None
    return resolved


def _record_for(agent: dict) -> dict | None:
    """Derive the artefact record from the agent's session.jsonl (if any).

    Returns the compact record ({question, answer, key_points, sources,
    cost, answers}) or None when there is no session to derive from (missing
    or unreadable session file). The record is derived from the verbatim
    session; the session itself is never edited (evidence principle).
    """
    session_file = agent.get("sessionFile")
    if not session_file:
        return None
    session_path = _confined_session_path(session_file)
    if session_path is None:
        return None
    try:
        derived = derive_artefact(session_path)
    except Exception:
        return None
    # A record only exists when there is a conclusion to record — if the
    # (absent or empty) session yielded no assistant answer, emit no record
    # rather than an all-empty artefact.
    if not derived["answer"]:
        return None
    return {
        "question": derived["question"],
        "answer": derived["answer"],
        # v1: server-heuristic key_points extraction is out of scope; keep the
        # field present but empty (PRD decision, avoids fabricating structure).
        "key_points": [],
        "sources": derived["sources"],
        "cost": derived["cost"],
        "answers": derived["answers"],
    }


def _write_artefact_md(record: dict, artefact: dict, captured_at: str) -> None:
    """Write the human form data/sessions/<uuid>/artefact.md next to the
    session evidence. Soft-failure: the canonical JSON line is already written;
    a markdown write problem must never lose the capture."""
    try:
        session_file = (artefact.get("agent") or {}).get("sessionFile", "")
        confined = _confined_session_path(session_file)
        if confined is None:
            return
        session_dir = confined.parent
        session_dir.mkdir(parents=True, exist_ok=True)
        notes = artefact.get("notes") or ""
        # one-line subject: leading text of the tweet, else the session id
        subject = artefact.get("tweet_text") or ""
        subject = subject.splitlines()[0] if subject else ""
        meta = {
            "subject": (subject[:120] or session_file.rsplit("/", 1)[0]),
            "tweet_url": artefact.get("tweet_url", ""),
            "author": artefact.get("author", ""),
            "captured_at": captured_at,
            "model": (artefact.get("agent") or {}).get("model", ""),
            "session": session_file,
            "notes": notes,
        }
        (session_dir / "artefact.md").write_text(
            render_markdown(record, meta), encoding="utf-8"
        )
    except Exception:
        pass


@app.post("/api/capture")
async def capture(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400, content={"status": "error", "error": "invalid JSON body"}
        )

    if not isinstance(body, dict):
        return JSONResponse(
            status_code=400, content={"status": "error", "error": "payload must be an object"}
        )

    try:
        # `require_identity=False` keeps the existing permissive anchor (a
        # non-status tweet_url stays storable) while enforcing the PRD-1 rules
        # for links and nest refs.
        validate_tweet_node(body, require_identity=False)
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "error": str(exc)},
        )

    agent = body.get("agent")
    if agent is not None:
        if not isinstance(agent, dict):
            return JSONResponse(
                status_code=400,
                content={"status": "error", "error": "agent must be an object when present"},
            )
        if not agent.get("sessionId") or not agent.get("sessionFile"):
            return JSONResponse(
                status_code=400,
                content={"status": "error", "error": "agent envelope must carry sessionId and sessionFile"},
            )

    captured_at = capture_time_for(body, "capture")
    # Request-only hint (never stored): the sticky fields the user explicitly
    # changed/cleared in the panel. Absent/empty means "fresh extract defaults",
    # which must not clobber a stored value on a partial revisit.
    raw_explicit = body.get("sticky_explicit") or []
    explicit_sticky = {f for f in raw_explicit if isinstance(f, str)} if isinstance(raw_explicit, list) else set()
    # Request-only: true only when the client completed the stored-capture
    # lookup, so it knows the full curated-child set. A failed lookup must not
    # let an empty incoming list erase stored children.
    children_complete = body.get("children_complete") is True
    artefact = {
        "tweet_url": body["tweet_url"],
        "author": body.get("author", ""),
        "tweet_text": body.get("tweet_text", ""),
        "links": body.get("links", []),
        "parent_url": body.get("parent_url"),
        "provenance": "capture",
    }
    # Sticky fields are authoritative only when the client actually sends them,
    # so a revisit extract cannot clobber stored notes or curated children.
    if "notes" in body:
        artefact["notes"] = body.get("notes") or ""
    if "children" in body:
        artefact["children"] = body.get("children") or []
    if body.get("nests"):
        artefact["nests"] = body["nests"]
    people = extract_people(artefact["tweet_text"])
    if people:
        artefact["people"] = people
    if body.get("people"):
        # extend (never shrink) with any client-supplied people
        extra = [p for p in _as_people_list(body.get("people")) if p not in artefact.get("people", [])]
        artefact["people"] = (artefact.get("people") or []) + extra
    if agent is not None:
        artefact["agent"] = agent
        # Medium-layer record: derive from the verbatim session and write both
        # forms (JSON `artefact` field on this line + sibling artefact.md).
        record = _record_for(agent)
        if record is not None:
            artefact["artefact"] = record
            # artefact.md stamps the save moment; use receipt time when the
            # content-time decode was unavailable.
            _write_artefact_md(record, artefact, captured_at or now_iso())

    # US6 prerequisite: capture POST is an upsert-merge by status id (parity with
    # ingest) — one artefact per tweet across all write paths.
    sid = status_id_from_url(artefact["tweet_url"])
    rows = load_artefacts()
    by_id = {}
    for i, r in enumerate(rows):
        s = status_id_from_url(r.get("tweet_url"))
        if s:
            by_id[s] = i
    if sid and sid in by_id:
        merged = _merge_record(
            rows[by_id[sid]],
            artefact,
            "capture",
            captured_at,
            explicit_sticky,
            children_complete,
        )
        rows[by_id[sid]] = merged
        write_artefacts(rows)
        write_path_best_effort()
        return {
            "status": "merged",
            "captured_at": merged.get("captured_at"),
            "updated_at": merged["updated_at"],
        }

    artefact["captured_at"] = captured_at
    artefact["saved_at"] = now_iso()
    artefact["updated_at"] = artefact["saved_at"]
    append_artefact(artefact)
    write_path_best_effort()
    return {
        "status": "saved",
        "captured_at": captured_at,
        "saved_at": artefact["saved_at"],
        "updated_at": artefact["updated_at"],
    }


@app.get("/search")
async def search(q: str = "", author: str | None = None, since: str | None = None, limit: int = 50):
    """Read API over the derived FTS5 index (BM25 relevance-ranked).

    GET /search?q=arxiv&author=@user&since=2026-08-01T00:00:00+00:00&limit=50

    The index is derived from artefacts.jsonl; if it does not exist yet it is
    rebuilt on the fly so a fresh checkout still answers.
    """
    idx = _index()
    if not idx.exists():
        # derived + rebuildable: safest to build on first read so /search works
        # right after a fresh start without a manual rebuild step.
        try:
            idx.rebuild(data_path())
        except Exception:
            return JSONResponse(status_code=500, content={"status": "error", "error": "could not build index"})

    try:
        items, total = idx.search(q=q or None, author=author or None, since=since or None, limit=limit)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"status": "error", "error": str(exc)})
    except Exception as exc:  # pragma: no cover - defensive
        return JSONResponse(status_code=500, content={"status": "error", "error": str(exc)})
    # The timeline's search view uses the same cards/filters as /api/timeline,
    # so serve labels here too (US1 attaches them wherever a post is served).
    _attach_labels(items)
    return {"items": items, "total": total, "rank": True}


@app.get("/api/url-resolve")
async def url_resolve_lookup(request: Request):
    """Derived URL-resolve read surface (sidecar-only unless refresh=1).

    Single:  GET /api/url-resolve?url=<url>       -> {record: <row>|null}
    Batch:   GET /api/url-resolve?url=<a>&url=<b>
                                                   -> {records: [{url, record}…]}
    Refresh: add refresh=1 to resolve before reading.

    A read never resolves by default. The explicit refresh path resolves the
    requested URLs (fresh or not) and returns the stored row shape.
    """
    urls = request.query_params.getlist("url")
    refresh = request.query_params.get("refresh") in ("1", "true", "True")
    store = url_resolve.store_path(data_path())
    if not urls:
        return {"records": []}
    if refresh:
        try:
            resolved = url_resolve.resolve_batch(urls, store, refresh=True, delay=0.0)
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"status": "error", "error": str(exc)})
        except OSError as exc:
            return JSONResponse(
                status_code=500,
                content={"status": "error", "error": f"resolve store read failed: {exc}"},
            )
        # Echo the requested URL exactly (batch order is preserved).
        records = [
            {"url": requested, "record": item["record"]}
            for requested, item in zip(urls, resolved)
        ]
    else:
        records = []
        for url in urls:
            try:
                row = url_resolve.find(store, url)
            except ValueError as exc:
                return JSONResponse(status_code=400, content={"status": "error", "error": str(exc)})
            except OSError as exc:
                return JSONResponse(
                    status_code=500,
                    content={"status": "error", "error": f"resolve store read failed: {exc}"},
                )
            records.append({"url": url, "record": row})
    if len(urls) == 1:
        return {"record": records[0]["record"]}
    return {"records": records}


@app.get("/stats")
async def stats():
    """Summary of the capture corpus, read from the canonical artefacts.jsonl
    (the source of truth, not the derived index): total captures, how many
    carry agent evidence, author distribution by normalized handle, and the
    three most recent captures."""
    rows = []
    p = data_path()
    if p.exists():
        for line in p.read_text(encoding="utf-8").split("\n"):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    total = len(rows)
    with_agent = sum(1 for r in rows if r.get("agent"))
    by_author = {}
    for r in rows:
        handle = normalize_author_handle(r.get("author")) or "unknown"
        by_author[handle] = by_author.get(handle, 0) + 1
    latest = [
        {
            "tweet_url": r.get("tweet_url"),
            "author": normalize_author_handle(r.get("author")) or r.get("author", ""),
            "captured_at": r.get("captured_at"),
            "has_agent": bool(r.get("agent")),
        }
        for r in rows[-3:]
    ]
    return {"total": total, "with_agent": with_agent, "by_author": by_author, "latest": latest}



def _as_people_list(value) -> list:
    """Coerce a client-supplied people value (list or single string) to a
    list of "@handle" strings; ignore anything malformed."""
    raw = value if isinstance(value, list) else [value]
    out = []
    for p in raw:
        s = str(p).strip()
        if not s:
            continue
        if not s.startswith("@"):
            s = "@" + s.lstrip("@")
        out.append(s)
    return out


@app.post("/api/ingest")
async def ingest(request: Request):
    """Bulk-append/upsert artefacts from a scraper or the legacy migration.

    Body: { "items": [flat node, …], "provenance": "repost" | "legacy-import" }.
    Each node must carry a tweet_url. Nodes are upserted by twitter status id
    (dedup across all provenances): content fields refresh, user-context fields
    (notes/agent/children/legacy extras) are sticky, provenance is last-wins,
    and captured_at follows the per-provenance snowflake rule.
    Returns {"saved": n, "updated": n, "skipped": n}.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error", "error": "invalid JSON body"})

    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={"status": "error", "error": "payload must be an object"})

    items = body.get("items")
    provenance = body.get("provenance")
    if not isinstance(items, list):
        return JSONResponse(status_code=400, content={"status": "error", "error": "items must be a list"})
    if provenance not in INGEST_PROVENANCES:
        return JSONResponse(status_code=400, content={"status": "error", "error": f"provenance must be one of {list(INGEST_PROVENANCES)}"})

    for i, it in enumerate(items):
        if not isinstance(it, dict) or not it.get("tweet_url"):
            return JSONResponse(
                status_code=400,
                content={"status": "error", "error": f"items[{i}] is missing required field 'tweet_url'"},
            )
        try:
            validate_tweet_node(it, f"items[{i}]", require_identity=False)
        except ValueError as exc:
            return JSONResponse(
                status_code=400,
                content={"status": "error", "error": str(exc)},
            )

    rows = load_artefacts()
    # map status id -> (index in rows, artefact) for in-place upsert
    by_id = {}
    for i, r in enumerate(rows):
        sid = status_id_from_url(r.get("tweet_url"))
        if sid:
            by_id[sid] = i

    saved = updated = skipped = 0
    for it in items:
        sid = status_id_from_url(it["tweet_url"])
        if not sid:
            # cannot key/time a node without a status id — leave it out
            skipped += 1
            continue
        flat = build_flat_node(it)
        people = extract_people(flat.get("tweet_text", ""))
        captured_at = capture_time_for(flat, provenance)
        idx = by_id.get(sid)
        if idx is None:
            art = dict(flat)
            art.pop("legacy_timestamp", None)
            art["provenance"] = provenance
            art["captured_at"] = captured_at
            art["saved_at"] = now_iso()
            art["updated_at"] = art["saved_at"]
            if people:
                art["people"] = people
            rows.append(art)
            by_id[sid] = len(rows) - 1
            saved += 1
        else:
            if people:
                flat["people"] = people
            rows[idx] = _merge_record(rows[idx], flat, provenance, captured_at)
            updated += 1

    write_artefacts(rows)
    write_path_best_effort()
    return {"saved": saved, "updated": updated, "skipped": skipped}


@app.get("/api/capture")
async def capture_lookup(url: str = ""):
    """Read-only lookup of the stored artefact for a tweet_url (US6).

    Backs interact-mode prefill: match by status id (canonical) with an exact
    string fallback. Returns {found, artefact} where artefact carries the
    fields the panel prefills (notes/children/links/intent/tldr/agent/artefact).
    """
    if not url:
        return {"found": False, "artefact": None}
    target = status_id_from_url(url)
    for r in load_artefacts():
        same = str(r.get("tweet_url")) == str(url)
        if not same and target:
            same = status_id_from_url(r.get("tweet_url")) == target
        if same:
            return {
                "found": True,
                "artefact": {
                    "tweet_url": r.get("tweet_url", ""),
                    "author": r.get("author", ""),
                    "tweet_text": r.get("tweet_text", ""),
                    "notes": r.get("notes", ""),
                    "children": r.get("children", []),
                    "links": r.get("links", []),
                    "intent": r.get("intent"),
                    "tldr": r.get("tldr"),
                    "tags": r.get("tags"),
                    "agent": r.get("agent"),
                    "artefact": r.get("artefact"),
                    "captured_at": r.get("captured_at"),
                },
            }
    return {"found": False, "artefact": None}


@app.get("/api/timeline")
async def timeline(limit: int = 100, offset: int = 0):
    """Newest-first artefact paging over the KB (backs the Timeline view).

    Each served post carries its derived ``labels`` when the derived store has
    records for its URL; posts without labels serve unchanged (US1).
    """
    rows = load_artefacts()
    ordered = sorted(rows, key=lambda r: _norm_ts(r.get("captured_at")) or "", reverse=True)
    page = ordered[offset:offset + limit]
    _attach_labels(page)
    return {"items": page, "total": len(ordered), "offset": offset, "limit": limit}


def _attach_labels(rows) -> None:
    """Attach the read-only derived labels to each row that has them. Rows
    without records get no field (never null, never {})."""
    for r in rows:
        labels = labels_index().get(r.get("tweet_url"))
        if labels is not None:
            r["labels"] = labels


@app.get("/api/viz/summary")
async def viz_summary():
    """Derived-library dashboard aggregates (US5): domain distribution,
    learning-value histogram, and a top-10 table. Read-only, empty-safe."""
    labels_by_url, records = labels_index().snapshot()
    return {
        "profile": highest_profile(records),
        "total_labelled": len(labels_by_url),
        **build_summary(labels_by_url, load_artefacts()),
    }


@app.get("/api/viz/timeseries")
async def viz_timeseries():
    """Weekly capture rhythm (US1): captures per ISO week, stacked by domain.
    Read-only projection over the derived label index + raw-store
    ``captured_at``; empty-safe (no captures → no buckets)."""
    labels_by_url, _records = labels_index().snapshot()
    return build_timeseries(labels_by_url, load_artefacts())


@app.get("/api/viz/composition")
async def viz_composition():
    """Domain x form matrix + per-domain sub-area breakdowns (US2). Read-only,
    empty-safe projection over the derived label index."""
    labels_by_url, _records = labels_index().snapshot()
    return build_composition(labels_by_url)


async def _json_body(request: Request):
    try:
        return await request.json()
    except Exception:
        return None


@app.get("/api/people-lists")
async def people_lists_get():
    """List definitions + memberships from the local curation sidecar."""
    return {"lists": people_lists.load(people_lists_path())["lists"]}


@app.post("/api/people-lists", status_code=201)
async def people_lists_create(request: Request):
    body = await _json_body(request)
    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={"status": "error", "error": "payload must be an object"})
    try:
        return people_lists.create(people_lists_path(), body.get("name"))
    except people_lists.ListError as exc:
        return _list_error(exc)


@app.patch("/api/people-lists/{list_id}")
async def people_lists_rename(list_id: str, request: Request):
    body = await _json_body(request)
    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={"status": "error", "error": "payload must be an object"})
    try:
        return people_lists.rename(people_lists_path(), list_id, body.get("name"))
    except people_lists.ListError as exc:
        return _list_error(exc)


@app.delete("/api/people-lists/{list_id}")
async def people_lists_delete(list_id: str):
    try:
        people_lists.delete(people_lists_path(), list_id)
    except people_lists.ListError as exc:
        return _list_error(exc)
    return {"status": "deleted", "id": list_id}


@app.put("/api/people-lists/{list_id}/members")
async def people_lists_member(list_id: str, request: Request):
    body = await _json_body(request)
    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={"status": "error", "error": "payload must be an object"})
    member = body.get("member")
    if not isinstance(member, bool):
        return JSONResponse(status_code=400, content={"status": "error", "error": "member must be a boolean"})
    try:
        return people_lists.set_member(people_lists_path(), list_id, body.get("creator_id"), member)
    except people_lists.ListError as exc:
        return _list_error(exc)


@app.get("/api/people-lists/{list_id}/projects")
async def people_list_projects(list_id: str):
    """Distinct resolved GitHub projects for one list's member captures.

    Read-only: joins each member artefact's links to the derived url-resolve
    sidecar. Only ``kind=github_repo`` rows with a resolved URL become
    projects; ``other`` / ``failed`` / ``github_non_repo`` rows are excluded.
    The endpoint never resolves URLs itself. ``sightings`` counts member
    posts that contributed a link to the project; ``author_count`` counts
    distinct member creators.

    A resolve-store read error is loud (500), never a false empty strip.
    """
    try:
        member_ids = set(people_lists.get(people_lists_path(), list_id)["creator_ids"])
    except people_lists.ListError as exc:
        return _list_error(exc)
    store = url_resolve.store_path(data_path())
    try:
        rows_by_url = {
            row.get("url_as_captured"): row for row in url_resolve.load(store)
        }
    except OSError as exc:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "error": f"resolve store read failed: {exc}"},
        )

    projects = {}
    unresolved = set()
    for artefact in load_artefacts():
        creator_id, _fallback = creator_identity_key(artefact)
        if creator_id not in member_ids:
            continue
        seen_repos = set()
        for url in captured_link_urls(artefact):
            row = rows_by_url.get(url)
            if row is None:
                unresolved.add(url)
                continue
            if row.get("kind") != "github_repo":
                continue
            owner, name = row.get("owner"), row.get("name")
            if not owner or not name or not row.get("resolved_url"):
                continue
            identity = (str(owner).lower(), str(name).lower())
            if identity in seen_repos:
                continue
            seen_repos.add(identity)
            project = projects.setdefault(
                identity,
                {
                    "owner": owner,
                    "name": name,
                    "full_name": f"{owner}/{name}",
                    "resolved_url": row["resolved_url"],
                    "sightings": 0,
                    "authors": set(),
                },
            )
            project["sightings"] += 1
            project["authors"].add(creator_id)

    ordered = sorted(
        projects.values(),
        key=lambda p: (-p["sightings"], p["full_name"].lower()),
    )
    return {
        "list_id": list_id,
        "projects": [
            {
                "owner": p["owner"],
                "name": p["name"],
                "full_name": p["full_name"],
                "resolved_url": p["resolved_url"],
                "sightings": p["sightings"],
                "author_count": len(p["authors"]),
            }
            for p in ordered
        ],
        "unresolved": len(unresolved),
    }


@app.get("/api/creators")
async def creators(sort: str = "count", limit: int = 200, q: str = "", list_id: str | None = None):
    """Derived per-creator aggregation, keyed on the canonical author_handle.

    Each creator: {id, display, count, first_seen, last_seen, fallback?}.
    `display` is the newest scraped author variant; handle-less rows form one
    fallback bucket per distinct raw author, flagged `fallback: true`.
    Sorted by item count (default) or by most-recent activity (sort=recency).

    Optional `q` keeps only creators whose id or display contains the text
    (case-insensitive substring). Optional `list_id` keeps only members of
    that list. Both filters run before sort/limit (and before the 200-item
    response cap), so a list member ranked below the unfiltered top 200 still
    appears when the list is selected. Unknown list IDs return 404; absent
    `list_id` preserves the original response shape and ordering.
    """
    member_ids = None
    if list_id is not None:
        try:
            member_ids = set(people_lists.get(people_lists_path(), list_id)["creator_ids"])
        except people_lists.ListError as exc:
            return _list_error(exc)
    agg = {}
    for r in load_artefacts():
        key, fallback = creator_identity_key(r)
        a = agg.setdefault(
            key,
            {
                "id": key,
                "display": r.get("author") or key,
                "count": 0,
                "first_seen": None,
                "last_seen": None,
                "fallback": fallback,
                "_display_ts": None,
            },
        )
        a["count"] += 1
        ts = r.get("captured_at")
        if ts:
            if a["first_seen"] is None or ts < a["first_seen"]:
                a["first_seen"] = ts
            if a["last_seen"] is None or ts > a["last_seen"]:
                a["last_seen"] = ts
                # newest scraped author variant wins as the display name
                if r.get("author"):
                    a["display"] = r["author"]
                    a["_display_ts"] = ts
    out = []
    for a in agg.values():
        a.pop("_display_ts", None)
        if not a["fallback"]:
            a.pop("fallback", None)
        out.append(a)
    if member_ids is not None:
        out = [a for a in out if a["id"] in member_ids]
    needle = q.strip().lower()
    if needle:
        out = [
            a
            for a in out
            if needle in a["id"].lower() or needle in (a["display"] or "").lower()
        ]
    fallback_count = sum(1 for a in out if a.get("fallback"))
    if sort == "recency":
        out.sort(key=lambda c: c["last_seen"] or "", reverse=True)
    else:
        out.sort(key=lambda c: (c["count"], c["last_seen"] or ""), reverse=True)
    return {
        "creators": out[:limit],
        "total": len(out),
        "fallback_buckets": fallback_count,
    }


@app.get("/api/creators/{creator_id}/posts")
async def creator_posts(creator_id: str, limit: int = 500):
    """A creator's artefacts, newest→oldest (recency-first reading order).

    Sort key is captured_at, which for post-shaped rows IS the post time
    (snowflake-decoded from the status id) — so this orders the person's
    tweets by their own creation time, newest first. Rows with no decodable
    time (empty string) sort last. Filters on the canonical handle; also
    matches the raw author string so the fallback-bucket ids and legacy
    `@handle` callers keep working.
    """
    candidate = creator_id.lstrip("@")
    mine = []
    for r in load_artefacts():
        key, _fallback = creator_identity_key(r)
        if key == creator_id or key == candidate or (r.get("author") or "") == creator_id:
            mine.append(r)
    mine.sort(key=lambda r: _norm_ts(r.get("captured_at")) or "", reverse=True)
    total = len(mine)
    mine = mine[:limit]
    _attach_labels(mine)
    return {"creator_id": creator_id, "items": mine, "total": total}


def main() -> None:
    import uvicorn

    port = int(os.environ.get("CAPTURE_PORT", DEFAULT_PORT))
    uvicorn.run(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
