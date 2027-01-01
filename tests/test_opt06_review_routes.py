"""Review regressions for failure accounting, guarded I/O and real vector dependence.
中文：故障必须可见；不允许评测通过吞掉路由错误或非法访问。
"""

import copy
import json
import sqlite3
import sys

import httpx
import pytest


def first_case():
    from eval.route_eval import load_cases

    case = copy.deepcopy(load_cases()["cases"][0])
    case["turns"][0]["expected"].setdefault("rescue_calls", 0)
    case["turns"][0].setdefault("expected_generation", {"verdict": "pass", "required_signals": [], "forbidden_signals": []})
    return case


def test_unexpected_http_failure_is_not_a_successful_not_applicable(monkeypatch):
    from fastapi.testclient import TestClient
    from eval import route_eval

    monkeypatch.setattr(TestClient, "post", lambda *a, **k: httpx.Response(500, json={"detail": "synthetic failure"}))
    report = route_eval.run_eval([first_case()])
    assert report["status"] == "failed" and report["generation"]["unexpected_http"] == 1
    assert report["route_contract"]["fail"] == 1 and report["expectation_mismatches"] >= 1
    assert route_eval.exit_code(report) == 1


def test_generation_expectations_and_console_exit_are_enforced(tmp_path, monkeypatch, capsys):
    from eval import route_eval
    from scripts import eval_route_offline as cli

    case = first_case()
    case["turns"][0]["expected_generation"]["required_signals"] = ["course_codes_outside_evidence"]
    report = route_eval.run_eval([case])
    assert report["expectation_mismatches"] == 1 and report["status"] == "failed"
    monkeypatch.setattr(route_eval, "run_eval", lambda: report)
    assert cli.main(["--out", str(tmp_path / "out.json")]) == 1
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["route_fail"] == 0 and line["expectation_mismatches"] == 1


@pytest.mark.parametrize("change", [{}, {"unexpected_key": 1}, {"notices": "text"}, {"must_include": "neu-cs-9001"},
    {"http_status": True}, {"rescue_calls": -1}, {"matched_via": "typo"}])
def test_invalid_expected_contracts_are_setup_errors(change):
    from eval.route_eval import run_eval

    case = first_case()
    case["turns"][0]["expected"] = {} if not change else {**case["turns"][0]["expected"], **change}
    with pytest.raises(ValueError):
        run_eval([case])


@pytest.mark.parametrize("key,value,reason", [("must_include", ["neu-cs-9002"], "required_hit_missing"),
    ("must_exclude", ["neu-cs-9001"], "forbidden_hit_present"), ("notices", ["not-a-real-notice"], "notices_mismatch"),
    ("matched_via", "context", "matched_via_mismatch"), ("detail_contains", ["nonexistent"], "decision_detail_mismatch")])
def test_each_route_comparison_can_independently_fail(key, value, reason):
    from eval.route_eval import run_eval

    case = first_case()
    case["turns"][0]["expected"][key] = value
    turn = run_eval([case])["cases"][0]["turns"][0]
    assert reason in turn["route_contract"]["reasons"]


def test_world_blocks_both_database_seams_raw_sqlite_and_restores_guards(tmp_path, monkeypatch):
    import api.dependencies as dependencies
    import db.connection as connection
    from eval.route_world import SyntheticWorld

    def outer_trap(*a, **k):
        pytest.fail("real connection seam was reached")

    monkeypatch.setattr(connection, "connect", outer_trap)
    original = dependencies.connect
    with SyntheticWorld() as world:
        for fn in (dependencies.connect, connection.connect):
            with pytest.raises(RuntimeError, match="forbidden"):
                fn("must-not-be-opened.sqlite")
        with pytest.raises(RuntimeError, match="forbidden"):
            sqlite3.connect(f"file:{tmp_path}/absent-dir/absent.sqlite?mode=ro", uri=True)
        assert world.guard.counters["database_attempts"] == 3
        with pytest.raises(RuntimeError, match="forbidden"):
            sys.audit("socket.connect", None, ("127.0.0.1", 1))
        assert world.guard.counters["network_attempts"] == 1
    assert dependencies.connect is original and connection.connect is outer_trap
    with SyntheticWorld() as other:
        assert not any(other.guard.counters.values())


def test_real_model_seams_are_blocked_before_any_provider_call(monkeypatch):
    import api.dependencies as dependencies
    import llm.gemini_client as gemini
    import rag.hyde as hyde
    from eval.route_world import SyntheticWorld

    def outer_trap(*a, **k):
        pytest.fail("provider was reached")

    monkeypatch.setattr(gemini, "generate_text_stream", outer_trap)
    monkeypatch.setattr(dependencies, "generate_text_stream", outer_trap)
    monkeypatch.setattr(hyde, "rescue_expand", outer_trap)
    with SyntheticWorld() as world:
        for fn in (gemini.generate_text_stream, dependencies.generate_text_stream, hyde.rescue_expand):
            with pytest.raises(RuntimeError, match="forbidden"):
                list(fn("synthetic"))
        assert world.guard.counters["model_attempts"] == 3


def test_partial_hard_failures_are_separate_from_complete_answers():
    from eval.route_eval import run_eval

    case = first_case()
    turn = case["turns"][0]
    turn["stream"] = {"chunks": ["neu-cs-9001"], "error": "upstream_error"}
    turn["expected"]["error_type"] = "upstream_error"
    turn["expected_generation"] = {"verdict": "stream_error", "required_signals": ["ids_fail"], "forbidden_signals": []}
    report = run_eval([case])
    assert report["generation"]["partial_hard_fail"] == 1
    assert report["generation"]["checked"] == report["generation"]["hard_fail"] == 0
    assert report["stream_contract"]["pass"] == 1


def test_new_world_and_cases_use_ui_config_and_explicit_provenance():
    from eval.route_eval import run_eval

    report = run_eval()
    assert 25 <= report["index"]["course_count"] <= 30
    assert all(turn["request"]["k"] == 10 for case in report["cases"] for turn in case["turns"])
    assert report["settings"]["rerank_pool_size"]["value"] == 20
    assert report["settings"]["acronym_expansion"]["value"] is True
    assert report["settings"]["blend_alpha"]["source"] == "code_default"
    assert report["settings"]["deployment_verified"] is False
    turns = [turn for case in report["cases"] for turn in case["turns"]]
    for setting in (turn["settings"]["hyde_rescue"] for turn in turns if turn.get("settings")):
        assert setting["value"] is (setting["source"] == "harness_pin")  # Off by default. 中文：默认是关的。
    assert "recall_at_10" in report["route_contract"]["hybrid_metrics"]
    assert report["database"]["query_log_rows"] == report["database"]["http_200_turns"]
    assert not any(report["isolation"].values())
    assert report["expectation_mismatches"] == 0
    assert report["route_contract"]["fail"] == report["stream_contract"]["fail"] == 0


@pytest.mark.parametrize("mode", ["constant", "anti_topic", "disabled"])
def test_vector_required_cases_detect_single_factor_degradation(mode):
    from eval.route_eval import load_cases, run_eval

    cases = [case for case in load_cases()["cases"] if case.get("vector_required")]
    assert len(cases) >= 3
    normal, broken = run_eval(cases), run_eval(cases, vector_mode=mode)
    assert normal["status"] == "complete" and normal["route_contract"]["fail"] == 0
    assert broken["route_contract"]["fail"] > 0 and broken["status"] == "failed"
    assert normal["route_contract"]["vector_required_metrics"]["n"] == len(cases)
    assert normal["case_input_sha256"] == broken["case_input_sha256"]


def test_report_exit_policy_distinguishes_mismatch_and_incomplete():
    from eval.route_eval import exit_code

    assert exit_code({"status": "complete"}) == 0
    assert exit_code({"status": "failed"}) == 1
    assert exit_code({"status": "incomplete"}) == 3


def scored_turn(http_status=404, stream="pass", expected=None, result_ids=()):
    return {"http_status": http_status, "result_ids": list(result_ids),
            "stream_contract": {"verdict": stream}, "generation_expectation": {"verdict": "pass"},
            "route_contract": {"verdict": "pass", "expected": expected or {}},
            "generation": {"verdict": "not_applicable", "checks": None}}


@pytest.mark.parametrize("code, stream, status", [
    (404, "pass", "complete"), (404, "fail", "failed"),
    (200, "pass", "failed"),  # Answered, but no query_log row was written. 中文：答了，却没有写查询日志。
])
def test_a_wrong_stream_or_a_missing_log_row_fails_the_whole_run(code, stream, status, monkeypatch):
    from contextlib import nullcontext

    from eval import route_eval

    monkeypatch.setattr("fastapi.testclient.TestClient", lambda app: nullcontext())
    monkeypatch.setattr(route_eval, "execute_turn", lambda *args: scored_turn(code, stream))
    assert route_eval.run_eval([first_case()])["status"] == status


@pytest.mark.parametrize("expected, actual, reason", [
    ({"exact_ids": ["a"]}, {"result_ids": ["a", "b"]}, "exact_ids_mismatch"),
    ({"result_count": 1}, {"result_ids": ["a", "b"]}, "result_count_mismatch"),
    # The retry dropped the department filter. 中文：重试那次没按系过滤。
    ({"department_filtered": True}, {"department_filters": [True, False]},
     "department_filter_mismatch"),
])
def test_an_extra_course_or_one_unfiltered_search_is_a_mismatch(expected, actual, reason):
    from eval.route_eval import score_retrieval

    actual = {"result_ids": [], "notices": [], "request": {}, **actual}
    assert score_retrieval(expected, actual)["reasons"] == [reason]


def test_recall_is_the_share_of_the_expected_courses_found():
    from eval.route_eval import _summaries

    expected = {"matched_via": "hybrid", "must_include": ["a", "b"]}
    turn = scored_turn(200, expected=expected, result_ids=["x", "a"])
    case = {"category": "alias_hybrid", "errored": False, "turns": [turn]}
    metrics = _summaries([case], [case])[1]["hybrid_metrics"]
    assert (metrics["recall_at_10"], metrics["mrr"]) == (0.5, 0.5)


def test_a_prompt_about_other_courses_than_the_page_is_not_scored():
    from eval.route_eval import context_from_chat

    prompt = '# Courses found (JSON DATA)\n[{"course_id": "neu-cs-9001"}]\n\nAnswer:'
    with pytest.raises(ValueError, match="course identity"):
        context_from_chat({"results": [{"course_id": "neu-cs-9002"}]}, prompt, "en")


def test_the_guard_stops_and_counts_env_files_the_google_sdk_and_network_calls(tmp_path):
    import importlib

    from eval.route_world import SyntheticWorld

    with SyntheticWorld() as world:
        for action in (lambda: (tmp_path / ".env.local").read_text(),
                       lambda: importlib.import_module("google.not_loaded"),
                       *[lambda: sys.audit("socket.getaddrinfo", "example.invalid", 443)] * 2):
            with pytest.raises(RuntimeError, match="forbidden"):
                action()
        files = world.guard.counters["file_attempts"]
        assert (files, world.real_model_calls, world.real_api_calls) == (1, 1, 2)
