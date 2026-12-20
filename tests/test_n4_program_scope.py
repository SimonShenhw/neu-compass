"""The fixed corpus must be usable on the baseline, before any N4 product change."""

import pytest

from eval.n4_program_scope import _validate_cases, load_cases, run_eval
from llm.query_filter_extractor import KNOWN_PROGRAM_PREFIXES


def test_fixed_cases_cover_the_scope_contract():
    cases = load_cases()["cases"]
    assert len({c["case_id"] for c in cases}) == len(cases)
    assert {c["rule"] for c in cases} == {1, 2, 3, 4, 5}
    assert len({(c["query"], c["selected_program"]) for c in cases}) == len(cases)
    for lang in ("zh", "en"):
        names = [c for c in cases if c["category"] == "full_name" and c["lang"] == lang]
        assert {c["expected"][0]["prefixes"][0] for c in names} == KNOWN_PROGRAM_PREFIXES
    short = [c for c in cases if c["category"] == "short_name"]
    assert {c["expected"][0]["program"] for c in short} == {"AAI", "CS", "DS", "INFO"}
    unclear = [c for c in cases if c["category"] == "unclear"]
    assert len(unclear) >= 6
    assert all(c["status"] == "fixed" and c["expected"] == [{"action": "search"}] for c in unclear)
    assert {c["selected_program"] for c in cases if c["query"] == "DS 第一学期选什么？"} == {None, "CS", "DS"}


def test_duplicate_id_rejected_even_with_distinct_questions():
    cases = load_cases()["cases"]
    cases[1]["case_id"] = cases[0]["case_id"]
    with pytest.raises(ValueError, match="duplicate case_id"):
        _validate_cases(cases)


@pytest.mark.parametrize("change", [
    {"query": " "},
    {"selected_program": "IE"},
    {"rule": True},
    {"status": "规则没定"},
    {"expected": [{"action": "search", "prefixes": ["DS"]}]},
    {"expected": [{"action": "plan", "program": "BINF"}]},
    {"expected": [{"action": "filter", "prefixes": ["DS", "DS"]}]},
    {"expected": [{"action": "clarify", "candidates": ["program:CS"]}]},
    {"expected": [{"action": "clarify", "candidates": ["program:CS", "program:CS"]}]},
])
def test_invalid_scope_rejected(change):
    cases = load_cases()["cases"]
    cases[0].update(change)
    with pytest.raises(ValueError):
        _validate_cases(cases)


def test_offline_accounting_keeps_undecided_cases_out_of_scores():
    report = run_eval()
    rows = report["cases"]
    assert len(rows) == len(load_cases()["cases"])
    assert sum(report["total"].values()) == len(rows)
    for rule, group in report["by_rule"].items():
        actual = [row["verdict"] for row in rows if row["rule"] == int(rule)]
        assert group == {key: actual.count(key) for key in report["total"]}
    for row in rows:
        assert (row["verdict"] == "undecided") == (row["status"] == "规则没定")
        if row["chat"]["stage"] == "conflict":
            assert row["chat"]["prefix"] is None
        if row["chat"]["stage"] == "hybrid":
            assert row["chat"]["prefix"] == row["search"]["prefix"]
