"""Tests for eval/run_eval — pure metric computations + harness driving."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from api.routes.common import BLEND_ALPHA, RERANKER_REJECT_THRESHOLD
from config import settings
from db.repository import CourseRepository
from eval import run_eval as runner, sweep_blend_alpha, sweep_reject_threshold
from eval.latency_metrics import percentile
from eval.run_eval import (
    EvalReport,
    QueryResult,
    recall_at_k,
    reciprocal_rank,
    render_text,
    run_eval,
)
from eval.run_eval import cli as run_eval_cli
from rag.index import FaissIndex
from rag.rejection import CalibratedRejectionGate, RejectionFeatures
from rag.reranker import zscore_blend
from rag.retriever import SearchHit
from schemas.course import Course
from scripts import calibrate_rejection
from tests.conftest import INIT_SQL_PATH, FixtureEmbedder, FixtureReranker, seed_minimal_corpus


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


def test_a_real_question_left_empty_is_no_correct_rejection() -> None:
    report = run_eval({"queries": [
        {"query_id": "real", "query": "real", "expected_course_ids": ["c-1"]},
        {"query_id": "fake", "query": "fake", "expected_course_ids": []},
    ]}, lambda query: [])
    assert (report.correct_rejections, report.negative_queries) == (1, 1)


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


@pytest.mark.parametrize(("module", "mode"), [
    (runner, "vector_only"), (runner, "hybrid"), (runner, "hybrid_with_alias"),
    (sweep_blend_alpha, None), (sweep_reject_threshold, None),
])
def test_eval_checks_ids_before_warmup(module, mode, empty_db, tmp_path, monkeypatch, capsys):
    seed_minimal_corpus(empty_db)
    empty_db.commit()
    db = tmp_path / "courses.sqlite"
    with closing(sqlite3.connect(db)) as conn:
        empty_db.backup(conn)
    monkeypatch.setattr(settings, "faiss_index_path", str(tmp_path))
    queries = tmp_path / "queries.json"
    queries.write_text(json.dumps({"queries": [
        {"query_id": "q", "query": "Algo", "expected_course_ids": ["c-cs-5800"]},
    ]}), encoding="utf-8")
    report = tmp_path / "results.json"
    args = ["eval", "--db-path", str(db), "--test-set", str(queries), "--out-json", str(report)]
    if mode:
        args.extend(["--mode", mode])
    monkeypatch.setattr(sys, "argv", args)
    calls = []

    def encoder(**kwargs):
        calls.append("embedder")
        return FixtureEmbedder()

    monkeypatch.setattr("rag.embedder.BGEM3Embedder", encoder)
    monkeypatch.setattr("rag.reranker.CrossEncoderReranker", FixtureReranker)
    index = FaissIndex()
    index.add(FixtureEmbedder().encode(["a", "b"]), ["c-cs-5800", "old"])
    index.save(tmp_path)
    assert module.cli() == 2
    assert not calls and not report.exists()
    error = capsys.readouterr().err
    assert "db_only=2" in error and "index_only=1" in error
    assert "--allow-index-mismatch" in error

    # Same size, different IDs. 中文：数量相等也可能是不同的课。
    index.add(FixtureEmbedder().encode(["c"]), ["c-aai-6600"])
    index.save(tmp_path)
    assert module.cli() == 2 and not calls
    capsys.readouterr()
    args.append("--allow-index-mismatch")
    assert module.cli() == 0 and report.exists() and calls
    warning = capsys.readouterr().err.lower()
    assert "warning" in warning and "db_only=1" in warning and "index_only=1" in warning

    args.pop()
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE courses SET status='pending' WHERE course_id='c-aai-6600'")
        conn.execute("UPDATE courses SET raw_text='' WHERE course_id='c-ds-5220'")
        conn.commit()
    index.remove(["old", "c-aai-6600"])
    index.save(tmp_path)
    assert module.cli() == 0
    assert "mismatch" not in capsys.readouterr().err.lower()


def test_eval_suggests_marking_pending_courses_after_rebuild(empty_db, capsys):
    seed_minimal_corpus(empty_db)
    ids = frozenset(row[0] for row in empty_db.execute("SELECT course_id FROM courses"))
    empty_db.execute("UPDATE courses SET status='pending' WHERE course_id='c-aai-6600'")
    assert not runner.check_index_ids(empty_db, ids, allow_mismatch=False)
    error = capsys.readouterr().err
    assert "index_only=1" in error and "mark_pending_indexed.py" in error


def test_eval_alias_only_does_not_need_index(empty_db, monkeypatch, tmp_path):
    queries = tmp_path / "queries.json"
    queries.write_text('{"queries": []}', encoding="utf-8")
    monkeypatch.setattr("db.connection.connect", lambda path: empty_db)
    monkeypatch.setattr(settings, "faiss_index_path", str(tmp_path / "absent"))
    monkeypatch.setattr(sys, "argv", ["eval", "--test-set", str(queries)])
    assert runner.cli() == 0


# === The CLIs on a scripted stack ===

IDS = [f"c-{number}" for number in range(1, 8)]
RRF = [0.07, 0.06, 0.05, 0.04, 0.03, 0.02, 0.01]
RISING = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]  # The reverse of retrieval. 中文：和检索正好相反。


@pytest.fixture
def measure(tmp_path, monkeypatch):
    """Runs a CLI on a real database file and returns its JSON report. Retrieval always gives c-1
    to c-7 in that order; a query is (text, expected ids, sigmoids of c-1 to c-7).
    中文：在真数据库文件上跑命令行，返回它写的 JSON。检索固定按 c-1 到 c-7 返回，重排分由问句写明。"""
    courses = [Course(course_id=c, primary_code=f"DS 700{c[-1]}", primary_name=f"name of {c}") for c in IDS]
    db = tmp_path / "courses.sqlite"
    index_dir = tmp_path / "index"
    monkeypatch.setattr(settings, "sqlite_path", str(db))
    monkeypatch.setattr(settings, "faiss_index_path", str(index_dir))
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript(INIT_SQL_PATH.read_text(encoding="utf-8"))
        seed_minimal_corpus(conn)  # "Algo" is an alias of c-cs-5800. 中文：Algo 是它的别名。
        repo = CourseRepository(conn)
        for course in courses:
            repo.insert(course, raw_text=course.course_id)
            repo.mark_indexed(course.course_id)
        indexed = [course.course_id for course in repo.list_by_status("indexed")]
        conn.commit()
    index = FaissIndex()
    index.add(FixtureEmbedder().encode(indexed), indexed)
    index.save(index_dir)
    hits, sigmoids = [SearchHit(course, score) for course, score in zip(courses, RRF)], {}
    monkeypatch.setattr("rag.embedder.BGEM3Embedder", lambda **kwargs: FixtureEmbedder())
    monkeypatch.setattr("rag.hybrid.HybridRetriever", lambda **kwargs: SimpleNamespace(
        search=lambda query, *, k: hits[:k]))
    monkeypatch.setattr("rag.reranker.CrossEncoderReranker", lambda: SimpleNamespace(
        score=lambda query, texts: [sigmoids.get((query, text), 0.0) for text in texts]))

    def run(cli, queries, *options):
        sigmoids.update({(q, c): value for q, _, row in queries for c, value in zip(IDS, row)})
        (tmp_path / "set.json").write_text(json.dumps({"queries": [
            {"query_id": q, "query": q, "expected_course_ids": ids} for q, ids, _ in queries]}))
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("sys.argv", ["cli", "--test-set", "set.json",
                                         "--out-json", "out.json", *options])
        assert cli() == 0
        return json.loads(Path("out.json").read_text(encoding="utf-8"))

    return run


@pytest.mark.usefixtures("measure")
@pytest.mark.parametrize("cli, options", [
    (run_eval_cli, ["--mode", "hybrid_with_alias", "--with-rejection"]),
    (sweep_blend_alpha.cli, []),
    (sweep_reject_threshold.cli, []),
])
def test_db_override_with_stale_index_stops_before_models(
    cli, options, empty_db, tmp_path, monkeypatch, capsys,
) -> None:
    # Only the three seed courses remain in the replacement DB.
    seed_minimal_corpus(empty_db)
    empty_db.commit()
    replacement = tmp_path / "replacement.sqlite"
    with closing(sqlite3.connect(replacement)) as conn:
        empty_db.backup(conn)
    queries = tmp_path / "queries.json"
    queries.write_text('{"queries": []}', encoding="utf-8")
    report = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", [
        "cli", "--db-path", str(replacement), "--test-set", str(queries),
        "--out-json", str(report), *options,
    ])

    def unexpected_model(*args, **kwargs):
        pytest.fail("model loaded before checking the replacement database")

    monkeypatch.setattr("rag.embedder.BGEM3Embedder", unexpected_model)
    monkeypatch.setattr("rag.reranker.CrossEncoderReranker", unexpected_model)
    assert cli() == 2
    assert "db_only=0, index_only=7" in capsys.readouterr().err
    assert not report.exists()


@pytest.mark.parametrize("cli, options", [
    (run_eval_cli, ["--mode", "hybrid"]), (sweep_blend_alpha.cli, []), (sweep_reject_threshold.cli, []),
])
def test_questions_are_encoded_with_the_model_the_index_was_built_with(measure, tmp_path, monkeypatch, cli, options):
    models = []
    monkeypatch.setattr("rag.embedder.BGEM3Embedder",
                        lambda model_name="unset": models.append(model_name) or FixtureEmbedder())
    monkeypatch.setattr(settings, "embedding_model", "other/encoder")
    questions = [("q", ["c-7"], RISING)]
    with pytest.raises(ValueError, match="other/encoder"):  # The index still holds the old model's vectors.
        measure(cli, questions, *options)
    assert models == []
    index = FaissIndex.load(tmp_path / "index")
    index.save(tmp_path / "index", model_name="other/encoder")
    measure(cli, questions, *options)
    assert models == ["other/encoder"]
    id_map = tmp_path / "index" / FaissIndex.ID_MAP_FILE  # A rebuild cut off between two files.
    id_map.write_bytes(id_map.read_bytes() + b" ")
    with pytest.raises(ValueError, match="Checksum"):
        measure(cli, questions, *options)


@pytest.mark.parametrize("options, found", [
    (["--blend-alpha", "1"], IDS[:5]), (["--blend-alpha", "0"], IDS[:1:-1]),
    (["--reject-threshold", "0.7"], IDS[:1:-1]), (["--reject-threshold", "0.71"], []),
])
def test_the_blend_and_the_cut_off_are_the_ones_asked_for(measure, options, found) -> None:
    if "--reject-threshold" in options:
        options = [*options, "--blend-alpha", "0"]
    report = measure(run_eval_cli, [("q", ["c-7"], RISING)], "--mode", "hybrid", "--with-rejection", *options)
    assert report["per_query"][0]["retrieved"] == found


@pytest.mark.parametrize("alpha, recall", [("1", 0), ("0", 1)])
def test_the_threshold_sweep_ranks_with_the_blend_asked_for(measure, alpha, recall) -> None:
    report = measure(sweep_reject_threshold.cli, [("q", ["c-7"], RISING)],
                     "--thresholds", "0.1", "--blend-alpha", alpha)
    assert report["results"][0]["real_recall_at_5"] == recall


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


@pytest.mark.parametrize("module", [sweep_reject_threshold, sweep_blend_alpha])
@pytest.mark.parametrize("labels", [
    {"expected_ids": ["c-1"]}, {"expected_course_ids": None},
    {"expected_course_ids": [" "]}, {"expected_course_ids": ["c-1", "c-1"]},
])
def test_sweeps_validate_every_label_before_loading(module, labels, tmp_path, monkeypatch, capsys):
    queries = tmp_path / "set.json"
    queries.write_text(json.dumps({"queries": [
        {"query_id": "valid", "query": "reject", "expected_course_ids": []},
        {"query_id": "q-broken", "query": "Algo", **labels},
    ]}), encoding="utf-8")
    output = tmp_path / "out.json"
    monkeypatch.setattr(sys, "argv", ["cli", "--test-set", str(queries), "--out-json", str(output)])

    def unexpected_load(*args, **kwargs):
        pytest.fail("loading before label validation")

    monkeypatch.setattr(FaissIndex, "load", unexpected_load)
    monkeypatch.setattr("db.connection.connect", unexpected_load)
    monkeypatch.setattr("rag.embedder.BGEM3Embedder", unexpected_load)
    monkeypatch.setattr("rag.reranker.CrossEncoderReranker", unexpected_load)
    assert module.cli() == 2
    error = capsys.readouterr().err
    assert "q-broken" in error and "expected_course_ids" in error
    assert not output.exists()


def test_blend_latency_uses_shared_ranks_in_every_row(measure, monkeypatch):
    # A whole rank at both p50 and p95. Keep the fake clock local to the sweep.
    samples = list(range(20, 0, -1))
    ticks = iter(t for ms in samples for t in (0, ms / 1000))
    monkeypatch.setattr(sweep_blend_alpha, "time", SimpleNamespace(perf_counter=lambda: next(ticks)))
    report = measure(sweep_blend_alpha.cli, [(f"query {i}", ["c-1"], RISING) for i in samples],
                     "--alphas", "0,1")
    assert [(row["p50_ms"], row["p95_ms"]) for row in report["results"]] == [
        (percentile(samples, .5), percentile(samples, .95))] * 2


def test_blend_latency_without_samples_is_unknown(measure):
    report = measure(sweep_blend_alpha.cli, [], "--alphas", "1")
    [row] = report["results"]
    assert row["p50_ms"] is None and row["p95_ms"] is None


def test_the_threshold_sweep_counts_kept_questions_the_way_the_site_does(measure) -> None:
    report = measure(sweep_reject_threshold.cli, [
        ("low", ["c-7"], [0.0] * 6 + [0.2]), ("high", ["c-7"], RISING), ("missed", ["c-1"], RISING),
        ("Algo", ["c-cs-5800"], [0.0] * 7), ("fake", [], [0.1] * 7),
    ], "--thresholds", "0.1,0.2,0.3")
    assert (report["n_real"], report["n_adv"]) == (4, 1)
    # On the line is answered; a rejected one still counts. 中文：踩线的放行，拒掉的仍在分母里。
    assert [(row["real_recall_at_5"], row["real_false_rejections"], row["adv_rejections"])
            for row in report["results"]] == [(0.75, 0, 0), (0.75, 0, 1), (0.5, 1, 1)]
    assert [row["adv_rejection_rate"] for row in report["results"]] == [0, 1, 1]
    assert [row["real_kept_rate"] for row in report["results"]] == [1, 1, 0.75]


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


def test_blend_compromise_uses_best_mrr_and_only_positives_for_recall(measure) -> None:
    # c-5 ranks fifth and third. Both settings miss the second positive.
    report = measure(sweep_blend_alpha.cli, [
        ("found", ["c-5"], RISING), ("miss", ["c-cs-5800"], RISING), ("negative", [], RISING),
    ], "--alphas", "1.0,0.0")
    assert [r["category_recall_at_5"]["uncategorized"] for r in report["results"]] == [0.5, 0.5]
    assert [r["mrr"] for r in report["results"]] == [0.1, 0.1667]
    assert report["decision"]["kind"] == "compromise"
    assert report["decision"]["winner"]["alpha"] == 0.0


@pytest.mark.parametrize("labels", [[0, 1], [1, 0]])
def test_auc_gives_half_credit_for_a_tie(labels) -> None:
    assert calibrate_rejection.auc(np.array([0.5, 0.5]), np.array(labels)) == 0.5


def test_auc_is_invariant_to_shuffling_tied_groups() -> None:
    scores = np.array([0.1, 0.5, 0.5, 0.5, 0.9, 0.9])
    labels = np.array([0, 1, 0, 1, 1, 0])
    # Four wins and three ties among nine positive-negative pairs.
    rng = np.random.default_rng(42)
    for _ in range(20):
        order = rng.permutation(len(scores))
        assert calibrate_rejection.auc(scores[order], labels[order]) == 5.5 / 9


def test_auc_without_ties_matches_original_ranks_exactly() -> None:
    rng = np.random.default_rng(42)
    for n in (2, 3, 10, 101):
        scores = rng.permutation(n)
        labels = np.arange(n) % 2
        ranks = np.empty(n, dtype=np.float64)
        ranks[np.argsort(scores)] = np.arange(1, n + 1)
        pos = labels == 1
        count = int(pos.sum())
        previous = (ranks[pos].sum() - count * (count + 1) / 2) / (count * (n - count))
        assert calibrate_rejection.auc(scores, labels) == previous


@pytest.mark.parametrize("labels", [[], [0, 0], [1, 1]])
def test_auc_without_both_classes_is_undefined(labels) -> None:
    assert np.isnan(calibrate_rejection.auc(np.zeros(len(labels)), np.array(labels)))


def test_calibration_reproduces_archived_auc_from_rows(tmp_path, monkeypatch) -> None:
    archive = Path(__file__).resolve().parents[1] / "eval" / "rejection_calibration.json"
    saved = json.loads(archive.read_text(encoding="utf-8"))
    monkeypatch.setattr(calibrate_rejection, "collect_features", lambda args: saved["rows"])
    output = tmp_path / "recomputed.json"
    monkeypatch.setattr(sys, "argv", ["cli", "--out", str(output)])
    assert calibrate_rejection.cli() == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    for key in ("n_fit", "auc_max_sigmoid_only", "auc_full_gate"):
        assert report[key] == saved[key]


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
    assert [line["threshold"] for line in report["threshold_grid"]] == [0.3, 0.4, 0.5, 0.6, 0.7]
    for line in report["threshold_grid"]:
        assert [line["false_reject_answerable"], line["caught_unanswerable"]] == [
            f"{sum(p < line['threshold'] for p in side)}/{len(side)}" for side in chances.values()]
    baseline = {label: [r["max_sigmoid"] for r in rows if r["label"] == label] for label in (1, 0)}
    pairs = [(good > bad) + 0.5 * (good == bad) for good in baseline[1] for bad in baseline[0]]
    assert report["auc_max_sigmoid_only"] == round(sum(pairs) / len(pairs), 4)
    wins = [(good > bad) + 0.5 * (good == bad) for good in chances[1] for bad in chances[0]]
    assert report["auc_full_gate"] == pytest.approx(sum(wins) / len(wins), abs=0.01)
