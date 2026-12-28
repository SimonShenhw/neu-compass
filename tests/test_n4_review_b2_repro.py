"""Route-level review reproductions using only the existing synthetic N4 world.

中文：按审查编号断言应有行为。真实路由和提示词构造器，内存库、假检索和假流。
"""

import re

import pytest

from api.program_scope import plan_selection
from db.alias_repository import AliasRepository
from db.repository import CourseRepository
from schemas.alias import Alias, AliasReviewStatus, AliasSource, AliasType
from schemas.course import Course
from tests import test_n4_program_routes as n4

# Expose both dependencies to pytest without collecting the original tests again.
# 中文：只复用原有夹具链，不重复收集原模块的测试。
decision_client = n4.decision_client
world = n4.world

EECE_CODES = {"EECE 5100", "EECE 5200"}
SHARED = ("CS 5800", "INFO 5100")
DIRECTIONS = {"data": "DS 5220", "theory": "AAI 6600"}


@pytest.fixture
def catalog(world):
    courses = CourseRepository(world.conn)
    for code in ("CS 5010", "INFO 5100", *sorted(EECE_CODES)):
        cid = "c-" + code.lower().replace(" ", "-")
        courses.insert(Course(course_id=cid, primary_code=code, primary_name=f"Synthetic {code}", credits=4))
        courses.mark_indexed(cid)

    aliases = AliasRepository(world.conn)
    for text, kind in (("5800", AliasType.SLANG), ("CS 7800", AliasType.RENAME)):
        aliases.add(Alias(
            alias_text=text, alias_type=kind, primary_course_id="c-cs-5800",
            source=AliasSource.MANUAL, review_status=AliasReviewStatus.APPROVED,
        ))

    # Identical positions for both shared courses, different remaining requirements.
    # 中文：两份 DS 方案的共同课位置完全相同，最后一门必修不同。
    world.ds = {}
    for key, different in DIRECTIONS.items():
        world.ds[key] = n4._plan(world, key, direction=key, rules={
            "kind": "all_of", "label": "Core", "children": [
                {"kind": "course", "label": "Required", "course_code": code}
                for code in (*SHARED, different)
            ],
        })
    n4._plan(world, "cs-standard", program="cs", code="CS 5800")
    world.align = n4._plan(world, "cs-align", program="cs", pathway="align", code="CS 5010")
    n4._plan(world, "info-only", program="info", code="INFO 5100")
    return world


def _selected(plan):
    return {"program_id": plan.program_id, "plan": plan_selection(plan).model_dump(mode="json")}


def _answer(state):
    return "".join(frame["text"] for frame in state.frames if frame["type"] == "token")


@pytest.mark.parametrize("route", n4.ROUTES)
@pytest.mark.parametrize("query", ["MSDS 除了 CS 5800，还有哪些必修课？", "我上过 CS 5010，DS 还有哪些必修课"])
def test_m1_compare_all_requirements_despite_incidental_code(catalog, route, query):
    """M1. Compare whole plans when a shared or completed course only sets the scene.
    中文：共有课、已修课都不能代替对其余必修的版本比较，应先确认 DS 方向。
    """
    body = n4._post(catalog, route, {"query": query}, 409)
    assert body["result"] == "needs_confirmation"
    assert body["reason"] == "program_ambiguous"
    buttons = body["candidates"]
    assert len(buttons) == 2 and all(b["type"] == "plan" for b in buttons)
    assert {b["plan"]["plan_id"] for b in buttons} == set(DIRECTIONS)
    assert not catalog.prompts


@pytest.mark.parametrize("route", n4.ROUTES)
@pytest.mark.parametrize("query", ["MSDS 除了 CS 5800，还有哪些必修课？", "我上过 CS 5010，DS 还有哪些必修课"])
def test_m1_selected_plan_retrieves_the_other_requirements(catalog, route, query):
    """M1. Isolate retrieval from version selection, allowing the cited course as evidence.
    中文：页面已选方向时也必须取到其他必修。是否一并展示原课作对照不在本条定。
    """
    plan = catalog.ds["data"]
    body = n4._post(catalog, route, {"query": query, **_selected(plan)})
    assert body["plan_context"]["plan_id"] == plan.plan_id
    cited = "CS 5800" if "5800" in query else "CS 5010"
    assert set(n4._codes(body)) - {cited} == {*SHARED, DIRECTIONS["data"]} - {cited}


@pytest.mark.parametrize("route", n4.ROUTES)
def test_m2_exclude_provider_from_plan_hits(catalog, route):
    """M2. An explicit exclusion also constrains plan enumeration.
    中文：固定 DS 方向以隔离版本判断，否定 CS 后仍应列出其他院系的必修。
    """
    payload = {"query": "DS 能选哪些课，不要 CS 的课", **_selected(catalog.ds["data"])}
    body = n4._post(catalog, route, payload)
    assert body["scope"]["program_id"] == "ds"
    assert set(n4._codes(body)) == {"DS 5220", "INFO 5100"}
    assert "c-cs-5800" not in body["plan_context"]["placements"]


@pytest.mark.parametrize("k", [1, 2])
def test_m2_credit_followup_applies_focus_before_limit(catalog, k):
    """M2. Filter the previous courses by provider before taking the first k.
    中文：上一轮先 DS 后 CS，只问 CS 课时应先筛再截断，不能只在元数据里标焦点。
    """
    body = n4._post(catalog, "/chat", {
        **_selected(catalog.ds["data"]),
        "query": "这些课里，哪些 CS 课能算进 MSDS 学分？",
        "context_course_ids": ["c-ds-5220", "c-cs-5800"], "k": k,
    })
    assert body["scope"]["course_focus"] == ["CS"]
    assert n4._codes(body) == ["CS 5800"]
    assert set(body["plan_context"]["placements"]) == {"c-cs-5800"}


def test_m3_confirmed_program_reaches_prompt_without_plan_block(catalog):
    """M3. Changing only the confirmed program must change the program in the model input.
    中文：页面和原问都不变，分别点 CS、DS，模型实际收到的文本须能区分两次确认。
    """
    # Keep evidence identical. Count program mentions relative to the other reply
    # so a course example or the raw DS question cannot satisfy the assertion.
    # 中文：两次给同一门无关的课，比较两份提示词，排除模板示例和原问中的项目字样。
    catalog.hybrid.ids = ["c-aai-6600"]
    request = {"query": "DS 第一学期选什么？", "program_id": "cs"}
    conflict = n4._post(catalog, "/chat", request, 409)
    assert conflict["reason"] == "program_conflict"
    buttons = {item["id"]: item for item in conflict["candidates"]}
    prompts = {}
    for prefix in ("CS", "DS"):
        choice = n4._click(buttons[f"program:{prefix}"])
        body = n4._post(catalog, "/chat", {**request, "scope_choices": [choice]})
        assert body["scope"]["program_id"] == prefix.lower()
        assert "plan_context" not in body
        assert body["notices"] == ["program_schedule_unverified"]
        # The fake stream records the real route's build_prompt output.
        # 中文：假流只记录真实构造器送给模型的最终文本。
        assert len(catalog.prompts) == len(prompts) + 1
        prompts[prefix] = catalog.prompts[-1]
    for chosen, other in (("CS", "DS"), ("DS", "CS")):
        name = re.compile(rf"\b{chosen}\b", re.I | re.ASCII)
        assert len(name.findall(prompts[chosen])) > len(name.findall(prompts[other])), chosen


def test_m3_only_verified_plan_is_not_described_as_student_selected(catalog):
    """M3. A sole automatic plan is not a document the student explicitly selected.
    中文：学生只选项目，唯一方案由服务端采用，提示词不能断言学生明确选择了该文档。
    """
    body = n4._post(catalog, "/chat", {"query": "MSIS 有哪些必修课？", "program_id": "info"})
    assert body["plan_context"]["plan_id"] == "info-only"
    assert len(catalog.prompts) == 1
    prompt = " ".join(catalog.prompts[-1].split())
    assert "Test INFO" in prompt and "INFO 5100" in prompt
    assert not re.search(r"\bdocument (?:that )?the student (?:explicitly )?(?:selected|chose)\b", prompt, re.I)


@pytest.mark.parametrize("route", n4.ROUTES)
@pytest.mark.parametrize("query,expected", [
    ("5800 能算学分吗？", "CS 5800"),
    ("info 5100 能算学分吗？", "INFO 5100"),
    ("CS 7800 能算学分吗？", "CS 5800"),
])
def test_m4_plan_credit_uses_exact_course_lookup(catalog, route, query, expected):
    """M4. Resolve approved numbers, lowercase spaced codes and approved former codes.
    中文：选定方案后，裸数字、小写带空格课号和已核准的旧课号都只应返回对应的主课。
    """
    body = n4._post(catalog, route, {"query": query, **_selected(catalog.ds["data"])})
    assert n4._codes(body) == [expected]
    cid = body["results"][0]["course_id"]
    assert body["plan_context"]["placements"][cid][0]["relation"] == "required"


@pytest.mark.parametrize("route", n4.ROUTES)
def test_m4_number_alias_identifies_shared_course_before_version_check(catalog, route):
    """M4. With no page plan the approved alias still identifies the common course.
    中文：页面只选 DS 时，先按已核准的 5800 别名锁定共同课，不应为无关必修差异追问版本。
    """
    body = n4._post(catalog, route, {"query": "5800 能算学分吗？", "program_id": "ds"})
    assert n4._codes(body) == ["CS 5800"]


def test_m5_follow_the_suggested_request_for_references(catalog):
    """M5. Following the server's suggested wording must keep the missing department.
    中文：照首答提示追问应得到 EECE 参考课，允许提示本身改为带院系的完整问句。
    """
    question = "EECE 的必修课有哪些"
    first = n4._post(catalog, "/chat", {"query": question})
    assert first["notices"] == ["no_plan_only"] and not first["results"]
    answer = _answer(catalog)
    assert "EECE" in answer
    suggestion = re.search(r"「([^」]*给点参考[^」]*)」", answer)
    followup = suggestion[1] if suggestion else "给点参考"
    body = n4._post(catalog, "/chat", {
        "query": followup,
        "history": [{"role": "user", "content": question}, {"role": "assistant", "content": answer}],
    })
    assert set(n4._codes(body)) == EECE_CODES
    assert body["notices"] == ["no_plan_reference"]
    assert body["scope"]["missing_plan_for"] == "EECE"
    assert not catalog.prompts


@pytest.mark.parametrize("route", n4.ROUTES)
def test_m6_page_align_answers_the_pathway_question(catalog, route):
    """M6. A verified Align page plan already answers which pathway the student means.
    中文：已选 CS Align 时直接按该方案列必修，不再追问 Align 或其他项目。
    """
    payload = {"query": "Align 的必修课有哪些", **_selected(catalog.align)}
    body = n4._post(catalog, route, payload)
    assert body["plan_context"]["plan_id"] == catalog.align.plan_id
    assert body["plan_context"]["pathway"] == "align"
    assert n4._codes(body) == ["CS 5010"]


@pytest.mark.parametrize("route", n4.ROUTES)
def test_m7_catalog_credit_hours_do_not_depend_on_plan(catalog, route):
    """M7. Credit hours belong to the course even when its plan placements differ.
    中文：CS 两份方案对 5800 的要求不同，问课本身几个学分仍应直接返回该课。
    """
    body = n4._post(catalog, route, {"query": "CS 5800 算几个学分", "program_id": "cs"})
    assert n4._codes(body) == ["CS 5800"]


def test_m7_one_context_course_compares_only_its_placement(catalog):
    """M7. A unique antecedent shared across versions needs no version question.
    中文：上轮只有 CS 5800，核对这门课在 DS 的位置时不为其他必修差异追问版本。
    """
    body = n4._post(catalog, "/chat", {
        "query": "这门课算不算 DS 的学分",
        "context_course_ids": ["c-cs-5800"],
        "history": [{"role": "user", "content": "CS 5800 讲什么？"},
                    {"role": "assistant", "content": "CS 5800 是算法课。"}],
    })
    assert body["scope"]["program_id"] == "ds"
    assert n4._codes(body) == ["CS 5800"]
    assert body["plan_context"]["placements"]["c-cs-5800"][0]["relation"] == "required"


@pytest.mark.parametrize("route", n4.ROUTES)
def test_f1_department_references_are_not_plan_hits(catalog, route):
    """f1. Nonempty department suggestions cannot be presented as plan-derived hits.
    中文：没有方案页的 EECE 只有参考课。聊天元数据、搜索整体和搜索逐课都不能标成按方案取课。
    """
    body = n4._post(catalog, route, {"query": "EECE 的必修课有哪些？给点参考"})
    assert body["notices"] == ["no_plan_reference"]
    assert set(n4._codes(body)) == EECE_CODES
    assert "plan_context" not in body
    if route == "/chat":
        answer = _answer(catalog)
        assert "本站没有 EECE 培养方案" in answer
        assert all(code in answer for code in EECE_CODES)
    tags = [body["matched_via"]]
    if route == "/search":
        tags.extend(hit["matched_via"] for hit in body["results"])
    assert "program" not in tags


def test_a_shared_first_course_cannot_settle_a_question_about_two_courses(catalog):
    payload = {"program_id": "ds", "query": "CS 5800 和 DS 5220 都能算学分吗？"}
    body = n4._post(catalog, "/search", payload, 409)
    assert {c["plan"]["plan_id"] for c in body["candidates"]} == set(DIRECTIONS)


def test_a_full_width_course_number_still_identifies_the_shared_requirement(catalog):
    payload = {"program_id": "ds", "query": "ＣＳ－５８００ 是必修课吗？"}
    body = n4._post(catalog, "/search", payload)
    assert n4._codes(body) == ["CS 5800"]
    assert body["plan_context"]["placements"]["c-cs-5800"][0]["relation"] == "required"


def test_an_excluded_department_stays_out_after_confirming_program_and_direction(catalog):
    payload = {"program_id": "cs", "query": "DS 能选哪些课，不要 CS 的课"}
    conflict = n4._post(catalog, "/search", payload, 409)
    ds = next(c for c in conflict["candidates"] if c["id"] == "program:DS")
    payload["scope_choices"] = [n4._click(ds)]
    page = n4._post(catalog, "/search", payload, 409)
    data = next(c for c in page["candidates"] if c["plan"]["plan_id"] == "data")
    payload["scope_choices"].append(n4._click(data))
    body = n4._post(catalog, "/search", payload)
    assert body["plan_context"]["plan_id"] == "data"
    assert set(n4._codes(body)) == {"INFO 5100", "DS 5220"}
