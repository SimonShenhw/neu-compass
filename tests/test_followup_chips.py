"""The web's generic follow-up buttons ("接着问" in web/src/features/search-answer/SearchConversation.tsx)
take the context tier and get the previous turn's courses back, in their order, with no
program selected, with a program selected (a legacy family or one with version-scoped rules) and with a plan
selected. The button texts are read from the web's source, so a text the back end does not take as a follow-up
fails here. A prerequisite question naming the first listed course resolves by code instead.

中文：新前端「接着问」中不带课号的按钮都要被认成追问：走上下文那一层，按原来的顺序拿回上一轮列出的课；不选项目、
选了项目（旧 seed 项目，或已有版本化规则的项目）、选了培养方案都一样。按钮的字从前端源码里读，前端改了字、
后台认不出来，这里就会失败。写明列表第一门课课号的先修问题按课号解析。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from db.program_repository import ProgramRepository
from rag.followup import is_followup_query
from schemas.program import Program, ProgramRequiredCourse
from tests.program_plan_support import align_plan
from tests.test_chat_plan_core import selection_data, stored

ROOT = Path(__file__).resolve().parent.parent
CONVERSATION = ROOT / "web" / "src" / "features" / "search-answer" / "SearchConversation.tsx"
STRING = r"'[^'\\\n]*'"


def _array(name: str) -> str | None:
    match = re.search(
        rf"export const {name} = \[(.*?)\](?: as const)?;",
        CONVERSATION.read_text(encoding="utf-8"),
        re.DOTALL,
    )
    return match.group(1) if match else None


def _chips(name: str) -> list[str]:
    body = _array(name)
    return [] if body is None else [text[1:-1] for text in re.findall(STRING, body)]


SINGLE = _chips("SINGLE_FOLLOWUPS")
MULTI = _chips("MULTI_FOLLOWUPS")
# The previous turn's courses, out of any sorted order, so a context tier that sorted them would show.
ONE = ["c-cs-5800"]
SEVERAL = ["c-ds-5220", "c-aai-6600", "c-cs-5800"]


@pytest.mark.parametrize("name", ["SINGLE_FOLLOWUPS", "MULTI_FOLLOWUPS"])
def test_the_buttons_are_read_whole_from_the_web_source(name):
    """Each array holds string literals only, so no button escapes the tests below."""
    body = _array(name)
    assert body is not None, f"{name} is not an array literal in {CONVERSATION.name}"
    assert _chips(name), f"{name} has no button"
    assert re.sub(STRING, "", body).strip(", \n") == "", f"{name} holds more than string literals"


@pytest.mark.parametrize("text", SINGLE + MULTI)
def test_every_generic_button_is_a_followup(text):
    assert is_followup_query(text) is True


@pytest.mark.parametrize(
    "query",
    [
        "这几门课怎么选？",
        "这两门课哪门更难？",
        "那几门课的作业多吗",
        "这三门有什么区别",
        "这五门课哪门最难",
        "那十门都要先修吗",
        "这些课都要考试吗？",
        "这些课程哪门适合零基础",
        "那些课都在 Boston 上吗",
        "这些课本身难吗",
    ],
)
def test_these_courses_point_back(query):
    assert is_followup_query(query) is True


@pytest.mark.parametrize(
    "query",
    [
        # A bare 哪门 asks a new question.
        "哪门课讲强化学习",
        "哪门最适合零基础？",
        "推荐几门基础课",
        "有哪几门机器学习的课",
        "这学期选哪几门课好",
        "第一门课选什么",
        "一共要修几门课",
        # 这些 alone is not about courses.
        "这些年 AI 方向的课变化大吗",
        # Nor is 这些课 inside a longer word.
        "哪些课讲这些课题：强化学习、计算机视觉？",
        "这些课外活动多吗",
        # Besides these: OTHER courses.
        "除了这些课，还有哪些数据库课？",
        "除了这几门，还有别的数据库课吗",
        "除这些课以外有没有讲强化学习的",
        "除去那几门课还剩哪些选修",
        "除开这几门，还有哪些推荐",
    ],
)
def test_which_or_how_many_courses_is_a_new_question(query):
    assert is_followup_query(query) is False


def _no_model(api_client):
    from api.dependencies import get_chat_stream_fn, get_hyde_rescue_fn  # noqa: PLC0415

    api_client.app.dependency_overrides[get_chat_stream_fn] = lambda: (lambda prompt: iter(["ok"]))
    api_client.app.dependency_overrides[get_hyde_rescue_fn] = lambda: None


def _meta(api_client, query, context, selection):
    # Shaped as the web sends it (SearchContext.tsx): ten results, the previous turn's courses as context.
    response = api_client.post(
        "/chat", json={"query": query, "k": 10, "context_course_ids": context, **selection}
    )
    assert response.status_code == 200, response.text
    return json.loads(response.text.splitlines()[0])


def _legacy_aai(conn):
    """AAI as production has it: no version-scoped rules, a seeded first semester."""
    repo = ProgramRepository(conn)
    repo.add_program(Program(program_id="aai-ms", full_name="AAI", prefix="AAI"))
    repo.upsert_required_course(
        ProgramRequiredCourse(
            program_id="aai-ms",
            course_id="c-aai-6600",
            requirement_type="core",
            semester_recommended=1,
        )
    )
    return {"program_id": "aai-ms"}


def _selection(conn, kind):
    if kind == "nothing selected":
        return {}
    if kind == "legacy program":
        return _legacy_aai(conn)
    plan = stored(conn, align_plan())
    if kind == "program with version-scoped rules":
        return {"program_id": plan.program_id}
    return {"program_id": plan.program_id, "plan": selection_data(plan)}


@pytest.mark.parametrize(
    "kind",
    ["nothing selected", "legacy program", "program with version-scoped rules", "plan selected"],
)
def test_every_generic_button_answers_about_the_previous_courses_in_their_order(api_client, empty_db, kind):
    selection = _selection(empty_db, kind)
    _no_model(api_client)
    for chips, context in ((SINGLE, ONE), (MULTI, SEVERAL)):
        assert chips
        for text in chips:
            meta = _meta(api_client, text, context, selection)
            assert meta["matched_via"] == "context", text
            assert [result["course_id"] for result in meta["results"]] == context, text


def test_named_prerequisite_question_resolves_only_the_first_listed_course(api_client):
    _no_model(api_client)
    history = [
        {"role": "user", "content": "推荐几门课"},
        {"role": "assistant", "content": "CS 5800、AAI 6600 和 DS 5220 都可以。"},
    ]
    meta = _meta(api_client, "DS 5220 的先修要求是什么？", SEVERAL, {"history": history})
    assert meta["matched_via"] == "alias"
    assert [result["course_id"] for result in meta["results"]] == ["c-ds-5220"]


def test_with_aai_selected_n25_and_qita_still_route_as_before(api_client, empty_db):
    """N25 (#77) with a selected legacy family and courses from the previous turn: a background question goes to
    normal retrieval and a course-selection ask to the program tier. #50: 其它 points at other courses."""
    selection = _legacy_aai(empty_db)
    _no_model(api_client)
    assert _meta(api_client, "机器学习需要什么数学基础", SEVERAL, selection)["matched_via"] not in (
        "program",
        "context",
    )
    assert _meta(api_client, "推荐几门基础课", SEVERAL, selection)["matched_via"] == "program"
    assert _meta(api_client, "有没有其它类似的课？", SEVERAL, selection)["matched_via"] != "context"
    assert _meta(api_client, "除了这些课，还有哪些数据库课？", SEVERAL, selection)["matched_via"] != "context"
