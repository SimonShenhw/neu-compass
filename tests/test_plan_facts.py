"""Credits, directions, electives, exit project and GPA are plan questions; a plain search says no plan was used.

中文：总学分、方向、选修、毕业项目、GPA 也按方案答；没用到方案的搜课，回答前加一句说明。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from llm.prompts.chat_v4 import _NO_PLAN_NOTE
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
    # A course project, a price and admission are not plan facts. 中文：课里的项目、学费、录取都不是方案里的事。
    "CS哪门选修课要做项目？", "How much is a credit for MSCS?", "What is the minimum GPA to get in the CS program?",
    "How much does a credit cost in the AAI program?", "How much for a credit in the DS program?", "DS哪些选修课有项目要做啊",
    "CS的选修课能拿A吗",
]
# Two programs named: plain search, as before. 中文：点到两个以上有方案的项目，照旧搜课。
TWO_PROGRAMS = ["AAI、CS 和 DS 的选修课要修几门，我拿不准", "我是MSDS，CS track的选修有哪些",
                "Which tracks does DS have? Is CS one of them?", "AAI 和 DS 的选修课要修几门，我拿不准",
                "DS和Align方向的毕业学分一样吗"]
CROSS = "DS 整个硕士读完要几学分呀，听同学说是32"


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
    ("CS", CROSS, ("clarify", ("program:CS", "program:DS", SEARCH), True)),
    # Perhaps about one course: its usual credits, or the lowest grade. 中文：也可能在问一门课：一般几学分、最低多少分。
    (None, "AAI的选修课一般是几学分", ("plan", (), True)), (None, "DS选修课最低要多少分", ("plan", (), True)),
    # The same words about the whole program stay sure. 中文：同样的词说整个项目，照样看得准。
    (None, "AAI毕业一般要多少学分", ("plan", (), False)), (None, "DS分方向吗", ("plan", (), False)),
    (None, "Do I need a thesis in the DS program?", ("plan", (), False)),
])
def test_unsure_questions_offer_the_search_instead_of_other(page, query, expected):
    d = resolve_scope(query, selected_program=page)
    assert (d.action, d.candidates, d.tentative) == expected


@pytest.mark.parametrize("query", [*STILL_SEARCH, *TWO_PROGRAMS])
@pytest.mark.parametrize("page", [None, *PLAN_PROGRAMS])
def test_course_searches_stay_searches(query, page):
    d = resolve_scope(query, selected_program=page)
    assert d.action in ("search", "filter") and not d.tentative and SEARCH not in d.candidates


@pytest.mark.parametrize("page", [None, *PLAN_PROGRAMS])
@pytest.mark.parametrize("names", ["AAI、CS、DS 和 INFO", "AAI、CS 和 DS", "CS、DS 和 INFO"])
def test_never_more_than_three_buttons(page, names):
    for template in (f"{names}整个硕士读完要几学分呀", f"{names}毕业一共要多少学分", f"{names}有哪几个方向"):
        assert len(resolve_scope(template, selected_program=page).candidates) <= 3


@pytest.mark.parametrize("page", [None, *PLAN_PROGRAMS])
@pytest.mark.parametrize("query", ["CS Align方向的必修课有哪些？", "Align方向的必修课有哪些", "CS Align方向的核心课"])
def test_align_rules_always_ask_about_align(page, query):
    d = resolve_scope(query, selected_program=page)
    assert (d.action, d.candidates) == ("clarify", ("plan:CS-Align", "other_program"))


def test_align_as_a_topic_is_still_a_modifier():
    """Opening this up misread the second sentence. 中文：全放开时第二句会带错，所以只认规则词。"""
    assert resolve_scope("Align方向的课有哪些").action == "search"
    assert resolve_scope("Align方向的课能算进 DS 的毕业学分吗").program == "DS"


@pytest.mark.parametrize("page", [None, *PLAN_PROGRAMS])
@pytest.mark.parametrize("query", ["Align方向的必修课能算进DS的毕业学分吗", "Align方向的核心课和 AAI 的比哪个难",
                                   "Align方向的必修课跟 Business Analytics 的一样吗"])
def test_align_rules_with_another_program_read_as_before(monkeypatch, page, query):
    """Another program named: every field as without the Align rule. 中文：有别的项目名时，逐字段跟没有这条一样。"""
    import re

    from schemas import program_scope

    now = resolve_scope(query, selected_program=page)
    monkeypatch.setattr(program_scope, "_ALIGN_RULES", re.compile("(?!)"))
    assert now == resolve_scope(query, selected_program=page)


S_ZH, S_EN = "不是问方案，搜课", "Not a plan question, search courses"


def _plain_search(query, *, selected_program=None, lang=None, choices=()):
    """What the same question gets when it is read as a plain search. 中文：同一句话直接判成搜课时的结果。"""
    from schemas.program_scope import ScopeDecision

    d = resolve_scope(query, selected_program=selected_program, lang=lang)
    return ScopeDecision("search", background=d.background, retrieval_query=query, lang=d.lang,
                         unlisted_names=d.unlisted_names, plan_question=d.plan_question)


def _what_the_model_gets(state, route, payload, labels):
    state.hybrid.calls.clear()
    state.prompts.clear()
    body, pages = _ask(state, route, payload, labels)
    body = {key: value for key, value in body.items() if not key.endswith("_ms")}
    return body, state.hybrid.calls[-1], state.prompts[-1] if route == "/chat" else None, pages


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("page,plan,query,labels,pages", [
    ("aai-ms", None, MAYBE, [S_ZH], [["Connect", "普通方向", S_ZH]]),
    ("ds-ms", None, MAYBE, ["其他方案", S_ZH],
     [["普通方向", "计算机科学方向", "其他方案"], ["数据设计与可视化方向", "工程理论与建模方向", S_ZH]]),
    ("cs-ms", None, CROSS, [S_ZH], [["计算机科学（CS）", "数据科学（DS）", S_ZH]]),
    ("cs-ms", "standard", CROSS, [S_ZH], [["计算机科学（CS）", "数据科学（DS）", S_ZH]]),
    (None, None, "毕业一共要多少学分", ["其他项目", S_ZH],
     [["应用人工智能（AAI）", "计算机科学（CS）", "其他项目"], ["数据科学（DS）", "信息系统（INFO）", S_ZH]]),
    (None, None, "How many credits do I need to graduate?", ["Other program", S_EN],
     [["Applied Artificial Intelligence (AAI)", "Computer Science (CS)", "Other program"],
      ["Data Science (DS)", "Information Systems (INFO)", S_EN]]),
])
def test_search_button_is_the_same_as_a_plain_search(world, monkeypatch, route, page, plan, query, labels, pages):
    """Same retrieval call, filters and model input as reading the question as a search. 中文：检索、过滤、给模型的材料都一样。"""
    from api import program_scope as api_scope

    payload = {"query": query, "program_id": page, **({"plan": _page_plan(world, page, plan)} if plan else {})}
    *clicked, seen = _what_the_model_gets(world, route, payload, labels)
    assert seen == pages
    monkeypatch.setattr(api_scope, "resolve_scope", _plain_search)
    *plain, _ = _what_the_model_gets(world, route, payload, [])
    if plain[2] is not None:
        # 4.10: read as a search without the click, the no-plan note goes above the answer and its section into the
        # prompt. 中文：4.10 起没点「搜课」直接判成搜课时，回答前面有那句，提示词多那一节。
        plain[2] = plain[2].replace(_NO_PLAN_NOTE, "")
    assert clicked == plain


@pytest.mark.parametrize("route", ROUTES)
def test_search_after_a_version_page_restores_the_page_plan(world, monkeypatch, route):
    """Reached only if a click leaves the question unsure; forced here. 中文：正常走不到，这里强制看不准，确认页面方案照样交给模型。"""
    from dataclasses import replace

    from api import program_scope as api_scope

    real = api_scope.resolve_scope
    payload = {"query": "INFO 毕业一共要多少学分", "program_id": "ds-ms", "plan": _page_plan(world, "ds-ms", "standard")}
    monkeypatch.setattr(api_scope, "resolve_scope", lambda *args, **kw: replace(real(*args, **kw), tentative=True))
    *clicked, seen = _what_the_model_gets(world, route, payload, ["信息系统（INFO）", S_ZH])
    assert seen[-1] == ["Bridge", "通用方向", S_ZH]
    monkeypatch.setattr(api_scope, "resolve_scope", _plain_search)
    *plain, _ = _what_the_model_gets(world, route, payload, [])
    assert clicked == plain and clicked[0]["plan_context"]["plan_id"].startswith("ds-ms")


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("page,plan,query,labels,plan_id", [
    ("cs-ms", "standard", "CS Align毕业到底要多少学分", ["CS Align"], "cs-ms-boston-2026-2027-align"),
    ("aai-ms", "connect", "我不是Connect，我读AAI，要修多少学分", ["普通 AAI"], "aai-ms-boston-2026-2027-standard"),
])
def test_a_click_on_a_page_with_search_settles_the_question(world, route, page, plan, query, labels, plan_id):
    body, _ = _ask(world, route, {"query": query, "program_id": page, "plan": _page_plan(world, page, plan)}, labels)
    assert body["plan_context"]["plan_id"] == plan_id


@pytest.mark.parametrize("route", ROUTES)
def test_a_chosen_program_is_not_offered_the_search_again(world, route):
    """Only the last page of programs offers it. 中文：没说项目时，只有项目的最后一页有「搜课」，选版本那页没有。"""
    for labels, page in ((["应用人工智能（AAI）"], ["Connect", "普通方向"]), (["其他项目"], ["数据科学（DS）", "信息系统（INFO）", S_ZH]),
                         (["其他项目", "信息系统（INFO）"], ["Bridge", "通用方向"])):
        pages = _ask(world, route, {"query": "毕业一共要多少学分"}, [*labels, page[-1]])[1]
        assert pages[len(labels)] == page


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("payload", [
    {"query": TWO_PROGRAMS[0]}, {"query": TWO_PROGRAMS[0], "program_id": "info-ms"},
    {"query": TWO_PROGRAMS[1], "program_id": "cs-ms", "standard": True}, {"query": TWO_PROGRAMS[2]},
])
def test_two_programs_named_answer_as_a_search(world, route, payload):
    if payload.pop("standard", False):
        payload["plan"] = _page_plan(world, "cs-ms", "standard")
    body = _post(world, route, payload)
    assert "scope" not in body and body["matched_via"] == "hybrid"


@pytest.mark.parametrize("page,plan_id,facts", [
    ("aai-ms", "aai-ms-boston-2026-2027-standard", ["总共 34 学分", "3.000"]),
    ("aai-ms", "aai-ms-boston-2026-2027-connect", ["总共 43 学分", "3.000"]),
    ("cs-ms", "cs-ms-boston-2026-2027-standard", ["32 semester hours", "3.000"]),
    ("cs-ms", "cs-ms-boston-2026-2027-align", ["36–44 semester hours", "3.000"]),
    ("ds-ms", "ds-ms-boston-2026-2027-standard", ["32 学分", "3.000"]),
    *(("ds-ms", f"ds-ms-boston-2026-2027-standard-{name}", ["32 学分", "3.000"])
      for name in ("computer-science", "data-design-visualization", "engineering-theory-modeling")),
    ("info-ms", "info-ms-boston-2026-2027-standard-general", ["32 学分", "3.000"]),
    ("info-ms", "info-ms-boston-2026-2027-bridge", ["36 学分", "3.000"]),
])
def test_the_chosen_plan_gives_the_model_total_credits_and_gpa(world, page, plan_id, facts):
    clicks = []
    while (response := world.client.post("/chat", json={"query": "毕业一共要多少学分", "program_id": page,
                                                         "scope_choices": clicks})).status_code == 409:
        buttons = response.json()["candidates"]
        pick = next((b for b in buttons if (b.get("plan") or {}).get("plan_id") == plan_id), None)
        clicks.append(_click(pick) if pick else {"id": "other_plan"})
    assert response.status_code == 200
    assert json.loads(response.text.splitlines()[0])["plan_context"]["plan_id"] == plan_id
    for fact in facts:
        assert fact in world.prompts[-1] or json.dumps(fact)[1:-1] in world.prompts[-1]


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


# What these read as before the fix, by page: a search, on the last courses when there are any.
# 中文：修之前的结果：搜课，有上一轮就接着上一轮的课。
UNCHANGED = {page: [("hybrid", plan), ("context", plan)]
             for page, plan in (("none", None), ("CS", None), ("CS+standard", "cs-ms-boston-2026-2027-standard"))}
LAST_TURN = {"context_course_ids": ["c-aai-6600"]}
PAGES = {"none": {}, "CS": {"program_id": "cs-ms"}, "CS+standard": {"program_id": "cs-ms"}}


def _seen(state, page, query, context):
    """Buttons, or how the chat answered. 中文：给的按钮，或者聊天怎么答的。"""
    payload = {"query": query, **PAGES[page], **(LAST_TURN if context else {})}
    if page == "CS+standard":
        payload["plan"] = _page_plan(state, "cs-ms", "standard")
    response = state.client.post("/chat", json=payload)
    if response.status_code == 409:
        return tuple(item["label"] for item in response.json()["candidates"])
    meta = _post(state, "/chat", payload)
    return meta["matched_via"], (meta.get("plan_context") or {}).get("plan_id")


@pytest.mark.parametrize("context", [False, True])
@pytest.mark.parametrize("page", PAGES)
@pytest.mark.parametrize("query", ["How many credits does it take to graduate?",
                                   "How many credits does it take to graduate from the CS program?",
                                   "How many electives does it take to finish the MSCS?",
                                   "How many credits does it take in total to finish my masters?",
                                   "Can you tell me how many credits it takes to graduate?"])
def test_does_it_take_reads_like_do_i_need(world, query, page, context):
    # The "it" in "does it take" points at nothing, first turn or not. 中文：「does it take」的 it 不指任何东西，有没有上一轮都一样。
    assert _seen(world, page, query, context) == _seen(world, page, query.replace("does it take", "do I need").replace(
        "it takes", "I need"), context)


@pytest.mark.parametrize("query", ["How many credits is the INFO bridge program, is it 36?",
                                   "Is it required to do a capstone in the CS program?"])
def test_an_unsure_it_is_a_follow_up_only_after_a_last_turn(world, query):
    first = _seen(world, "none", query, False)
    assert isinstance(first, tuple) and first[-1] == "Not a plan question, search courses"
    assert _seen(world, "none", query, True) == ("context", None)


@pytest.mark.parametrize("page", PAGES)
@pytest.mark.parametrize("query", ["does it have a capstone", "how long does it take to finish the homework",
                                   "这门课几个学分"])
def test_other_its_read_as_before(world, query, page):
    assert [_seen(world, page, query, context) for context in (False, True)] == UNCHANGED[page]


@pytest.mark.parametrize("page", PAGES)
@pytest.mark.parametrize("query", ["What does it take to earn credit for the course?",
                                   "For the course, what does it take to earn credit in my program?",
                                   "What does it take to earn credit in my program for the courses?"])
def test_credit_for_the_last_course_is_a_follow_up(world, query, page):
    # This "it takes" is about that course. 中文：这个「it takes」问的是上一门课。
    assert _seen(world, page, query, True) == UNCHANGED[page][1]


def test_its_total_asks_for_the_plan_only_without_a_last_turn(world):
    # On a CS page with no last turn there is nothing for 它 to point at. 中文：选着 CS、没有上一轮时，「它」无所指。
    assert _seen(world, "CS", "它一共多少学分", False) == ("Align", "普通方向", "不是问方案，搜课")
    assert _seen(world, "CS", "它一共多少学分", True) == ("context", None)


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
    # Not found by a search: a follow-up lists the last turn's courses. 中文：接着上一轮追问，列的是上一轮的课，不是搜到的。
    assert _answer(world, {"query": "这几门课里哪些是核心课", "context_course_ids": ["c-aai-6600"]}) == "fixed answer"
    assert world.frames[0]["matched_via"] == "context"
    # 4. Nothing found. 中文：没搜到课。
    world.hybrid.ids = []
    assert _answer(world, {"query": query}) == "fixed answer"


@pytest.mark.parametrize("payload,clicks,shown", [
    ({"query": "Business Analytics 的核心课有哪些？"}, [], True),
    ({"query": "What are the core courses in Business Analytics?"}, [], True),
    ({"query": "数据库方向的课"}, [], False),
    ({"query": MAYBE, "program_id": "aai-ms", "plan": "standard"}, [], False),
    ({"query": "MS in Business Analytics 的核心课有哪些？"}, [], False),
    ({"query": MAYBE, "program_id": "aai-ms"}, [{"id": SEARCH}], False),
    ({"query": "毕业一共要多少学分"}, [{"id": "other_program"}, {"id": SEARCH}], False),
    ({"query": "这几门课里哪些是核心课", "context_course_ids": ["c-aai-6600"]}, [], False),
])
def test_the_model_is_told_about_the_note_only_when_it_is_shown(world, payload, clicks, shown):
    """4.10: the prompt gets its no-plan section exactly when the answer starts with the note. 中文：回答前面加了那句，
    提示词里才有那一节；附了方案、点了「搜课」、没收录的项目、接着上一轮问的，都没有。"""
    if "plan" in payload:
        payload = {**payload, "plan": _page_plan(world, "aai-ms", payload["plan"])}
    world.prompts.clear()
    answer = _answer(world, payload, clicks)
    assert len(world.prompts) == 1 and answer.startswith((NOTE_ZH, NOTE_EN)) is shown
    assert world.prompts[0].splitlines().count("# No program plan used (instructions)") == int(shown)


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
