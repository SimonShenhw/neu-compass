"""Tests for eval/run_eval — pure metric computations + harness driving."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from api.routes.common import BLEND_ALPHA, RERANKER_REJECT_THRESHOLD
from db.repository import CourseRepository
from eval import sweep_blend_alpha, sweep_reject_threshold
from eval.run_eval import (
    EvalReport,
    QueryResult,
    recall_at_k,
    reciprocal_rank,
    render_text,
    run_eval,
)
from eval.run_eval import cli as run_eval_cli
from rag.rejection import CalibratedRejectionGate, RejectionFeatures
from rag.reranker import zscore_blend
from rag.retriever import SearchHit
from schemas.course import Course
from scripts import calibrate_rejection
from tests.conftest import INIT_SQL_PATH, FixtureEmbedder, seed_minimal_corpus


# === recall_at_k ===

def test_recall_full_hit() -> None:
    assert recall_at_k(["a", "b", "c"], ["a"], k=5) == 1.0


def test_recall_partial_hit() -> None:
    assert recall_at_k(["a", "b"], ["a", "x"], k=5) == 0.5


def test_recall_no_hit() -> None:
    assert recall_at_k(["x", "y"], ["a"], k=5) == 0.0


def test_recall_respects_k() -> None:
    """Item present at rank 6 should NOT count toward Recall@5."""
    retrieved = ["x"] * 5 + ["target"]
    assert recall_at_k(retrieved, ["target"], k=5) == 0.0
    assert recall_at_k(retrieved, ["target"], k=10) == 1.0


def test_recall_empty_expected_correct_rejection() -> None:
    """Adversarial query: expected=[], retrieved=[] -> 1.0 (correct rejection)."""
    assert recall_at_k([], [], k=5) == 1.0


def test_recall_empty_expected_false_positive() -> None:
    """Adversarial: expected=[], but retriever returned something -> 0.0."""
    assert recall_at_k(["something"], [], k=5) == 0.0


# === reciprocal_rank ===

def test_rr_first_position() -> None:
    assert reciprocal_rank(["target", "x"], ["target"]) == 1.0


def test_rr_second_position() -> None:
    assert reciprocal_rank(["x", "target"], ["target"]) == 0.5


def test_rr_no_hit() -> None:
    assert reciprocal_rank(["x", "y"], ["target"]) == 0.0


def test_rr_first_relevant_wins() -> None:
    """If multiple expected items, RR = 1/rank of FIRST relevant one."""
    assert reciprocal_rank(["b", "a", "c"], ["a", "c"]) == 0.5


def test_rr_empty_expected_correct() -> None:
    assert reciprocal_rank([], []) == 1.0


def test_rr_empty_expected_false_positive() -> None:
    assert reciprocal_rank(["x"], []) == 0.0


# === run_eval harness ===

def test_run_eval_aggregate() -> None:
    """search_fn is a stub returning hardcoded results per query."""
    test_set = {
        "queries": [
            {
                "query_id": "q1",
                "query": "AAI 6600",
                "expected_course_ids": ["c-aai-6600"],
            },
            {
                "query_id": "q2",
                "query": "CS 5800",
                "expected_course_ids": ["c-cs-5800"],
            },
            {
                "query_id": "q3",
                "query": "AAI 9999",
                "expected_course_ids": [],  # adversarial
            },
        ],
    }

    routes = {
        "AAI 6600": ["c-aai-6600"],
        "CS 5800": ["c-other", "c-cs-5800"],  # CS 5800 found at rank 2
        "AAI 9999": [],  # correctly rejected
    }
    report = run_eval(test_set, lambda q: routes[q], k=5)

    # 2 queries with expected; recall: 1.0 + 1.0 / 2 = 1.0; MRR: 1.0 + 0.5 / 2 = 0.75
    assert report.queries_with_expected == 2
    assert report.recall_at_5 == 1.0
    assert report.mrr == 0.75


def test_run_eval_records_per_query_results() -> None:
    test_set = {"queries": [
        {"query_id": "q1", "query": "x",
         "expected_course_ids": ["c-1"]},
    ]}
    report = run_eval(test_set, lambda q: ["c-1"])
    assert len(report.per_query) == 1
    assert isinstance(report.per_query[0], QueryResult)
    assert report.per_query[0].hit is True


def test_run_eval_no_queries_with_expected_yields_zero_recall() -> None:
    """Test set of only adversarial queries."""
    test_set = {"queries": [
        {"query_id": "q1", "query": "AAI 9999", "expected_course_ids": []},
    ]}
    report = run_eval(test_set, lambda q: [])
    assert report.queries_with_expected == 0
    # MRR / Recall stay at 0 default since denominator is 0
    assert report.recall_at_5 == 0.0
    assert report.mrr == 0.0


# === to_dict / render ===

def test_to_dict_serializable() -> None:
    report = EvalReport(
        per_query=[QueryResult(
            query_id="q1", query="x", expected=["e"], retrieved=["e"],
            recall_at_5=1.0, reciprocal_rank=1.0,
        )],
        recall_at_5=1.0, mrr=1.0, queries_with_expected=1,
    )
    d = report.to_dict()
    assert d["summary"]["total_queries"] == 1
    assert d["summary"]["recall_at_5"] == 1.0
    assert d["per_query"][0]["query_id"] == "q1"


def test_render_text_marks_hit_and_miss() -> None:
    report = EvalReport(per_query=[
        QueryResult(query_id="q1", query="x", expected=["e"], retrieved=["e"],
                    recall_at_5=1.0, reciprocal_rank=1.0),
        QueryResult(query_id="q2", query="y", expected=["e"], retrieved=["other"],
                    recall_at_5=0.0, reciprocal_rank=0.0),
    ])
    out = render_text(report)
    assert "✓" in out
    assert "✗" in out
    assert "q1" in out
    assert "q2" in out


# === The CLIs on a scripted stack ===

IDS = [f"c-{number}" for number in range(1, 8)]
RRF = [0.07, 0.06, 0.05, 0.04, 0.03, 0.02, 0.01]
RISING = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]  # The reverse of retrieval. 中文：和检索正好相反。


@pytest.fixture
def measure(tmp_path, monkeypatch):
    """Runs a CLI on a real database file and returns its JSON report. Retrieval always gives c-1
    to c-7 in that order; a query is (text, expected ids, sigmoids of c-1 to c-7).
    中文：在真数据库文件上跑命令行，返回它写的 JSON。检索固定按 c-1 到 c-7 返回，重排分由问句写明。"""
    courses = [Course(course_id=c, primary_code=f"DS 700{c[-1]}", primary_name=c) for c in IDS]
    with closing(sqlite3.connect(tmp_path / "courses.db")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript(INIT_SQL_PATH.read_text(encoding="utf-8"))
        seed_minimal_corpus(conn)  # "Algo" is an alias of c-cs-5800. 中文：Algo 是它的别名。
        for course in courses:
            CourseRepository(conn).insert(course, raw_text=course.course_id)
        conn.commit()
    hits, sigmoids = [SearchHit(course, score) for course, score in zip(courses, RRF)], {}
    monkeypatch.setattr("rag.index.FaissIndex.load", lambda path: SimpleNamespace(count=7))
    monkeypatch.setattr("rag.embedder.BGEM3Embedder", FixtureEmbedder)
    monkeypatch.setattr("rag.hybrid.HybridRetriever", lambda **kwargs: SimpleNamespace(
        search=lambda query, *, k: hits[:k]))
    monkeypatch.setattr("rag.reranker.CrossEncoderReranker", lambda: SimpleNamespace(
        score=lambda query, texts: [sigmoids.get((query, text), 0.0) for text in texts]))

    def run(cli, queries, *options):
        sigmoids.update({(q, c): value for q, _, row in queries for c, value in zip(IDS, row)})
        (tmp_path / "set.json").write_text(json.dumps({"queries": [
            {"query_id": q, "query": q, "expected_course_ids": ids} for q, ids, _ in queries]}))
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("sys.argv", ["cli", "--test-set", "set.json", "--db-path", "courses.db",
                                         "--out-json", "out.json", *options])
        assert cli() == 0
        return json.loads(Path("out.json").read_text(encoding="utf-8"))

    return run


def test_the_default_options_measure_what_search_does_in_production(measure) -> None:
    """--with-rejection alone gives the site's own order, cut-off and alias tier.
    中文：只写 --with-rejection，量到的就是网站自己的排序、拒答线和别名这一层。"""
    line = RERANKER_REJECT_THRESHOLD
    report = measure(run_eval_cli, [
        ("order", ["c-7"], RISING), ("at the line", ["c-7"], [0.0] * 6 + [line]),
        ("below it", [], [0.9 * line] * 7), ("Algo", ["c-cs-5800"], [0.0] * 7),
    ], "--mode", "hybrid_with_alias", "--with-rejection")
    found = {item["query_id"]: item["retrieved"] for item in report["per_query"]}
    ranked = sorted(zip(zscore_blend(RRF, RISING, BLEND_ALPHA), IDS), reverse=True)
    assert found["order"] == [cid for _, cid in ranked][:5]
    assert found["at the line"][0] == "c-7" and found["below it"] == []
    assert found["Algo"] == ["c-cs-5800"]


def test_standard_recall_stops_at_k() -> None:
    test_set = {"queries": [{"query_id": "q1", "query": "x", "expected_course_ids": ["a", "b"]}]}
    report = run_eval(test_set, lambda query: ["x1", "x2", "x3", "x4", "a", "b"], k=5)
    assert report.standard_recall_at_k == 0.5  # b is sixth. 中文：b 排第六，不算前五命中。


def test_the_threshold_sweep_counts_kept_questions_the_way_the_site_does(measure) -> None:
    report = measure(sweep_reject_threshold.cli, [
        ("low", ["c-7"], [0.0] * 6 + [0.2]), ("high", ["c-7"], RISING), ("missed", ["c-1"], RISING),
        ("Algo", ["c-cs-5800"], [0.0] * 7), ("fake", [], [0.1] * 7),
    ], "--thresholds", "0.1,0.2,0.3")
    # On the line is answered; a rejected one still counts. 中文：踩线的放行，拒掉的仍在分母里。
    assert [(row["real_recall_at_5"], row["real_false_rejections"], row["adv_rejections"])
            for row in report["results"]] == [(0.75, 0, 0), (0.75, 0, 1), (0.5, 1, 1)]


@pytest.mark.parametrize("extra, kind", [(0, "soft_fallback"), (2, "pareto")])
def test_the_blend_sweep_never_buys_rank_with_lost_courses(measure, extra, kind) -> None:
    """Retrieval alone (1.0) ranks a right course first but finds one of three; the reranker alone
    (0.0) finds two. 中文：只用检索首位就对，但三门只找到一门；只用重排找到两门，应当选它。"""
    expected = ["c-1", "c-6", "c-7"]
    queries = [("second", expected, [0.1, 0.9, 0.3, 0.2, 0.15, 0.7, 0.8])]
    queries += [(f"first {number}", expected, RISING) for number in range(extra)]
    report = measure(sweep_blend_alpha.cli, queries, "--alphas", "1.0,0.0")
    assert [row["recall_at_5"] for row in report["results"]] == [0.3333, 0.6667]
    assert (report["decision"]["kind"], report["decision"]["winner"]["alpha"]) == (kind, 0.0)


def test_the_calibration_table_is_what_the_pasted_gate_would_do(tmp_path, monkeypatch) -> None:
    """The site's gate, given the printed coefficients, rejects the questions the table counts.
    中文：把打印出来的系数放进网站的拒答门，拒掉的正好是表里数的那些题。"""
    sigmoids, bm25 = [0.02, 0.3, 0.01, 0.6, 0.2, 0.05, 0.9], [0.0, 9.0, 3.0, 14.0]
    rows = [{"label": int(n % 5 > 1), "max_sigmoid": sigmoids[n % 7], "bm25_top": bm25[n % 4],
             "vec_top": 0.4 + 0.03 * (n % 11), "code_miss": n % 6 == 0, "cjk": n % 3 == 0,
             "skipped": False} for n in range(40)]
    monkeypatch.setattr(calibrate_rejection, "collect_features", lambda args: [
        *rows, {"label": 1, "path": "alias", "skipped": True}])
    monkeypatch.setattr("sys.argv", ["cli", "--out", str(tmp_path / "out.json")])
    assert calibrate_rejection.cli() == 0
    report = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    gate, chances = CalibratedRejectionGate(report["coefficients"]), {1: [], 0: []}
    for row in rows:
        chances[row["label"]].append(gate.probability(RejectionFeatures(
            row["max_sigmoid"], row["bm25_top"], row["vec_top"], row["code_miss"], row["cjk"])))
    assert sum(chances[1] + chances[0]) == pytest.approx(24, abs=0.5)  # 24 answerable. 中文：24 题能答。
    for line in report["threshold_grid"]:
        assert [line["false_reject_answerable"], line["caught_unanswerable"]] == [
            f"{sum(p < line['threshold'] for p in side)}/{len(side)}" for side in chances.values()]
    wins = [good > bad for good in chances[1] for bad in chances[0]]
    assert report["auc_full_gate"] == pytest.approx(sum(wins) / len(wins), abs=0.01)
