"""N25: in chat, 基础 / 入门 count as course-selection ("foundational") intent
only when the same sentence asks about choosing courses.

中文（N25）：聊天里的「基础」「入门」，只有同一句里明确在问选课时才算选课意图；
「机器学习需要什么数学基础」这种不算。英文和其他信号（第一学期、第一年、刚入学）不变。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from api.routes.chat import _FOUNDATIONAL_INTENT_RE
from db.program_plan_repository import ProgramPlanRepository
from db.program_repository import ProgramRepository
from schemas.program import Program, ProgramRequiredCourse
from schemas.program_plan import ProgramPlan

ROOT = Path(__file__).resolve().parent.parent

COUNTS = [
    # The three onboarding phrasings tests/test_program_plan_contract.py pins.
    "CS 专业第一学期选什么课",
    "CS 有没有基础一点的课",
    "CS 入门课推荐",
    # 基础 / 入门 naming a course.
    "CS 基础课",
    "CS 想上基础一点的课",
    "有入门级的课吗",
    "基础类课程",
    # A choosing word anywhere in the same sentence, before or after.
    "CS 有哪些基础课",
    "基础课怎么选",
    "推荐几门入门的课",
    "有没有适合入门的",
    "我数学基础比较弱，有没有推荐的课",
    # Unchanged: English (even without a choosing word) and the other Chinese signals.
    "CS first semester",
    "first-year courses",
    "CS foundational courses",
    "what foundational math does machine learning need",
    "core course list",
    "recommended for new students",
    "第一个学期",
    "第一年怎么规划",
    "刚入学要注意什么",
]

NOT_COUNTS = [
    "机器学习需要什么数学基础",
    "CS 机器学习需要什么数学基础",
    "深度学习怎么入门",
    "学算法之前要打好什么基础",
    "这门课的基础要求高吗",
    # The choosing word is in another sentence.
    "机器学习需要什么数学基础？推荐一下复习资料",
    "数学基础要多好?\n有没有好的教材",
]


@pytest.mark.parametrize("query", COUNTS)
def test_counts_as_foundational_intent(query):
    assert _FOUNDATIONAL_INTENT_RE.search(query)


@pytest.mark.parametrize("query", NOT_COUNTS)
def test_does_not_count_as_foundational_intent(query):
    assert not _FOUNDATIONAL_INTENT_RE.search(query)


def _no_model(api_client):
    from api.dependencies import get_chat_stream_fn, get_hyde_rescue_fn  # noqa: PLC0415

    api_client.app.dependency_overrides[get_chat_stream_fn] = lambda: (lambda prompt: iter(["ok"]))
    api_client.app.dependency_overrides[get_hyde_rescue_fn] = lambda: None


def _meta(api_client, payload):
    response = api_client.post("/chat", json=payload)
    assert response.status_code == 200, response.text
    return json.loads(response.text.splitlines()[0])


def test_background_question_skips_the_legacy_first_semester_shortcut(api_client, empty_db):
    """A legacy-only family keeps its semester-1 shortcut for a course-selection
    ask; a background question goes to normal retrieval instead."""
    repo = ProgramRepository(empty_db)
    repo.add_program(Program(program_id="cs-ms", full_name="CS", prefix="CS"))
    repo.upsert_required_course(ProgramRequiredCourse(
        program_id="cs-ms", course_id="c-cs-5800", requirement_type="core", semester_recommended=1))
    _no_model(api_client)
    assert _meta(api_client, {"query": "CS 入门课推荐"})["matched_via"] == "program"
    assert _meta(api_client, {"query": "CS 机器学习需要什么数学基础"})["matched_via"] != "program"


def test_background_question_with_selected_program_gets_no_schedule_notice(api_client, empty_db):
    """Version-scoped rules stored: only a course-selection ask gets the
    program_schedule_unverified notice, also when the program comes from the selector."""
    ProgramRepository(empty_db).upsert_program(Program(program_id="cs-ms", full_name="CS seed", prefix="CS"))
    data = json.loads(
        (ROOT / "data/program_plan_seed/boston_2026_2027_core_fragments.json").read_text(encoding="utf-8")
    )[0]
    ProgramPlanRepository(empty_db).store(ProgramPlan.model_validate(data))
    _no_model(api_client)
    asked = _meta(api_client, {"query": "有没有基础一点的课", "program_id": "cs-ms"})
    assert asked["notices"] == ["program_schedule_unverified"]
    background = _meta(api_client, {"query": "机器学习需要什么数学基础", "program_id": "cs-ms"})
    assert "notices" not in background
