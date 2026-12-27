"""The live answer eval's selected-plan question group (PLAN_QUESTIONS, --plan-questions).

A default run never asks them and reads no plan; --plan-questions asks them, reads each named program once
(GET /programs/{program_id}) and refuses to answer when the live API does not confirm the exact reviewed plan the
question names, the way /chat refuses with a 409. A plan question's prompt carries the plan the way /chat builds
it, and the checks know the course codes the plan's rules name. The fake API serves tests/fixtures/eval_answers_plan.json.
Only the built-in version check reads data/program_plan_seed. All tests run offline with a fake model.
中文：线上回答评测里带所选方案的那组问法。默认运行从不问它们、也不读方案；给了 --plan-questions 才会问，并把每个
指名的项目各读一次（GET /programs/{program_id}）；线上 API 认不出问题指名的那份已核对方案时就不作答，和 /chat 的
409 一样。带方案的问题按 /chat 的方式带上方案，检查器也知道方案规则点名的课号。假 API 用的是
tests/fixtures/eval_answers_plan.json，只有核对内置问题的版本时才读 data/program_plan_seed。全程离线，模型用替身。
"""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "eval_answers_plan.json"
REAL_CLIENT = httpx.Client
CATALOG = "https://catalog.northeastern.edu/course-descriptions/cs/"
PLAN_HEADER = "# Program plan (JSON DATA)\n"
PROGRAM_HEADER = "# Program for this answer (JSON DATA)\n"
COURSES_HEADER = "# Courses found (JSON DATA)\n"
QUESTION_KEYS = {"qid", "lang", "query", "course_ids", "route", "notices"}
SELECTION_KEYS = {"program_id", "plan_id", "campus", "catalog_year", "pathway", "concentration", "plan_content_sha256"}
SCOPE_KEYS = ("program_id", "campus", "catalog_year", "pathway", "concentration")
PROGRAM_NAMES = {"cs-ms": "Computer Science, MSCS", "ds-ms": "Data Science, MS"}
# The fixture's plan (a copy of a source_checked seed plan) and an answer about CS 5800 that names the plan's
# other two courses plus one course neither retrieved nor named by the plan.
PLAN = json.loads(FIXTURE.read_text(encoding="utf-8"))[0]
ANSWER = "CS 5800 在所选方案的 Core 课程组合里，同一组还列了 CS 5010 和 CS 5011。想多学一点，也可以看看 CS 6140。"


def digest(plan: dict) -> str:
    from db.program_plan_repository import content_hash  # noqa: PLC0415
    from schemas.program_plan import ProgramPlan  # noqa: PLC0415

    return content_hash(ProgramPlan.model_validate(plan))


def served(plan: dict) -> dict:
    from schemas.program_plan import ProgramPlan  # noqa: PLC0415

    return ProgramPlan.model_validate(plan).model_dump(mode="json")


def selection(plan: dict, **changes) -> dict:
    chosen = {"program_id": plan["program_id"], "plan_id": plan["plan_id"], "campus": plan["campus"],
              "catalog_year": plan["catalog_year"], "pathway": plan["pathway"],
              "concentration": plan.get("concentration"), "plan_content_sha256": digest(plan)}
    chosen.update(changes)
    return chosen


def course_code(course_id: str) -> str:
    _, subject, number = course_id.split("-", 2)
    return f"{subject.upper()} {number.upper()}"


def course_payload(course_id: str) -> dict:
    """GET /course/{id} shaped like the API's CourseDetailOut, for any neu-<subject>-<number> id."""
    from db.catalog_source_repository import CatalogSourceRepository  # noqa: PLC0415
    from rag.answer_evidence import course_answer_evidence, requisite_evidence  # noqa: PLC0415
    from schemas.course import Course  # noqa: PLC0415
    from schemas.course_requisite_document import CourseRequisiteListing  # noqa: PLC0415
    from scrapers.neu_catalog import CatalogEntry  # noqa: PLC0415

    code = course_code(course_id)
    course = Course(course_id=course_id, primary_code=code, primary_name=f"Course {code}", workload_hours_per_week=10.0,
                    source_review_ids=["rmp_review_a"],
                    evidence_snippets=[{"field": "workload_hours_per_week", "value": 10, "source_id": "rmp_review_a",
                                        "quote": "About 10 hours a week", "confidence": 0.8}])
    catalog = CatalogSourceRepository.snapshot(CatalogEntry(
        course_code=code, course_name=f"Course {code}", description="Topics.", catalog_url=CATALOG))
    data = course.model_dump(mode="json")
    data["answer_evidence"] = course_answer_evidence(
        course, catalog, requisites=requisite_evidence(course, [])).model_dump(mode="json")
    data["course_requisites"] = CourseRequisiteListing(schema_available=True).model_dump(mode="json")
    data.update(program_context=[], prerequisites=[])
    return data


class FakeApi:
    """GET /course/{id}[/requisites] and GET /programs/{program_id} over the given plans."""

    def __init__(self, plans: list[dict]):
        self.plans = [served(plan) for plan in plans]
        self.requests: list[tuple[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if request.method != "GET":
            return httpx.Response(405, json={"detail": "GET only"})
        parts = request.url.path.strip("/").split("/")
        if parts[0] == "course" and len(parts) == 2:
            return httpx.Response(200, json=course_payload(parts[1]))
        if parts[0] == "course" and len(parts) == 3 and parts[2] == "requisites":
            from schemas.course_requisite_document import CourseRequisiteListing  # noqa: PLC0415

            return httpx.Response(200, json=CourseRequisiteListing(schema_available=True).model_dump(mode="json"))
        if parts[0] == "programs" and len(parts) == 2 and parts[1] in PROGRAM_NAMES:
            pid = parts[1]
            plans = copy.deepcopy([plan for plan in self.plans if plan["program_id"] == pid])
            return httpx.Response(200, json={
                "program_id": pid, "full_name": PROGRAM_NAMES[pid], "prefix": pid.split("-")[0].upper(),
                "notes": None, "semesters": [], "plans": plans,
                "plan_revisions": {plan["plan_id"]: digest(plan) for plan in plans},
                "plan_schema_available": True, "warnings": ["legacy_seed_unverified", "legacy_scope_unknown"]})
        return httpx.Response(404, json={"detail": "not found"})


def use_api(monkeypatch, api: FakeApi) -> None:
    monkeypatch.setattr(httpx, "Client", lambda *args, **kwargs: REAL_CLIENT(
        *args, transport=httpx.MockTransport(api.handler), **kwargs))


def use_model(monkeypatch, answers: list[str]) -> list[str]:
    """generate_text_stream gives the next answer; an empty list makes any model call an error. Returns the prompts."""
    import llm.gemini_client as gemini  # noqa: PLC0415
    from config import settings  # noqa: PLC0415

    script = iter(answers)
    calls: list[str] = []

    def stream(prompt):
        calls.append(prompt)
        yield next(script)

    monkeypatch.setattr(gemini, "generate_text_stream", stream)
    monkeypatch.setattr(settings, "gemini_api_key", "test-key-not-real")
    return calls


def write_questions(path: Path, questions: list[dict]) -> Path:
    path.write_text(json.dumps(questions, ensure_ascii=False), encoding="utf-8")
    return path


def plan_question(chosen: dict, qid: str = "P1", course_ids: list[str] = ("neu-cs-5800",), lang: str = "zh") -> dict:
    return {"qid": qid, "lang": lang, "query": "按我选的方案，CS 5800 算在哪一组要求里？",
            "course_ids": list(course_ids), "route": "alias", "notices": [], "plan": chosen}


def plan_block(prompt: str) -> str:
    return prompt.split(PLAN_HEADER, 1)[1].split("\n\n# Conversation history", 1)[0].strip()


def course_block(prompt: str) -> list[dict]:
    return json.loads(prompt.split(COURSES_HEADER, 1)[1].rsplit("\n\nAnswer:", 1)[0].strip())


def rule_codes(node: dict) -> set[str]:
    """Every course code a plan's rules name: course nodes, and a select node's pools, exclusions and areas."""
    codes = {node["course_code"]} if node.get("course_code") else set()
    for name in ("course_codes", "excluded_course_codes"):
        codes.update(node.get(name) or [])
    for listed in (node.get("areas") or {}).values():
        codes.update(listed)
    for child in node.get("children") or []:
        codes |= rule_codes(child)
    return codes


def _plan(plan: dict):
    from schemas.program_plan import ProgramPlan  # noqa: PLC0415

    return ProgramPlan.model_validate(plan)


def test_a_default_dry_run_reads_no_program_and_keeps_every_plan_block_null(tmp_path, monkeypatch):
    from scripts.eval_answers_live import DEFAULT_QUESTIONS, main  # noqa: PLC0415

    api = FakeApi([PLAN])
    use_api(monkeypatch, api)
    out = tmp_path / "out"
    assert main(["--api-base", "http://api.test", "--out", str(out), "--dry-run"]) == 0
    assert sorted(path.name for path in (out / "prompts").glob("*.txt")) == sorted(
        f"{question['qid']}.txt" for question in DEFAULT_QUESTIONS)
    assert api.requests and all(method == "GET" and path.startswith("/course/") for method, path in api.requests)
    for path in (out / "prompts").glob("*.txt"):
        assert plan_block(path.read_text(encoding="utf-8")) == "null"
        context = json.loads((out / "prompts" / f"{path.stem}.context.json").read_text(encoding="utf-8"))
        assert context["plan_codes"] is None  # No plan selected: the checks stay as they were.


def test_plan_questions_are_a_group_of_their_own_with_a_plan_selection_each():
    from scripts.eval_answers_live import DEFAULT_QUESTIONS, PLAN_QUESTIONS  # noqa: PLC0415

    assert 2 <= len(PLAN_QUESTIONS) <= 4
    assert {question["lang"] for question in PLAN_QUESTIONS} == {"zh", "en"}
    seen = {question["qid"].casefold() for question in DEFAULT_QUESTIONS}
    for question in PLAN_QUESTIONS:
        assert set(question) == QUESTION_KEYS | {"plan"}
        assert question["qid"].casefold() not in seen
        seen.add(question["qid"].casefold())
        assert set(question["plan"]) == SELECTION_KEYS
    assert len({question["plan"]["plan_content_sha256"] for question in PLAN_QUESTIONS}) == len(PLAN_QUESTIONS)
    # The fixture is the earlier reviewed CS core. Same ID and scope, stale content.
    # 中文：夹具是早期核对过的 CS 核心片段，ID 和范围相同，内容版本已过期。
    asked = next(question for question in PLAN_QUESTIONS if question["plan"]["plan_id"] == PLAN["plan_id"])
    assert {key: PLAN.get(key) for key in SCOPE_KEYS} == {key: asked["plan"][key] for key in SCOPE_KEYS}
    assert asked["plan"]["plan_content_sha256"] != digest(PLAN)
    assert PLAN["review_status"] == "source_checked"


def test_fetch_plans_uses_the_declared_curriculum_get_route():
    from scripts.eval_answers_live import fetch_plans  # noqa: PLC0415

    # Read the router declaration without importing the retrieval stack.
    # 中文：直接读路由声明，不加载检索依赖。
    tree = ast.parse((ROOT / "api/routes/program.py").read_text(encoding="utf-8"))
    [router] = [node.value for node in tree.body if isinstance(node, ast.Assign)
                and ast.unparse(node.targets[0]) == "router"]
    prefix = next(ast.literal_eval(kw.value) for kw in router.keywords if kw.arg == "prefix")
    [endpoint] = [node for node in tree.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
                  and node.name == "get_program_curriculum"]
    [path] = [ast.literal_eval(d.args[0]) for d in endpoint.decorator_list
              if isinstance(d, ast.Call) and ast.unparse(d.func) == "router.get"]

    client = Mock()
    client.get.return_value = httpx.Response(200, json={"plans": [PLAN], "full_name": PROGRAM_NAMES[PLAN["program_id"]],
                                                        "prefix": "CS"})
    fetch_plans(client, [plan_question(selection(PLAN))])
    client.get.assert_called_once_with(prefix + path.format(program_id=PLAN["program_id"]))


def test_plan_questions_pin_the_versions_after_seed_imports():
    from scripts.eval_answers_live import PLAN_QUESTIONS  # noqa: PLC0415

    # In sync order (core, extended, pathway), store updates by plan_id. The shared DS core survives.
    # 中文：按核心、扩展、路径的同步顺序，同 ID 更新内容，DS 共享核心仍在。
    installed = {}
    for layer in ("core_fragments", "extended_rules", "pathway_rules"):
        seed = ROOT / "data/program_plan_seed" / f"boston_2026_2027_{layer}.json"
        for plan in json.loads(seed.read_text(encoding="utf-8")):
            installed[plan["plan_id"]] = plan
    for question in PLAN_QUESTIONS:
        chosen = question["plan"]
        plan = installed[chosen["plan_id"]]
        assert chosen == selection(plan), question["qid"]
        assert plan["review_status"] == "source_checked", question["qid"]


@pytest.mark.parametrize("with_schedule", [False, True], ids=["original", "new-class-schedule-option"])
def test_the_flag_builds_the_plan_prompts_like_chat(tmp_path, monkeypatch, with_schedule):
    from scripts.eval_answers_live import main  # noqa: PLC0415
    from tests.test_class_schedule_api import write

    chosen = selection(PLAN)
    questions = write_questions(tmp_path / "questions.json", [
        plan_question(chosen, qid="P1", course_ids=["neu-cs-5800", "neu-cs-5010"])])
    api = FakeApi([PLAN, {**copy.deepcopy(PLAN), "plan_id": "cs-ms-boston-2026-2027-align", "pathway": "align"}])
    use_api(monkeypatch, api)
    out = tmp_path / "out"
    options = []
    if with_schedule:
        path = tmp_path / "schedule.json"
        write(path)
        options = ["--class-schedule", str(path)]
    assert main(["--api-base", "http://api.test", "--out", str(out), "--questions", str(questions),
                 "--plan-questions", "--dry-run", *options]) == 0
    assert sorted(path.name for path in (out / "prompts").glob("*.txt")) == ["P1.txt"]
    assert sorted({path for _, path in api.requests if path.startswith("/programs/")}) == ["/programs/cs-ms"]
    prompt = (out / "prompts" / "P1.txt").read_text(encoding="utf-8")
    block = json.loads(plan_block(prompt))
    assert {key: block.get(key) for key in SCOPE_KEYS} == {key: chosen[key] for key in SCOPE_KEYS}
    assert block["program_name"] == PROGRAM_NAMES["cs-ms"]
    assert [item["course"] for item in block["placements"]] == ["CS 5800", "CS 5010"]
    records = course_block(prompt)
    assert [record["primary_code"] for record in records] == ["CS 5800", "CS 5010"]
    # The courses' requisites follow the plan's catalog year.
    assert all(record["catalog_requisites"]["selected_year"] == PLAN["catalog_year"] for record in records)
    context = json.loads((out / "prompts" / "P1.context.json").read_text(encoding="utf-8"))
    assert context["course_codes"] == ["CS 5800", "CS 5010"]  # The retrieved courses only.
    assert set(context["plan_codes"]) == rule_codes(PLAN["requirements"])
    if with_schedule:
        assert "CS 5800" in block["class_times"] and "CS 5010" in block["last_ran"]
        assert {"class_schedule", "class_times", "last_ran", "schedule_url"} <= set(context["prompt_keys"])
    else:
        assert "class_times" not in block and "class_schedule" not in records[0]


def test_the_plan_courses_are_not_listed_outside_the_evidence_while_other_codes_still_are(tmp_path, monkeypatch):
    from eval.answer_checks import AnswerContext, check_answer  # noqa: PLC0415
    from scripts.eval_answers_live import main  # noqa: PLC0415

    questions = write_questions(tmp_path / "questions.json", [plan_question(selection(PLAN))])
    use_api(monkeypatch, FakeApi([PLAN]))
    calls = use_model(monkeypatch, [ANSWER])
    out = tmp_path / "out"
    assert main(["--api-base", "http://api.test", "--out", str(out), "--questions", str(questions),
                 "--plan-questions", "--runs", "1"]) == 0
    assert len(calls) == 1
    [record] = json.loads((out / "results.json").read_text(encoding="utf-8"))["records"]
    assert record["checks"]["course_codes_outside_evidence"] == ["CS 6140"]
    # The same answer without a plan (plan_codes None) flags every code the evidence does not carry.
    plain = AnswerContext(lang="zh", course_codes=("CS 5800",))  # No plan selected: plan_codes stays None.
    assert check_answer(ANSWER, plain)["course_codes_outside_evidence"] == ["CS 5010", "CS 5011", "CS 6140"]


def test_the_record_keeps_the_plan_selection_and_rescore_gives_the_same_result(tmp_path, monkeypatch):
    from scripts.eval_answers_live import main  # noqa: PLC0415

    chosen = selection(PLAN)
    questions = write_questions(tmp_path / "questions.json", [plan_question(chosen)])
    use_api(monkeypatch, FakeApi([PLAN]))
    use_model(monkeypatch, [ANSWER])
    out = tmp_path / "out"
    assert main(["--api-base", "http://api.test", "--out", str(out), "--questions", str(questions),
                 "--plan-questions", "--runs", "1"]) == 0
    [record] = json.loads((out / "results.json").read_text(encoding="utf-8"))["records"]
    assert record["plan"] == chosen
    assert set(record["plan"]) == SELECTION_KEYS
    assert main(["--rescore", str(out / "results.json"), "--out", str(tmp_path / "again")]) == 0
    [again] = json.loads((tmp_path / "again" / "results.json").read_text(encoding="utf-8"))["records"]
    assert again["plan"] == chosen
    assert again["checks"] == record["checks"]
    assert again["checks"]["course_codes_outside_evidence"] == ["CS 6140"]


def test_a_saved_context_loads_with_plan_codes_absent_null_or_a_list():
    from scripts.eval_answers_live import _context_ok, context_from_json, context_to_json, prepare  # noqa: PLC0415

    prompt, context = prepare([plan_question(selection(PLAN))], {"neu-cs-5800": course_payload("neu-cs-5800")},
                              plans={PLAN["plan_id"]: (_plan(PLAN), PROGRAM_NAMES["cs-ms"], "CS")})[0][1:]
    saved = context_to_json(context)
    assert saved["plan_codes"] == sorted(rule_codes(PLAN["requirements"]))
    assert context_from_json(saved).plan_codes == tuple(sorted(rule_codes(PLAN["requirements"])))
    assert _context_ok(saved)
    for name in ("plan_codes", "course_codes"):
        assert name in saved
    without = {key: value for key, value in saved.items() if key != "plan_codes"}
    assert _context_ok(without) and context_from_json(without).plan_codes is None
    nulled = {**saved, "plan_codes": None}
    assert _context_ok(nulled) and context_from_json(nulled).plan_codes is None
    assert not _context_ok({**saved, "plan_codes": "CS 5010"})
    assert not _context_ok({**saved, "plan_codes": ["CS 5010", ""]})


def test_plan_codes_are_read_from_the_plan_block_the_prompt_carries():
    from llm.prompts.chat_v4 import build_prompt  # noqa: PLC0415
    from schemas.program_plan import ProgramPlan  # noqa: PLC0415
    from scripts.eval_answers_live import plan_codes_from_prompt  # noqa: PLC0415

    select_plan = {**copy.deepcopy(PLAN), "requirements": {"kind": "all_of", "label": "规则", "children": [
        {"kind": "course", "label": "Core", "course_code": "CS 5800"},
        {"kind": "select", "label": "广度", "min_courses": 2, "min_credits": 8,
         "course_codes": ["CS 5200", "CS 6140", "CS 7250"], "excluded_course_codes": ["CS 5800"],
         "subject_codes": ["CS"], "areas": {"AI": ["CS 7250"], "Systems": ["CS 5200"]}},
        {"kind": "select", "label": "区间", "min_credits": 4, "subject_codes": ["CS"],
         "course_ranges": [{"start": "CS 5000", "end": "CS 5999"}]},
        {"kind": "course", "label": "备选", "course_code": "CS 5500"},
    ]}
    }
    prompt = build_prompt("问题", [], history=None, retrieval_mode="alias",
                          plan=ProgramPlan.model_validate(select_plan), plan_context=None,
                          program_name=PROGRAM_NAMES["cs-ms"])
    # A course node, a select pool, an exclusion and an area's codes; subjects and ranges are not codes.
    assert plan_codes_from_prompt(prompt) == ("CS 5200", "CS 5500", "CS 5800", "CS 6140", "CS 7250")
    # A plan block whose rules are not shown names no code, and no plan at all is None.
    shown = json.loads(plan_block(prompt))
    assert "rules" in shown
    assert plan_codes_from_prompt(prompt.replace('"rules":', '"hidden_rules":')) == ()
    assert plan_codes_from_prompt(build_prompt("问题", [], history=None, retrieval_mode="alias")) is None


def test_route_eval_gives_the_checker_the_plan_codes_the_prompt_carries(tmp_path):
    from scripts.eval_answers_live import context_to_json, prepare  # noqa: PLC0415
    from eval.route_eval import context_from_chat  # noqa: PLC0415

    question = plan_question(selection(PLAN))
    payload = course_payload("neu-cs-5800")
    prompt, context = prepare([question], {"neu-cs-5800": payload},
                              plans={PLAN["plan_id"]: (_plan(PLAN), PROGRAM_NAMES["cs-ms"], "CS")})[0][1:]
    meta = {"query": question["query"], "mode": question["route"], "notices": [],
            "results": [{"course_id": "neu-cs-5800", "answer_evidence": payload["answer_evidence"]}]}
    from_chat = context_to_json(context_from_chat(meta, prompt, question["lang"]))
    assert from_chat["plan_codes"] == context_to_json(context)["plan_codes"]
    assert set(from_chat["plan_codes"]) == rule_codes(PLAN["requirements"])
    # With no plan the same call reads no plan codes.
    plain = {key: value for key, value in question.items() if key != "plan"}
    plain_prompt, plain_context = prepare([plain], {"neu-cs-5800": payload})[0][1:]
    assert context_to_json(context_from_chat(meta, plain_prompt, question["lang"]))["plan_codes"] is None


def test_notices_are_read_alone_when_the_no_plan_section_follows():
    """Since 4.10 a section of instructions can stand between the notices and the courses; all of it was read as JSON.
    中文：4.10 起通知和课程之间可能多一节说明，以前连这节一起当 JSON 读，直接报错。"""
    from eval.route_eval import context_from_chat
    from llm.prompts.chat_v4 import build_prompt

    notices = ["program_schedule_unverified"]
    prompt = build_prompt("MSCS 有哪些核心课", [], notices=notices, search_note_shown=True)
    assert "# No program plan used (instructions)" in prompt
    context_from_chat({"results": [], "notices": notices}, prompt, "zh")
    with pytest.raises(ValueError, match="prompt/meta notice mismatch"):
        context_from_chat({"results": [], "notices": []}, prompt, "zh")


def test_the_notice_the_page_shows_itself_stays_out_of_the_prompt_like_chat():
    from eval.route_eval import context_from_chat
    from schemas.unlisted_program import NOTICE
    from scripts.eval_answers_live import build_case

    question = {**plan_question(selection(PLAN)), "notices": [NOTICE, "program_schedule_unverified"]}
    del question["plan"]
    payload = course_payload("neu-cs-5800")
    prompt, _ = build_case(question, {"neu-cs-5800": payload})
    assert NOTICE not in prompt and "program_schedule_unverified" in prompt
    results = [{"course_id": "neu-cs-5800", "answer_evidence": payload["answer_evidence"]}]
    context_from_chat({"results": results, "notices": question["notices"]}, prompt, "zh")
    with pytest.raises(ValueError, match="prompt/meta notice mismatch"):
        context_from_chat({"results": results, "notices": [NOTICE]}, prompt, "zh")


@pytest.mark.parametrize("part", ["links", "keys", "courses"])
def test_route_checks_use_only_the_visible_schedule_and_plan_data(part):
    from eval.answer_checks import check_answer
    from eval.route_eval import context_from_chat
    from llm.prompts.chat_v4 import build_prompt
    from schemas.class_schedule import ClassSchedule
    from tests.test_class_schedule_api import PLAN as open_plan, SCHEDULE

    question = "CS 9999, EECE 5644 and CS 9876?"
    prompt = build_prompt(question, [], plan=open_plan, schedule=ClassSchedule.model_validate(SCHEDULE),
                          asked_codes=["EECE 5644", "CS 9876"])
    plan = json.loads(plan_block(prompt))
    # Make each source observable even when the real plan would repeat a code in two places.
    # 中文：让每处各有一个独有课号，避免重复出现掩盖漏读。
    select = plan["rules"]["all_of"][1]["any_of"][1]["select"]
    select["classes"]["online_only"] = "CS 7991, CS 7992"
    select["course_ranges"] = [{"start": "CS 7100", "end": "CS 7198"}]
    plan["class_times"] = {"CS 7993": {"name": "See CS 9001"}}
    plan["last_ran"] = {"CS 7994": "Spring 2026"}
    prompt = prompt.replace(plan_block(prompt), json.dumps(plan))
    context = context_from_chat({"results": []}, prompt, "en")
    if part == "links":
        from dataclasses import replace

        context = replace(context, allowed_urls=frozenset({CATALOG}), fetch_date_relevant=True)
        url = SCHEDULE["source_url"]
        for link in (url, f"[NEU class schedule]({url})"):
            result = check_answer(link, context)
            assert result["links"][0]["allowed_target"] and not result["links_fail"]
            assert "fetch_date" not in result["caveats_missing"]
            assert "fetch_date" in check_answer(f"{link} {CATALOG}", context)["caveats_missing"]
        for wrong in (url + "/", url + "?other", url.upper()):
            assert check_answer(wrong, context)["links_fail"]
        plain = context_from_chat({"results": []}, build_prompt(question, []), "en")
        assert check_answer(url, plain)["links_fail"]
    elif part == "keys":
        for key in ("selection_source", "also_by_prefix_or_range", "boston_and_online", "checked_on", "asked_for"):
            assert check_answer(key, context)["ids_fail"], key
    else:
        assert set(context.plan_codes) == {"CS 5010", "CS 7999", "AAI 6600", "CS 5002"}
        answer = f"{question} CS 9001, DS 5230A, CS 5870, CS 7991, CS 7992, CS 7993, CS 7994, CS 7100 to CS 7198, CS 7150"
        assert check_answer(answer, context)["course_codes_outside_evidence"] == [
            "CS 7150", "CS 9001", "CS 9876", "CS 9999"]


def test_a_plan_question_needs_the_flag_and_a_plan_run_needs_a_plan(tmp_path, monkeypatch):
    from scripts.eval_answers_live import main  # noqa: PLC0415

    api = FakeApi([PLAN])
    use_api(monkeypatch, api)
    calls = use_model(monkeypatch, [])
    chosen = selection(PLAN)
    with_plan = write_questions(tmp_path / "with.json", [plan_question(chosen)])
    without_plan = write_questions(tmp_path / "without.json", [{key: value for key, value in plan_question(
        chosen).items() if key != "plan"}])
    bad_plan = write_questions(tmp_path / "bad.json", [plan_question(
        selection(PLAN, plan_content_sha256="not-a-digest"))])
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path / "a"), "--questions", str(with_plan)]) == 2
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path / "b"), "--questions", str(without_plan),
                 "--plan-questions"]) == 2
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path / "c"), "--questions", str(bad_plan),
                 "--plan-questions"]) == 2
    assert api.requests == [] and calls == []


def test_a_plan_the_api_cannot_confirm_stops_the_run_before_any_model_call(tmp_path, monkeypatch):
    from scripts.eval_answers_live import main  # noqa: PLC0415

    calls = use_model(monkeypatch, [])
    draft = {**copy.deepcopy(PLAN), "review_status": "draft"}
    cases = {
        "stale": ([PLAN], selection(PLAN, plan_content_sha256="0" * 64)),
        "missing_plan": ([], selection(PLAN)),
        "draft": ([draft], selection(draft)),
        "other_scope": ([PLAN], selection(PLAN, pathway="align")),
        "unknown_program": ([PLAN], selection(PLAN, program_id="eece-ms")),
    }
    for name, (plans, chosen) in cases.items():
        api = FakeApi(plans)
        use_api(monkeypatch, api)
        questions = write_questions(tmp_path / f"{name}.json", [plan_question(chosen)])
        assert main(["--api-base", "http://api.test", "--out", str(tmp_path / name), "--questions", str(questions),
                     "--plan-questions", "--runs", "1"]) == 2, name
        assert all(path.startswith("/course/") or path.startswith("/programs/") for _, path in api.requests), name
    assert calls == []


def test_a_plan_named_by_two_questions_is_confirmed_for_each(tmp_path, monkeypatch):
    from scripts.eval_answers_live import main  # noqa: PLC0415

    use_api(monkeypatch, FakeApi([PLAN]))
    calls = use_model(monkeypatch, [])
    questions = write_questions(tmp_path / "twice.json", [
        plan_question(selection(PLAN)), plan_question(selection(PLAN, plan_content_sha256="0" * 64), qid="P2")])
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path / "out"), "--questions", str(questions),
                 "--plan-questions", "--runs", "1"]) == 2
    assert calls == []


def test_requisites_without_a_readable_table_are_labelled_the_way_chat_labels_them():
    from schemas.program_plan import ProgramPlan  # noqa: PLC0415
    from scripts.eval_answers_live import build_case  # noqa: PLC0415

    plans = {PLAN["plan_id"]: (ProgramPlan.model_validate(PLAN), "Computer Science, MSCS", "CS")}
    missing, unreadable = course_payload("neu-cs-5800"), course_payload("neu-cs-5800")
    missing["course_requisites"]["schema_available"] = False
    unreadable["course_requisites"]["warnings"] = ["structured_requisite_schema_unusable"]
    for payload, flagged in ((missing, False), (unreadable, True)):
        prompt, _ = build_case(plan_question(selection(PLAN)), {"neu-cs-5800": payload}, plans=plans)
        [record] = course_block(prompt)
        assert ("structured_requisites_unusable" in record["answer_evidence"]["warnings"]) is flagged


def test_a_plan_prompt_names_the_answer_program_and_how_the_plan_was_chosen_like_chat(tmp_path, monkeypatch):
    """Prompt 4.9: /chat gives every plan answer the program block and says how the plan was chosen.
    中文：4.9 起 /chat 每个按方案作答的提示词都单列本问项目，并写明方案是学生点选、唯一一份还是版本等价。"""
    from llm.prompts.chat_v4 import _PLAN_SOURCES  # noqa: PLC0415
    from scripts.eval_answers_live import main  # noqa: PLC0415

    chosen = selection(PLAN)
    questions = write_questions(tmp_path / "questions.json", [
        plan_question(chosen, qid="P1"), {**plan_question(chosen, qid="P2"), "plan_origin": "unique"},
        {**plan_question(chosen, qid="P3"), "plan_origin": "equivalent"}])
    use_api(monkeypatch, FakeApi([PLAN]))
    out = tmp_path / "out"
    assert main(["--api-base", "http://api.test", "--out", str(out), "--questions", str(questions),
                 "--plan-questions", "--dry-run"]) == 0
    for qid, origin in (("P1", "student"), ("P2", "unique"), ("P3", "equivalent")):
        prompt = (out / "prompts" / f"{qid}.txt").read_text(encoding="utf-8")
        assert PROGRAM_HEADER in prompt, qid
        program = json.loads(prompt.split(PROGRAM_HEADER, 1)[1].split("\n", 2)[1])
        assert program == {"prefix": "CS", "program_name": PROGRAM_NAMES["cs-ms"]}, qid
        assert json.loads(plan_block(prompt))["selection_source"] == _PLAN_SOURCES[origin], qid


@pytest.mark.parametrize("query, shown", [
    ("按我选的方案，CS 5800 算在哪一组要求里？", True),
    ("按我选的 Align 方案，CS 5002 和 CS 5800 各自算在哪一部分要求里？", True),  # The page's plan settles the pathway.
    ("CS 5800 难不难？", False),
    ("What is CS 5800 about?", False),
])
def test_a_plain_course_search_gets_no_program_block_like_chat(query, shown):
    from scripts.eval_answers_live import build_case  # noqa: PLC0415

    plans = {PLAN["plan_id"]: (_plan(PLAN), PROGRAM_NAMES["cs-ms"], "CS")}
    question = {**plan_question(selection(PLAN)), "query": query}
    prompt, _ = build_case(question, {"neu-cs-5800": course_payload("neu-cs-5800")}, plans=plans)
    assert (PROGRAM_HEADER in prompt) is shown and plan_block(prompt) != "null"


def test_a_plan_answered_from_its_rules_carries_no_seed_warning_like_chat():
    """/chat marks program_seed_unverified only on the legacy seed path, never when it answers from a checked plan.
    中文：/chat 只在退回旧种子表时标「未核验的种子建议」，按已核对方案取课时不标。"""
    from scripts.eval_answers_live import build_case  # noqa: PLC0415

    plans = {PLAN["plan_id"]: (_plan(PLAN), PROGRAM_NAMES["cs-ms"], "CS")}
    question = {**plan_question(selection(PLAN)), "route": "program"}
    payloads = {"neu-cs-5800": course_payload("neu-cs-5800")}
    [record] = course_block(build_case(question, payloads, plans=plans)[0])
    assert "program_seed_unverified" not in record["answer_evidence"]["warnings"]
    plain = {key: value for key, value in question.items() if key != "plan"}
    [seeded] = course_block(build_case(plain, payloads)[0])
    assert "program_seed_unverified" in seeded["answer_evidence"]["warnings"]


def test_plan_origins_are_the_ones_the_prompt_knows():
    from llm.prompts.chat_v4 import _PLAN_SOURCES  # noqa: PLC0415
    from scripts.eval_answers_live import PLAN_ORIGINS  # noqa: PLC0415

    assert tuple(_PLAN_SOURCES) == PLAN_ORIGINS


def test_plan_origin_is_checked_before_any_request(tmp_path, monkeypatch):
    from scripts.eval_answers_live import main  # noqa: PLC0415

    api = FakeApi([PLAN])
    use_api(monkeypatch, api)
    calls = use_model(monkeypatch, [])
    chosen = selection(PLAN)
    unknown = write_questions(tmp_path / "unknown.json", [{**plan_question(chosen), "plan_origin": "page"}])
    plain = {key: value for key, value in plan_question(chosen).items() if key != "plan"}
    stray = write_questions(tmp_path / "stray.json", [{**plain, "plan_origin": "unique"}])
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path / "a"), "--questions", str(unknown),
                 "--plan-questions", "--runs", "1"]) == 2
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path / "b"), "--questions", str(stray),
                 "--runs", "1"]) == 2
    assert api.requests == [] and calls == []


def test_a_program_without_a_prefix_is_a_setup_error():
    from scripts.eval_answers_live import resolve_plan  # noqa: PLC0415

    program = {"plans": [served(PLAN)], "full_name": PROGRAM_NAMES["cs-ms"]}
    for prefix in (None, "", " "):
        with pytest.raises(ValueError, match="no prefix"):
            resolve_plan({**program, "prefix": prefix}, selection(PLAN), "P1")
    assert resolve_plan({**program, "prefix": "CS"}, selection(PLAN), "P1")[1:] == (PROGRAM_NAMES["cs-ms"], "CS")
