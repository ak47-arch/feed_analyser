"""Topic discovery tests (US4): deterministic sampling + parsing + report."""

from distil.discover import (build_prompt, parse_topics, render_report, run_discovery,
                             stratified_sample, stratum_of)


def test_stratum_key_reflects_provenance_links_and_text():
    assert stratum_of({"provenance": "repost", "links": ["u"], "tweet_text": "hi"}) == \
        "repost|links|text"
    assert stratum_of({"tweet_text": ""}) == "capture|nolinks|empty"


def test_stratified_sample_is_deterministic_and_covers_strata():
    rows = []
    for index in range(50):
        rows.append({"provenance": "repost", "links": ["u"], "tweet_text": f"text {index}"})
        rows.append({"provenance": "legacy", "tweet_text": ""})
    first = stratified_sample(rows, sample=10, seed=3)
    second = stratified_sample(rows, sample=10, seed=3)
    assert first == second
    assert len(first) == 10
    assert {stratum_of(r) for r in first} == {"repost|links|text", "legacy|nolinks|empty"}


def test_stratified_sample_caps_at_corpus_size():
    assert len(stratified_sample([{"tweet_text": "x"}] * 3, sample=10)) == 3


def test_build_prompt_includes_posts():
    prompt = build_prompt([{"tweet_text": "hello agents", "provenance": "repost"}])
    assert "hello agents" in prompt
    assert "8-12 topic buckets" in prompt


def test_parse_topics_handles_object_list_and_fences():
    assert parse_topics('{"topics": [{"id": "agents", "description": "d"}]}') == [
        {"id": "agents", "description": "d"}]
    assert parse_topics('```json\n["agents", "llm"]\n```') == [
        {"id": "agents", "description": ""}, {"id": "llm", "description": ""}]


def test_render_report_lists_candidates_and_strata():
    sample = [{"tweet_text": "t", "provenance": "repost", "links": ["u"]}]
    report = render_report([{"id": "agents", "description": "d"}], sample, "model-x", 0.001)
    assert "agents" in report
    assert "owner review" in report
    assert "repost|links|text: 1" in report


class _FakeChatLLM:
    def __init__(self, content):
        self.content = content
        self.prompts = []

    def chat(self, prompt, system=None, json_mode=True):
        self.prompts.append(prompt)
        return {"content": self.content, "usage": {"cost": 0.0002}, "model": "model-x"}


def test_run_discovery_parses_topics_and_builds_report():
    rows = [{"provenance": "repost", "links": ["u"], "tweet_text": f"post {i}"} for i in range(5)]
    llm = _FakeChatLLM('{"topics": [{"id": "agents", "description": "d"}, '
                       '{"id": "llm", "description": "d"}]}')
    result = run_discovery(rows, llm, sample=5, seed=0)
    assert [t["id"] for t in result["topics"]] == ["agents", "llm"]
    assert result["cost"] == 0.0002
    assert "# Topic discovery report" in result["report"]
