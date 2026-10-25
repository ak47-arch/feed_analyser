"""Rebuildable SQLite + FTS5 search index for captured artefacts.

The canonical truth is the plain files (artefacts.jsonl + sessions/). This
module derives a SQLite FTS5 index (BM25 ranked) at data/index.db so the
capture server can expose relevance-ranked keyword search without re-parsing
files on every query. The index is throwaway: delete and rebuild it any time
from bin/rebuild-index.py.

Schema:
  captures      structured rows (tweet_url, author, tweet_text, links JSON,
                timestamp, agent JSON, plus the artefact record's
                answer/key_points/question)
  captures_fts  FTS5 virtual table over tweet_url/author/tweet_text/links
                plus answer/key_points/question, storing its own copy of the
                tokenized text

Url handling: FTS5's unicode61 tokenizer splits urls on punctuation, so url
path components (owner, repo) become individual searchable tokens — the
"preserve path components" strategy for searchable urls.
"""

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_INDEX_PATH = Path(__file__).resolve().parent / "data" / "index.db"

SCHEMA = """
CREATE TABLE captures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tweet_url TEXT NOT NULL,
    author TEXT,
    author_handle TEXT,
    tweet_text TEXT,
    links TEXT,
    timestamp TEXT,
    agent TEXT,
    answer TEXT,
    key_points TEXT,
    question TEXT,
    provenance TEXT,
    people TEXT,
    saved_at TEXT,
    updated_at TEXT,
    intent TEXT,
    tldr TEXT
);
CREATE VIRTUAL TABLE captures_fts USING fts5(
    tweet_url,
    author,
    tweet_text,
    links,
    answer,
    key_points,
    question,
    people,
    provenance,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""


def normalize_author_handle(author):
    """Extract a bare, lowercased @handle from a messy scraped author string
    (e.g. '@caspar_br · Caspar\\n@caspar_br' -> 'caspar_br'). Returns '' if
    none found. This is the canonical key for author filtering/grouping."""
    if not author:
        return ""
    m = re.search(r"@([A-Za-z0-9_]+)", str(author))
    return m.group(1).lower() if m else ""


def creator_identity_key(row):
    """Return ``(key, fallback)`` for one artefact row's creator.

    Prefer the materialized ``author_handle``; else derive it from the author
    string. Handle-less rows fall back to the raw author string and are
    flagged as a fallback bucket, so they are never silently merged.
    """
    handle = row.get("author_handle") or normalize_author_handle(row.get("author"))
    if handle:
        return handle, False
    return (row.get("author") or "unknown"), True


def _links_to_text(links):
    """Join link entries to indexable text. A link may be a plain url string
    or a {url, text} dict (older captures); flatten dicts to their url so the
    FTS index never gets Python dict reprs."""
    parts = []
    for l in links or []:
        if isinstance(l, dict):
            parts.append(str(l.get("url", "")))
        else:
            parts.append(str(l))
    return " ".join(p for p in parts if p)

# FTS5 MATCH is brittle to bare punctuation (a `:` reads as a column filter,
# `/` as part of tokens, etc.), so we parse the user query into a safe
# expression: quoted phrase tokens joined with AND, honouring AND/OR/NOT and
# `author:`-style column qualifiers.
_OPERATORS = {"AND", "OR", "NOT"}
_COLUMNS = {"author", "tweet_text", "tweet_url", "links", "people", "provenance"}


def _query_tokens(q):
    return re.findall(r'"[^"]*"|\S+', q)


def build_fts_query(q):
    """Translate a user query into a safe FTS5 MATCH expression.

    Returns None for an empty query (caller treats it as "match everything").
    Raises ValueError for structurally invalid queries.
    """
    q = (q or "").strip()
    if not q:
        return None
    tokens = _query_tokens(q)
    parts = []
    pending_operator = False

    def flush_value(expr):
        nonlocal pending_operator
        if parts and parts[-1] not in _OPERATORS:
            parts.append("AND")
        parts.append(expr)
        pending_operator = False

    for tok in tokens:
        upper = tok.upper()
        if upper in _OPERATORS:
            if not parts:  # operator at start is invalid
                raise ValueError(f"Invalid query near '{tok}'")
            parts.append(upper)
            pending_operator = True
            continue
        # column qualifier: e.g. author:@user  /  author:"someone nice"
        m = re.match(r"^([A-Za-z_]+):(.*)$", tok)
        if m and m.group(1) in _COLUMNS:
            col = m.group(1)
            val = m.group(2).strip().strip('"')
            if not val:
                raise ValueError(f"Empty value for column '{col}'")
            flush_value(f'{col}:"{val}"')
            continue
        # prefix search: foo*
        if tok.endswith("*") and len(tok) > 1:
            base = tok[:-1].strip('"')
            if not base:
                raise ValueError("Empty prefix term")
            flush_value(f'"{base}"*')
            continue
        # plain word or phrase
        flush_value(f'"{tok.strip(chr(34))}"')

    if pending_operator:
        raise ValueError("Query cannot end with an operator")
    return " ".join(parts)


def _norm_ts(iso):
    """Normalize an ISO timestamp to a sortable UTC microseconds form."""
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return str(iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


class CaptureIndex:
    """Read/write access to the derived index.db."""

    def __init__(self, path=None):
        self.path = Path(path) if path is not None else DEFAULT_INDEX_PATH

    def connect(self):
        conn = sqlite3.connect(str(self.path))
        conn.row_factory = sqlite3.Row
        return conn

    def exists(self):
        return self.path.exists()

    def schema_current(self):
        """True if the index exists AND its captures table has the expected
        columns. Handles drift from older index.db builds (e.g. before the
        author_handle column was added) so callers can decide to rebuild."""
        if not self.exists():
            return False
        conn = self.connect()
        try:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(captures)")}
            return {"author_handle", "answer", "key_points", "question", "provenance", "people", "saved_at", "updated_at", "intent", "tldr"}.issubset(cols)
        except sqlite3.OperationalError:
            return False
        finally:
            conn.close()

    def add(self, artefact):
        """Incrementally index one new artefact (append-only). Caller is
        responsible for schema_current() being True (call rebuild() first if
        not), and for having already written the artefact to the canonical
        file — the index is derived, never canonical."""
        conn = self.connect()
        try:
            self._insert(conn, artefact)
            conn.commit()
        finally:
            conn.close()

    def rebuild(self, artefacts_path):
        """(Re)build the index from an artefacts.jsonl file. Idempotent —
        drops and recreates the derived tables."""
        artefacts_path = Path(artefacts_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self.connect()
        try:
            conn.executescript("DROP TABLE IF EXISTS captures_fts; DROP TABLE IF EXISTS captures;")
            conn.executescript(SCHEMA)
            if artefacts_path.exists():
                # split on \n only (NOT .splitlines()) — a tweet string may
                # embed U+2028 (line separator), which .splitlines() treats as a
                # row boundary and would re-open across rows.
                for line in artefacts_path.read_text(encoding="utf-8").split("\n"):
                    if not line.strip():
                        continue
                    try:
                        artefact = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    self._insert(conn, artefact)
            conn.commit()
        finally:
            conn.close()

    def _insert(self, conn, artefact):
        links = artefact.get("links") or []
        if not isinstance(links, list):
            links = [links] if isinstance(links, str) else []
        links_text = _links_to_text(links)
        agent = artefact.get("agent")
        # Prefer the stored canonical handle when the backfill (US2) wrote one;
        # otherwise derive it from the raw scraped author string.
        handle = artefact.get("author_handle") or normalize_author_handle(artefact.get("author", ""))
        rec = artefact.get("artefact") or {}
        answer = rec.get("answer", "")
        question = rec.get("question", "")
        key_points = rec.get("key_points") or []
        if not isinstance(key_points, list):
            key_points = []
        key_points_text = " ".join(str(p) for p in key_points)
        people = artefact.get("people") or []
        if not isinstance(people, list):
            people = []
        # tokenize people handles for FTS without the leading '@' (punctuation
        # would split them into noise tokens): "@alice" -> "alice"
        people_text = " ".join(str(p).lstrip("@") for p in people)
        provenance = artefact.get("provenance") or "capture"
        conn.execute(
            "INSERT INTO captures (tweet_url, author, author_handle, tweet_text, links, timestamp, agent, "
            "answer, key_points, question, provenance, people, saved_at, updated_at, intent, tldr) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                artefact.get("tweet_url", ""),
                artefact.get("author", ""),
                handle,
                artefact.get("tweet_text", ""),
                json.dumps(links, ensure_ascii=False),
                _norm_ts(artefact.get("captured_at")),
                json.dumps(agent, ensure_ascii=False) if agent else None,
                answer,
                json.dumps(key_points, ensure_ascii=False) if key_points else "",
                question,
                provenance,
                json.dumps(people, ensure_ascii=False) if people else "[]",
                artefact.get("saved_at"),
                artefact.get("updated_at"),
                artefact.get("intent"),
                artefact.get("tldr"),
            ),
        )
        rowid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO captures_fts (rowid, tweet_url, author, tweet_text, links, answer, key_points, question, people, provenance) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (rowid, artefact.get("tweet_url", ""), artefact.get("author", ""),
             artefact.get("tweet_text", ""), links_text, answer, key_points_text,
             question, people_text, provenance),
        )

    def search(self, q=None, author=None, since=None, limit=50):
        """Relevance-ranked search over the index. Returns (items, total)."""
        if not self.exists():
            return [], 0
        conn = self.connect()
        try:
            try:
                match_expr = build_fts_query(q)
            except ValueError as exc:
                raise ValueError(str(exc))

            where = []
            params = []
            if match_expr is not None:
                where.append("captures_fts MATCH ?")
                params.append(match_expr)
            if author:
                # accept author=alice, author=@alice, author=@Alice alike
                candidate = str(author).strip().lstrip("@").lower()
                if candidate and re.fullmatch(r"[A-Za-z0-9_]+", candidate):
                    where.append("(c.author_handle = ? OR c.author LIKE ?)")
                    params.extend([candidate, "%" + candidate + "%"])
                else:
                    where.append("c.author = ?")
                    params.append(author)
            if since:
                since_norm = _norm_ts(since)
                if since_norm is not None:
                    where.append("c.timestamp >= ?")
                    params.append(since_norm)

            where_sql = ("WHERE " + " AND ".join(where)) if where else ""
            rank_sql = ""
            if match_expr is not None:
                # Column weights: tweet_url=1.0 author=1.0 tweet_text=1.0
                # links=1.0 answer=5.0 key_points=2.0 question=2.0 — the
                # answer (the conclusion) ranks highest per PRD tentative
                # decision.
                rank_sql = (
                    ", bm25(captures_fts, 5.0, 1.0, 1.0, 1.0, 1.0, 5.0, 2.0, 2.0, 1.0, 1.0) AS rank"
                )

            sql = (
                "SELECT c.*" + rank_sql + " "
                "FROM captures c "
            )
            if match_expr is not None:
                sql += "JOIN captures_fts ON captures_fts.rowid = c.id "
            sql += where_sql
            if match_expr is not None:
                sql += " ORDER BY rank"
            sql += " LIMIT ?"
            args = params + [int(limit)]

            rows = conn.execute(sql, args).fetchall()
            total = len(rows)
            items = [self._row_to_item(r) for r in rows]
            return items, total
        finally:
            conn.close()

    @staticmethod
    def _row_to_item(row):
        def _load(raw, default):
            try:
                return json.loads(raw) if raw else default
            except (json.JSONDecodeError, TypeError):
                return default

        return {
            "id": row["id"],
            "tweet_url": row["tweet_url"],
            "author": row["author"],
            "author_handle": row["author_handle"],
            "tweet_text": row["tweet_text"],
            "links": _load(row["links"], []),
            "timestamp": row["timestamp"],
            "agent": _load(row["agent"], None),
            # artefact record fields (conclusion layer) — populated only when
            # the capture carried an agent session that produced a record.
            "answer": row["answer"] or "" if "answer" in row.keys() else "",
            "key_points": _load(row["key_points"], [])
            if "key_points" in row.keys()
            else [],
            "question": row["question"] or "" if "question" in row.keys() else "",
            "provenance": row["provenance"] if "provenance" in row.keys() else "capture",
            "people": _load(row["people"], [])
            if "people" in row.keys()
            else [],
            "saved_at": row["saved_at"] if "saved_at" in row.keys() else None,
            "updated_at": row["updated_at"] if "updated_at" in row.keys() else None,
            "intent": row["intent"] if "intent" in row.keys() else None,
            "tldr": row["tldr"] if "tldr" in row.keys() else None,
        }


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Rebuild the capture search index from artefacts.jsonl")
    parser.add_argument("--artefacts", default=None, help="path to artefacts.jsonl (default: server data/artefacts.jsonl)")
    parser.add_argument("--index", default=None, help="output index.db path (default: server data/index.db)")
    parser.add_argument("--verbose", action="store_true", help="print the artefact count")
    args = parser.parse_args()

    artefacts = Path(args.artefacts) if args.artefacts else DEFAULT_INDEX_PATH.parent / "artefacts.jsonl"
    index = CaptureIndex(args.index)
    index.rebuild(artefacts)
    if args.verbose:
        import sqlite3 as _sqlite3

        with index.connect() as conn:
            n = conn.execute("SELECT COUNT(*) AS n FROM captures").fetchone()["n"]
        print(f"Indexed {n} capture(s) from {artefacts} -> {index.path}")


if __name__ == "__main__":
    main()
