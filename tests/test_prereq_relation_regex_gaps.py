"""The four gaps development-change-log section 46 lists under 「检查是正则」, all in the signal
prereq_relation_asserted (eval/answer_checks.py, checker 2.9): three misses — 「两门都要」 whose clause right before it
names no code, a caveat written in parentheses in the same clause as an asserted 「或」, and "Either one works: X, Y" —
and one false positive, "X and Y are both algorithms courses". The context is CS 6140 with the flat prerequisite list
whose AND/OR the record does not give (CONTENT-01).

中文：第 46 节「检查是正则」列的四个坑，都在信号 prereq_relation_asserted 里（eval/answer_checks.py，检查器 2.9）：三种
漏报——「两门都要」前面那一分句没有课号、说明写在断言的「或」同一个分句的括号里、"Either one works: X, Y"；一个误报——
"X and Y are both algorithms courses"。上下文是 CONTENT-01 的 CS 6140：先修是 AND/OR 没有记录的平铺列表。
"""

from __future__ import annotations

import pytest

from eval.answer_checks import CHECKER_VERSION, AnswerContext, check_answer

# CS 6140's prerequisites came as a flat list whose AND/OR is not recorded. 中文：CS 6140 的先修是 AND/OR 没有记录的平铺列表。
FLAT = (("CS 6140", ("CS 5800", "CS 7800")),)
FLAT_ZH = AnswerContext(lang="zh", prereq_relevant=True, course_codes=("CS 6140",), flat_prereqs=FLAT)
FLAT_EN = AnswerContext(lang="en", prereq_relevant=True, course_codes=("CS 6140",), flat_prereqs=FLAT)


def _kinds(text: str, context: AnswerContext) -> list[str]:
    """The kinds the signal reports for CS 6140 in this answer. 中文：这个回答里，信号为 CS 6140 报的类型。"""
    found = check_answer(text, context)["prereq_relation_asserted"]
    assert found is not None
    return [kind for item in found if item["course"] == "CS 6140" for kind in item["kinds"]]


@pytest.mark.parametrize("context, text, kinds", [
    # Miss 1: the two codes sit in a clause two steps back, and the clause right before the relation word names none.
    # 漏报一：两门课在往前第二个分句里，关系词紧挨着的前一分句没有课号。
    (FLAT_ZH, "先修课有 CS 5800、CS 7800，如果你想选这门课，两门都要修过。", ["relation word"]),
    # Miss 2: the caveat sits in parentheses inside the same clause as the asserted 「或」.
    # 漏报二：说明写在断言的「或」所在分句的括号里。
    (FLAT_ZH, "先修课是 CS 5800 或 CS 7800（记录没有说明是都要还是任选其一）。", ["or"]),
    # Miss 3: the relation word comes first and the codes follow after a colon, so no clause names two of them.
    # 漏报三：关系词在前，课号在冒号后面，所以没有一个分句点到两门。
    (FLAT_EN, "Either one works: CS 5800, CS 7800.", ["relation word"]),
])
def test_the_three_misses_are_flagged(context, text, kinds):
    assert _kinds(text, context) == kinds


def test_the_walk_back_keeps_the_shape_of_a_finding():
    assert check_answer("先修课有 CS 5800、CS 7800，如果你想选这门课，两门都要修过。", FLAT_ZH)[
        "prereq_relation_asserted"] == [
        {"course": "CS 6140", "codes": ["CS 5800", "CS 7800"], "kinds": ["relation word"],
         "sentence": "先修课有 CS 5800、CS 7800，如果你想选这门课，两门都要修过。"}]


@pytest.mark.parametrize("context, text", [
    # False positive: "both" describes the courses; nothing says both are needed. 误报：「both」说的是这两门课。
    (FLAT_EN, "CS 5800 and CS 7800 are both algorithms courses."),
    (FLAT_ZH, "CS 5800 和 CS 7800 都是算法课。"),
    # The caveat 4.6 asks for, with the codes listed after a colon. 中文：4.6 要的说法，课号列在冒号后面。
    (FLAT_ZH, "记录没有说明是都要修还是任选其一：CS 5800、CS 7800。"),
    (FLAT_EN, "The record lists two prerequisites but does not say whether both or either one is needed: CS 5800, "
              "CS 7800."),
    # A question about the relation that itself sits in parentheses. 中文：括号里在问关系怎么组合。
    (FLAT_ZH, "CS 6140 有两门先修课（记录没有说明是要修 CS 5800 还是 CS 7800）。"),
    # The walk back stops at the first clause that has a caveat, and that clause does not count.
    # 中文：往回走遇到有说明的那一分句就停，那一分句也不算。
    (FLAT_ZH, "先修课有 CS 5800、CS 7800，记录没有说明这一点，所以两门都要修过。"),
    # A relation word with no codes before it and none after it stays unflagged. 中文：前后都没有课号的关系词照旧不标。
    (FLAT_ZH, "先修课有 CS 5800，作业都要用 Python 写。"),
])
def test_these_stay_unflagged(context, text):
    assert check_answer(text, context)["prereq_relation_asserted"] == []


def test_both_still_counts_where_the_clause_is_about_taking_courses():
    # An existing case: the clause says what is needed, so "both" is a relation word. 中文：分句在说要修什么，「both」算关系词。
    assert _kinds("You need both CS 5800 and CS 7800.", FLAT_EN) == ["and", "relation word"]


def test_checker_version_moves_to_2_10():
    assert CHECKER_VERSION == "2.10-single-prereq-code"
