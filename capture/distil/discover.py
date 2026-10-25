"""Authoring aid: propose taxonomy revisions for a profile review.

Text generation is LLM work, not Jev work: an LLM proposes 8-12 topic buckets
from a stratified sample of the real archive. This is **not** a pipeline
stage — profiles are authored classifiers, and Jev only ever sorts into the
options a profile supplies. The output is a proposal for a human to fold into
a profile as a version bump.

    python -m distil.discover --sample 200

Writes ``discovery-report.md`` and ``topics-candidate.json`` under the derived
directory. Network/LLM access is opt-in; the deterministic sampling and
rendering are unit-tested with a fake chat provider.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from .providers.llm import LLMProvider
from .run import DEFAULT_ARTEFACTS, DEFAULT_DERIVED, read_rows

DISCOVERY_SYSTEM = (
    "You design a topic taxonomy for a personal knowledge base of saved "
    "social-media posts. Propose a small set of topic buckets that fit the "
    "material. Reply with ONLY a JSON object: "
    '{"topics": [{"id": "snake_case", "description": "one line"}]}.'
)


def stratum_of(row) -> str:
    """Stratum key: provenance × link-bearing × empty-text."""
    provenance = row.get("provenance") or "capture"
    links = "links" if row.get("links") else "nolinks"
    text = "text" if (row.get("tweet_text") or "").strip() else "empty"
    return f"{provenance}|{links}|{text}"


def stratified_sample(rows, sample=200, seed=0):
    """Fixed-seed stratified sample: shuffle within each stratum and take
    round-robin until ``sample`` rows are drawn (or the corpus is exhausted)."""
    groups: dict[str, list] = {}
    for row in rows:
        groups.setdefault(stratum_of(row), []).append(row)
    rng = random.Random(seed)
    for group in groups.values():
        rng.shuffle(group)
    order = sorted(groups)
    picked = []
    while len(picked) < sample and any(groups[k] for k in order):
        for key in order:
            if groups[key] and len(picked) < sample:
                picked.append(groups[key].pop())
    return picked


def build_prompt(sample) -> str:
    lines = [f"Sample of {len(sample)} saved posts:", ""]
    for index, row in enumerate(sample, 1):
        text = (row.get("tweet_text") or "").strip().replace("\n", " ")
        if len(text) > 280:
            text = text[:280] + "…"
        links = ", ".join(str(l) for l in (row.get("links") or [])[:3])
        lines.append(f"{index}. [{stratum_of(row)}] {text}" + (f" <{links}>" if links else ""))
    lines += ["", "Propose 8-12 topic buckets that cover this material."]
    return "\n".join(lines)


def parse_topics(content: str) -> list[dict]:
    text = (content or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()
    data = json.loads(text)
    topics = data.get("topics") if isinstance(data, dict) else data
    if not isinstance(topics, list):
        raise ValueError("discovery response carried no topic list")
    out = []
    for topic in topics:
        if isinstance(topic, dict):
            tid = topic.get("id") or topic.get("name")
            if tid:
                out.append({"id": str(tid), "description": topic.get("description", "")})
        elif topic:
            out.append({"id": str(topic), "description": ""})
    return out


def render_report(topics, sample, model, cost) -> str:
    lines = [
        "# Topic discovery report (v1 candidates — for owner review)",
        "",
        f"- sample: {len(sample)} rows, stratified by provenance × links × text",
        f"- model: {model}",
        f"- cost: ${cost:.6f}",
        f"- candidates: {len(topics)}",
        "",
        "This is a proposal for profile review only: fold the candidates into a",
        "profile as an explicit version bump. It does not alter any run.",
        "",
        "## Candidate topics",
        "",
    ]
    for topic in topics:
        lines.append(f"- **{topic['id']}** — {topic.get('description', '')}")
    lines += ["", "## Sample strata", ""]
    counts: dict[str, int] = {}
    for row in sample:
        counts[stratum_of(row)] = counts.get(stratum_of(row), 0) + 1
    for key in sorted(counts):
        lines.append(f"- {key}: {counts[key]}")
    return "\n".join(lines) + "\n"


def run_discovery(rows, llm, sample=200, seed=0) -> dict:
    picked = stratified_sample(rows, sample=sample, seed=seed)
    reply = llm.chat(build_prompt(picked), system=DISCOVERY_SYSTEM)
    topics = parse_topics(reply["content"])
    cost = float((reply.get("usage") or {}).get("cost") or 0.0)
    report = render_report(topics, picked, reply.get("model"), cost)
    return {"topics": topics, "sample": picked, "report": report,
            "model": reply.get("model"), "cost": cost}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m distil.discover")
    parser.add_argument("--artefacts", default=str(DEFAULT_ARTEFACTS))
    parser.add_argument("--derived-dir", default=str(DEFAULT_DERIVED))
    parser.add_argument("--sample", type=int, default=200)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)

    rows = read_rows(args.artefacts)
    if not rows:
        print(f"no rows found at {args.artefacts}")
        return 2
    result = run_discovery(rows, LLMProvider(), sample=args.sample, seed=args.seed)
    out_dir = Path(args.derived_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "discovery-report.md").write_text(result["report"], encoding="utf-8")
    (out_dir / "topics-candidate.json").write_text(
        json.dumps(result["topics"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{len(result['topics'])} topics -> {out_dir / 'discovery-report.md'} "
          f"(cost ${result['cost']:.6f})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
