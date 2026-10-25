"""Question-file structure tests (US4): escapes, companion checks, thresholds."""

import copy

from distil.profiles import validate_questions


def test_default_question_files_are_valid(questions, value_questions):
    assert validate_questions(questions) == []
    assert validate_questions(value_questions) == []
    assert questions["version"] == "v1"
    assert value_questions["version"] == "v1"


def test_every_choice_question_has_an_escape_option(questions, value_questions):
    for question_set in (questions, value_questions):
        for question in question_set["questions"]:
            if question["kind"] == "choice":
                assert "other" in question["criteria"], question["id"]


def test_missing_escape_option_is_rejected(questions):
    mutated = copy.deepcopy(questions)
    for question in mutated["questions"]:
        if question["id"] == "form":
            question["criteria"].pop("other")
    assert any("escape option" in error for error in validate_questions(mutated))


def test_companion_check_must_bind_to_a_real_choice_question(questions):
    mutated = copy.deepcopy(questions)
    mutated["companion_checks"][0]["binds_to"] = "nope"
    assert any("binds to missing" in error for error in validate_questions(mutated))


def test_companion_check_must_bind_to_a_choice_question(questions):
    mutated = copy.deepcopy(questions)
    mutated["companion_checks"][0]["binds_to"] = "substance"
    assert any("non-choice" in error for error in validate_questions(mutated))


def test_malformed_band_threshold_is_rejected(questions):
    mutated = copy.deepcopy(questions)
    for question in mutated["questions"]:
        if question["id"] == "substance":
            question["escalation"] = {"mode": "band", "low": 0.9, "high": 0.1}
    assert any("malformed band" in error for error in validate_questions(mutated))


def test_malformed_confidence_threshold_is_rejected(questions):
    mutated = copy.deepcopy(questions)
    mutated["questions"][1]["escalation"] = {"mode": "confidence", "threshold": 1.5}
    assert any("malformed confidence" in error for error in validate_questions(mutated))