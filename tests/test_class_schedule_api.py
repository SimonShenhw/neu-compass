"""The class schedule in the API's answers: a course page, a program's plans and a draft check say what is on it, and
without a usable file they answer as before. Synthetic courses, plan and schedule.

中文：接口回答里的课表：课程页、方案页和草案核对说课表上有什么；没有能用的文件时和原来一样回答。课程、方案、课表都是编的。"""

from __future__ import annotations

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from api.dependencies import get_class_schedule
from config import settings
from db.program_plan_repository import ProgramPlanRepository, content_hash
from db.program_repository import ProgramRepository
from rag import class_schedule as reading
from schemas.class_schedule import ClassSchedule
from schemas.program import Program
from schemas.program_plan import CourseRange, RequirementNode
from tests.conftest import build_test_app
from tests.program_plan_support import plans

CLASS = {"campus": "Boston", "mode": "in_person"}
FALL, SUMMER = {"season": "fall", "year": 2026}, {"season": "summer", "year": 2026}
SCHEDULE = {
    "format": 1, "source_url": "https://example.edu/classes", "checked_on": "2026-12-20", "past_terms": [FALL, SUMMER],
    "term_codes": ["202650", "202710", "202730"],
    "term": {"season": "spring", "year": 2027, "code": "202730", "starts_on": "2027-01-13", "ends_on": "2027-05-02"},
    "courses": {
        "CS 5800": {"title": "Algorithms", "credits": 4, "arranged": 1, "sections": [
            {**CLASS, "title": "Algorithms", "count": 2,
             "meetings": [{"days": "MR", "begin": "11:45", "end": "13:25"}]},
            {"campus": "Online", "mode": "online", "title": "Algorithms for Data"},
            {"campus": "Seattle, WA", "mode": "hybrid", "count": 3}],
            "past": [{**FALL, "places": ["boston", "online"]}, {**SUMMER, "places": ["online"]}]},
        "CS 5010": {"credits": 4, "past": [{**SUMMER, "places": ["elsewhere"]}]},
        "CS 5002": {"credits": 4, "sections": [CLASS]},  # Excluded by the plan. 中文：方案排除的。
        "CS 5801": {"credits": 0, "sections": [CLASS]},  # A recitation. 中文：0 学分的讨论课。
        "CS 5850": {"credits": 4, "arranged": 2},  # One by one only. 中文：只有单独安排的。
        "CS 5860": {"credits": 4, "past": [{**FALL, "places": ["boston"]}]},  # Not this term. 中文：这学期没有。
        "CS 5870": {"sections": [CLASS]},  # Credits vary. 中文：学分不固定。
        "CS 6140": {"credits": 4, "sections": [CLASS]},  # Outside the range. 中文：不在编号范围里。
        "DS 3000": {"credits": 4, "sections": [CLASS]},  # Undergraduate. 中文：本科课。
        "DS 4999": {"credits": 4, "sections": [CLASS]},
        "DS 5000": {"credits": 4, "sections": [CLASS]},
        "DS 5230A": {"credits": 4, "sections": [{**CLASS, "campus": "Online"}]},
        "EECE 5644": {"credits": 4, "sections": [CLASS]},  # Another subject. 中文：别的科目。
    }}
OPEN = ["CS 5800", "CS 5870", "DS 5000", "DS 5230A"]


def select(**fields) -> RequirementNode:
    return RequirementNode(kind="select", label="Synthetic pool", min_courses=1, **fields)


PLAN = plans()[0].model_copy(update={"requirements": RequirementNode(kind="all_of", label="Synthetic plan", children=[
    RequirementNode(kind="course", label="Core", course_code="CS 5010"),
    RequirementNode(kind="any_of", label="Either", children=[
        RequirementNode(kind="course", label="Nowhere on the schedule", course_code="CS 7999"),
        select(subject_codes=["DS"], course_codes=["AAI 6600"],
               course_ranges=[CourseRange(start="CS 5000", end="CS 5999")], excluded_course_codes=["CS 5002"])]),
])})
COURSE, PROGRAM = "/course/c-cs-5800", f"/programs/{PLAN.program_id}"
DRAFT = f"{PROGRAM}/plans/{PLAN.plan_id}/draft"
NO_CLASS = {"title": None, "boston": 0, "online": 0, "elsewhere": 0, "arranged": 0, "last": None, "coop": False}


@pytest.fixture()
def path(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "class_schedule_path", tmp_path / "class_schedule.json")
    monkeypatch.setattr(reading, "boston_today", lambda: date(2027, 5, 2))
    return tmp_path / "class_schedule.json"


@pytest.fixture()
def client(empty_db, path):
    app = build_test_app(empty_db)
    for program_id, prefix in ((PLAN.program_id, "CS"), ("no-plans", "XX")):
        ProgramRepository(empty_db).upsert_program(Program(program_id=program_id, full_name="Synthetic", prefix=prefix))
    ProgramPlanRepository(empty_db).store(PLAN)
    empty_db.commit()
    with TestClient(app) as connected:
        yield connected


def draft(client, *ids: str, url: str = DRAFT):
    return client.post(url, json={"plan_content_sha256": content_hash(PLAN), "course_ids": list(ids)})


def answers(client) -> list:
    responses = [client.get(COURSE), client.get(PROGRAM), draft(client, "c-ds-5220", "c-cs-5800")]
    assert [response.status_code for response in responses] == [200, 200, 200]
    return responses


def write(path, **changes) -> None:
    path.write_text(json.dumps({**SCHEDULE, **changes}), encoding="utf-8")


INFO = {"term": SCHEDULE["term"], "ended": False, "checked_on": "2026-12-20",
        "source_url": "https://example.edu/classes", "past_since": SUMMER}


def info(body: dict) -> dict:
    return {key: body[key] for key in INFO}


def test_a_course_page_lists_its_classes(client, path):
    write(path)
    body = client.get(COURSE).json()["class_schedule"]
    assert info(body) == INFO and body["arranged"] == 1
    assert body["past"] == SCHEDULE["courses"]["CS 5800"]["past"]
    # The course's own name is not repeated; a class that has another keeps it. 中文：和课名一样的不重复，不一样的留着。
    assert [(item["campus"], item["title"], item["count"]) for item in body["sections"]] == [
        ("Boston", None, 2), ("Online", "Algorithms for Data", 1), ("Seattle, WA", None, 3)]
    assert body["sections"][0]["meetings"] == [{"days": "MR", "begin": "11:45", "end": "13:25", "dates": None}]


def test_course_evidence_uses_the_schedule_for_missing_term_and_mode(client, path, empty_db):
    from db.repository import CourseRepository

    repo = CourseRepository(empty_db)
    record = repo.get("c-cs-5800")
    record.term = record.delivery_mode = None
    repo.upsert(record)
    empty_db.commit()
    before = client.get(COURSE).json()["answer_evidence"]
    write(path)
    after = client.get(COURSE).json()["answer_evidence"]
    assert set(before["missing_fields"]) - set(after["missing_fields"]) == {"term", "delivery_mode"}


def test_a_course_not_on_the_schedule_says_so_with_empty_lists_not_null(client, path):
    write(path)
    body = client.get("/course/c-aai-6600").json()["class_schedule"]
    assert info(body) == INFO and (body["sections"], body["arranged"], body["past"]) == ([], 0, [])


def test_a_program_page_has_the_named_courses_and_the_open_choices_with_a_class(client, path):
    write(path)
    body = client.get(PROGRAM).json()["class_schedule"]
    assert info(body) == INFO
    assert list(body["courses"]) == sorted([*OPEN, "CS 5010", "CS 7999", "AAI 6600"])
    assert body["courses"]["CS 5800"] == {"title": "Algorithms", "boston": 2, "online": 1, "elsewhere": 3,
                                          "arranged": 1, "last": {**FALL, "places": ["boston", "online"]},
                                          "coop": False}
    assert body["courses"]["CS 5010"] == {**NO_CLASS, "last": {**SUMMER, "places": ["elsewhere"]}}
    assert body["courses"]["CS 7999"] == NO_CLASS
    assert client.get("/programs/no-plans").json()["class_schedule"] is None


def test_a_program_page_covers_every_plan_of_the_program(client, path, empty_db):
    another = PLAN.model_copy(update={"plan_id": f"{PLAN.plan_id}-another", "concentration": "Another", "requirements":
                                      RequirementNode(kind="course", label="Core", course_code="CS 6140")})
    ProgramPlanRepository(empty_db).store(another)
    empty_db.commit()
    write(path)
    body = client.get(PROGRAM).json()
    assert len(body["plans"]) == 2
    assert list(body["class_schedule"]["courses"]) == sorted([*OPEN, "CS 5010", "CS 7999", "AAI 6600", "CS 6140"])


def test_a_draft_has_its_own_courses_and_an_empty_one_has_none(client, path):
    write(path)
    body = draft(client, "c-ds-5220", "c-cs-5800").json()["class_schedule"]
    assert info(body) == INFO and list(body["courses"]) == ["CS 5800", "DS 5220"]
    assert body["courses"]["CS 5800"]["boston"] == 2 and body["courses"]["DS 5220"] == NO_CLASS
    assert list(draft(client, "c-cs-5800").json()["class_schedule"]["courses"]) == ["CS 5800"]
    assert draft(client).json()["class_schedule"] is None


def test_without_a_schedule_the_field_is_null_and_nothing_else_changes(client, path):
    before = [response.content for response in answers(client)]
    write(path)
    for old, response in zip(before, answers(client), strict=True):
        added = json.dumps(response.json()["class_schedule"], separators=(",", ":"), ensure_ascii=False).encode()
        assert response.content.count(added) == 1 and len(added) > 100
        assert response.content.replace(added, b"null") == old
        assert json.loads(old)["class_schedule"] is None


@pytest.mark.parametrize("spoil", [
    lambda path: path.write_bytes(b"{ half a fi"), lambda path: path.write_text('{"format": 2}'),
    lambda path: path.mkdir(), lambda path: write(path, courses={}),
    lambda path: write(path, courses={"cs5800": {"arranged": 1}}),
    lambda path: write(path, courses={"CS 5800": {"past": [{"season": "fall", "year": 2020, "places": ["boston"]}]}}),
])
def test_a_schedule_that_cannot_be_read_fails_no_page(spoil, client, path):
    spoil(path)
    assert [response.json()["class_schedule"] for response in answers(client)] == [None] * 3


def test_a_new_file_shows_without_a_restart_and_a_bad_one_keeps_the_last(client, path):
    def terms():
        found = [response.json()["class_schedule"] for response in answers(client)]
        return [item and item["checked_on"] for item in found]

    assert terms() == [None] * 3
    write(path)
    assert terms() == ["2026-12-20"] * 3
    write(path, checked_on="2027-01-02")
    assert terms() == ["2027-01-02"] * 3
    path.write_text("broken")
    assert terms() == ["2027-01-02"] * 3
    path.unlink()
    assert terms() == [None] * 3


@pytest.mark.parametrize(("today", "ended"), [(date(2027, 5, 2), False), (date(2027, 5, 3), True)])
def test_every_page_says_when_the_term_is_over(today, ended, client, path, monkeypatch):
    monkeypatch.setattr(reading, "boston_today", lambda: today)
    write(path)
    assert [response.json()["class_schedule"]["ended"] for response in answers(client)] == [ended] * 3


def test_the_file_is_beside_the_database_unless_the_setting_names_another(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "data" / "x.db"))
    monkeypatch.setattr(settings, "class_schedule_path", None)
    assert get_class_schedule() is None
    write(tmp_path / "data" / "class_schedule.json")
    write(tmp_path / "other.json", checked_on="2027-01-02")
    assert get_class_schedule().checked_on == date(2026, 12, 20)
    monkeypatch.setattr(settings, "class_schedule_path", tmp_path / "other.json")
    assert get_class_schedule().checked_on == date(2027, 1, 2)


CS = ["CS 5002", "CS 5800", "CS 5870", "CS 6140"]  # The graduate CS courses with a class. 中文：有班的研究生 CS 课。


@pytest.mark.parametrize(("pool", "elsewhere", "codes"), [
    ({"course_codes": ["CS 5800", "CS 6140"]}, [], []),  # Closed: only what it names. 中文：不开放，只有点名的。
    ({"subject_codes": ["CS"]}, [], CS),
    ({"course_ranges": [CourseRange(start="DS 3000", end="DS 5999")]}, [], ["DS 5000"]),
    ({"course_ranges": [CourseRange(start="EECE 5000", end="EECE 5999"), CourseRange(start="DS 3000", end="DS 5999")]}, [],
     ["DS 5000", "EECE 5644"]),
    ({"subject_codes": ["DS", "EECE"]}, [], ["DS 5000", "DS 5230A", "EECE 5644"]),
    ({"subject_codes": ["CS"], "course_codes": ["CS 5800"]}, [], ["CS 5002", "CS 5870", "CS 6140"]),
    ({"subject_codes": ["CS"], "excluded_course_codes": ["CS 5870"]}, [], ["CS 5002", "CS 5800", "CS 6140"]),
    # Named anywhere in the plan: a core course, another list. 中文：方案别处点过名的：单门主课，别的候选列表。
    ({"subject_codes": ["CS"]}, [RequirementNode(kind="course", label="Core", course_code="CS 5800")],
     ["CS 5002", "CS 5870", "CS 6140"]),
    ({"subject_codes": ["CS"]}, [select(course_codes=["CS 6140", "CS 5002"])], ["CS 5800", "CS 5870"]),
    # Ruled out by another list: as the site's own rule, never offered as an open choice. 中文：别的列表写明不算的，也不当成可选。
    ({"subject_codes": ["CS"]}, [select(course_ranges=[CourseRange(start="CS 5801", end="CS 5899")], excluded_course_codes=["CS 5870"])],
     ["CS 5002", "CS 5800", "CS 6140"]),
])
def test_an_open_pool_leaves_out_every_course_the_plan_names(pool, elsewhere, codes):
    node = select(**pool)
    # One level down, so the whole tree has to be read. 中文：放深一层，要读完整棵树才看得到。
    plan = RequirementNode(kind="all_of", label="Plan", children=[
        node, RequirementNode(kind="any_of", label="Rest", children=[
            RequirementNode(kind="condition", label="A rule"), *(elsewhere or [select(course_codes=["AAI 6600"])])])])
    named = reading.named_codes(plan)
    assert reading.open_pool_codes(ClassSchedule.model_validate(SCHEDULE), node, named) == codes


def test_a_plans_courses_are_the_named_ones_and_the_open_choices():
    """Named courses show even without a class; one a list both names and excludes shows nowhere. 中文：点了名的课没有班也
    列；同一组里又点名又排除的不列。"""
    plan = PLAN.model_copy(update={"requirements": RequirementNode(kind="all_of", label="Plan", children=[
        RequirementNode(kind="course", label="Core", course_code="CS 5010"),
        select(subject_codes=["CS"], course_codes=["CS 7999", "CS 5870"], excluded_course_codes=["CS 5870"])])})
    listed = reading.plan_schedule(ClassSchedule.model_validate(SCHEDULE), [plan]).courses
    assert list(listed) == ["CS 5002", "CS 5010", "CS 5800", "CS 6140", "CS 7999"]
