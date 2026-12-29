"""scripts/eval_answers_live.py offline: GET-only fetch with the eval tag, cases built like /chat,
and full runs with a fake model (no network, no Gemini).

中文：离线测试 scripts/eval_answers_live.py：只用带评测标记的 GET 取数据、按 /chat 的方式构造
用例、用假模型跑完整流程（不联网、不调 Gemini）。
"""

from __future__ import annotations

import json

import httpx
import pytest

from scripts.eval_answers_live import DEFAULT_QUESTIONS, build_case, fetch_courses, main, run

CATALOG = "https://catalog.northeastern.edu/course-descriptions/cs/"


def payload(course_id="neu-cs-5800", code="CS 5800", name="Algorithms", *, snapshot=True, quote="About 12 hours a week"):
    from db.catalog_source_repository import CatalogSourceRepository  # noqa: PLC0415
    from rag.answer_evidence import course_answer_evidence  # noqa: PLC0415
    from schemas.course import Course  # noqa: PLC0415
    from scrapers.neu_catalog import CatalogEntry  # noqa: PLC0415

    course = Course(course_id=course_id, primary_code=code, primary_name=name, workload_hours_per_week=12.0,
                    difficulty_score=4.0, prereqs=["CS 5002"], source_review_ids=["rmp_review_a"],
                    evidence_snippets=[{"field": "workload_hours_per_week", "value": 12, "source_id": "rmp_review_a",
                                        "quote": quote, "confidence": 0.8},
                                       {"field": "difficulty_score", "value": 4.0, "source_id": "rmp_review_a",
                                        "quote": "Very hard exams", "confidence": 0.7}])
    catalog = CatalogSourceRepository.snapshot(CatalogEntry(
        course_code=code, course_name=name, description="Graphs.", catalog_url=CATALOG)) if snapshot else None
    data = course.model_dump(mode="json")
    data["answer_evidence"] = course_answer_evidence(course, catalog).model_dump(mode="json")
    return data


PAYLOADS = {"neu-cs-5800": payload(), "neu-cs-5200": payload("neu-cs-5200", "CS 5200", "Databases", snapshot=False,
                                                             quote="Heavy weekly homework")}
QUESTION = {"qid": "Q1", "lang": "zh", "query": "CS 5800 和 CS 5200 哪门课更难？", "course_ids": ["neu-cs-5800", "neu-cs-5200"],
            "route": "alias", "notices": []}


def test_fetch_reads_each_course_once_with_get_and_the_eval_tag():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers.get("X-Eval-Run")))
        return httpx.Response(200, json=PAYLOADS["neu-cs-5800"])

    with httpx.Client(base_url="http://api.test", headers={"X-Eval-Run": "tag"}, transport=httpx.MockTransport(handler)) as client:
        assert list(fetch_courses(client, ["neu-cs-5800", "neu-cs-5800"])) == ["neu-cs-5800"]
    assert seen == [("GET", "/course/neu-cs-5800", "tag")]
    with httpx.Client(base_url="http://api.test", transport=httpx.MockTransport(lambda r: httpx.Response(404))) as client:
        with pytest.raises(RuntimeError, match="returned 404"):
            fetch_courses(client, ["neu-x"])


def test_case_is_built_like_chat_and_the_context_reflects_the_evidence():
    prompt, context = build_case(QUESTION, PAYLOADS)
    assert "snapshot_id" not in prompt and "rmp_review_a" not in prompt  # The 4.x projection.
    assert context.allowed_urls == {CATALOG} and context.lang == "zh"
    assert not context.no_catalog_relevant and context.fetch_date_relevant and context.prereq_relevant
    assert context.has_rmp_data and not context.program_notice
    # No quote states 4.0 (difficulty); 12 is stated for CS 5800 but not for CS 5200.
    assert context.unstated == (("CS 5200", "difficulty_score", 4.0),
                                ("CS 5200", "workload_hours_per_week", 12.0),
                                ("CS 5800", "difficulty_score", 4.0))
    _, only_5800 = build_case({**QUESTION, "course_ids": ["neu-cs-5800"]}, PAYLOADS)
    assert only_5800.unstated == (("CS 5800", "difficulty_score", 4.0),)  # Its quote states the 12 hours.
    assert not only_5800.no_catalog_relevant
    assert {"field_evidence", "recorded_sources", "primary_code"} <= context.prompt_keys
    # Neither has a year rule: each flat list, as the prompt gave it (4.6), for the relation check.
    assert context.flat_prereqs == (("CS 5800", ("CS 5002",)), ("CS 5200", ("CS 5002",)))
    assert "prereq_codes_and_or_unknown" in context.prompt_keys


@pytest.mark.parametrize("flag, ids, relevant", [
    (True, ["neu-cs-5200"], True), (True, ["neu-cs-5800"], False), (False, ["neu-cs-5200"], False),
])
def test_description_note_only_for_an_explicit_question_and_missing_catalog(flag, ids, relevant):
    from scripts.eval_answers_live import validate_questions

    [question] = validate_questions([{**QUESTION, "asks_description": flag, "course_ids": ids}])
    assert build_case(question, PAYLOADS)[1].no_catalog_relevant is relevant


@pytest.mark.parametrize("key, value", [
    ("asks_description", 1), ("asks_description", "true"), ("asks_description", None),
    ("asked_codes", "CS 5800"), ("asked_codes", [None]), ("asked_codes", [" "]), ("asked_codes", ["invalid"]),
])
def test_question_options_are_checked(key, value):
    from scripts.eval_answers_live import validate_questions

    with pytest.raises(ValueError):
        validate_questions([{**QUESTION, key: value}])


def test_only_codes_in_structured_course_fields_are_evidence():
    from eval.answer_checks import check_answer
    from llm.prompts.chat_v4 import FLAT_PREREQS_KEY
    from scripts.eval_answers_live import context_from_records

    block = build_case(QUESTION, PAYLOADS)[0].split("# Courses found (JSON DATA)\n")[1].split("\n\nAnswer:")[0]
    flat, yearly = json.loads(block)
    flat["answer_evidence"]["catalog"].update({FLAT_PREREQS_KEY: ["cs5001"], "description": "See CS 9001"})
    flat["answer_evidence"]["field_evidence"][0]["quote"] = "Like CS 9002"
    yearly["recorded_metadata"].pop(FLAT_PREREQS_KEY)
    yearly["catalog_requisites"] = {"editions": [{
        "prerequisite": {"rule": {"all_of": [{"course": "CS 5004"}, {"any_of": [{"course": "DS 5110"}]}]}},
        "corequisite": {"rule": {"course": "CS 5010"}, "clause_text": "See CS 9003"},
    }]}
    context = context_from_records(json.dumps([flat, yearly]), [item["answer_evidence"] for item in PAYLOADS.values()],
                                   lang="zh")
    answer = "CS 5001、CS 5002、CS 5004、DS 5110、CS 5010、CS 9001、CS 9002、CS 9003"
    assert check_answer(answer, context)["course_codes_outside_evidence"] == ["CS 9001", "CS 9002", "CS 9003"]


def test_dry_run_writes_prompts_and_makes_no_model_calls(tmp_path):
    report = run([QUESTION], PAYLOADS, out=tmp_path, runs=2, max_calls=5, stream_fn=None)
    assert report["model_calls"] == 0 and report["records"] == []
    assert report["status"] == "dry run" and report["planned_calls"] == 0
    saved = json.loads((tmp_path / "prompts" / "Q1.context.json").read_text(encoding="utf-8"))
    assert saved["lang"] == "zh" and saved["allowed_urls"] == [CATALOG]  # The context is kept as well.
    assert (tmp_path / "prompts" / "Q1.txt").read_text(encoding="utf-8").startswith("You are a concise")
    assert json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))["summary"]["answers"] == 0
    assert report["requested_model"] is None and report["requested_thinking"] is None
    assert "null" in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_requested_model_and_the_streams_final_fields_survive_rescore(tmp_path, monkeypatch):
    from config import settings
    from llm.gemini_client import AnswerStream
    from scripts.eval_answers_live import rescore

    monkeypatch.setattr(settings, "gemini_answer_model", "requested-name")
    monkeypatch.setattr(settings, "gemini_answer_thinking", "high")
    fields = {}

    def chunks():
        yield "有班。"
        fields.update(model_version="returned-name", thinking_tokens=37, other="ignore-me")

    streams = iter([AnswerStream(chunks(), fields), iter(["有班。"])])
    run([QUESTION], PAYLOADS, out=tmp_path, runs=2, max_calls=2, stream_fn=lambda _: next(streams))
    monkeypatch.setattr(settings, "gemini_answer_model", "later-name")
    rescore(tmp_path / "results.json", out=tmp_path / "again")
    for out in (tmp_path, tmp_path / "again"):
        report = json.loads((out / "results.json").read_text(encoding="utf-8"))
        assert (report["requested_model"], report["requested_thinking"]) == ("requested-name", "high")
        assert [(r["model_version"], r["thinking_tokens"]) for r in report["records"]] == [
            ("returned-name", 37), (None, None)]
        assert "ignore-me" not in str(report)
        summary = (out / "summary.md").read_text(encoding="utf-8")
        assert all(word in summary for word in ("requested-name", "high", "returned-name", "mismatch"))


def test_runs_check_every_answer_and_stop_at_the_call_cap(tmp_path):
    answers = iter([f"CS 5800 的内容来自 [NEU 官方课程目录]({CATALOG}) 的存档副本，不是实时核对。", "Leaked neu-cs-5800.",
                    "never reached"])
    calls = []

    def fake(prompt):
        calls.append(prompt)
        yield next(answers)

    report = run([QUESTION], PAYLOADS, out=tmp_path, runs=3, max_calls=2, stream_fn=fake)
    assert len(calls) == 2 and report["model_calls"] == 2 and len(report["records"]) == 2
    assert report["planned_calls"] == 3 and report["status"] == "incomplete"  # The cap stopped it early.
    assert report["summary"]["ids_fail"] == 1 and report["summary"]["links_fail"] == 0
    assert (tmp_path / "answers" / "Q1_run1.md").exists() and (tmp_path / "answers" / "Q1_run2.md").exists()
    assert "| Q1 run 2 | ids_fail |" in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_model_errors_are_recorded_with_the_key_redacted(tmp_path):
    def broken(prompt):
        # The run's own key and another Google key the error quotes. 中文：自己那把，和报错里带出来的另一把。
        raise RuntimeError("upstream rejected key SECRET-KEY-VALUE, project key AIza" + "x" * 35)
        yield  # pragma: no cover - makes this a generator, like the real stream

    report = run([QUESTION], PAYLOADS, out=tmp_path, runs=1, max_calls=1, stream_fn=broken, secret="SECRET-KEY-VALUE")
    assert report["errors"] == 1 and "checks" not in report["records"][0] and report["status"] == "incomplete"
    saved = (tmp_path / "results.json").read_text(encoding="utf-8")
    assert "SECRET-KEY-VALUE" not in saved and "AIza" not in saved and "[REDACTED]" in saved


def fake_api(monkeypatch):
    real_client = httpx.Client

    def handler(request):
        course_id = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json=payload(course_id, "CS " + course_id[-4:], "Course " + course_id[-4:]))

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))


def fake_model(monkeypatch, answers):
    """generate_text_stream yields the next answer in turn; an exception in the list is raised."""
    import llm.gemini_client as gemini  # noqa: PLC0415
    from config import settings  # noqa: PLC0415

    script = iter(answers)

    def stream(prompt):
        answer = next(script)
        if isinstance(answer, Exception):
            raise answer
        yield answer

    monkeypatch.setattr(gemini, "generate_text_stream", stream)
    monkeypatch.setattr(settings, "gemini_api_key", "test-key-not-real")


PLAIN = "这门课讲图算法。"


@pytest.mark.parametrize("blank", ["", " \t\n", "\u3000"])
@pytest.mark.parametrize("rescore", [False, True])
def test_blank_answer_is_a_failed_call(tmp_path, blank, rescore):
    from scripts.eval_answers_live import exit_code

    out = tmp_path / "run"
    if rescore:
        # Emulate a legacy report with stale hard failures on a blank answer.
        saved = run([QUESTION], PAYLOADS, out=tmp_path / "old", runs=1, max_calls=1,
                    stream_fn=lambda _: ["neu-cs-5800"])
        saved["records"][0]["answer"] = blank
        source = tmp_path / "old/results.json"
        source.write_text(json.dumps(saved), encoding="utf-8")
        before = source.read_bytes()
        assert main(["--rescore", str(source), "--out", str(out)]) == 3
        assert source.read_bytes() == before
    else:
        live = run([QUESTION], PAYLOADS, out=out, runs=1, max_calls=1, stream_fn=lambda _: [blank])
        assert exit_code(live) == 3
        assert not list((out / "answers").iterdir())
    report = json.loads((out / "results.json").read_text(encoding="utf-8"))
    [record] = report["records"]
    assert record["error"] and "checks" not in record
    assert report["model_calls"] == report["errors"] == 1
    assert report["summary"]["answers"] == report["summary"]["ids_fail"] == 0
    assert report["status"] == "incomplete" and exit_code(report) == 3


def test_blank_answer_counts_against_cap_and_does_not_end_run(tmp_path):
    streams = iter([[], [" ", "\n"], [" ", PLAIN, "\n"]])
    report = run([QUESTION], PAYLOADS, out=tmp_path, runs=4, max_calls=3, stream_fn=lambda _: next(streams))
    assert report["model_calls"] == 3 and report["errors"] == 2
    assert report["summary"]["answers"] == 1 and report["status"] == "incomplete"
    assert report["records"][2]["answer"] == f" {PLAIN}\n"
    assert [p.name for p in (tmp_path / "answers").iterdir()] == ["Q1_run3.md"]


def test_blank_answer_keeps_other_calls_and_errors_on_repeated_rescore(tmp_path):
    from scripts.eval_answers_live import exit_code, rescore

    def stream(prompt):
        if next(attempts) == 1:
            raise RuntimeError("timeout")
        return [" ", "neu-cs-5800", "\n"]

    attempts = iter(range(3))
    report = run([QUESTION], PAYLOADS, out=tmp_path, runs=3, max_calls=3, stream_fn=stream)
    report["records"][0]["answer"] = " \n"
    source = tmp_path / "results.json"
    source.write_text(json.dumps(report), encoding="utf-8")
    for name in ("again", "twice"):
        report = rescore(source, out=tmp_path / name)
        assert report["errors"] == 2 and report["model_calls"] == 3
        assert "timeout" in report["records"][1]["error"]
        assert report["summary"]["answers"] == report["summary"]["ids_fail"] == 1
        assert report["status"] == "incomplete" and exit_code(report) == 1
        source = tmp_path / name / "results.json"


def test_run_refuses_to_mix_two_batches(tmp_path):
    out = tmp_path / "batch"
    run([QUESTION], PAYLOADS, out=out, runs=1, max_calls=1, stream_fn=lambda _: [PLAIN])
    original = (out / "results.json").read_bytes()
    with pytest.raises(FileExistsError, match="--out.*new"):
        run([dict(QUESTION, qid="Q2")], PAYLOADS, out=out, runs=1, max_calls=1,
            stream_fn=lambda _: pytest.fail("unexpected model call"))
    assert (out / "results.json").read_bytes() == original
    assert not (out / "prompts/Q2.txt").exists()


@pytest.mark.parametrize("options", [[], ["--dry-run"]])
def test_nonempty_out_stops_before_fetch(tmp_path, monkeypatch, capsys, options):
    marker = tmp_path / ".keep"
    marker.write_text("old", encoding="utf-8")
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: pytest.fail("unexpected fetch"))
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path), *options]) == 2
    error = capsys.readouterr().err
    assert "--out" in error and "new" in error
    assert list(tmp_path.iterdir()) == [marker] and marker.read_text(encoding="utf-8") == "old"


@pytest.mark.parametrize("answers, code, status", [
    ([PLAIN] * 5, 0, "complete"),
    ([RuntimeError("upstream unavailable")] * 5, 3, "incomplete"),  # Nothing was checked.
    ([PLAIN] * 4 + [RuntimeError("timeout")], 3, "incomplete"),
    ([PLAIN] * 4 + ["Leaked neu-cs-5800."], 1, "complete"),
    ([PLAIN] * 4 + ["RateMyProfessors 上说这门课很难。"], 1, "complete"),  # Reviews of a professor.
    (["Leaked neu-cs-5800."] + [RuntimeError("timeout")] * 4, 1, "incomplete"),  # A hard failure comes first.
])
def test_exit_code_tells_complete_incomplete_and_failed_runs_apart(answers, code, status, tmp_path, monkeypatch):
    fake_api(monkeypatch)
    fake_model(monkeypatch, answers)
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path), "--runs", "1"]) == code
    report = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert report["status"] == status and report["planned_calls"] == report["model_calls"] == 5
    assert (tmp_path / "summary.md").read_text(encoding="utf-8").splitlines()[0].endswith(f"· {status}")


def test_a_run_stopped_by_the_call_cap_is_incomplete(tmp_path, monkeypatch):
    fake_api(monkeypatch)
    fake_model(monkeypatch, [PLAIN] * 3)
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path), "--runs", "2", "--max-calls", "3"]) == 3
    report = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert (report["planned_calls"], report["model_calls"], report["status"]) == (10, 3, "incomplete")


@pytest.mark.parametrize("flag", ["--runs", "--max-calls"])
def test_runs_and_the_call_cap_must_be_positive(flag, tmp_path):
    with pytest.raises(SystemExit) as raised:
        main(["--api-base", "http://api.test", "--out", str(tmp_path), flag, "0"])
    assert raised.value.code == 2


def test_rescore_keeps_the_original_runs_errors(tmp_path):
    answers = iter([PLAIN, RuntimeError("timeout")])

    def stream(prompt):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        yield answer

    run([QUESTION], PAYLOADS, out=tmp_path, runs=2, max_calls=5, stream_fn=stream)
    assert main(["--rescore", str(tmp_path / "results.json"), "--out", str(tmp_path / "rescored")]) == 3
    rescored = json.loads((tmp_path / "rescored/results.json").read_text(encoding="utf-8"))
    assert rescored["errors"] == 1 and rescored["status"] == "incomplete"


def test_status_of_reports_written_before_the_plan_was_recorded():
    from scripts.eval_answers_live import run_status  # noqa: PLC0415

    checked = {"checks": {}}
    assert run_status({"model_calls": 0, "records": [], "errors": 0}) == "dry run"
    assert run_status({"model_calls": 2, "records": [checked, checked], "errors": 0}) == "complete"
    assert run_status({"model_calls": 2, "records": [checked, {"error": "x"}], "errors": 1}) == "incomplete"
    # A real run that planned nothing checked nothing: never "complete".
    assert run_status({"dry_run": False, "planned_calls": 0, "model_calls": 0, "records": [], "errors": 0}) == (
        "incomplete")


@pytest.mark.parametrize("questions_text", [
    "not json", "[]", '[{"qid": "Q1"}]', json.dumps([{**QUESTION, "course_ids": []}]),
    json.dumps([{**QUESTION, "route": "guess"}]), json.dumps([{**QUESTION, "lang": "fr"}]),
    json.dumps([{**QUESTION, "notices": "program_schedule_unverified"}]),
    json.dumps([{**QUESTION, "course_ids": [5800]}]), json.dumps([{**QUESTION, "course_ids": [""]}]),
    # The qid names output files: no path separator, nothing empty, no repeats.
    json.dumps([{**QUESTION, "qid": "a/b"}]), json.dumps([{**QUESTION, "qid": ""}]), json.dumps([QUESTION, QUESTION]),
    json.dumps([QUESTION, {**QUESTION, "qid": "q1"}]),  # Same files on a case-insensitive file system.
])
def test_a_bad_questions_file_is_a_setup_error_before_any_request(questions_text, tmp_path, monkeypatch):
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: pytest.fail("no request for a bad questions file"))
    questions = tmp_path / "questions.json"
    questions.write_text(questions_text, encoding="utf-8")
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path / "out"), "--questions", str(questions)]) == 2
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path / "out"),
                 "--questions", str(tmp_path / "missing.json")]) == 2
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("response", [
    httpx.Response(503, text="busy"), httpx.Response(200, text="<html>not json</html>"),
    httpx.Response(200, json={"unexpected": True}),
])
def test_api_problems_are_setup_errors_before_any_model_call(response, tmp_path, monkeypatch):
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(lambda request: response), **kwargs))
    fake_model(monkeypatch, [])  # Any model call would raise StopIteration inside the run.
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path / "out"), "--runs", "1"]) == 2
    assert not (tmp_path / "out").exists()


def test_an_out_path_that_cannot_be_a_folder_is_a_setup_error_before_any_model_call(tmp_path, monkeypatch):
    fake_api(monkeypatch)
    fake_model(monkeypatch, [])  # Any model call would raise StopIteration inside the run.
    taken = tmp_path / "taken"
    taken.write_text("a file", encoding="utf-8")
    assert main(["--api-base", "http://api.test", "--out", str(taken), "--runs", "1"]) == 2


def test_every_prompt_is_saved_before_the_first_model_call(tmp_path):
    seen = []

    def fake(prompt):
        seen.append(sorted(path.name for path in (tmp_path / "prompts").iterdir()))
        yield PLAIN

    run([QUESTION, {**QUESTION, "qid": "Q2"}], PAYLOADS, out=tmp_path, runs=1, max_calls=5, stream_fn=fake)
    assert seen[0] == ["Q1.context.json", "Q1.txt", "Q2.context.json", "Q2.txt"]


def test_a_bad_rescore_file_is_a_setup_error(tmp_path):
    target = tmp_path / "bad-out"
    assert main(["--rescore", str(tmp_path / "missing.json"), "--out", str(target)]) == 2
    assert not target.exists()
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert main(["--rescore", str(broken), "--out", str(target)]) == 2
    assert not target.exists()
    run([QUESTION], PAYLOADS, out=tmp_path / "good", runs=1, max_calls=1, stream_fn=lambda prompt: iter([PLAIN]))
    good = json.loads((tmp_path / "good/results.json").read_text(encoding="utf-8"))
    record, context = good["records"][0], good["records"][0]["context"]
    odd = tmp_path / "odd.json"
    bad_records = [
        {**record, "context": {"lang": "zh"}},  # A saved context missing its fields.
        {**record, "answer": ["not", "text"]}, {**record, "context": {**context, "extra": 1}},
        {**record, "context": {**context, "allowed_urls": 5}}, {**record, "context": {**context, "unstated_values": ["x"]}},
        {**record, "context": {**context, "prompt_keys": [5]}}, {**record, "context": {**context, "lang": "fr"}},
        {**record, "context": {**context, "extra_codes": "CS 5001"}},
        {**record, "context": {**context, "schedule_url": []}},
        {**record, "context": {**context, "has_rmp_data": "yes"}}, {**record, "run": "1"}, {**record, "run": True},
        {key: value for key, value in record.items() if key != "answer"},  # Leftover checks, nothing to recheck.
    ]
    for bad in bad_records:
        odd.write_text(json.dumps({**good, "records": [bad]}), encoding="utf-8")
        assert main(["--rescore", str(odd), "--out", str(target)]) == 2, bad
        assert not target.exists()
    for report in ({key: value for key, value in good.items() if key != "chat_v4_sha256"}, {**good, "chat_v4_sha256": 5},
                   {**good, "model_calls": "1"}, {**good, "planned_calls": None}):
        odd.write_text(json.dumps(report), encoding="utf-8")
        assert main(["--rescore", str(odd), "--out", str(target)]) == 2
        assert not target.exists()
    odd.write_text(json.dumps(good), encoding="utf-8")
    assert main(["--rescore", str(odd), "--out", str(tmp_path / "rescored")]) == 0


def test_a_bug_in_the_checks_is_not_reported_as_a_setup_error(tmp_path, monkeypatch):
    import eval.answer_checks as checks  # noqa: PLC0415

    run([QUESTION], PAYLOADS, out=tmp_path, runs=1, max_calls=1, stream_fn=lambda prompt: iter([PLAIN]))

    def broken(text, context):
        raise TypeError("a bug in a check")

    monkeypatch.setattr(checks, "check_answer", broken)
    with pytest.raises(TypeError, match="a bug in a check"):
        main(["--rescore", str(tmp_path / "results.json"), "--out", str(tmp_path / "rescored")])


def test_main_redacts_the_configured_key_from_recorded_errors(tmp_path, monkeypatch):
    fake_api(monkeypatch)
    fake_model(monkeypatch, [RuntimeError("upstream rejected test-key-not-real")] * 5)
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path), "--runs", "1"]) == 3
    saved = (tmp_path / "results.json").read_text(encoding="utf-8")
    assert "test-key-not-real" not in saved and "[REDACTED]" in saved


def test_context_flags_follow_the_evidence_both_ways():
    plain = {**payload(snapshot=False), "source_review_ids": ["syllabus_a"], "evidence_snippets": [],
             "workload_hours_per_week": None, "difficulty_score": None, "prereqs": []}
    _, context = build_case({**QUESTION, "course_ids": ["neu-cs-5800"]}, {"neu-cs-5800": plain})
    assert not context.has_rmp_data and not context.prereq_relevant and not context.fetch_date_relevant
    # One course of two is enough; the question's own language and notice come along.
    # 中文：两门里有一门关系不明就要说明；问句自己的语言和提示也要带上。
    _, context = build_case({**QUESTION, "lang": "en", "notices": ["program_schedule_unverified"]},
                            {**PAYLOADS, "neu-cs-5800": plain})
    assert (context.prereq_relevant, context.lang, context.program_notice) == (True, "en", True)
    dated = payload()
    dated["answer_evidence"]["catalog"]["retrieved_at"] = "2026-10-01T00:00:00Z"
    _, context = build_case({**QUESTION, "course_ids": ["neu-cs-5800"]}, {"neu-cs-5800": dated})
    assert not context.fetch_date_relevant and not context.no_catalog_relevant
    program_prompt, _ = build_case({**QUESTION, "route": "program"}, PAYLOADS)
    alias_prompt, _ = build_case(QUESTION, PAYLOADS)
    # The rules name the code in both prompts; only the program route adds it to the course evidence.
    assert program_prompt.count("program_seed_unverified") > alias_prompt.count("program_seed_unverified")


def test_a_quote_speaks_only_for_its_own_field_and_marks_reviews_by_itself():
    """The workload quote happens to say 4.0, and only the quotes name the review as their source.
    中文：工作量的引文碰巧有 4.0，不能算难度有出处；只有引文写着来自教授评价，也要算用了评价。"""
    course = {**payload(quote="Rated 4.0 overall"), "source_review_ids": ["syllabus_a"]}
    _, context = build_case({**QUESTION, "course_ids": ["neu-cs-5800"]}, {"neu-cs-5800": course})
    assert ("CS 5800", "difficulty_score", 4.0) in context.unstated
    assert context.has_rmp_data


def test_main_dry_run_uses_only_tagged_get_requests(tmp_path, monkeypatch):
    seen = []
    real_client = httpx.Client

    def handler(request):
        seen.append((request.method, request.headers.get("X-Eval-Run"), request.headers.get("User-Agent")))
        course_id = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json=payload(course_id, "CS " + course_id[-4:], "Course " + course_id[-4:]))

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))
    assert main(["--api-base", "http://api.test", "--out", str(tmp_path), "--dry-run", "--eval-run", "tag-1"]) == 0
    assert seen and all(entry == ("GET", "tag-1", "neu-compass-answer-eval/1") for entry in seen)
    assert len(seen) == len({cid for question in DEFAULT_QUESTIONS for cid in question["course_ids"]})
    assert json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))["model_calls"] == 0


# New CLI option. The checker regressions above also run on the previous CLI.
# 中文：以下用例需要新课表参数，上面的检查器回归用例可在旧版运行。
@pytest.mark.parametrize("bad", [None, "broken", "{}"])
def test_bad_class_schedule_stops_before_fetch(tmp_path, monkeypatch, bad):
    path = tmp_path / "schedule.json"
    if bad is not None:
        path.write_text(bad, encoding="utf-8")
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: pytest.fail("unexpected request"))
    assert main(["--api-base", CATALOG, "--out", str(tmp_path / "out"),
                 "--class-schedule", str(path), "--dry-run"]) == 2


def test_schedule_run_shares_one_day_and_keeps_the_schedule_for_rescore(tmp_path, monkeypatch):
    import hashlib
    from datetime import date
    from unittest.mock import Mock

    from llm.prompts import chat_v4
    from rag import class_schedule
    from tests.test_class_schedule_api import SCHEDULE, write

    today = Mock(return_value=date(2027, 1, 2))
    monkeypatch.setattr(class_schedule, "boston_today", today)
    monkeypatch.setattr(chat_v4, "boston_today", today)
    path = tmp_path / "schedule.json"
    write(path)
    questions = tmp_path / "questions.json"
    question = {**QUESTION, "query": "EECE 5644 和 CS 9999 呢？", "asked_codes": ["EECE 5644", "CS 9999"]}
    questions.write_text(json.dumps([question, {**QUESTION, "qid": "Q2"}]), encoding="utf-8")
    fake_api(monkeypatch)
    fake_model(monkeypatch, ["EECE 5644、CS 9999，见 " + SCHEDULE["source_url"], PLAIN])
    out = tmp_path / "out"
    args = ["--api-base", CATALOG, "--questions", str(questions), "--runs", "1"]
    assert main([*args, "--out", str(out), "--class-schedule", str(path)]) == 0
    today.assert_called_once_with()
    for qid in ("Q1", "Q2"):
        prompt = (out / "prompts" / f"{qid}.txt").read_text(encoding="utf-8")
        facts = json.loads(prompt.split("# Class schedule (JSON DATA)\n")[1].split("\n")[0])
        assert facts["today"] == "2027-01-02"
        assert list(facts.get("asked_for", {})) == (["EECE 5644"] if qid == "Q1" else [])
        course = json.loads(prompt.split("# Courses found (JSON DATA)\n")[1].split("\n\nAnswer:")[0])[0]
        assert "11:45" in course["class_schedule"]["boston"]
        assert not {"term", "delivery_mode"}.intersection(course["answer_evidence"]["missing_fields"])
    again = tmp_path / "again"
    assert main(["--rescore", str(out / "results.json"), "--out", str(again)]) == 0
    for folder in (out, again):
        report = json.loads((folder / "results.json").read_text(encoding="utf-8"))
        record = report["records"][0]
        assert record["checks"]["course_codes_outside_evidence"] == ["CS 9999"]
        assert "fetch_date" not in record["checks"]["caveats_missing"]
        assert "class_schedule" in record["context"]["prompt_keys"]
        assert record["context"]["schedule_url"] == SCHEDULE["source_url"]
        info = report["class_schedule"]
        assert (info["sha256"], info["term"], info["checked_on"]) == (
            hashlib.sha256(path.read_bytes()).hexdigest(), "Spring 2027", SCHEDULE["checked_on"])
        summary = (folder / "summary.md").read_text(encoding="utf-8")
        assert all(info[key] in summary for key in ("sha256", "term", "checked_on"))


def test_default_questions_are_well_formed():
    for question in DEFAULT_QUESTIONS:
        assert set(question) == {"qid", "lang", "query", "course_ids", "route", "notices"}
        assert question["lang"] in {"zh", "en"} and question["route"] in {"alias", "hybrid", "program"}
    assert any(question["notices"] == ["program_schedule_unverified"] for question in DEFAULT_QUESTIONS)


def test_context_round_trips_through_results_json():
    from scripts.eval_answers_live import context_from_json, context_to_json  # noqa: PLC0415

    _, context = build_case(QUESTION, PAYLOADS)
    assert context_from_json(json.loads(json.dumps(context_to_json(context)))) == context


def test_a_stated_prerequisite_relation_reaches_the_report_and_old_contexts_say_not_checked(tmp_path):
    """Checker 2.7 flags an answer that says how a flat list's codes combine (CONTENT-01); a results.json saved before it
    has no flat_prereqs, still loads and rescores, and its rows say the check did not run. 中文：2.7 标出说了平铺列表课号
    之间关系的回答；之前保存的 results.json 没有 flat_prereqs，照样能读、能重评，这一项标「没查」。"""
    from scripts.eval_answers_live import _context_ok, rescore  # noqa: PLC0415

    # The course record lists one code and its catalog snapshot another: the check reads both lists, once each.
    two = {**payload(), "prereqs": ["CS 5002"]}
    two["answer_evidence"] = {**two["answer_evidence"], "catalog": {**two["answer_evidence"]["catalog"],
                                                                   "prereq_codes": ["CS 5004", "CS 5002"]}}
    question = {**QUESTION, "course_ids": ["neu-cs-5800"]}
    run([question], {"neu-cs-5800": two}, out=tmp_path / "run", runs=1, max_calls=1,
        stream_fn=lambda prompt: iter(["这门课的先修是 CS 5002 或 CS 5004。"]))
    saved = json.loads((tmp_path / "run/results.json").read_text(encoding="utf-8"))
    assert saved["records"][0]["context"]["flat_prereqs"] == [["CS 5800", ["CS 5002", "CS 5004"]]]
    assert saved["records"][0]["checks"]["prereq_relation_asserted"][0]["kinds"] == ["or"]
    assert saved["summary"]["prereq_relation_asserted"] == 1
    row = (tmp_path / "run/summary.md").read_text(encoding="utf-8").splitlines()[6]
    assert row.startswith("| Q1 run 1 | none |") and row.endswith("| 1 |")
    del saved["records"][0]["context"]["flat_prereqs"]  # As checker 2.6 wrote it.
    (tmp_path / "old.json").write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    rescored = rescore(tmp_path / "old.json", out=tmp_path / "rescored")
    assert rescored["records"][0]["checks"]["prereq_relation_asserted"] is None
    assert rescored["summary"]["prereq_relation_asserted"] == 0
    assert (tmp_path / "rescored/summary.md").read_text(encoding="utf-8").splitlines()[6].endswith("| not checked |")
    for bad in ([["CS 5800", "CS 5002"]], [["CS 5800"]], [[5800, ["CS 5002"]]], [["CS 5800", [5002]]], "CS 5800"):
        assert not _context_ok({**saved["records"][0]["context"], "flat_prereqs": bad}), bad
    assert _context_ok({**saved["records"][0]["context"], "flat_prereqs": None})


def test_rescore_rechecks_saved_answers_without_any_call(tmp_path, monkeypatch):
    """Tuning a detector must not need new model calls: --rescore re-checks the saved answers."""
    def fake(prompt):
        yield "这门课讲图算法。"

    run([QUESTION], PAYLOADS, out=tmp_path, runs=1, max_calls=1, stream_fn=fake)
    saved = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    saved["records"][0]["answer"] = "Leaked neu-cs-5800."  # As if the stored answer had been this.
    (tmp_path / "results.json").write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: pytest.fail("rescore must not open HTTP"))
    assert main(["--rescore", str(tmp_path / "results.json"), "--out", str(tmp_path / "rescored")]) == 1
    rescored = json.loads((tmp_path / "rescored/results.json").read_text(encoding="utf-8"))
    assert rescored["summary"]["ids_fail"] == 1 and rescored["model_calls"] == 1 and "rescored_utc" in rescored
    assert "| Q1 run 1 | ids_fail |" in (tmp_path / "rescored/summary.md").read_text(encoding="utf-8")
    with pytest.raises(SystemExit):
        main(["--out", str(tmp_path)])  # --api-base is required unless --rescore is given.
