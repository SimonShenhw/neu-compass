"""Direct scope checks, regression cases and offline comparison.

中文：直接测范围决策、额外反例和离线对齐，不依赖本地改前报告。
"""

import json
from collections import Counter
from time import perf_counter

import pytest

from eval.n4_program_scope import (
    BEFORE_LAYER,
    _action,
    _validate_cases,
    _verdict,
    load_cases,
    run_eval,
)
from schemas import program_names, program_scope
from schemas.program_names import KNOWN_PROGRAM_PREFIXES, PLAN_PROGRAMS, PROGRAM_NAMES
from schemas.program_scope import ScopeDecision, _normalized_query, named_pathway, resolve_scope
from scripts.eval_n4_program_scope import main


def test_fixed_cases_cover_the_scope_contract():
    cases = load_cases()["cases"]
    assert len(cases) == 80
    assert Counter(c["lang"] for c in cases) == {"zh": 51, "en": 29}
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


# Keep this oracle independent of the report projection.
# 中文：直接读决策字段，避免评测里的转换错误掩盖范围错误。
def _matches(decision, option):
    action = option["action"]
    prefixes = option.get("prefixes", [])
    return (
        decision.action == ("filter" if action == "exclude" else action)
        and sorted(decision.include) == (sorted(prefixes) if action == "filter" else [])
        and sorted(decision.exclude) == (sorted(prefixes) if action == "exclude" else [])
        and decision.program == option.get("program")
        and sorted(decision.candidates) == sorted(option.get("candidates", []))
    )


@pytest.mark.parametrize("case", load_cases()["cases"], ids=lambda case: case["case_id"])
def test_scope_corpus(case):
    decision = resolve_scope(case["query"], selected_program=case["selected_program"], lang=case["lang"])
    assert any(_matches(decision, option) for option in case["expected"]), decision
    assert decision.lang == case["lang"]
    assert decision.retrieval_query.strip()
    if decision.action == "clarify":
        conflict = case["case_id"] in {"n4_068", "n4_073"}
        assert decision.reason == ("program_conflict" if conflict else "program_ambiguous")
        assert 2 <= len(decision.candidates) <= 3
    else:
        assert decision.reason is None
    if case["category"] == "no_plan":
        assert decision.notices == ("no_plan_reference",)
        assert decision.missing_plan_for == decision.include[0]
    else:
        assert not decision.notices
        assert decision.missing_plan_for is None


def test_shared_legacy_objects():
    # Import the old entry points only in this compatibility test.
    # 中文：仅在兼容性测试里加载旧入口，纯函数与离线评测都不需要它们。
    from llm import query_filter_extractor
    from llm.prompts import chat_v4

    assert chat_v4._ANSWER_CODE_RE is program_names._ANSWER_CODE_RE
    assert chat_v4._ANY_CASE_SUBJECTS is program_names._ANY_CASE_SUBJECTS
    assert chat_v4._words_language("cs 5800 or 6140?") == "English"
    assert chat_v4._words_language("Fall 2026") == "English"
    assert chat_v4._words_language("DS5220 和 CS 5800") == "Chinese"
    assert chat_v4._words_language("cs 5800") is None
    assert query_filter_extractor.KNOWN_PROGRAM_PREFIXES is KNOWN_PROGRAM_PREFIXES
    assert query_filter_extractor.AMBIGUOUS_PREFIXES is program_names.AMBIGUOUS_PREFIXES


def test_table_names_are_unique_across_subjects_and_usable():
    assert len(PROGRAM_NAMES) == 12
    assert set(PLAN_PROGRAMS) == {"AAI", "CS", "DS", "INFO"}
    assert {"INFO", "IE", "MATH", "STAT"} == program_names.AMBIGUOUS_PREFIXES
    seen = {}
    for code, name in PROGRAM_NAMES.items():
        for alias in (code, name.zh, name.en, *name.variants, *name.marked, *name.degrees):
            assert seen.setdefault(alias.lower(), code) == code
            if alias in name.degrees:
                assert resolve_scope(f"{alias} 第一学期").program == code
            else:
                assert resolve_scope(f"{alias}系的课").include == (code,)


@pytest.mark.parametrize("code", [
    "CS 5800", "cs 5800", "DS5220", "CS-5800", "cs_5800", "ＣＳ　５８００", "CSYE 6200",
])
def test_course_reference_never_claims_a_program_or_provider(code):
    question = f"{code} 能算学分吗？"
    decision = resolve_scope(question, selected_program="INFO")
    assert (decision.action, decision.program, decision.intent) == ("plan", "INFO", "credit")
    assert not decision.include and not decision.course_focus
    assert decision.retrieval_query == question
    assert resolve_scope(f"只看 {code} 的课").action == "search"


@pytest.mark.parametrize("text", [
    "数学", "分析", "统计", "信息", "Applied AI", "AI courses", "机器学习的课",
    "想学计算机视觉", "只看 math courses", "Only show info courses", "XCS 的课",
    "How can I learn statistics in my first semester?", "只看人工智能",
])
def test_topics_and_unmarked_words_are_not_providers(text):
    assert resolve_scope(text).action == "search"


# Another program's name is not ours, even when one of our names sits inside it.
# 中文：别的项目名里包着本站名称，也不当成本站的项目或院系。
@pytest.mark.parametrize("text, page, expected", [
    ("地理信息系统专业第一学期选什么课", None, ("search", None, ())),
    ("地理信息系统专业第一学期选什么课", "DS", ("plan", "DS", ())),
    ("地理信息系统的课有哪些", None, ("search", None, ())),
    ("Geographic Information Systems courses", None, ("search", None, ())),
    ("What are the core courses of the Geographic Information Systems program?", None, ("search", None, ())),
    ("我本科是地理信息系统专业，DS 的核心课有哪些", None, ("plan", "DS", ())),
    # A refusal still covers what follows the name. 中文：前面的「不要」照样管到后面的 CS。
    ("不要地理信息系统和CS的课，想学数据库", None, ("search", None, ())),
    ("What are the core courses of the Business Analytics program?", None, ("search", None, ())),
    ("What does the Business Analytics department offer?", None, ("search", None, ())),
    ("What are the core courses of the Urban Analytics program?", None, ("search", None, ())),
    ("What are the core courses of the Cybersecurity Align program?", None, ("search", None, ())),
    # Unchanged: our own names, and longer names that really are ours.
    # 中文：对照，本站自己的名称和本来就归本站的长名照旧。
    ("管理信息系统专业第一学期选什么课", None, ("plan", "INFO", ())),
    ("信息系统的课有哪些", None, ("filter", None, ("INFO",))),
    ("What are the core courses of the Analytics program?", None, ("no_plan", None, ())),
    ("Applied Mathematics program core courses", None, ("no_plan", None, ())),
    ("What are the core courses of the CS Align program?", None, ("clarify", None, ())),
])
def test_longer_program_names_are_not_ours(text, page, expected):
    result = resolve_scope(text, selected_program=page)
    assert (result.action, result.program, result.include) == expected
    assert not result.background


@pytest.mark.parametrize("text, expected", [
    ("不要 CS 的课", ("CS",)),
    ("CS 的课我不要", ("CS",)),
    ("排除 CS 和 DS 的课", ("CS", "DS")),
    ("Exclude Data Science courses", ("DS",)),
    ("Do not show courses offered by CS", ("CS",)),
])
def test_explicit_negation_is_exclusion(text, expected):
    result = resolve_scope(text)
    assert result.action == "filter"
    assert not result.include and result.exclude == expected
    assert _action(result) == {"action": "exclude", "prefixes": list(expected)}


@pytest.mark.parametrize("text", [
    "不要只看 CS 的课", "别只看 CS 的课", "不只要 CS 的课", "不限于 CS 的课",
    "不确定要不要 CS 的课", "不一定要 CS 的课", "不排除 CS 的课", "拿不准要选 CS 的课",
    "not only CS", "Not only CS courses", "Don't show only CS courses",
    "Not only CS but also DS courses", "我不确定 CS 的课合不合适", "我不是不要 CS 的课",
    "Not necessarily CS courses", "Not sure if I want CS courses", "只看 DS 的课，不要 DS 的课",
])
def test_widening_or_unclear_negation_never_narrows(text):
    result = resolve_scope(text)
    assert result.action == "search"
    assert not result.include and not result.exclude
    assert result.retrieval_query == text


def test_filter_union_exclusion_and_retrieval_copy():
    result = resolve_scope("只看 CS 和 DS 开的课，不要 IE 的课，数据库 CS 5800")
    assert (result.action, result.include, result.exclude) == ("filter", ("CS", "DS"), ("IE",))
    assert result.retrieval_query == "数据库 CS 5800"
    assert resolve_scope("只看 DS 开的课").retrieval_query == "只看 DS 开的课"
    assert resolve_scope("CS 和 CS 和 CSYE 的课").include == ("CS", "CSYE")
    assert resolve_scope("我是 CS，想选 DS 的课").background == ("CS",)


def test_cross_department_credit_is_a_plan_with_focus():
    decision = resolve_scope("Which CS courses count toward my MSDS degree?")
    assert (decision.program, decision.course_focus, decision.intent) == ("DS", ("CS",), "credit")
    assert not decision.include and not decision.exclude
    assert resolve_scope("数据科学专业能选哪些课").intent == "eligibility"
    assert resolve_scope("DS 第一学期选什么").intent == "schedule"
    assert resolve_scope("What are the core courses for MSCS?").intent == "requirements"
    assert resolve_scope("计算机科学的毕业要求").intent == "requirements"
    assert resolve_scope("Does this align with MSDS degree requirements?").program == "DS"


@pytest.mark.parametrize("text, code", [
    ("IE 必修课有哪些？", "IE"),
    ("What are the core courses for BINF majors?", "BINF"),
    ("生物信息学有哪些必修课？不用给参考。", "BINF"),
    ("Which courses are required for IE? No suggestions please.", "IE"),
])
def test_no_plan_without_consent_stops_before_retrieval(text, code):
    result = resolve_scope(text)
    assert result.action == "no_plan"
    assert result.missing_plan_for == code and result.notices == ("no_plan_only",)
    assert not result.program and not result.include and not result.exclude


@pytest.mark.parametrize("query, remaining", [
    ("AI 专业第一学期选什么", ("CS", "DS", "INFO")),
    ("I'm in Align. Which degree requirements apply to me?", ("AAI", "DS", "INFO")),
    ("机器学习专业必修课有哪些？", ("AAI", "INFO")),
])
def test_other_program_replays_the_question_with_remaining_programs(query, remaining):
    more = resolve_scope(query, choices=["other_program"])
    assert more.action == "clarify"
    assert more.candidates == tuple(f"program:{code}" for code in remaining)
    for candidate in more.candidates:
        answer = resolve_scope(query, choices=["other_program", candidate])
        assert answer.action == "plan" and answer.program == candidate.split(":")[1]
        assert answer.retrieval_query == query and answer.intent == more.intent


def test_confirmations_keep_roles_and_do_not_require_a_version():
    question = "DS 第一学期选什么？"
    for code in ("CS", "DS"):
        answer = resolve_scope(question, selected_program="CS", choices=[f"program:{code}"])
        assert (answer.action, answer.program, answer.intent) == ("plan", code, "schedule")
    question = "我是 CS，不确定是普通 MSCS 还是 Align，必修课有哪些？"
    answer = resolve_scope(question, selected_program="CS", choices=["plan:CS-Align"])
    assert (answer.program, answer.pathway) == ("CS", "align")
    answer = resolve_scope("只看计算机那边开的课", selected_program="DS", choices=["department:CSYE"])
    assert answer.include == ("CSYE",) and answer.program is None


def test_invalid_selection_and_language_override():
    with pytest.raises(ValueError, match="unknown selected program"):
        resolve_scope("DS 第一学期", selected_program="IE")
    assert resolve_scope("AI 专业第一学期选什么").lang == "zh"
    assert resolve_scope("AI 专业第一学期选什么", lang="en").lang == "en"


def test_more_departments_do_not_cycle():
    query = "只看 AI 系开的课"
    choices = []
    seen = set()
    for _ in range(len(PROGRAM_NAMES)):
        result = resolve_scope(query, choices=choices)
        assert 2 <= len(result.candidates) <= 3
        page = {item for item in result.candidates if item != "other_department"}
        assert page.isdisjoint(seen)
        seen.update(page)
        if "other_department" not in result.candidates:
            break
        choices.append("other_department")
    assert seen == {f"department:{code}" for code in PROGRAM_NAMES}


@pytest.mark.parametrize("choices", [
    ["program:DS"], ["other_program", "program:AAI"], ["other_program", "other_program"],
    ["department:AAI"], ["program:AAI", "program:CS"],
])
def test_unoffered_or_stale_choices_are_rejected(choices):
    with pytest.raises(ValueError, match="not offered"):
        resolve_scope("AI 专业第一学期选什么", choices=choices)


def test_offline_accounting_keeps_undecided_cases_out_of_scores():
    report = run_eval()
    rows = report["cases"]
    assert report["layer"] == "scope_decision"
    assert len(rows) == len(load_cases()["cases"])
    assert sum(report["total"].values()) == len(rows)
    assert report["total"]["pass"] == 80
    for rule, group in report["by_rule"].items():
        actual = [row["verdict"] for row in rows if row["rule"] == int(rule)]
        assert group == {key: actual.count(key) for key in report["total"]}
    for lang, group in report["by_language"].items():
        assert sum(group.values()) == sum(row["lang"] == lang for row in rows)
    for row in rows:
        assert (row["verdict"] == "undecided") == (row["status"] == "规则没定")
    assert _verdict({"status": "规则没定"}, {"action": "search"}) == "undecided"


def test_grader_compares_complete_alternatives_without_losing_duplicate_ids():
    case = {"status": "fixed", "expected": [
        {"action": "filter", "prefixes": ["CS", "DS"]},
        {"action": "clarify", "candidates": ["program:DS", "program:INFO"]},
    ]}
    assert _verdict(case, _action(ScopeDecision("filter", include=("DS", "CS")))) == "pass"
    for wrong in (
        ScopeDecision("filter", include=("CS",)),
        ScopeDecision("filter", include=("CS", "DS", "DS")),
        ScopeDecision("filter", include=("CS", "DS"), exclude=("IE",)),
        ScopeDecision("clarify", candidates=("program:DS", "program:INFO", "program:DS")),
        ScopeDecision("clarify", candidates=("program:DS", "program:CS")),
    ):
        assert _verdict(case, _action(wrong)) == "fail"


def _synthetic_baseline():
    # Reorder the rows and create one lookup and one miss, independent of this machine.
    # 中文：合成一条未判和一条错判，倒序放置，确保按编号对齐。
    before = load_cases()
    before["layer"] = BEFORE_LAYER
    for row in before["cases"]:
        row["verdict"] = {"n4_001": "fail", "n4_071": "unverified"}.get(row["case_id"], "pass")
    before["cases"].reverse()

    def counts(rows):
        values = Counter(row["verdict"] for row in rows)
        return {key: values[key] for key in ("pass", "fail", "unverified", "undecided")}

    before["total"] = counts(before["cases"])
    before["by_rule"] = {
        str(i): counts(row for row in before["cases"] if row["rule"] == i) for i in range(1, 6)
    }
    return before


@pytest.mark.parametrize("field, value", [
    ("case_id", "n4_001"), ("query", "DS"), ("selected_program", "CS"),
    ("expected", [{"action": "search"}]), ("verdict", "unknown"),
])
def test_baseline_mismatch_is_not_scored(field, value):
    before = _synthetic_baseline()
    before["cases"][0][field] = value
    with pytest.raises(ValueError, match="baseline"):
        run_eval(before)


def test_baseline_requires_complete_matching_counts_and_layer():
    before = _synthetic_baseline()
    with pytest.raises(ValueError, match="layer|contract"):
        run_eval({**before, "layer": "scope_decision"})
    with pytest.raises(ValueError, match="missing"):
        run_eval({**before, "cases": before["cases"][:-1]})
    with pytest.raises(ValueError, match="counts"):
        run_eval({**before, "total": {}})


def test_cli_matches_by_id_and_never_overwrites_reports(tmp_path):
    source = tmp_path / "before.json"
    original = json.dumps(_synthetic_baseline(), ensure_ascii=False)
    source.write_text(original, encoding="utf-8")
    directory = tmp_path / "reports"
    args = ["--before", str(source), "--out-dir", str(directory)]
    assert main(args) == 0
    output = directory / "n4_program_scope_after.json"
    written = output.read_text(encoding="utf-8")
    report = json.loads(written)
    assert report["transitions"] == {"pass->pass": 78, "fail->pass": 1, "unverified->pass": 1}
    rows = {row["case_id"]: row for row in report["cases"]}
    assert rows["n4_001"]["before_verdict"] == "fail"
    assert rows["n4_071"]["transition"] == "unverified->pass"
    assert rows["n4_057"]["notices"] == ["no_plan_reference"]
    assert rows["n4_068"]["reason"] == "program_conflict"
    with pytest.raises(SystemExit):
        main(args)
    assert source.read_text(encoding="utf-8") == original
    assert output.read_text(encoding="utf-8") == written


def test_a_question_that_grows_when_normalized_is_cut_before_the_patterns():
    """U+FDFA becomes 18 characters under NFKC: 500 of them stopped the whole process for a second.
    中文：这个字归一化以后一个变 18 个，500 个字能让整个进程停一秒。"""
    question = "CS Align 第一学期修什么？"
    assert named_pathway(question, "CS") == ("CS", "align")
    grown = question + "\ufdfa" * (500 - len(question))
    assert named_pathway(grown, "CS") == ("CS", "align")
    assert len(_normalized_query(grown)) <= 1_000
    # One that nearly doubles is still read to its end. 中文：长了将近一倍的，结尾也还读得到。
    listed = "⑴" * 210 + "课" * (290 - len(question)) + question
    assert len(listed) == 500 and len(_normalized_query(listed)) == 920
    assert named_pathway(listed, "CS") == ("CS", "align")
    # A real question at the 500-character limit keeps every character, "…" included. 中文：真的长问题一个字都不少。
    real = ("这门课难不难…" * 80)[:500]
    assert _normalized_query(real) == real.replace("…", "...")


@pytest.mark.parametrize("question", [
    pytest.param("INFO Bridge 要上哪些课？" + "\ufdfa" * 480, id="characters that grow"),
    pytest.param("课" + "\n" * 160 + "bridge", id="line breaks before the pathway"),
    pytest.param("bridge" + "\n \r\n" * 100 + "课", id="line breaks after it"),
    pytest.param("必修。connect。" + "我是否" * 152 + "\ufdfa" * 33, id="doubts without a connect"),
    pytest.param("必修。connect" + "我是否" * 152 + "\ufdfa" * 33, id="doubts after the connect"),
])
def test_no_question_takes_far_longer_than_a_plain_one_as_long(question):
    """One process answers everybody, so a question that is slow to read stops the site: the line breaks took 1 s, and
    240 of them 5 s. 中文：所有人用同一个进程，一句读得慢的问句会让全站停住：这串换行要 1 秒，240 个要 5 秒。"""
    def fastest(text):
        times = []
        for _ in range(3):
            start = perf_counter()
            for program in (None, "INFO"):
                resolve_scope(text, selected_program=program)
                named_pathway(text, program)
            times.append(perf_counter() - start)
        return min(times)
    assert len(question) <= 500
    # The slowest of these now takes 25 times as long, before the fixes 200 times and more. 中文：现在最慢 25 倍，以前 200 倍起。
    assert fastest(question) < 60 * fastest("这门课难不难，" * 71)


@pytest.mark.parametrize("breaks", ["\n", "\r\n", "\n\n\n", " \n \u3000\n "])
def test_several_line_breaks_say_what_one_does(breaks):
    assert _normalized_query(f"CS Align{breaks}第一学期修什么？") == "CS Align\n第一学期修什么?"


@pytest.mark.parametrize("question, doubted", [
    ("我是不是 connect", True), ("必修。不知道我是否要读 connect，谢谢", True), ("connect 是不是我读的", False),
    ("我是不是要修 5 门？connect", False), ("connect，我是不是 Connect 的", True), ("CONNECT 代表 connect 吗", True),
])
def test_a_doubt_counts_when_a_connect_follows_it_in_its_clause(question, doubted):
    assert program_scope._connect_doubted(question) is doubted
