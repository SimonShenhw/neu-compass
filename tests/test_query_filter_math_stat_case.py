"""Backlog N18 tests: lowercase "math" and "stat" are not program prefixes.

The user's rule: only the ALL-CAPS spellings MATH and STAT name the
Mathematics / Statistics programs. Lowercase or title-case "math"/"stat" are
ordinary English words, so they must not become a `primary_code LIKE 'MATH %'`
hard filter that hides every other course. Every other prefix keeps today's
case-insensitive matching.

中文:backlog N18 测试 —— 小写的 "math"/"stat" 不算专业前缀,只有全大写
的 MATH / STAT 才代表数学 / 统计专业;其余前缀的大小写不敏感匹配保持不变。

A /chat route case runs through `eval.route_eval.run_eval` with inline case
dicts (the packaged eval/route_cases_v1.json stays untouched).
"""

from __future__ import annotations

import pytest

from llm.query_filter_extractor import (
    AMBIGUOUS_PREFIXES,
    KNOWN_PROGRAM_PREFIXES,
    extract_filters_adaptive,
    extract_filters_regex,
)


# === Lowercase / title-case math and stat are ordinary words ===


@pytest.mark.parametrize(
    "query",
    [
        "any good math courses for machine learning?",
        "math heavy electives",
        "我想找 math 相关的课",
        "我是math专业的",
        "Math 2310 refresher",
    ],
)
def test_lowercase_math_is_not_a_program_prefix(query: str) -> None:
    result = extract_filters_regex(query)
    assert result.program_prefix is None, query
    assert result.is_empty(), query
    assert result.sanitized_query == query, query


@pytest.mark.parametrize(
    "query",
    [
        "any stat courses on probability?",
        "need a stat refresher before inference",
        "stat 课程推荐",
        "Stat 课程推荐",
    ],
)
def test_lowercase_stat_is_not_a_program_prefix(query: str) -> None:
    result = extract_filters_regex(query)
    assert result.program_prefix is None, query
    assert result.is_empty(), query
    assert result.sanitized_query == query, query


@pytest.mark.parametrize(
    "query",
    ["Math courses for data science", "Stat courses for beginners"],
)
def test_title_case_math_and_stat_are_not_program_prefixes(query: str) -> None:
    assert extract_filters_regex(query).program_prefix is None, query


# === ALL-CAPS MATH / STAT still name the program ===


def test_all_caps_math_and_stat_are_still_program_prefixes() -> None:
    result = extract_filters_regex("MATH 专业第一学期推荐")
    assert result.program_prefix == "MATH"
    assert result.sanitized_query == "专业第一学期推荐"

    result = extract_filters_regex("what should a STAT student take first")
    assert result.program_prefix == "STAT"
    assert result.sanitized_query == "what should a student take first"


def test_all_caps_math_glued_to_chinese_still_matches() -> None:
    """`re.ASCII` keeps the word boundary alive next to CJK characters."""
    assert extract_filters_regex("我是MATH专业的").program_prefix == "MATH"


# === A lowercase math/stat must not mask a later genuine prefix ===


@pytest.mark.parametrize(
    "query,expected_prefix",
    [
        ("math courses for AAI students", "AAI"),
        ("stat electives for ds students", "DS"),
        ("math and info for CS majors", "CS"),
    ],
)
def test_lowercase_math_or_stat_does_not_hide_a_later_prefix(
    query: str, expected_prefix: str
) -> None:
    assert extract_filters_regex(query).program_prefix == expected_prefix, query


# === Every other prefix keeps today's case-insensitive matching ===


@pytest.mark.parametrize(
    "query,expected_prefix",
    [
        ("aai 课怎么样", "AAI"),
        ("cs electives on graphs", "CS"),
        ("aly 专业怎么选", "ALY"),
        ("eecs-style eece courses", "EECE"),
    ],
)
def test_other_prefixes_still_match_in_lowercase(
    query: str, expected_prefix: str
) -> None:
    assert extract_filters_regex(query).program_prefix == expected_prefix, query


def test_math_and_stat_stay_known_and_ambiguous() -> None:
    """The prefixes are still recognized (all-caps) and now join the
    English-word group that demands ALL-CAPS."""
    assert "MATH" in KNOWN_PROGRAM_PREFIXES
    assert "STAT" in KNOWN_PROGRAM_PREFIXES
    assert {"INFO", "IE", "MATH", "STAT"} <= AMBIGUOUS_PREFIXES


# === Adaptive path (/chat and /search call this with llm_fn=None) ===


@pytest.mark.parametrize(
    "query", ["any good math courses?", "stat courses on probability"]
)
def test_route_extraction_ignores_lowercase_math_and_stat(query: str) -> None:
    result = extract_filters_adaptive(query, llm_fn=None)
    assert result.program_prefix is None, query
    assert result.to_hard_filter() == {}, query


def test_lowercase_math_does_not_call_the_llm_without_a_program_keyword() -> None:
    calls = []

    def fake(query: str) -> dict:
        calls.append(query)
        return {"program_prefix": "MATH", "sanitized_query": query}

    result = extract_filters_adaptive("any good math courses?", llm_fn=fake)
    assert result.program_prefix is None
    assert calls == []


# === /chat route: lowercase math/stat must not narrow retrieval ===


def _case(case_id: str, query: str, must_include: list[str]) -> dict:
    return {
        "case_id": case_id,
        "category": "filters",
        "answer_kind": "good",
        "turns": [{
            "request": {"query": query},
            "stream": {"chunks": ["This is a synthetic topic match; verify the returned evidence."]},
            "expected": {
                "http_status": 200, "matched_via": "hybrid", "result_count": 10,
                "must_include": must_include, "notices": [], "error_type": None,
                "rescue_calls": 0,
            },
            "expected_generation": {"verdict": "pass", "required_signals": [], "forbidden_signals": []},
        }],
    }


def test_chat_route_does_not_narrow_lowercase_math_or_stat_to_a_prefix() -> None:
    """The synthetic world has CS, DS and AAI courses only: a STAT or MATH
    prefix filter would leave nothing, so these must go to plain hybrid."""
    from eval.route_eval import run_eval

    wanted = {
        "acceptance_stat_lowercase": ("stat courses on probability inference", ["neu-ds-9017", "neu-ds-9026"]),
        "acceptance_math_lowercase": ("math courses on graph algorithms shortest paths", ["neu-cs-9001"]),
    }
    report = run_eval([_case(case_id, query, ids) for case_id, (query, ids) in wanted.items()])
    assert [item["case_id"] for item in report["cases"]] == list(wanted)
    for item in report["cases"]:
        assert not item["errored"], item["case_id"]
        turn = item["turns"][0]
        assert turn["http_status"] == 200, item["case_id"]
        assert turn["matched_via"] == "hybrid", (item["case_id"], turn["matched_via"])
        assert set(wanted[item["case_id"]][1]) <= set(turn["result_ids"]), (item["case_id"], turn["result_ids"])
