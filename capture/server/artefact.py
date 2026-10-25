"""Derive a capture artefact record from a pi session.jsonl.

The artefact record is the missing "medium layer" of the capture knowledge
base's progressive disclosure: a small, structured summary of *what was
concluded* about an agent-enriched capture, sitting between the cheap `agent`
envelope (a pointer to evidence) and the raw `session.jsonl` transcript.

This module produces the record by **server-side derivation** — the cheapest
possible path (zero model cost, verbatim, no format drift): the answer is the
last assistant text turn, the question is the first user text turn, sources
are the fetch_url tool arguments, and cost is the summed usage across
messages. `session.jsonl` is never edited; the record is always derived from
it. See docs/artefact-schema.md (§5, "Fallback") for the design.
"""

import json
from pathlib import Path


def _text_blocks(content):
    """Concatenate the plain-text blocks of a message content list.

    A message content list is a sequence of `{type: ..., ...}` blocks; the
    human-facing text lives in `{type: "text", text: ...}` blocks (thinking
    and tool-call blocks are interleaved and ignored here).
    """
    parts = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text", "")
            if text:
                parts.append(text)
    return "\n".join(parts)


def derive_artefact(session_path: Path) -> dict:
    """Derive `{question, answer, sources, cost, answers}` from a pi
    session.jsonl.

    - answer   = last assistant text turn (verbatim)
    - question = first user text turn
    - sources  = de-duplicated fetch_url tool-call URLs, in call order
    - cost     = summed usage.cost across all messages
    - answers  = number of assistant text turns

    Tolerates empty/missing file (returns the record with empty fields) and
    skips malformed JSON lines. Never edits the session file.
    """
    question = ""
    answer = ""
    cost = 0.0
    answers = 0
    sources = []
    seen = set()
    try:
        lines = Path(session_path).read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):  # valid JSON, not an object (null, list, string…)
            continue
        if rec.get("type") != "message":
            continue
        msg = rec.get("message") or {}
        role = msg.get("role")
        content = msg.get("content") or []
        if role == "user":
            if not question:  # first user turn wins
                question = _text_blocks(content)
            continue
        if role == "assistant":
            text = _text_blocks(content)
            for block in content:
                if (
                    isinstance(block, dict)
                    and block.get("type") == "toolCall"
                    and block.get("name") == "fetch_url"
                ):
                    try:
                        args = json.loads(block.get("arguments") or "{}")
                    except (json.JSONDecodeError, TypeError):
                        args = {}
                    url = (args or {}).get("url")
                    if url and url not in seen:
                        seen.add(url)
                        sources.append(url)
            usage = msg.get("usage") or {}
            uc = usage.get("cost")
            # pi's usage.cost is a {input, output, cacheRead, cacheWrite, total}
            # object (the per-message cost breakdown); take the summed total.
            if isinstance(uc, dict):
                uc = uc.get("total")
            if uc is None:
                uc = 0.0
            try:
                cost += float(uc)
            except (TypeError, ValueError):
                pass
            if text:
                answer = text  # last assistant text wins
                answers += 1
    return {
        "question": question,
        "answer": answer,
        "sources": sources,
        "cost": round(cost, 8),
        "answers": answers,
    }


def render_markdown(artefact: dict, meta: dict) -> str:
    """Human-readable artefact.md for a derived record.

    `artefact` carries the record fields ({question, answer, key_points,
    sources, cost, answers}); `meta` carries the surrounding capture metadata
    (subject, tweet_url, author, captured_at, model, session, notes).
    """
    key_points = artefact.get("key_points") or []
    kp_section = (
        "\n".join(f"- {p}" for p in key_points) if key_points else "_none_"
    )
    sources = artefact.get("sources") or []
    src_section = (
        "\n".join(f"- {s}" for s in sources) if sources else "_none_"
    )
    answers = artefact.get("answers")
    cost = artefact.get("cost") or 0.0
    return (
        f"# Capture: {meta.get('subject', '')}\n\n"
        f"**tweet_url**: {meta.get('tweet_url', '')}\n"
        f"**author**: {meta.get('author', '')}\n"
        f"**captured_at**: {meta.get('captured_at', '')}\n"
        f"**model**: {meta.get('model', '')}\n"
        f"**session**: {meta.get('session', '')}\n"
        f"**answers**: {answers}\n"
        f"**cost**: ${cost}\n\n"
        "## Question\n\n"
        f"{artefact.get('question', '')}\n\n"
        "## Answer\n\n"
        f"{artefact.get('answer', '')}\n\n"
        "## Key points\n\n"
        f"{kp_section}\n\n"
        "## Sources\n\n"
        f"{src_section}\n\n"
        "## Notes\n\n"
        f"{meta.get('notes', '') or '_none_'}\n\n"
        "## Revision triggers\n\n"
        "- Re-fetch sources before trusting this answer if the page content is "
        "likely stale.\n"
        "- Re-ask if follow-up questions change the conclusion.\n"
    )