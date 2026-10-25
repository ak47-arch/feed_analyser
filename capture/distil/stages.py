"""Stage-runner helpers: declarative routing over prior answers.

A stage declares a ``when`` predicate over answers produced by earlier stages
(e.g. ``{substance: [true]}``). Predicates are plain data — no expression
language, no eval. A stage with no ``when`` runs over every row.
"""

from __future__ import annotations


def answer_value(answer):
    """Extract the comparable value from a canonical answer (or a bare value)."""
    if isinstance(answer, dict):
        return answer.get("value")
    return answer


def _matches_value(value, expected) -> bool:
    for want in expected:
        if isinstance(want, bool):
            if isinstance(value, bool):
                if value is want:
                    return True
            elif isinstance(value, (int, float)) and (value >= 0.5) is want:
                return True
        elif value == want:
            return True
    return False


def matches_when(answers, when) -> bool:
    """True if ``answers`` satisfies every clause of the stage predicate.

    ``answers`` is one row's ``{qid: answer}`` map from the composite view;
    ``when`` maps ``qid -> [allowed values]``. An empty/absent predicate
    matches everything.
    """
    if not when:
        return True
    for qid, expected in when.items():
        if not _matches_value(answer_value(answers.get(qid)), expected):
            return False
    return True


def select_rows(rows, stage, answers_by_url) -> list[dict]:
    """Rows whose prior answers satisfy the stage predicate, order preserved."""
    return [
        row for row in rows
        if matches_when(answers_by_url.get(row.get("tweet_url", ""), {}), stage.when)
    ]


def resolve_provider(stage, providers):
    """Provider instance for a stage: stage-id override, else provider name."""
    if stage.id in providers:
        return providers[stage.id]
    return providers[stage.provider]