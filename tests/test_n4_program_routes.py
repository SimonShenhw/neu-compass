"""N4 route and wire contracts with SQLite fixtures, deterministic retrieval and fake tokens.

中文：两个入口共用内存合成库、可记录过滤条件的检索器和假流。
"""

import json
from pathlib import Path
from urllib.parse import urljoin

import pytest
from structlog.testing import capture_logs

from api.dependencies import get_model_budget
from api.models import ScopeConfirmation
from api.program_scope import plan_selection
from api.routes import chat, search
from config import settings
from db.alias_repository import AliasRepository
from db.program_plan_repository import PlanResolution, ProgramPlanRepository
from db.program_repository import ProgramRepository
from db.repository import CourseRepository
from eval.n4_program_scope import load_cases
from rag.filters import filter_course_ids, scope_filters
from schemas.alias import Alias, AliasReviewStatus, AliasSource, AliasType
from schemas.course import Course
from schemas.plan_selection import PLAN_SELECTION_MESSAGES
from schemas.program import Program
from schemas.program_plan import ProgramPlan
from schemas.program_policy import DS_COLLEGES
from schemas.program_scope import _FOUNDATIONAL_INTENT_RE, ScopeDecision
from tests import test_retrieval_decision_parity as parity
from tests.plan_draft_support import seed_documents
from tests.test_answer_checks import CATALOG

decision_client = parity.decision_client
ROUTES = ("/chat", "/search")
CASES = {case["case_id"][-3:]: case for case in load_cases()["cases"]}


@pytest.fixture
def world(decision_client):
    state = decision_client
    state.programs = ProgramRepository(state.conn)
    state.plans = ProgramPlanRepository(state.conn)
    for code in ("CS", "DS", "AAI", "INFO"):
        state.programs.add_program(Program(program_id=code.lower(), prefix=code, full_name=f"Test {code}"))
    state.client.app.dependency_overrides[get_model_budget] = lambda: None
    return state


def _plan(state, key, *, program="ds", direction=None, campus="boston", pathway="standard",
          code="CS 5800", rules=None, checked=True, notes="Synthetic rules"):
    plan = ProgramPlan(
        plan_id=key, program_id=program, campus=campus, catalog_year="2026-2027",
        pathway=pathway, concentration=direction, source_title="Synthetic test",
        source_url=urljoin(CATALOG, "/graduate/synthetic/"), source_catalog_year="2026-2027",
        source_excerpt="Synthetic example", captured_on="2026-01-01", notes=notes,
        checked_on="2026-01-02" if checked else None, checked_by="fixture" if checked else None,
        review_status="source_checked" if checked else "draft",
        requirements=rules or {"kind": "course", "label": "Core", "course_code": code},
    )
    state.plans.store(plan)
    return plan


def _post(state, route, payload, status=200):
    response = state.client.post(route, json=payload)
    assert response.status_code == status, response.text
    if status != 200 or route == "/search":
        return response.json()
    assert response.headers["content-type"].startswith("application/x-ndjson")
    frames = [json.loads(line) for line in response.text.splitlines()]
    assert frames[0]["type"] == "meta" and frames[-1]["type"] == "done"
    assert all(frame["type"] == "token" for frame in frames[1:-1])
    state.frames = frames
    return frames[0]


def _click(button):
    return {key: button[key] for key in ("id", "plan") if key in button}


def _codes(body):
    return [hit["primary_code"] for hit in body["results"]]


def _forbidden(*args, **kwargs):
    pytest.fail("unexpected retrieval or generation")


def test_shared_regex_and_openapi_contract(world):
    assert chat._FOUNDATIONAL_INTENT_RE is _FOUNDATIONAL_INTENT_RE
    doc = world.client.app.openapi()
    schemas = doc["components"]["schemas"]
    for name in ("ChatRequest", "SearchRequest"):
        assert {"program_id", "plan", "scope_choices"} <= schemas[name]["properties"].keys()
        assert "scope_choices" not in schemas[name]["required"]
    conflicts = [doc["paths"][route]["post"]["responses"]["409"] for route in ROUTES]
    assert conflicts[0] == conflicts[1]
    # Follow the shared component instead of relying on a generated operation title.
    # 中文：仍严格比两路整体，再沿共同引用核对两个分支，避免绑定自动生成的标题。
    assert conflicts[0]["content"]["application/json"]["schema"]["$ref"] == "#/components/schemas/ScopeConflict"
    assert {item["$ref"] for item in schemas["ScopeConflict"]["anyOf"]} == {
        "#/components/schemas/ScopeConfirmation", "#/components/schemas/PlanRefusal",
    }
    for route in ROUTES:
        for status in ("404", "422"):
            error = doc["paths"][route]["post"]["responses"][status]
            assert error["content"]["application/json"]["schema"]["$ref"] == "#/components/schemas/ErrorResponse"
    for name in ("SearchHitOut", "SearchResponse"):
        assert {"program", "department"} <= set(schemas[name]["properties"]["matched_via"]["enum"])
    assert "plan_references" not in schemas["SearchResponse"]["properties"]


@pytest.mark.parametrize("number", ["064", "065", "066", "067", "068", "073", "076", "077", "078"])
def test_confirm_before_retrieval_and_replay_each_button(world, monkeypatch, number):
    case = CASES[number]
    payload = {"query": case["query"], "program_id": (case["selected_program"] or "").lower() or None}
    with monkeypatch.context() as patch, capture_logs() as logs:
        for module in (chat, search):
            patch.setattr(module, "normalize_query_to_course_ids", _forbidden)
        patch.setattr(CourseRepository, "get_batch", _forbidden)
        patch.setattr(world.hybrid, "search", _forbidden)
        first, second = (_post(world, route, payload, 409) for route in ROUTES)
    assert first == second
    ScopeConfirmation.model_validate(first)
    assert first["lang"] == case["lang"]
    assert first["reason"] == ("program_conflict" if number in ("068", "073") else "program_ambiguous")
    assert [item["id"] for item in first["candidates"]] == case["expected"][0]["candidates"]
    assert not world.prompts and not world.rescue_calls
    assert case["query"] not in json.dumps(logs, ensure_ascii=False)
    assert world.conn.execute("SELECT count(*) FROM query_log").fetchone()[0] == 0
    for route in ROUTES:
        for button in first["candidates"]:
            retry = {**payload, "scope_choices": [_click(button)]}
            if button["type"] == "other":
                page = _post(world, route, retry, 409)
                assert len(page["candidates"]) == 3
                assert button["id"] not in {item["id"] for item in page["candidates"]}
                retry["scope_choices"].append(_click(page["candidates"][0]))
            _post(world, route, retry)


@pytest.mark.parametrize("route", ROUTES)
def test_filter_union_exclusion_before_k_and_retry(world, route):
    state = world
    state.reranker.scores = [0.0] * 3
    state.enable_rescue()
    query = "只看 CS 和 DS 开的课，不要 AAI 的课，图论"
    body = _post(world, route, {"query": query, "credits": 4, "k": 1})
    limits = {"primary_code_prefixes": ["CS", "DS"], "excluded_code_prefixes": ["AAI"], "credits": 4}
    assert [call[1] for call in state.hybrid.calls] == [limits, limits]
    assert state.rescue_calls == [query]
    assert body["scope"] == {"action": "filter", "include": ["CS", "DS"], "exclude": ["AAI"]}
    assert all(call[0] == query for call in state.reranker.calls)


@pytest.mark.parametrize("route", ROUTES)
def test_no_implicit_prefix_and_filtered_out_anchor(world, route):
    for query in ("CS opaque topic", "CS 9999", "我是数据科学专业，想学机器学习"):
        _post(world, route, {"query": query})
        assert world.hybrid.calls[-1][:2] == (query, {})
    _post(world, route, {"query": "planning courses like CS 5800", "credits": 3})
    assert world.hybrid.calls[-1][1] == {"credits": 3}
    body = _post(world, route, {"query": "不要 CS 的课"})
    assert world.hybrid.calls[-1][1] == {"excluded_code_prefixes": ["CS"]}
    assert "CS 5800" not in _codes(body)
    body = _post(world, route, {"query": "只看 DS 的课，CS 5800 DS 5220", "k": 1})
    assert body["matched_via"] == "alias" and _codes(body) == ["DS 5220"]


def test_sql_boundaries_and_bound_parameters(world):
    repo = CourseRepository(world.conn)
    repo.insert(Course(course_id="test-csye", primary_code="CSYE 6600", primary_name="Systems", credits=4))
    repo.mark_indexed("test-csye")
    limits = scope_filters(ScopeDecision("filter", include=("CS", "DS", "CS"), exclude=("AAI", "AAI")))
    assert set(filter_course_ids(world.conn, limits)) == {"c-cs-5800", "c-ds-5220"}
    assert scope_filters(ScopeDecision("filter", include=("DS",))) == {"primary_code_prefix": "DS"}
    assert filter_course_ids(world.conn, {"excluded_code_prefixes": ["CS", "DS"], "credits": 4}) == ["test-csye"]
    assert filter_course_ids(world.conn, {}, primary_codes=[]) == []
    codes = ["DS 5220", *[f"CS {n}" for n in range(7000, 7450)], "CS 5800", "DS 5220"]
    assert filter_course_ids(world.conn, {}, primary_codes=codes) == ["c-ds-5220", "c-cs-5800"]
    with pytest.raises(ValueError):
        filter_course_ids(world.conn, {"primary_code_prefixes": ["CS", "%"]})


def test_context_filters_before_truncation(world, monkeypatch):
    monkeypatch.setattr(chat, "is_followup_query", lambda _: True)
    body = _post(world, "/chat", {"query": "只看 DS 的课", "k": 1, "context_course_ids": parity.IDS})
    assert body["matched_via"] == "context" and _codes(body) == ["DS 5220"]
    assert not world.hybrid.calls


@pytest.mark.parametrize("route", ROUTES)
def test_rules_use_primary_codes_not_department_and_never_claim_seed(world, route):
    rules = {"kind": "all_of", "label": "Rules", "children": [
        {"kind": "course", "label": "Core", "course_code": "DS 5220"},
        {"kind": "select", "label": "Pool", "min_courses": 1,
         "course_codes": ["AAI 6600", "CS 5800", "DS 5220"], "excluded_course_codes": ["AAI 6600"]},
    ]}
    plan = _plan(world, "rules", rules=rules)
    _plan(world, "draft", direction="Draft", checked=False)
    body = _post(world, route, {"query": CASES["004"]["query"]})
    assert body["matched_via"] == "program" and _codes(body) == ["DS 5220", "CS 5800"]
    assert body["plan_context"]["plan_id"] == plan.plan_id
    positions = body["plan_context"]["placements"]
    assert positions["c-ds-5220"][0]["relation"] == "required"
    assert positions["c-cs-5800"][0]["relation"] == "select_candidate"
    if route == "/chat":
        assert all("program_seed_unverified" not in h["answer_evidence"]["warnings"] for h in body["results"])
        assert "Test DS" in world.prompts[-1] and "CS 5800" in world.prompts[-1]
    else:
        assert body["rejection_reason"] is None
        assert all(h["matched_via"] == "program" for h in body["results"])
    limited = _post(world, route, {"query": "MSDS 必修课", "k": 1})
    assert _codes(limited) == ["DS 5220"] and limited["scope"]["omitted"] == 1
    by_term = _post(world, route, {"query": "MSDS 必修课", "k": 1, "term": "Spring 2026"})
    assert _codes(by_term) == ["CS 5800"]
    focus = _post(world, route, {"query": CASES["005"]["query"]})
    assert _codes(focus) == ["CS 5800"] and focus["scope"]["course_focus"] == ["CS"]
    world.conn.execute("UPDATE courses SET status='pending' WHERE course_id='c-cs-5800'")
    assert not _post(world, route, {"query": CASES["005"]["query"]})["results"]
    assert not world.hybrid.calls and not world.reranker.calls


def test_search_plan_placements_can_reach_search_k(world):
    repo = CourseRepository(world.conn)
    codes = [f"DS {n}" for n in range(7000, 7021)]
    for index, code in enumerate(codes):
        cid = f"test-course-{index}"
        repo.insert(Course(course_id=cid, primary_code=code, primary_name="Synthetic"))
        repo.mark_indexed(cid)
    _plan(world, "long", rules={"kind": "select", "label": "Pool", "course_codes": codes, "min_courses": 1})
    body = _post(world, "/search", {"query": "MSDS 必修", "k": 50})
    assert _codes(body) == codes and len(body["plan_context"]["placements"]) == 21


@pytest.mark.parametrize("route", ROUTES)
def test_identity_credit_and_program_schedule_are_distinct(world, route):
    plan = _plan(world, "credit", program="cs", code="DS 5220")
    payload = {"program_id": "cs", "plan": plan_selection(plan).model_dump()}
    body = _post(world, route, {**payload, "query": CASES["069"]["query"]})
    assert _codes(body) == ["DS 5220"]
    assert body["plan_context"]["placements"]["c-ds-5220"][0]["relation"] == "required"
    missing = _post(world, route, {**payload, "query": "DS 9999 能算学分吗"})
    assert missing["matched_via"] == "empty" and not world.hybrid.calls
    assert missing["plan_context"]["placements"] == {}
    body = _post(world, route, {**payload, "query": CASES["070"]["query"]})
    assert _codes(body) == ["DS 5220"] and world.hybrid.calls[-1][1] == {"primary_code_prefix": "DS"}
    assert body["plan_context"]["plan_id"] == "credit"
    _plan(world, "ds-version")
    conflict = {**payload, "query": CASES["068"]["query"]}
    buttons = _post(world, route, conflict, 409)["candidates"]
    switched = _post(world, route, {**conflict, "scope_choices": [_click(buttons[1])]})
    assert switched["notices"] == ["program_schedule_unverified"] and world.hybrid.calls[-1][1] == {}
    assert switched["plan_context"]["plan_id"] == "ds-version"
    again = _post(world, route, {**payload, "query": "CS 5800"})
    assert again["plan_context"]["plan_id"] == "credit"


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("sep", ["-", "–", "—", "‑", "−", "+", "_", "＿", "  "])
def test_a_plan_question_keeps_the_department_however_the_code_is_written(world, route, sep):
    # 5220 alone is a nickname of DS 5220, which this plan requires. 中文：光写 5220 是 DS 5220 的俗称，而这份方案正好要求它。
    AliasRepository(world.conn).add(Alias(
        alias_text="5220", alias_type=AliasType.SLANG, primary_course_id="c-ds-5220",
        source=AliasSource.MANUAL, review_status=AliasReviewStatus.APPROVED,
    ))
    plan = _plan(world, "credit", program="cs", code="DS 5220")
    payload = {"program_id": "cs", "plan": plan_selection(plan).model_dump()}
    for query in (f"CS{sep}5220 是必修吗", f"CS{sep}5220 能算学分吗"):
        body = _post(world, route, {**payload, "query": query})
        assert _codes(body) == [] and body["plan_context"]["placements"] == {}, query
    assert _codes(_post(world, route, {**payload, "query": f"DS{sep}5220 是必修吗"})) == ["DS 5220"]


@pytest.mark.parametrize("route", ROUTES)
def test_exact_version_paging_revalidation_and_selected_priority(world, route):
    first = _plan(world, "v1", direction="Data", campus="boston")
    _plan(world, "v2", direction="Systems", code="DS 5220")
    _plan(world, "v3", direction="Data", campus="seattle", code="AAI 6600")
    _plan(world, "v4", direction="Theory", code="DS 5220")
    payload = {"query": "MSDS 必修课", "program_id": "ds"}
    result = _post(world, route, payload, 409)
    a, b, more = result["candidates"]
    assert a["label"] == "Data · boston" and b["label"] == "Systems"
    assert a["plan"] == plan_selection(first).model_dump(mode="json")
    assert more["id"] == "other_plan" and more["type"] == "other"
    later = {**payload, "scope_choices": [_click(more)]}
    page = _post(world, route, later, 409)["candidates"]
    assert len(page) == 2 and "seattle" in page[-1]["label"]
    assert not world.prompts and not world.hybrid.calls
    for bad in ({"id": a["id"]}, _click(page[-1]), {**_click(a), "plan": b["plan"]},
                {**_click(a), "plan": {**a["plan"], "plan_content_sha256": "0" * 64}}):
        _post(world, route, {**payload, "scope_choices": [bad]}, 422)
    assert world.conn.execute("SELECT count(*) FROM query_log").fetchone()[0] == 0
    selected = _post(world, route, {**payload, "plan": a["plan"]})
    assert _codes(selected) == ["CS 5800"]
    clicked = _post(world, route, {**payload, "scope_choices": [_click(more), _click(page[-1])]})
    assert _codes(clicked) == ["AAI 6600"] and clicked["plan_context"]["plan_id"] == "v3"
    # Same ID, changed revision. The old button cannot acknowledge the replacement.
    # 中文：编号不变但内容更新，旧按钮不能代为确认新版本。
    _plan(world, "v1", direction="Data", notes="Revision")
    refreshed = _post(world, route, {**payload, "scope_choices": [_click(a)]}, 409)
    assert refreshed["candidates"][0]["plan"] != a["plan"]
    assert refreshed["reason"] == "program_ambiguous"


@pytest.fixture
def seeded(decision_client):
    """The repository's own checked plans instead of synthetic ones. 中文：存入仓库里真实的种子方案，不用合成方案。"""
    state = decision_client
    programs, plans = ProgramRepository(state.conn), ProgramPlanRepository(state.conn)
    for code in ("CS", "DS", "INFO"):
        programs.add_program(Program(program_id=f"{code.lower()}-ms", prefix=code, full_name=f"Test {code}"))
    for _, plan in seed_documents():
        plans.store(plan)
    state.client.app.dependency_overrides[get_model_budget] = lambda: None
    return state


DS_CODES = [None, "computer-science", "data-design-visualization", "engineering-theory-modeling"]


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("query,labels,codes", [
    ("MSDS 必修课有哪些？", ["普通方向", "计算机科学方向", "数据设计与可视化方向", "工程理论与建模方向"], DS_CODES),
    ("Which courses are required for MSDS?", ["Standard", "Computer Science", "Data Design and Visualization",
                                              "Engineering Theory and Modeling"], DS_CODES),
    ("MSIS 必修课有哪些？", ["Bridge", "通用方向"], [None, "general"]),
    ("Which courses are required for MSIS?", ["Bridge", "General"], [None, "general"]),
    ("MSCS 必修课有哪些？", ["Align", "普通方向"], [None, None]),
    ("Which courses are required for MSCS?", ["Align", "Standard"], [None, None]),
])
def test_version_buttons_name_each_direction_and_send_back_its_code(seeded, route, query, labels, codes):
    page = _post(seeded, route, {"query": query}, 409)["candidates"]
    more = [_click(item) for item in page if item["type"] == "other"]
    buttons = page[:2]
    if more:
        buttons += _post(seeded, route, {"query": query, "scope_choices": more}, 409)["candidates"]
    assert [button["label"] for button in buttons] == labels
    # Only the text changes. The ID and the plan sent back keep the stored code.
    # 中文：只换显示的文字，按钮编号和回传的方案仍是原来的代号。
    assert [button["plan"]["concentration"] for button in buttons] == codes
    for button in buttons:
        plan = button["plan"]
        assert button["id"] == f"version:{plan['plan_id']}:{plan['plan_content_sha256']}"
        body = _post(seeded, route, {"query": query, "scope_choices": [
            *(more if button not in page else []), _click(button)]})
        assert {key: body["plan_context"][key] for key in ("plan_id", "concentration")} == {
            key: plan[key] for key in ("plan_id", "concentration")}


@pytest.mark.parametrize("route", ROUTES)
def test_a_direction_without_a_name_shows_its_code(world, route):
    _plan(world, "core")
    _plan(world, "new", direction="quantum-computing", code="DS 5220")
    for query, standard in (("MSDS 必修课", "普通方向"), ("Which courses are required for MSDS?", "Standard")):
        page = _post(world, route, {"query": query}, 409)["candidates"]
        assert [button["label"] for button in page] == [standard, "quantum-computing"]


@pytest.mark.parametrize("route", ROUTES)
def test_a_named_direction_at_two_campuses_keeps_its_name(world, route):
    _plan(world, "v1", direction="computer-science", campus="boston")
    _plan(world, "v2", direction="computer-science", campus="seattle", code="DS 5220")
    for query, name in (("MSDS 必修课", "计算机科学方向"), ("Which courses are required for MSDS?", "Computer Science")):
        page = _post(world, route, {"query": query}, 409)["candidates"]
        assert [button["label"] for button in page] == [f"{name} · boston", f"{name} · seattle"]


def test_every_direction_in_the_seed_files_has_a_name():
    """A new seed with an unnamed direction fails here, before students see the code.
    中文：新种子里有没配名字的方向，先在这里失败，不等学生看到代号。
    """
    from schemas.program_names import DIRECTION_NAMES

    folder = Path(__file__).resolve().parents[1] / "data/program_plan_seed"
    rows = [row for path in sorted(folder.glob("*.json")) for row in json.loads(path.read_text(encoding="utf-8"))]
    codes = {row["concentration"] for row in rows if row.get("concentration")}
    assert codes == {*DS_COLLEGES, "general"} and codes <= DIRECTION_NAMES.keys()
    assert {code: DIRECTION_NAMES[code].en for code in DS_COLLEGES} == {
        code: name for code, (_, name) in DS_COLLEGES.items()}
    # Buttons with the same text cannot be told apart. 中文：两个按钮文字相同就分不出来。
    taken = ["普通方向", "Standard", "Align", "Bridge"]
    for names in ([row.zh for row in DIRECTION_NAMES.values()], [row.en for row in DIRECTION_NAMES.values()]):
        assert len({*names, *taken}) == len(names) + len(taken)


@pytest.mark.parametrize("route", ROUTES)
def test_version_choice_depends_on_the_question(world, route):
    # Two directions share one core course but name different second courses.
    # 中文：两个方向第一门必修相同，第二门不同。只核对第一门时无需选方向。
    for key, code in (("data", "DS 5220"), ("theory", "AAI 6600")):
        _plan(world, key, direction=key, rules={
            "kind": "all_of", "label": "Core", "children": [
                {"kind": "course", "label": "Shared", "course_code": "CS 5800"},
                {"kind": "course", "label": "Second", "course_code": code},
            ],
        })
    body = _post(world, route, {"query": "CS 5800 能算学分吗？", "program_id": "ds"})
    assert _codes(body) == ["CS 5800"]
    assert body["plan_context"]["placements"]["c-cs-5800"][0]["relation"] == "required"
    # M1. The same shared course can be the subject or just a completed example.
    # 中文：问这门课本身只查它的位置，问其余必修不能沿用前一句的课号。
    for query in ("CS 5800 是 MSDS 的必修课吗？", "Is CS 5800 required for MSDS?"):
        one = _post(world, route, {"query": query, "program_id": "ds"})
        assert _codes(one) == ["CS 5800"]
    for query in ("DS 5220 能算学分吗？", "MSDS 必修课", "I took CS 5800. What else is required for MSDS?"):
        conflict = _post(world, route, {"query": query, "program_id": "ds"}, 409)
        assert [c["label"] for c in conflict["candidates"]] == ["data", "theory"]
    assert not world.hybrid.calls
    schedule = _post(world, route, {"query": CASES["071"]["query"]})
    assert schedule["notices"] == ["program_schedule_unverified"] and "plan_context" not in schedule
    assert world.hybrid.calls[-1][1] == {}


@pytest.mark.parametrize("route", ROUTES)
def test_the_completed_course_is_not_the_subject_of_the_requirement(world, route):
    _plan(world, "core", code="CS 5800")
    query = "已修 DS 5220。CS 5800 是 MSDS 的必修课吗？"
    body = _post(world, route, {"query": query, "program_id": "ds"})
    assert _codes(body) == ["CS 5800"]


@pytest.mark.parametrize("route", ROUTES)
def test_a_second_course_can_be_the_only_reason_to_ask_for_a_direction(world, route):
    for key, code in (("data", "DS 5220"), ("theory", "AAI 6600")):
        _plan(world, key, direction=key, rules={
            "kind": "all_of", "label": "Core", "children": [
                {"kind": "course", "label": "Shared", "course_code": "CS 5800"},
                {"kind": "course", "label": "Second", "course_code": code},
            ],
        })
    payload = {"query": "CS 5800 和 DS 5220 能算学分吗？", "program_id": "ds"}
    choices = _post(world, route, payload, 409)["candidates"]
    assert [c["label"] for c in choices] == ["data", "theory"]
    body = _post(world, route, {**payload, "scope_choices": [_click(choices[1])]})
    assert _codes(body) == ["CS 5800", "DS 5220"]


@pytest.mark.parametrize("route", ROUTES)
def test_a_shared_old_code_returns_each_current_course_in_the_plan(world, route):
    _plan(world, "core", code="AAI 6600")
    for cid in ("c-cs-5800", "c-ds-5220"):
        AliasRepository(world.conn).add(Alias(
            alias_text="CS 5999", alias_type=AliasType.RENAME, primary_course_id=cid,
            source=AliasSource.MANUAL, review_status=AliasReviewStatus.APPROVED,
        ))
    body = _post(world, route, {"query": "CS 5999 能算学分吗", "program_id": "ds"})
    assert sorted(_codes(body)) == ["CS 5800", "DS 5220"]


@pytest.fixture
def numbered(world):
    for code in ("IS 6200", "OR 6200", "ME 6200", "GET 6200", "BIOT 5800"):
        cid = "c-" + code.lower().replace(" ", "-")
        CourseRepository(world.conn).insert(Course(
            course_id=cid, primary_code=code, primary_name=code,
        ))
        CourseRepository(world.conn).mark_indexed(cid)
    for number, cid in (("6600", "c-aai-6600"), ("5800", "c-cs-5800"), ("5220", "c-ds-5220")):
        AliasRepository(world.conn).add(Alias(
            alias_text=number, alias_type=AliasType.SLANG, primary_course_id=cid,
            source=AliasSource.MANUAL, review_status=AliasReviewStatus.APPROVED,
        ))
    return world


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("query", [
    "Does 6600 count toward my degree?", "Will 6600 count toward my degree?",
    "If I take 6600, will it count toward my degree?", "AAI 6600 能算学分吗",
    "get 6600 能算学分吗", "ｅｃｅ　６６００ 能算学分吗", "eCe 6600 能算学分吗",
    "iS 6600 能算学分吗", "ece-6600 能算学分吗",
    "AA-6600 能算学分吗", "ECE-6600 能算学分吗", "ECE_6600 能算学分吗", "ECE+6600 能算学分吗",
    "Is Algo 6600 required for MSDS?",
])
def test_number_in_prose_asks_for_the_direction_then_finds_the_course(numbered, route, query):
    _plan(numbered, "data", direction="data", code="AAI 6600")
    _plan(numbered, "theory", direction="theory", code="DS 5220")
    payload = {"query": query, "program_id": "ds"}
    choices = _post(numbered, route, payload, 409)["candidates"]
    assert [c["label"] for c in choices] == ["data", "theory"]
    # Even the plan without this requirement must answer about the requested course.
    # 中文：即使选了不要求这门课的方向，仍应回答所问的课。
    body = _post(numbered, route, {**payload, "scope_choices": [_click(choices[1])]})
    assert _codes(body) == ["AAI 6600"]


@pytest.mark.parametrize("route", ROUTES)
def test_a_courses_own_credits_never_wait_for_a_direction(numbered, route):
    # The number stands between Chinese characters. 中文：号码夹在汉字中间也认得出，课程本身几个学分跟方向无关。
    _plan(numbered, "data", direction="data", code="AAI 6600")
    _plan(numbered, "theory", direction="theory", code="DS 5220")
    body = _post(numbered, route, {"query": "这门6600算几个学分", "program_id": "ds"})
    assert body["matched_via"] == "alias" and _codes(body) == ["AAI 6600"]


@pytest.mark.parametrize("route", ROUTES)
def test_program_heading_before_a_number_still_asks_for_direction(numbered, route):
    _plan(numbered, "data", direction="data", code="DS 5220")
    _plan(numbered, "theory", direction="theory", code="AAI 6600")
    payload = {"query": "MSDS — 5220 能算学分吗", "program_id": "ds"}
    choices = _post(numbered, route, payload, 409)["candidates"]
    assert [c["label"] for c in choices] == ["data", "theory"]
    body = _post(numbered, route, {**payload, "scope_choices": [_click(choices[1])]})
    assert _codes(body) == ["DS 5220"]


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("code, listed", [
    ("ECE 6600", "ECE 6600"), ("ｅｃｅ６６００", "ECE 6600"), ("ＥＣＥ　６６００", "ECE 6600"),
    ("TAKE 6600", "TAKE 6600"),
])
def test_an_unlisted_code_can_still_distinguish_two_plans(numbered, route, code, listed):
    _plan(numbered, "data", direction="data", code=listed)
    _plan(numbered, "theory", direction="theory", code="AAI 6600")
    payload = {"query": f"{code} 能算学分吗", "program_id": "ds"}
    choices = _post(numbered, route, payload, 409)["candidates"]
    body = _post(numbered, route, {**payload, "scope_choices": [_click(choices[0])]})
    assert body["matched_via"] == "empty" and _codes(body) == []


@pytest.mark.parametrize("route", ROUTES)
def test_a_repeated_number_does_not_add_another_departments_course_to_the_plan(numbered, route):
    _plan(numbered, "data", code="CS 5800")
    for text, codes in [
        ("BIOT 5800（简称5800）", ["BIOT 5800"]), ("DS 5800 和 5800课", ["CS 5800"]),
        ("Does 5800", ["CS 5800"]), ("ds-5800", []), ("IS 5800", []),
        ("Fall 2026", ["CS 5800"]), ("CS 2026", ["CS 5800"]),
    ]:
        body = _post(numbered, route, {"query": f"{text} 能算学分吗", "program_id": "ds"})
        assert _codes(body) == codes, text


def test_prompt_distinguishes_student_unique_and_equivalent_plans(world):
    """M3. Name the source even when the plan ID stays the same. 中文：同一方案也要区分怎么选出的。"""
    first = _plan(world, "one", direction="data")
    question = {"query": "MSDS 必修课"}

    def source(**fields):
        _post(world, "/chat", {**question, **fields})
        prompt = world.prompts[-1]
        data = prompt.split("# Program plan (JSON DATA)\n", 1)[1].split("\n\n#", 1)[0]
        return json.loads(data)["selection_source"]

    assert "only verified plan" in source()
    assert "student explicitly selected" in source(program_id="ds", plan=plan_selection(first).model_dump())
    _plan(world, "two", direction="theory")
    assert "agree for this question" in source()
    _plan(world, "two", direction="theory", code="DS 5220")
    page = _post(world, "/chat", question, 409)
    assert "student explicitly selected" in source(scope_choices=[_click(page["candidates"][0])])


@pytest.mark.parametrize("route", ROUTES)
def test_matching_answers_and_path_choices(world, route):
    _plan(world, "one", program="cs")
    _plan(world, "two", program="cs", pathway="align")
    assert _post(world, route, {"query": "MSCS 必修课"})["plan_context"]["program_id"] == "cs"
    _plan(world, "two", program="cs", pathway="align", code="DS 5220")
    payload = {"query": CASES["078"]["query"], "program_id": "cs"}
    chosen = _post(world, route, {**payload, "scope_choices": [{"id": "plan:CS-Align"}]})
    assert chosen["plan_context"]["pathway"] == "align" and _codes(chosen) == ["DS 5220"]
    options = _post(world, route, {"query": "MSCS 必修课"}, 409)["candidates"]
    assert {item["label"] for item in options} == {"普通方向", "Align"}
    verified = _post(world, route, {**payload, "plan": options[0]["plan"]})
    assert verified["plan_context"]["plan_id"] == options[0]["plan"]["plan_id"]


def test_late_program_ambiguity_returns_safe_buttons(world, monkeypatch):
    from db.program_repository import ProgramAmbiguous

    def ambiguous(*args, **kwargs):
        raise ProgramAmbiguous("private-marker", [
            world.programs.get_program("cs"),
            Program(program_id="second", prefix="CS", full_name="Second"),
        ])

    monkeypatch.setattr(chat, "_retrieve", ambiguous)
    body = _post(world, "/chat", {"query": "Algo"}, 409)
    assert "private-marker" not in json.dumps(body)
    assert body["reason"] == "program_ambiguous" and body["result"] == "needs_confirmation"
    assert [item["id"] for item in body["candidates"]] == ["program_id:cs", "program_id:second"]
    assert not world.prompts


@pytest.mark.parametrize("route", ROUTES)
def test_same_prefix_and_forged_replay(world, route):
    world.programs.add_program(Program(program_id="second", prefix="CS", full_name="Second"))
    query = {"query": "CS first semester"}
    page = _post(world, route, query, 409)["candidates"]
    assert [b["id"] for b in page] == ["program_id:cs", "program_id:second"]
    _post(world, route, {**query, "scope_choices": [{"id": "program_id:ds"}]}, 422)
    _post(world, route, {**query, "scope_choices": [_click(page[0])] * 2}, 422)
    _post(world, route, {"query": "CS 5800", "scope_choices": [_click(page[0])]}, 422)
    _post(world, route, {**query, "program_id": "absent"}, 404)
    assert not world.hybrid.calls and not world.prompts
    chosen = _post(world, route, {**query, "scope_choices": [_click(page[1])]})
    assert chosen["scope"]["program_id"] == "second"


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("reason", PLAN_SELECTION_MESSAGES)
def test_page_refusals_keep_original_four_fields(world, route, reason, monkeypatch):
    selection = plan_selection(_plan(world, "selected")).model_dump()
    payload = {"query": "CS first semester", "program_id": "ds", "plan": selection}
    _post(world, route, {**payload, "program_id": "cs"}, 422)
    monkeypatch.setattr(ProgramPlanRepository, "resolve_selection", lambda *_: PlanResolution(reason))
    assert _post(world, route, payload, 409) == {
        "status_code": 409, "reason": "plan_" + reason, "error_type": "conflict",
        "detail": PLAN_SELECTION_MESSAGES[reason],
    }
    assert not world.hybrid.calls and not world.prompts


@pytest.mark.parametrize("number,code", [("057", "IE"), ("058", "BINF")])
def test_reference_and_notice_only_do_not_invoke_models(world, number, code, monkeypatch):
    repo = CourseRepository(world.conn)
    repo.insert(Course(course_id="test-ref", primary_code=f"{code} 5000", primary_name="Reference", credits=4))
    repo.mark_indexed("test-ref")
    repo.insert(Course(course_id="test-pending", primary_code=f"{code} 5001", primary_name="Pending", credits=4))
    monkeypatch.setattr(world.hybrid, "search", _forbidden)
    monkeypatch.setattr(world.reranker, "score", _forbidden)
    world.enable_rescue()
    world.client.app.dependency_overrides[get_model_budget] = lambda: object()
    monkeypatch.setattr(chat, "build_prompt", _forbidden)
    monkeypatch.setattr(settings, "answer_feedback_enabled", True)
    page = _plan(world, "page")
    payload = {"query": CASES[number]["query"], "program_id": "ds", "plan": plan_selection(page).model_dump()}
    for route in ROUTES:
        result = _post(world, route, payload)
        assert result["notices"] == ["no_plan_reference"] and result["scope"]["missing_plan_for"] == code
        assert "plan_context" not in result
        assert _codes(result) == [f"{code} 5000"]
        assert result["matched_via"] == "department"
        if route == "/search":
            assert result["results"][0]["matched_via"] == "department"
        if route == "/chat":
            first = "本站没有 IE 培养方案。" if code == "IE" else "No BINF plan is available here."
            assert world.frames[1] == {"type": "token", "text": first}
            assert world.frames[3]["text"] == f"\n- {code} 5000"
            assert world.frames[-1] == {"type": "done"}
        empty = _post(world, route, {**payload, "credits": 3})
        assert empty["notices"] == ["no_plan_reference"] and not empty["results"]
        if route == "/chat":
            assert world.frames[1]["text"] == first and len(world.frames) == 4
        only = _post(world, route, {"query": f"{code} 必修课有哪些？"})
        assert only["notices"] == ["no_plan_only"] and not only["results"]
        assert only["matched_via"] == "empty" and only["scope"]["action"] == "no_plan"
        if route == "/chat":
            assert "给点参考" in world.frames[2]["text"] and len(world.frames) == 4
    assert not world.prompts and not world.rescue_calls
    assert world.conn.execute("SELECT count(*) FROM chat_answers").fetchone()[0] == 0


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("query", ["EECE 必修课，给点参考", "EECE required courses, suggestions are fine"])
@pytest.mark.parametrize("numbers,k,listed", [
    (["2140", "2150", "4999", "5000", "5115", "7200"], 3, ["5000", "5115", "7200"]),
    (["2140", "2150", "4999", "5000", "5115", "5115A", "7200"], 6, ["5000", "5115", "5115A", "7200", "2140", "2150"]),
    (["5000", "6100", "8986"], 10, ["5000", "6100", "8986"]),
    (["1000", "2140", "4992"], 2, ["1000", "2140"]),
], ids=["graduate courses fill the list", "both kinds are listed", "graduate only", "undergraduate only"])
def test_reference_courses_list_graduate_numbers_first(world, route, query, numbers, k, listed):
    # The IDs run against the numbers, so an order taken from them would show. EECE 5001 has other credits than
    # the ones asked for: it must not take one of the k places.
    # 中文：内部编号跟课号反着排，照编号排就会露出来。EECE 5001 学分不符，不能占掉 k 门里的一个位置。
    repo = CourseRepository(world.conn)
    for index, (number, credits) in enumerate([("5001", 3), *((number, 4) for number in reversed(numbers))]):
        repo.insert(Course(course_id=f"ref-{index}", primary_code=f"EECE {number}", primary_name="Reference",
                           credits=credits))
        repo.mark_indexed(f"ref-{index}")
    result = _post(world, route, {"query": query, "k": k, "credits": 4})
    assert result["notices"] == ["no_plan_reference"]
    assert result["scope"].get("omitted", 0) == len(numbers) - len(listed)
    assert _codes(result) == [f"EECE {number}" for number in listed]
    if route == "/chat":
        assert [frame["text"] for frame in world.frames[3:-1]] == [f"\n- EECE {number}" for number in listed]


def test_feedback_binds_only_effective_program_and_revision(world, monkeypatch):
    monkeypatch.setattr(settings, "answer_feedback_enabled", True)
    page = _plan(world, "page", program="cs")
    target = _plan(world, "target")
    payload = {"query": "MSDS 必修课", "program_id": "cs", "plan": plan_selection(page).model_dump(),
               "allow_feedback_capture": True}
    _post(world, "/chat", payload, 409)
    assert world.conn.execute("SELECT count(*) FROM chat_answers").fetchone()[0] == 0
    _post(world, "/chat", {**payload, "scope_choices": [{"id": "program:DS"}]})
    assert "feedback" in world.frames[-1]
    context = json.loads(world.conn.execute("SELECT request_context FROM chat_answers").fetchone()[0])
    assert context["program_id"] == target.program_id and context["plan_id"] == target.plan_id
    assert "scope_choices" not in context and "plan" not in context
    assert world.conn.execute("SELECT count(*) FROM query_log").fetchone()[0] == 1


def test_a_different_fifth_placement_requires_a_version_choice(world):
    # Only the first four placements fit in the answer.
    # 中文：回答最多展示四处，两份方案从第五处才开始不同。
    for key, credits in (("data", 4), ("theory", 8)):
        exits = [
            {"kind": "select", "label": f"Track {i}", "course_codes": ["CS 5800", "DS 5220"],
             "min_credits": 4 if i < 4 else credits}
            for i in range(5)
        ]
        _plan(world, key, direction=key,
              rules={"kind": "any_of", "label": "Tracks", "children": exits})
    body = _post(world, "/search", {"program_id": "ds", "query": "CS 5800 能算学分吗"}, 409)
    assert {c["plan"]["plan_id"] for c in body["candidates"]} == {"data", "theory"}


def test_a_partial_plan_and_a_complete_one_cannot_agree_by_omission(world):
    _plan(world, "partial", direction="data")
    other = _plan(world, "full", direction="theory")
    world.plans.store(ProgramPlan.model_validate(other.model_dump() | {"coverage": "complete"}))
    body = _post(world, "/search", {"program_id": "ds", "query": "DS 5220 能算学分吗"}, 409)
    assert {c["plan"]["plan_id"] for c in body["candidates"]} == {"partial", "full"}
