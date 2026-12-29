"""A year written as "in 2026" / "for 2026" is not a course code.

query_has_code_pattern() must not count "in <year>" / "for <year>" as a
course-code-shaped token: the preposition's letters satisfy the
letters-then-digits shape, so they belong in rag/rejection.py's exclusion
word list. The format of the rejection reason stays as it is.
"""

from __future__ import annotations

from rag.rejection import (
    CalibratedRejectionGate,
    RejectionFeatures,
    build_gate_fn,
    query_has_code_pattern,
)


# === "in <year>" is not a course code ===


def test_in_year_is_not_a_course_code() -> None:
    assert not query_has_code_pattern("in 2026")
    assert not query_has_code_pattern("Which AI courses are offered in 2026?")
    assert not query_has_code_pattern("machine learning electives IN 2026")


def test_in_year_upper_and_mixed_case() -> None:
    assert not query_has_code_pattern("IN 2026")
    assert not query_has_code_pattern("In 2026")
    assert not query_has_code_pattern("electives In 2026 schedule")
    # no space between preposition and year still excluded
    assert not query_has_code_pattern("in2026 electives")


# === "for <year>" is not a course code ===


def test_for_year_is_not_a_course_code() -> None:
    assert not query_has_code_pattern("for 2026")
    assert not query_has_code_pattern("best data science courses for 2026")
    assert not query_has_code_pattern("For 2026, what should a new student take?")


def test_for_year_upper_and_mixed_case() -> None:
    assert not query_has_code_pattern("FOR 2026")
    assert not query_has_code_pattern("For 2026")
    assert not query_has_code_pattern("course list FOR 2025")


# === the gate must not read a year query as a code-pattern miss ===


def test_gate_does_not_count_a_year_query_as_code_miss() -> None:
    gate_fn = build_gate_fn(
        query="NLP courses offered in 2026", bm25_top=5.0, vec_top=0.6
    )
    _reject, reason = gate_fn([0.5])
    assert "code_miss=False" in reason
    expected = CalibratedRejectionGate().probability(
        RejectionFeatures(
            max_sigmoid=0.5,
            bm25_top=5.0,
            vec_top=0.6,
            code_pattern_miss=False,
            cjk_dominant=False,
        )
    )
    assert abs(gate_fn.last_p - expected) < 1e-12


def test_gate_does_not_count_for_year_query_as_code_miss() -> None:
    gate_fn = build_gate_fn(
        query="best courses for 2026", bm25_top=5.0, vec_top=0.6
    )
    _reject, reason = gate_fn([0.5])
    assert "code_miss=False" in reason


def test_gate_still_counts_a_real_code_query_as_code_miss() -> None:
    gate_fn = build_gate_fn(query="CS 0001", bm25_top=0.4, vec_top=0.35)
    reject, reason = gate_fn([0.01, 0.005, 0.002])
    assert reject is True
    assert "code_miss=True" in reason


# === real course codes next to a year still count ===


def test_course_codes_next_to_a_year_still_count() -> None:
    assert query_has_code_pattern("Fall 2026: CS 9999?")
    assert query_has_code_pattern("CS 5800 in 2026")
    assert query_has_code_pattern("is CS 9999 offered for 2026")
    assert query_has_code_pattern("cs5800 for 2026")
    assert query_has_code_pattern("DS 2000")
    assert query_has_code_pattern("CS 2500 in 2026")


# === the pre-existing calendar exclusions keep working ===


def test_calendar_words_still_excluded() -> None:
    assert not query_has_code_pattern("best courses for fall 2025")
    assert not query_has_code_pattern("fall 2026 schedule")
    assert not query_has_code_pattern("electives offered since 2024")


def test_exclusion_set_contents() -> None:
    from rag.rejection import _NOT_DEPT_WORDS

    assert {"in", "for"} <= _NOT_DEPT_WORDS
    # the pre-existing calendar words survive untouched
    assert {
        "fall", "spring", "summer", "winter", "autumn", "term", "year", "since",
    } <= _NOT_DEPT_WORDS
    # department-looking words must NOT be excluded
    assert "cs" not in _NOT_DEPT_WORDS
    assert "ds" not in _NOT_DEPT_WORDS
    assert all(w == w.lower() for w in _NOT_DEPT_WORDS)


# === the rejection reason keeps its format ===


def test_reason_format_unchanged() -> None:
    f = RejectionFeatures(
        max_sigmoid=0.25,
        bm25_top=3.5,
        vec_top=0.375,
        code_pattern_miss=True,
        cjk_dominant=False,
    )
    reject, p, reason = CalibratedRejectionGate().decide(f)
    assert reject is True
    assert reason == (
        f"calibrated_gate p_answerable={p:.3f} < 0.4 "
        "(max_sigmoid=0.2500, bm25_top=3.50, vec_top=0.375, "
        "code_miss=True, cjk=False)"
    )
