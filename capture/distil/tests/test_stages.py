"""Routing-predicate + stage-selection tests (US3)."""

from distil.stages import matches_when, resolve_provider, select_rows


class FakeStage:
    def __init__(self, id, when=None, provider="jev"):
        self.id = id
        self.when = when
        self.provider = provider


def _noul(value):
    return {"kind": "noul", "value": value}


def _choice(value):
    return {"kind": "choice", "value": value}


def test_boolean_predicate_matches_coerced_probability():
    assert matches_when({"substance": _noul(0.9)}, {"substance": [True]})
    assert matches_when({"substance": _noul(1.0)}, {"substance": [True]})
    assert matches_when({"substance": _noul(0.1)}, {"substance": [False]})
    assert not matches_when({"substance": _noul(0.1)}, {"substance": [True]})


def test_boolean_predicate_accepts_raw_booleans():
    assert matches_when({"substance": {"value": True}}, {"substance": [True]})


def test_choice_predicate_selects_named_values():
    assert matches_when({"form": _choice("research")}, {"form": ["research", "resource"]})
    assert not matches_when({"form": _choice("news")}, {"form": ["research", "resource"]})


def test_multiple_clauses_are_anded():
    answers = {"form": _choice("research"), "domain": _choice("science")}
    assert matches_when(answers, {"form": ["research"], "domain": ["science"]})
    assert not matches_when(answers, {"form": ["research"], "domain": ["software"]})


def test_missing_answer_does_not_match():
    assert not matches_when({}, {"substance": [True]})


def test_absent_or_empty_predicate_matches_all():
    assert matches_when({}, None)
    assert matches_when({}, {})


def test_select_rows_routes_only_matching_rows():
    rows = [{"tweet_url": "a"}, {"tweet_url": "b"}]
    answers = {"a": {"substance": _noul(0.9)}, "b": {"substance": _noul(0.1)}}
    stage = FakeStage("value", {"substance": [True]})
    assert [row["tweet_url"] for row in select_rows(rows, stage, answers)] == ["a"]


def test_overlapping_stages_each_select_their_subset():
    rows = [{"tweet_url": "a"}, {"tweet_url": "b"}, {"tweet_url": "c"}]
    answers = {"a": {"form": _choice("research")},
               "b": {"form": _choice("resource")},
               "c": {"form": _choice("news")}}
    research = FakeStage("refine-research", {"form": ["research"]})
    resources = FakeStage("refine-resource", {"form": ["resource"]})
    assert [r["tweet_url"] for r in select_rows(rows, research, answers)] == ["a"]
    assert [r["tweet_url"] for r in select_rows(rows, resources, answers)] == ["b"]


def test_resolve_provider_prefers_stage_id_then_provider_name():
    stage = FakeStage("value", None, "jev")
    assert resolve_provider(
        stage, {"value": "stage-provider", "jev": "name-provider"}) == "stage-provider"
    assert resolve_provider(stage, {"jev": "name-provider"}) == "name-provider"