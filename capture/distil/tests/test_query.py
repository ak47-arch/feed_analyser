"""Composite-view + query tests (US6). Golden output on a fixture store."""

from distil.query import build_review_sheet, filter_records, format_record
from distil.store import composite_view


def _answer(kind, value, confidence=None, escalated=False, used="first_pass",
            first_pass=None):
    answer = {"kind": kind, "value": value, "escalated": escalated, "used": used}
    if confidence is not None:
        answer["confidence"] = confidence
    if first_pass is not None:
        answer["first_pass"] = first_pass
    return answer


def _record(url, stage, answers, profile="default", version=1):
    return {
        "url": url,
        "profile": {"id": profile, "version": version, "hash": "h"},
        "stage": stage,
        "questionset": "v1",
        "run_id": "r1",
        "answers": answers,
    }


def _coarse(url, form, domain, substance=1.0, profile="default"):
    return _record(url, "coarse", {
        "substance": _answer("noul", substance),
        "form": _answer("choice", form, confidence=0.9),
        "domain": _answer("choice", domain, confidence=0.9),
    }, profile=profile)


def _value(url, learning_value, profile="default"):
    return _record(url, "value", {
        "learning_value": _answer("score", learning_value, confidence=0.6),
    }, profile=profile)


URL1 = "https://x.com/a/status/1"
URL2 = "https://x.com/b/status/2"
URL3 = "https://x.com/c/status/3"
RECORDS = [
    _coarse(URL1, "research", "science"),
    _value(URL1, 3.0),
    _coarse(URL2, "release", "software"),
    _value(URL2, 1.0),
    _coarse(URL3, "research", "science", substance=0.1),
]


# --- composite view --------------------------------------------------------

def test_composite_view_merges_answers_across_stages():
    view = {entry["url"]: entry for entry in composite_view(RECORDS)}
    assert set(view[URL1]["answers"]) == {"substance", "form", "domain", "learning_value"}
    assert view[URL1]["stages"] == ["coarse", "value"]


def test_composite_view_latest_answer_replaces_earlier():
    earlier = _coarse(URL1, "research", "science")
    later = _record(URL1, "coarse", {"form": _answer("choice", "opinion", confidence=0.8)})
    entry = composite_view([earlier, later])[0]
    assert entry["answers"]["form"]["value"] == "opinion"
    assert entry["answers"]["domain"]["value"] == "science"  # untouched question survives


# --- filters ---------------------------------------------------------------

def test_filter_by_form_and_domain():
    matches = filter_records(RECORDS, filters={"form": "research", "domain": "science"})
    assert [r["url"] for r in matches] == [URL1, URL3]


def test_filter_choice_accepts_dashes_or_underscores():
    dashed = filter_records(RECORDS, filters={"domain": "ai-agents"})
    underscored = filter_records(RECORDS, filters={"domain": "ai_agents"})
    assert dashed == underscored


def test_min_learning_value_filters_and_sort():
    matches = filter_records(RECORDS, min_learning_value=2.0, sort="learning_value")
    assert [r["url"] for r in matches] == [URL1]


def test_filter_by_profile_and_stage():
    alpha = _coarse(URL1, "research", "science", profile="alpha")
    default_only = filter_records(RECORDS + [alpha], profile="default")
    assert URL1 in [r["url"] for r in default_only]
    assert len(default_only) == len(composite_view(RECORDS))
    coarse_only = filter_records(RECORDS, stage="coarse")
    assert all("learning_value" not in entry["answers"] for entry in coarse_only)


def test_no_match_returns_empty():
    assert filter_records(RECORDS, filters={"form": "nonexistent"}) == []


def test_format_record_golden_output():
    entry = composite_view([_coarse(URL1, "research", "science")])[0]
    assert format_record(entry) == (
        f"{URL1}\n"
        "  substance: 1.00 @coarse\n"
        "  form: research (conf 0.90) @coarse\n"
        "  domain: science (conf 0.90) @coarse"
    )


def test_escalated_answer_is_marked_in_output():
    record = _record(URL1, "coarse", {
        "form": _answer("choice", "research", confidence=0.9, escalated=True,
                        used="escalated",
                        first_pass=_answer("choice", "opinion", confidence=0.4)),
    })
    assert "*escalated" in format_record(composite_view([record])[0])


# --- review sheet ----------------------------------------------------------

def test_review_sheet_is_fixed_seed_and_shows_owner_column():
    rows_by_url = {URL1: {"tweet_text": "source post text"}}
    sheet = build_review_sheet(RECORDS, rows_by_url, sample=2, seed=7)
    assert build_review_sheet(RECORDS, rows_by_url, sample=2, seed=7) == sheet
    assert "owner: [ ] agree  [ ] disagree" in sheet
    assert "seed=7" in sheet
    assert sheet.count("## ") == 2
    assert "learning_value" in sheet  # composite view: value-stage labels rendered