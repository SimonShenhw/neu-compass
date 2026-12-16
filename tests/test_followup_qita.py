"""Tests for rag.followup: the 它 inside 其它 ("other") does not point at the
previous turn's course, while a real 它 (or another referent) in the same
query still makes it a follow-up. New cases live here, not in
tests/test_followup.py or the route eval's default case set."""

from __future__ import annotations

import pytest

from rag.followup import is_followup_query


@pytest.mark.parametrize("q", [
    "有没有其它类似的课？",
    "还有其它课推荐吗",
    "其它课有推荐的吗",
    "我想看看其它机器学习方向的课",
    "除了深度学习，其它方向有什么好课",
    # The other spelling never had a 它 in it; both now agree.
    "有没有其他类似的课？",
])
def test_qita_is_not_a_referent(q: str) -> None:
    assert is_followup_query(q) is False


@pytest.mark.parametrize("q", [
    "它和其它课比哪个更难？",
    "其它几门都看过了，它的考核方式是什么",
    "这门课和其它课比作业多吗",
    "其它课跟它们比怎么样",
])
def test_real_referent_next_to_qita_still_counts(q: str) -> None:
    assert is_followup_query(q) is True


def test_course_code_still_wins_over_qita() -> None:
    # Naming a course keeps it a fresh query, 其它 or not.
    assert is_followup_query("CS 5800 和其它课比怎么样") is False
