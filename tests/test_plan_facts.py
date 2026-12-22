"""Credits, directions, electives, exit project and GPA are plan questions; a plain search says no plan was used.

中文：总学分、方向、选修、毕业项目、GPA 也按方案答；没用到方案的搜课，回答前加一句说明。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from schemas.program_names import PLAN_PROGRAMS
from schemas.program_scope import resolve_scope
from tests import test_retrieval_decision_parity as parity
from tests.test_n4_program_routes import _click, _post

decision_client = parity.decision_client
ROOT = Path(__file__).resolve().parent.parent
ROUTES = ["/chat", "/search"]
SEARCH = "other_search"
FIRST_PAGE = ("program:AAI", "program:CS", "other_program")
# The same five facts, with and without a program named. 中文：同样五样，点名和不点名各一句。
FACTS = ["{}毕业一共要多少学分", "{}有哪几个方向", "{}的选修课要修几门", "{}的 capstone 是哪门课", "{}毕业 GPA 最低多少"]
# Unsure: a plan fact plus something else. 中文：看不准——说了方案里的东西，又说了别的。
MAYBE = "整个硕士读完要几学分呀，听同学说是34"
NOTE_ZH = "这次没有用到培养方案，下面是搜到的课，不是官方的必修课清单。\n\n"
NOTE_EN = ("No program plan was used for this answer. The courses below come from a search, "
           "not from an official list of required courses.\n\n")
# Searches that must not turn into plan questions. 中文：必须照旧搜课的。
STILL_SEARCH = [
    "CS 5800 讲什么？", "人工智能导论课", "数据库方向的课", "推荐几门选修课", "有什么好的选修课推荐", "想选一门轻松的选修",
    "哪些课是 4 学分的", "这门课几学分", "CS 5800 几学分", "每学期最多修几学分", "想学机器学习方向", "AI 方向有什么课",
    "录取要多少 GPA", "哪门课给分好 GPA 高", "有没有做项目的课", "How many credits is CS 5800?", "Any easy electives?",
    "Recommend some electives about NLP", "Which courses have a final project?",
]


@pytest.fixture
def world(decision_client):
    """Four programs with every committed plan. 中文：四个项目，装上仓库里全部方案。"""
    from api.dependencies import get_model_budget
    from db.program_plan_repository import ProgramPlanRepository
    from db.program_repository import ProgramRepository
    from schemas.program import Program
    from schemas.program_plan import ProgramPlan

    state = decision_client
    for code in PLAN_PROGRAMS:
        seed = json.loads((ROOT / f"data/program_seed/{code.lower()}_ms.json").read_text(encoding="utf-8"))
        ProgramRepository(state.conn).add_program(Program.model_validate(seed["program"]))
    for name in ("core_fragments", "extended_rules", "pathway_rules", "aai_rules"):
        for row in json.loads((ROOT / f"data/program_plan_seed/boston_2026_2027_{name}.json").read_text("utf-8")):
            ProgramPlanRepository(state.conn).store(ProgramPlan.model_validate(row))
    state.client.app.dependency_overrides[get_model_budget] = lambda: None
    return state


def _page_plan(state, program_id, pathway):
    from api.program_scope import plan_selection
    from db.program_plan_repository import ProgramPlanRepository

    plan = next(p for p in ProgramPlanRepository(state.conn).list_for_program(program_id) if p.pathway == pathway)
    return plan_selection(plan).model_dump(mode="json")


def _ask(state, route, payload, labels):
    """Click buttons by label until an answer; returns the answer and every page seen. 中文：按字点按钮，直到给出回答。"""
    pages, clicks = [], []
    while True:
        response = state.client.post(route, json={**payload, "scope_choices": clicks})
        if response.status_code != 409:
            assert response.status_code == 200, response.text
            return _post(state, route, {**payload, "scope_choices": clicks}), pages
        buttons = response.json()["candidates"]
        pages.append([item["label"] for item in buttons])
        clicks.append(_click(next(item for item in buttons if item["label"] == labels[len(pages) - 1])))


@pytest.mark.parametrize("fact", FACTS)
@pytest.mark.parametrize("program", PLAN_PROGRAMS)
@pytest.mark.parametrize("page", ["none", "same", "other"])
def test_a_named_program_answers_from_its_plan(fact, program, page):
    other = next(code for code in PLAN_PROGRAMS if code != program)
    selected = {"none": None, "same": program, "other": other}[page]
    d = resolve_scope(fact.format(f"{program} "), selected_program=selected)
    if page == "other":
        assert (d.action, d.reason) == ("clarify", "program_conflict")
        assert d.candidates == (f"program:{other}", f"program:{program}")
    else:
        assert (d.action, d.program, d.intent, d.tentative) == ("plan", program, "requirements", False)


@pytest.mark.parametrize("query", [*(fact.format("") for fact in FACTS), "必修课有哪些",
                                   "How many credits do I need to graduate?"])
@pytest.mark.parametrize("page", [None, *PLAN_PROGRAMS])
def test_no_program_named_asks_which_with_search_on_the_last_page(query, page):
    d = resolve_scope(query, selected_program=page)
    if page:
        assert (d.action, d.program, d.tentative) == ("plan", page, False)
        return
    assert (d.action, d.candidates, d.tentative) == ("clarify", FIRST_PAGE, True)
    assert resolve_scope(query, choices=["other_program"]).candidates == ("program:DS", "program:INFO", SEARCH)
    assert resolve_scope(query, choices=["other_program", SEARCH]).action == "search"
    assert resolve_scope(query, choices=["program:CS"]).program == "CS"


@pytest.mark.parametrize("page,query,expected", [
    (None, MAYBE, ("search", (), False)),
    ("AAI", MAYBE, ("plan", (), True)),
    (None, "AI 项目整个硕士读完要几学分呀，听同学说是34", ("clarify", ("program:AAI", SEARCH), True)),
    ("CS", "AAI 和 DS 的选修课要修几门，我拿不准", ("clarify", ("program:AAI", "program:DS", SEARCH), True)),
])
def test_unsure_questions_offer_the_search_instead_of_other(page, query, expected):
    d = resolve_scope(query, selected_program=page)
    assert (d.action, d.candidates, d.tentative) == expected


@pytest.mark.parametrize("query", STILL_SEARCH)
@pytest.mark.parametrize("page", [None, *PLAN_PROGRAMS])
def test_course_searches_stay_searches(query, page):
    d = resolve_scope(query, selected_program=page)
    assert d.action in ("search", "filter") and not d.tentative


@pytest.mark.parametrize("page", [None, *PLAN_PROGRAMS])
@pytest.mark.parametrize("query", ["CS Align方向的必修课有哪些？", "Align方向的必修课有哪些", "CS Align方向的核心课"])
def test_align_rules_always_ask_about_align(page, query):
    d = resolve_scope(query, selected_program=page)
    assert (d.action, d.candidates) == ("clarify", ("plan:CS-Align", "other_program"))


def test_align_as_a_topic_is_still_a_modifier():
    """Opening this up misread the second sentence. 中文：全放开时第二句会带错，所以只认规则词。"""
    assert resolve_scope("Align方向的课有哪些").action == "search"
    assert resolve_scope("Align方向的课能算进 DS 的毕业学分吗").program == "DS"


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("page,query,labels,pages", [
    ("aai-ms", MAYBE, ["不是问方案，搜课"], [["Connect", "普通方向", "不是问方案，搜课"]]),
    ("ds-ms", MAYBE, ["其他方案", "不是问方案，搜课"],
     [["普通方向", "计算机科学方向", "其他方案"], ["数据设计与可视化方向", "工程理论与建模方向", "不是问方案，搜课"]]),
    ("cs-ms", "AAI 和 DS 的选修课要修几门，我拿不准", ["不是问方案，搜课"],
     [["应用人工智能（AAI）", "数据科学（DS）", "不是问方案，搜课"]]),
    (None, "毕业一共要多少学分", ["其他项目", "不是问方案，搜课"],
     [["应用人工智能（AAI）", "计算机科学（CS）", "其他项目"], ["数据科学（DS）", "信息系统（INFO）", "不是问方案，搜课"]]),
    (None, "How many credits do I need to graduate?", ["Other program", "Not a plan question, search courses"],
     [["Applied Artificial Intelligence (AAI)", "Computer Science (CS)", "Other program"],
      ["Data Science (DS)", "Information Systems (INFO)", "Not a plan question, search courses"]]),
])
def test_search_button_returns_to_the_plain_search(world, route, page, query, labels, pages):
    body, seen = _ask(world, route, {"query": query, "program_id": page}, labels)
    assert seen == pages
    assert body["matched_via"] == "hybrid" and "plan_context" not in body and "scope" not in body
    if route == "/chat":
        assert "".join(frame.get("text", "") for frame in world.frames[1:-1]) == "fixed answer"


@pytest.mark.parametrize("route", ROUTES)
def test_unsure_question_keeps_the_plan_chosen_on_the_page(world, route):
    standard = _page_plan(world, "aai-ms", "standard")
    body = _post(world, route, {"query": MAYBE, "program_id": "aai-ms", "plan": standard})
    assert body["plan_context"]["plan_id"] == standard["plan_id"] and "scope" not in body


@pytest.mark.parametrize("route", ROUTES)
def test_align_rules_on_a_standard_cs_page_ask_instead_of_answering_standard(world, route):
    payload = {"query": "CS Align方向的必修课有哪些？", "program_id": "cs-ms", "plan": _page_plan(world, "cs-ms", "standard")}
    buttons = _post(world, route, payload, 409)["candidates"]
    assert [item["label"] for item in buttons] == ["CS Align", "其他项目"]
    chosen = _post(world, route, {**payload, "scope_choices": [_click(buttons[0])]})
    assert chosen["plan_context"]["plan_id"] == "cs-ms-boston-2026-2027-align"


@pytest.mark.parametrize("payload", [
    {"query": MAYBE, "program_id": "aai-ms"}, {"query": "毕业一共要多少学分"}, {"query": "DS 有哪几个方向"},
    {"query": "How many credits do I need to graduate?", "program_id": "cs-ms"},
    {"query": "数据库方向的课", "program_id": "ds-ms"},
])
def test_chat_and_search_agree(world, payload):
    chat, search = (world.client.post(route, json=payload) for route in ROUTES)
    assert chat.status_code == search.status_code
    if chat.status_code == 409:
        assert chat.json()["candidates"] == search.json()["candidates"]


def test_an_unsure_follow_up_stays_on_the_last_courses(world):
    body = _post(world, "/chat", {"query": "这几门课整个硕士读完要几学分呀", "program_id": "aai-ms",
                                  "context_course_ids": ["c-aai-6600"]})
    assert body["matched_via"] == "context" and "plan_context" not in body


def _answer(state, payload, clicks=()):
    _post(state, "/chat", {**payload, "scope_choices": list(clicks)})
    return "".join(frame.get("text", "") for frame in state.frames[1:-1])


@pytest.mark.parametrize("query,note", [("Business Analytics 的核心课有哪些？", NOTE_ZH),
                                        ("What are the core courses in Business Analytics?", NOTE_EN)])
def test_note_only_when_a_plan_question_ends_as_a_plain_search(world, query, note):
    # Every rule holds: a search, a plan question, no other notice, no plan sent, courses found, no click.
    # 中文：五条都成立。
    assert _answer(world, {"query": query}) == note + "fixed answer"
    # 1. Not a plan question, or answered from a plan. 中文：不是问方案，或者用到了方案。
    assert _answer(world, {"query": "数据库方向的课"}) == "fixed answer"
    assert _answer(world, {"query": "AAI 毕业一共要多少学分", "program_id": "aai-ms",
                           "plan": _page_plan(world, "aai-ms", "standard")}) == "fixed answer"
    # 2. Another fixed notice speaks instead. 中文：没收录的项目、没有方案的院系，各说各的。
    unlisted = _answer(world, {"query": "MS in Business Analytics 的核心课有哪些？"})
    assert unlisted.startswith("本站没有收录") and NOTE_ZH not in unlisted
    assert NOTE_ZH not in _answer(world, {"query": "MATH 的必修课有哪些"})
    # 3. A plan chosen on the page goes with the search. 中文：页面选好的方案随搜课附上，就不能说没用到。
    assert _answer(world, {"query": MAYBE, "program_id": "aai-ms",
                           "plan": _page_plan(world, "aai-ms", "standard")}) == "fixed answer"
    # 5. The student chose the search. 中文：学生自己点了「搜课」。
    assert _answer(world, {"query": MAYBE, "program_id": "aai-ms"}, [{"id": SEARCH}]) == "fixed answer"
    assert _answer(world, {"query": "毕业一共要多少学分"}, [{"id": "other_program"}, {"id": SEARCH}]) == "fixed answer"
    # 4. Nothing found. 中文：没搜到课。
    world.hybrid.ids = []
    assert _answer(world, {"query": query}) == "fixed answer"


@pytest.mark.parametrize("name,payload,clicks", [
    ("programsZh", {"query": "毕业一共要多少学分"}, [{"id": "other_program"}]),
    ("plansZh", {"query": MAYBE, "program_id": "aai-ms"}, []),
    ("plansEn", {"query": "How many credits does the whole DS degree take? a friend said 32", "program_id": "ds-ms"},
     [{"id": "other_plan"}]),
])
def test_web_fixture_is_what_the_server_sends(world, name, payload, clicks):
    """The web tests read these bodies. 中文：网页测试用的就是这几份，跟服务端逐字一样。"""
    body = world.client.post("/chat", json={**payload, "scope_choices": clicks}).json()
    expected = json.loads((ROOT / "web/src/fixtures/n4/searchInstead.json").read_text("utf-8")).get(name)
    assert body == expected, json.dumps(body, ensure_ascii=False)


def test_search_route_has_no_answer_text_to_annotate(world):
    body = _post(world, "/search", {"query": "Business Analytics 的核心课有哪些？"})
    assert body["matched_via"] == "hybrid" and "plan_context" not in body
