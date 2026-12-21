"""Fix 3 route regressions using the pre-fix fixtures and HTTP contract only.

中文：沿用修复前的内存库、假检索和假流，测试可直接放回旧快照。
"""

import pytest

from tests import test_n4_program_routes as n4
from tests import test_n4_review_b2_repro as prior

decision_client = n4.decision_client
world = n4.world
catalog = prior.catalog

# Single-course phrasings other than "X 是／是不是……必修" keep the whole-plan comparison (a possible extra
# version question). A clause fallback was tried and picked a completed, excluded or empty course set instead.
# 中文：不是「X 是不是必修」的单课说法照旧比整份方案，可能多问一次版本。试过退回按必修所在分句取课号，会取到
# 已修的、被排除的课，或者一门都取不到，所以不再放宽。


@pytest.mark.parametrize("route", n4.ROUTES)
def test_b1_completed_course_in_previous_clause_is_not_the_subject(catalog, route):
    """B1 control. 中文：前一分句的已修课不参与版本比较，也不进入单课命中。"""
    body = n4._post(catalog, route, {"query": "我修过 CS 5010，CS 5800 是必修吗", "program_id": "ds"})
    assert n4._codes(body) == ["CS 5800"]


@pytest.mark.parametrize("route", n4.ROUTES)
@pytest.mark.parametrize("query", [
    "除了 CS 5800 还有哪些必修课", "What other core courses besides CS 5800?",
    "除了 CS 5800 还有什么必修课？", "2026 年 DS 必修课有哪些？", "我修过核心课 CS 5010，还要修 CS 5800 吗",
    # Only an unresolved bare number: the whole plan, not an empty course set. 中文：只有查不到的裸数字。
    "5000 级的课是不是 DS 的必修",
])
def test_b1_remaining_requirements_still_compare_the_whole_plan(catalog, route, query):
    """B1 control. 中文：问其余必修时，共有课不能掩盖两份方案的差别。"""
    body = n4._post(catalog, route, {"query": query, "program_id": "ds"}, 409)
    assert body["result"] == "needs_confirmation"
    assert {c["plan"]["plan_id"] for c in body["candidates"]} == set(prior.DIRECTIONS)


@pytest.mark.parametrize("route", n4.ROUTES)
def test_b1_unresolved_bare_number_answers_from_the_whole_plan(world, route):
    """Round 4 guard. One plan, so no version question. 中文：只剩查不到的裸数字时按整份方案取课，不按空集合。"""
    n4._plan(world, "ds-only", code="DS 5220")
    body = n4._post(world, route, {"query": "5000 级的课是不是 DS 的必修", "program_id": "ds"})
    assert body["scope"]["action"] == "plan" and body["plan_context"]["plan_id"] == "ds-only"
    assert body["matched_via"] == "program"


@pytest.mark.parametrize("route", n4.ROUTES)
@pytest.mark.parametrize("page", [{}, {"program_id": "ds"}], ids=["question", "page"])
def test_b2_total_degree_credits_keep_the_program(world, route, page):
    """B2. Only one plan to isolate routing. 中文：只有一份方案时，项目毕业总学分仍须按 DS 答。"""
    n4._plan(world, "ds-only", code="DS 5220")
    body = n4._post(world, route, {"query": "DS 毕业一共算多少学分", **page})
    assert "scope" in body and body["scope"]["action"] == "plan"
    assert body["scope"]["program_id"] == "ds"
    assert body["plan_context"]["plan_id"] == "ds-only"
    assert not world.hybrid.calls


@pytest.mark.parametrize("route", n4.ROUTES)
def test_b2_catalog_hours_still_use_the_course_lookup(catalog, route):
    """B2 control. 中文：问课本身的学分数，项目有多个方向也只查该课。"""
    body = n4._post(catalog, route, {"query": "CS 5800 算几个学分", "program_id": "ds"})
    assert body["matched_via"] == "alias" and n4._codes(body) == ["CS 5800"]
    assert "scope" not in body and "plan_context" not in body
