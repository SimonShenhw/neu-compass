"""The class schedule in the chat prompt (4.13) and in /chat, over made-up courses and classes.
中文：课表怎么进聊天提示词（4.13）和 /chat；课程和班都是编的。"""

from __future__ import annotations

import json
from datetime import date

import pytest

from api.dependencies import get_chat_stream_fn, get_class_schedule
from llm.prompts import chat_v4
from llm.prompts.chat_v4 import build_prompt, format_courses_block, format_plan_block
from llm.prompts.schedule_block import COOP, course_classes, leaf_classes
from rag.answer_evidence import build_answer_evidence, build_plan_context, course_answer_evidence
from rag.class_schedule import named_codes, open_pool_codes
from rag.retriever import SearchHit
from schemas.class_schedule import ClassSchedule, CourseClasses
from schemas.course import Course
from schemas.program_plan import ProgramPlan, RequirementNode
from tests.program_plan_support import align_plan

DAY = date(2026, 12, 26)


def term(name: str, *places: str) -> dict:
    season, year = name.split()
    return {"season": season, "year": int(year), **({"places": list(places)} if places else {})}


def classes(campus: str = "Boston", **fields) -> dict:
    return {"campus": campus, "mode": "online" if campus == "Online" else "in_person", **fields}


MONDAY = {"days": "M", "begin": "18:00", "end": "21:20"}
COURSES = {
    "ZZ 5010": {"title": "Applied Knots", "credits": 4, "sections": [
        classes(meetings=[{"days": "MR", "begin": "11:45", "end": "13:25"}]), classes(mode="hybrid", meetings=[MONDAY], count=2),
        classes("Online"), classes("Seattle, WA", count=3), classes("Oakland, CA")],
        "past": [term("fall 2026", "boston", "online"), term("spring 2026", "elsewhere")]},
    "ZZ 6100": {"title": "Knot Theory", "credits": 4, "sections": [classes("Online", meetings=[
        {"days": "S", "begin": "09:00", "end": "17:00", "dates": 8}], starts_on="2027-03-15", ends_on="2027-05-02")]},
    "ZZ 6200": {"title": "Ropes", "credits": 4, "sections": [classes("London", mode="live_cast")]},
    # A time without a campus: it may well be here. 中文：写了时间、没写校区，说不定就在波士顿。
    "ZZ 4250": {"title": "Lost Knots", "credits": 4, "sections": [
        classes("Not stated", meetings=[MONDAY], count=2), classes("London")]},
    # A lecture and a lab; two kinds of classes on one other campus. 中文：一个班分大课和实验课；同一个外地校区有两种班。
    "ZZ 4260": {"title": "Wet Knots", "credits": 4, "sections": [
        classes(meetings=[{"days": "TF", "begin": "09:50", "end": "11:30"}, {**MONDAY, "days": "W"}]),
        classes("Seattle, WA", count=3), classes("Seattle, WA", mode="hybrid", count=2)]},
    "ZZ 6300": {"title": "Old Knots", "credits": 4, "past": [term("summer 2026", "boston")]},
    "ZZ 7000": {"title": None, "credits": 4, "sections": [
        classes(title="Knots in Space", meetings=[MONDAY]), classes(title="Untying", mode="live_cast"), classes("Online")]},
    # Like most real courses: a class called what the course is called, and one on another campus. 中文：跟多数真课一样。
    "ZZ 7100": {"title": "Open Knots", "credits": 4, "sections": [classes(title="Open Knots"), classes("Seattle, WA")]},
    "ZZ 7101": {"title": "Recitation for ZZ 7100", "credits": 0, "sections": [classes()]},
    "ZZ 7200": {"title": "Far Knots", "credits": 4, "sections": [classes("London")]},
    "ZZ 7300": {"title": "Dropped Knots", "credits": 4, "sections": [classes()]},
    "ZZ 7945": {"title": "Knot Project", "credits": 4, "arranged": 5, "sections": [classes("Seattle, WA")]},
    "ZZ 7400": {"title": "Knots No More", "credits": 4, "past": [term("fall 2026", "boston")]},
    "ZZ 7990": {"title": "Thesis", "credits": 4, "arranged": 12, "past": [
        term(f"{season} {year}", "arranged") for year in (2026, 2025) for season in ("fall", "summer", "spring", "winter")][:7]},
}
SCHEDULE = ClassSchedule.model_validate({
    "format": 1, "source_url": "https://nubanner.neu.edu/StudentRegistrationSsb/ssb/term/termSelection?mode=search",
    "checked_on": "2026-12-25", "courses": COURSES, "term_codes": ["202730"], "past_terms": [
        term(f"{season} {year}") for year in (2026, 2025) for season in ("fall", "summer", "spring", "winter")],
    "term": {"season": "spring", "year": 2027, "code": "202730", "starts_on": "2027-01-13", "ends_on": "2027-05-02"},
})
RULES = {"kind": "all_of", "label": "Rules", "children": [
    {"kind": "course", "label": "Core", "course_code": "ZZ 5010"},
    {"kind": "course", "label": "Old core", "course_code": "ZZ 6300"},
    {"kind": "course", "label": "Co-op", "course_code": "ZZ 6964"},
    {"kind": "optional", "label": "Thesis", "activate_when": "if chosen", "children": [
        {"kind": "course", "label": "Thesis", "course_code": "ZZ 7990"}]},
    {"kind": "any_of", "label": "One of", "children": [
        {"kind": "select", "label": "Named", "min_courses": 1, "excluded_course_codes": ["ZZ 7300"],
         "course_codes": ["ZZ 6300", "ZZ 6200", "ZZ 6100", "ZZ 7000", "ZZ 7300", "ZZ 7945", "ZZ 9999"]},
        {"kind": "select", "label": "Open", "min_credits": 8, "course_codes": ["ZZ 7990"], "excluded_course_codes": ["ZZ 7300"],
         "course_ranges": [{"start": "ZZ 5000", "end": "ZZ 7989"}]}]}]}


@pytest.fixture
def plan() -> ProgramPlan:
    return ProgramPlan.model_validate(align_plan().model_dump() | {"requirements": RULES})


def hit(code: str, **fields) -> SearchHit:
    return SearchHit(course=Course(course_id=f"c-{code.lower().replace(' ', '-')}", primary_code=code,
                                   primary_name=fields.pop("name", f"Name of {code}"), **fields), score=1.0)


def found(code: str, **fields) -> dict:
    return json.loads(format_courses_block([hit(code, **fields)], schedule=SCHEDULE, today=DAY))[0]


def plan_block(plan: ProgramPlan, schedule: ClassSchedule | None = SCHEDULE) -> dict:
    return json.loads(format_plan_block(plan, build_plan_context(plan, []), schedule=schedule))


def test_prompt_with_a_schedule_says_which_term_and_where_the_rest_is(plan):
    hits = [hit("ZZ 5010")]
    context = build_plan_context(plan, [hits[0].course])
    before = build_prompt("q", hits, plan=plan, plan_context=context)
    after = build_prompt("q", hits, plan=plan, plan_context=context, schedule=SCHEDULE, today=DAY)
    assert "Class schedule" not in before and "public class schedule" not in before and "ZZ 7100" not in before
    facts = json.loads(after.split("# Class schedule (JSON DATA)\n")[1].split("\n", 1)[0])
    assert facts == {
        "term": "Spring 2027", "classes_run": "2027-01-13 to 2027-05-02, not started yet", "today": "2026-12-26",
        "checked_on": "2026-12-25", "past_terms_since": "Winter 2025",
        "schedule_url": "https://nubanner.neu.edu/StudentRegistrationSsb/ssb/term/termSelection?mode=search"}
    rules = after.split("# Evidence rules")[1].split("# How to write")[0]
    assert rules.count(chat_v4._SCHEDULE_RULES) == 1 and rules.index(chat_v4._SCHEDULE_RULES) > rules.index("do not reconstruct")
    # Every name the rules explain is one the data uses. 中文：规则里解释的字段名，数据里真有。
    for name in ("class_schedule", "past_terms_since", "checked_on", "classes_run", "schedule_url", "classes", "class_times",
                 "boston_and_online", "online_only", "also_by_prefix_or_range", "last_ran", "arranged one by one", "none"):
        assert name in chat_v4._SCHEDULE_RULES and name in after.split("# Class schedule (JSON DATA)")[1], name


@pytest.mark.parametrize("today,state", [("2027-01-12", "not started yet"), ("2027-01-13", "running now"),
                                         ("2027-05-02", "running now"), ("2027-05-03", "over")])
def test_the_term_is_not_started_running_or_over(today, state):
    prompt = build_prompt("q", [], schedule=SCHEDULE, today=date.fromisoformat(today))
    assert f'"classes_run": "2027-01-13 to 2027-05-02, {state}", "today": "{today}"' in prompt


def test_plan_courses_are_sorted_by_where_they_have_a_class(plan):
    data = plan_block(plan)
    core, old, coop, thesis, either = data["rules"]["all_of"]
    assert core["classes"] == "Boston, online, other campuses" and old["classes"] == "none"
    # "none" would read as no co-op this term. 中文：写 none 会读成这学期不能做 Co-op。
    assert coop["classes"] == COOP
    assert thesis["optional"]["classes"] == "arranged one by one"
    named, open_pool = (branch["select"]["classes"] for branch in either["any_of"])
    assert list(named.items()) == [
        ("boston_and_online", "ZZ 7000"), ("online_only", "ZZ 6100"), ("arranged_one_by_one", "ZZ 7945"),
        ("other_campuses_only", "ZZ 6200"), ("none", "ZZ 6300, ZZ 9999")]
    # The open pool leaves out courses the plan names anywhere (ZZ 5010, 6100, 7000), its own exclusion (ZZ 7300), a
    # class without credit (ZZ 7101) and other campuses (ZZ 7200). 中文：开放候选不列方案点过名的、排除的、没学分的、别的校区的。
    assert open_pool == {"arranged_one_by_one": "ZZ 7990", "also_by_prefix_or_range": {"boston_not_online": "ZZ 7100"}}
    # Every course above with a class here has its times, wherever the plan names it; without them "do the core courses
    # clash" had no answer. 中文：上面在这里有班的课都带时间，不然「核心课撞不撞」答不了。
    assert data["class_times"] == {
        "ZZ 5010": {"name": "Applied Knots", "boston": "Mon, Thu 11:45-13:25; Mon 18:00-21:20, hybrid, 2 classes",
                    "online": "time not listed"},
        "ZZ 6100": {"name": "Knot Theory", "online": "Sat 09:00-17:00 on 8 dates, only 2027-03-15 to 2027-05-02"},
        "ZZ 7000": {"name": "special topics, each class has its own title", "online": "time not listed",
                    "boston": "Knots in Space (Mon 18:00-21:20); Untying (time not listed, live cast)"},
        "ZZ 7100": {"name": "Open Knots", "boston": "time not listed"}}
    assert data["last_ran"] == {"ZZ 6300": "Summer 2026 (Boston)", "ZZ 9999": "not in the past terms"}
    # The rules themselves are the same with and without the schedule. 中文：规则本身有没有课表都一样。
    plain = plan_block(plan, None)

    def without_classes(node):
        if isinstance(node, dict):
            return {key: without_classes(value) for key, value in node.items() if key != "classes"}
        return [without_classes(item) for item in node] if isinstance(node, list) else node
    assert without_classes(data["rules"]) == plain["rules"] and "class_times" not in plain and "last_ran" not in plain
    assert "classes" not in json.dumps(plain)


def test_online_only_is_said_only_of_a_course_with_no_class_elsewhere(plan):
    """The exam of 2026-12-25 called AAI 6640 online only; it has a class in Portland too. 中文：线上有、别的校区也有的课，
    考试里被说成只有线上。"""
    away = SCHEDULE.model_copy(update={"courses": {**SCHEDULE.courses, "ZZ 7000": CourseClasses(
        credits=4, sections=[*SCHEDULE.courses["ZZ 6100"].sections, *SCHEDULE.courses["ZZ 7200"].sections])}})
    named = plan_block(plan, away)["rules"]["all_of"][-1]["any_of"][0]["select"]["classes"]
    assert (named["online_only"], named["online_and_other_campuses"]) == ("ZZ 6100", "ZZ 7000")
    for name in ("online_only", "online_and_other_campuses"):
        assert name in chat_v4._SCHEDULE_RULES


def test_an_open_pool_has_the_courses_taught_both_here_and_online(plan):
    both = SCHEDULE.model_copy(update={"courses": {**SCHEDULE.courses, "ZZ 7150": SCHEDULE.courses["ZZ 5010"]}})
    open_pool = plan_block(plan, both)["rules"]["all_of"][-1]["any_of"][-1]["select"]["classes"]
    assert open_pool["also_by_prefix_or_range"] == {"boston_and_online": "ZZ 7150", "boston_not_online": "ZZ 7100"}


def test_open_pool_needs_a_prefix_or_range_and_a_graduate_number(plan):
    named = named_codes(plan.requirements)
    # What a list rules out counts as named. 中文：某一组写明不算的课也算点过名。
    assert named == {"ZZ 5010", "ZZ 6100", "ZZ 6200", "ZZ 6300", "ZZ 6964", "ZZ 7000", "ZZ 7300", "ZZ 7945",
                     "ZZ 7990", "ZZ 9999"}
    pools = {node.label: open_pool_codes(SCHEDULE, node, named) for node in plan.requirements.children[-1].children}
    assert pools == {"Named": [], "Open": ["ZZ 7100", "ZZ 7200"]}
    prefix = RequirementNode(kind="select", label="Any ZZ", min_credits=4, subject_codes=["ZZ"])
    assert open_pool_codes(SCHEDULE, prefix, named) == ["ZZ 7100", "ZZ 7200"]
    assert open_pool_codes(SCHEDULE, prefix, named - {"ZZ 7300"}) == ["ZZ 7100", "ZZ 7200", "ZZ 7300"]
    undergraduate = SCHEDULE.model_copy(update={"courses": {"ZZ 4999": SCHEDULE.courses["ZZ 7100"]}})
    assert open_pool_codes(undergraduate, prefix, named) == []


def test_classes_never_push_the_rules_out(plan, monkeypatch):
    plain = plan_block(plan, None)
    monkeypatch.setattr(chat_v4, "SCHEDULE_BUDGET", 0)
    monkeypatch.setattr(chat_v4, "PLAN_PART_BUDGET", len(json.dumps(plain, ensure_ascii=False)))
    data = plan_block(plan)
    assert data["rules"] == plain["rules"] and data["classes_not_shown"] is True and "class_times" not in data
    monkeypatch.setattr(chat_v4, "PLAN_PART_BUDGET", 10)
    assert plan_block(plan)["rules_not_shown"] is True and "classes_not_shown" not in plan_block(plan)


def test_the_budget_counts_characters_whatever_the_labels_are_written_in(monkeypatch):
    """The plans' labels are partly in Chinese, three bytes a character. 中文：方案里有中文，一个字三个字节，不能按字节算。"""
    chinese = ProgramPlan.model_validate(align_plan().model_dump() | {"requirements": {**RULES, "children": [
        {"kind": "all_of", "label": "Rules", "children": RULES["children"]},
        {"kind": "condition", "label": "这一条要问项目" * 20}]}})
    shown = plan_block(chinese)
    size = {key: len(json.dumps({name: data[name] for name in list(data)[:list(data).index(last) + 1]}, ensure_ascii=False))
            for key, data, last in (("rules", plan_block(chinese, None), "rules"), ("all", shown, "last_ran"))}
    monkeypatch.setattr(chat_v4, "PLAN_PART_BUDGET", size["rules"])
    for spare, enough in ((0, True), (-1, False)):
        monkeypatch.setattr(chat_v4, "SCHEDULE_BUDGET", size["all"] - size["rules"] + spare)
        assert ("class_times" in plan_block(chinese)) is enough


def test_a_found_course_lists_its_classes_by_place():
    assert found("ZZ 5010", name="Applied Knots")["class_schedule"] == {
        "boston": "Mon, Thu 11:45-13:25; Mon 18:00-21:20, hybrid, 2 classes", "online": "time not listed",
        "other_campuses": "Seattle, WA (3), Oakland, CA (1); their days and times are not shown here",
        "past_terms": "Fall 2026 (Boston, online), Spring 2026 (other campuses)"}
    assert found("ZZ 6100")["class_schedule"] == {
        "online": "Sat 09:00-17:00 on 8 dates, only 2027-03-15 to 2027-05-02", "past_terms": "none"}
    # Special topics: the class's own title tells them apart. 中文：专题课靠班自己的题目区分。
    assert found("ZZ 7000")["class_schedule"]["boston"] == (
        "Knots in Space (Mon 18:00-21:20); Untying (time not listed, live cast)")
    assert found("ZZ 4250")["class_schedule"] == {
        "campus_not_listed": "Mon 18:00-21:20, 2 classes", "other_campuses": "London (1); their days and times are not shown here", "past_terms": "none"}
    assert found("ZZ 4260")["class_schedule"] == {
        "boston": "Tue, Fri 09:50-11:30 and Wed 18:00-21:20", "other_campuses": "Seattle, WA (5); their days and times are not shown here",
        "past_terms": "none"}
    assert found("ZZ 7945")["class_schedule"] == {
        "other_campuses": "Seattle, WA (1); their days and times are not shown here", "arranged_one_by_one": "yes",
        "past_terms": "none"}
    assert found("ZZ 6300")["class_schedule"] == {"classes": "none", "past_terms": "Summer 2026 (Boston)"}
    assert found("ZZ 9999")["class_schedule"] == {"classes": "none", "past_terms": "none"}
    thesis = found("ZZ 7990")["class_schedule"]
    assert thesis["arranged_one_by_one"] == "yes" and "classes" not in thesis
    assert thesis["past_terms"].count("arranged one by one") == 6 and thesis["past_terms"].endswith("Summer 2025 (arranged one by one) and earlier")


@pytest.mark.parametrize("arranged", [0, 3])
def test_a_co_op_registration_reads_the_same_listed_or_not(arranged):
    listed = {"ZZ 6964": CourseClasses(title="Co-op Work Experience", credits=0, arranged=arranged)} if arranged else {}
    schedule = SCHEDULE.model_copy(update={"courses": {**SCHEDULE.courses, **listed}})
    assert leaf_classes(schedule, "ZZ 6964") == COOP
    assert course_classes(schedule, "ZZ 6964", None, today=DAY) == {"classes": COOP}
    # With a class of its own it is told like any other. 中文：真有班时照普通课说。
    taught = CourseClasses(**{**SCHEDULE.courses["ZZ 6100"].model_dump(), "arranged": arranged})
    schedule = SCHEDULE.model_copy(update={"courses": {"ZZ 6964": taught}})
    assert leaf_classes(schedule, "ZZ 6964").startswith("online") and "online" in course_classes(schedule, "ZZ 6964", None, today=DAY)


def test_six_past_terms_fit_without_implying_an_earlier_offering():
    course = CourseClasses(past=COURSES["ZZ 7990"]["past"][:6])
    schedule = SCHEDULE.model_copy(update={"courses": {"ZZ 7990": course}})
    shown = course_classes(schedule, "ZZ 7990", None, today=DAY)
    assert shown["past_terms"].endswith("Summer 2025 (arranged one by one)")


def test_each_found_course_has_its_own_classes():
    codes = ["ZZ 6100", "ZZ 5010", "ZZ 6300"]
    listed = json.loads(format_courses_block([hit(code) for code in codes], schedule=SCHEDULE, today=DAY))
    assert [item["class_schedule"] for item in listed] == [found(code)["class_schedule"] for code in codes]


def test_a_course_the_student_names_that_the_catalog_lacks():
    """Its classes are all this site has on it. 中文：本站关于它只有这些班。"""
    prompt = build_prompt("ZZ 7000 and ZZ 6100?", [], schedule=SCHEDULE, asked_codes=["ZZ 7000", "ZZ 6100", "ZZ 9999"], today=DAY)
    facts = json.loads(prompt.split("# Class schedule (JSON DATA)\n")[1].split("\n", 1)[0])
    assert facts["asked_for"] == {
        "ZZ 7000": {"name": "special topics, each class has its own title", "description_and_prerequisites": "not on this site",
                    "online": "time not listed", "past_terms": "none",
                    "boston": "Knots in Space (Mon 18:00-21:20); Untying (time not listed, live cast)"},
        "ZZ 6100": {"name": "Knot Theory", "description_and_prerequisites": "not on this site", "past_terms": "none",
                    "online": "Sat 09:00-17:00 on 8 dates, only 2027-03-15 to 2027-05-02"}}
    assert chat_v4._SCHEDULE_RULES.count("asked_for") == 2


def test_the_day_in_the_prompt_is_bostons(monkeypatch):
    monkeypatch.setattr(chat_v4, "boston_today", lambda: date(2027, 5, 2))
    assert 'running now", "today": "2027-05-02"' in build_prompt("q", [], schedule=SCHEDULE)


def test_a_full_boston_list_leaves_room_for_a_sunday_online_class():
    meetings = [{"days": "U", "begin": "13:05", "end": "14:45"}]
    course = CourseClasses(sections=[
        *[classes(title=f"Topic {i}") for i in range(10)],
        classes("Online", meetings=meetings),
    ])
    schedule = SCHEDULE.model_copy(update={"courses": {"ZZ 7000": course}})
    shown = course_classes(schedule, "ZZ 7000", None, today=DAY)
    assert shown["online"] == "Sun 13:05-14:45"
    assert shown["boston"].endswith("; and 2 more classes")


def test_many_classes_are_cut_with_the_number_left():
    many = SCHEDULE.model_copy(update={"courses": {"ZZ 5010": SCHEDULE.courses["ZZ 5010"].model_copy(update={"sections": [
        SCHEDULE.courses["ZZ 5010"].sections[0].model_copy(update={"title": f"T{i}", "count": 1 + i % 3})
        for i in range(10)]})}})
    text = json.loads(format_courses_block([hit("ZZ 5010")], schedule=many, today=DAY))[0]["class_schedule"]["boston"]
    # Classes, not the lines they are listed on. 中文：剩下的数的是班，不是行。
    assert text.count("Mon, Thu") == 8 and "T7 (" in text and "T8 (" not in text and text.endswith("; and 4 more classes")


def test_empty_term_and_delivery_mode_go_only_with_a_schedule():
    """"term": null next to the real classes reads as "not offered". 中文：null 跟真的班放一起会读成「没开」。"""
    plain = json.loads(format_courses_block([hit("ZZ 5010")]))[0]
    assert plain["recorded_metadata"]["term"] is None and "class_schedule" not in plain
    data = found("ZZ 5010")
    assert not {"term", "delivery_mode"} & set(data["recorded_metadata"])
    assert list(data)[:4] == ["course_id", "primary_code", "primary_name", "class_schedule"]
    kept = found("ZZ 5010", term="Fall 2026", delivery_mode="hybrid")["recorded_metadata"]
    assert (kept["term"], kept["delivery_mode"]) == ("Fall 2026", "hybrid")
    record = hit("ZZ 5010").course
    before, after = (course_answer_evidence(record, schedule_known=known).missing_fields for known in (False, True))
    assert set(before) - set(after) == {"term", "delivery_mode"} and set(after) < set(before)


def test_chat_puts_the_schedule_into_the_prompt_and_leaves_it_out_without_a_file(api_client):
    prompts = []
    api_client.app.dependency_overrides[get_chat_stream_fn] = lambda: lambda prompt: prompts.append(prompt) or iter(["ok"])
    metas = []
    for schedule in (None, SCHEDULE):
        api_client.app.dependency_overrides[get_class_schedule] = lambda schedule=schedule: schedule
        reply = api_client.post("/chat", json={"query": "graph algorithms BFS"})
        assert reply.status_code == 200
        metas.append(json.loads(reply.text.splitlines()[0]))
    assert "# Class schedule (JSON DATA)" not in prompts[0] and '"class_schedule"' not in prompts[0]
    assert "# Class schedule (JSON DATA)" in prompts[1] and prompts[1].count('"class_schedule"') == len(metas[1]["results"]) > 0
    for before, after in zip(metas[0]["results"], metas[1]["results"], strict=True):
        gone = set(before["answer_evidence"]["missing_fields"]) - set(after["answer_evidence"]["missing_fields"])
        assert gone <= {"term", "delivery_mode"} and before["course_id"] == after["course_id"]
        assert not {"term", "delivery_mode"} & set(after["answer_evidence"]["missing_fields"])


@pytest.mark.parametrize("query,asked", [
    ("ZZ 7000 春季什么时候上", ["ZZ 7000"]), ("zz7000和ＺＺ 6100有班吗", ["ZZ 7000", "ZZ 6100"]),
    ("ZZ-7000 春季什么时候上", ["ZZ 7000"]),  # As a course page's address has it. 中文：课程页的网址里就这么写。
    ("CS 5800 和 ZZ 6300 选哪个", ["ZZ 6300"]),  # The catalog has CS 5800. 中文：CS 5800 目录里有。
    ("ZZ 9999 开吗", None), ("7000 开吗", None), ("graph algorithms BFS", None),
])
def test_chat_finds_a_named_course_that_only_the_schedule_has(query, asked, api_client):
    prompts = []
    api_client.app.dependency_overrides[get_chat_stream_fn] = lambda: lambda prompt: prompts.append(prompt) or iter(["ok"])
    both = SCHEDULE.model_copy(update={"courses": {**SCHEDULE.courses, "CS 5800": SCHEDULE.courses["ZZ 5010"]}})
    for schedule in (both, None):
        api_client.app.dependency_overrides[get_class_schedule] = lambda schedule=schedule: schedule
        assert api_client.post("/chat", json={"query": query}).status_code == 200
    facts = json.loads(prompts[0].split("# Class schedule (JSON DATA)\n")[1].split("\n", 1)[0])
    assert (list(facts["asked_for"]) if "asked_for" in facts else None) == asked and "asked_for" not in prompts[1]


def test_chat_tells_the_evidence_whether_there_is_a_schedule(api_client, monkeypatch):
    from api.routes import chat as chat_route

    told = []
    monkeypatch.setattr(chat_route, "build_answer_evidence", lambda *args, **kwargs: (
        told.append(kwargs["schedule_known"]), build_answer_evidence(*args, **kwargs))[1])
    api_client.app.dependency_overrides[get_chat_stream_fn] = lambda: lambda prompt: iter(["ok"])
    for schedule in (None, SCHEDULE):
        api_client.app.dependency_overrides[get_class_schedule] = lambda schedule=schedule: schedule
        assert api_client.post("/chat", json={"query": "graph algorithms BFS"}).status_code == 200
    assert told == [False, True]


def test_evidence_for_a_batch_takes_the_same_switch(empty_db):
    record = hit("ZZ 5010").course
    known, unknown = (build_answer_evidence(empty_db, [record], schedule_known=value)[record.course_id].missing_fields
                      for value in (True, False))
    assert [field for field in unknown if field not in known] == ["term", "delivery_mode"]
