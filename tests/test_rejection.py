"""Tests for rag.rejection — calibrated rejection gate (ADR-0018)."""

from __future__ import annotations

from rag.rejection import (
    CalibratedRejectionGate,
    RejectionFeatures,
    build_gate_fn,
    query_has_code_pattern,
    query_is_cjk_dominant,
)
from rag.reranker import rerank_blend_with_rejection
from rag.retriever import SearchHit
from schemas.course import Course


def _features(**overrides) -> RejectionFeatures:
    base = {
        "max_sigmoid": 0.5,
        "bm25_top": 5.0,
        "vec_top": 0.6,
        "code_pattern_miss": False,
    }
    base.update(overrides)
    return RejectionFeatures(**base)


# === query_has_code_pattern ===


def test_code_pattern_matches_standard_codes() -> None:
    assert query_has_code_pattern("CS 5800")
    assert query_has_code_pattern("cs5800 syllabus")
    assert query_has_code_pattern("is CSYE 12345 offered")


def test_code_pattern_ignores_plain_text_and_years() -> None:
    assert not query_has_code_pattern("graph algorithms BFS DFS")
    # bare 4-digit years have no letter prefix attached
    assert not query_has_code_pattern("best courses for fall 2025")


def test_code_pattern_cjk_does_not_extend_word_boundary() -> None:
    # ASCII flag: CJK chars must not block the match (same fix family as
    # query_normalizer's '那aai' case)
    assert query_has_code_pattern("请问AAI 9999这门课怎么样")


# === query_is_cjk_dominant ===


def test_cjk_dominant_pure_chinese() -> None:
    assert query_is_cjk_dominant("金融财报分析入门选课")


def test_cjk_dominant_mixed_with_english_terms() -> None:
    # CJK majority with embedded English jargon still counts — BM25 only
    # sees the few ASCII tokens, lexical evidence stays unreliable.
    assert query_is_cjk_dominant("CRM 认知偏差 团队决策 选课")


def test_cjk_dominant_english_query_false() -> None:
    assert not query_is_cjk_dominant("graph algorithms BFS DFS")
    assert not query_is_cjk_dominant("")


def test_cjk_feature_shifts_probability_when_weighted() -> None:
    coef = {
        "bias": 0.0, "w_logit_sigmoid": 0.0, "w_log1p_bm25": 0.0,
        "w_vec_top": 0.0, "w_code_miss": 0.0, "w_cjk": 2.0,
    }
    g = CalibratedRejectionGate(coef)
    p_zh = g.probability(_features(cjk_dominant=True))
    p_en = g.probability(_features(cjk_dominant=False))
    assert p_zh > p_en


def test_missing_w_cjk_coefficient_still_works() -> None:
    """Old 4-coefficient dicts (pre-v0.3 fit) must not crash. The CJK flag
    still zeroes the BM25 term STRUCTURALLY (interaction by design):
    lexical evidence only counts when the ASCII tokenizer saw the query."""
    coef = {
        "bias": 0.0, "w_logit_sigmoid": 0.0, "w_log1p_bm25": 1.0,
        "w_vec_top": 0.0, "w_code_miss": 0.0,
    }
    g = CalibratedRejectionGate(coef)
    p_en = g.probability(_features(bm25_top=5.0, cjk_dominant=False))
    p_zh = g.probability(_features(bm25_top=5.0, cjk_dominant=True))
    assert p_en > p_zh
    # For a CJK query, bm25_top's value is irrelevant — term is zeroed.
    assert p_zh == g.probability(_features(bm25_top=0.0, cjk_dominant=True))


# === CalibratedRejectionGate.probability — directional sanity ===


def test_probability_increases_with_max_sigmoid() -> None:
    g = CalibratedRejectionGate()
    lo = g.probability(_features(max_sigmoid=0.001))
    hi = g.probability(_features(max_sigmoid=0.9))
    assert hi > lo


def test_probability_increases_with_bm25_evidence() -> None:
    g = CalibratedRejectionGate()
    lo = g.probability(_features(bm25_top=0.0))
    hi = g.probability(_features(bm25_top=20.0))
    assert hi > lo


def test_probability_increases_with_vector_similarity() -> None:
    g = CalibratedRejectionGate()
    lo = g.probability(_features(vec_top=0.2))
    hi = g.probability(_features(vec_top=0.9))
    assert hi > lo


def test_code_pattern_miss_lowers_probability() -> None:
    g = CalibratedRejectionGate()
    without = g.probability(_features(code_pattern_miss=False))
    with_miss = g.probability(_features(code_pattern_miss=True))
    assert with_miss < without


def test_probability_bounded() -> None:
    g = CalibratedRejectionGate()
    for f in (
        _features(max_sigmoid=0.0, bm25_top=0.0, vec_top=0.0,
                  code_pattern_miss=True),
        _features(max_sigmoid=1.0, bm25_top=100.0, vec_top=1.0),
    ):
        p = g.probability(f)
        assert 0.0 < p < 1.0


# === decide ===


def test_decide_reject_below_threshold_with_reason() -> None:
    g = CalibratedRejectionGate(reject_below=0.99)  # force rejection
    reject, p, reason = g.decide(_features())
    assert reject is True
    assert 0.0 < p < 0.99
    assert "calibrated_gate" in reason
    assert "p_answerable" in reason


def test_decide_accept_above_threshold() -> None:
    g = CalibratedRejectionGate(reject_below=0.0001)  # force acceptance
    reject, p, _ = g.decide(_features())
    assert reject is False
    assert p > 0.0001


# === build_gate_fn + rerank_blend_with_rejection integration ===


class _FakeReranker:
    """Returns a fixed sigmoid per candidate (order-preserving)."""

    def __init__(self, scores: list[float]) -> None:
        self._scores = scores

    def score(self, query: str, candidates: list[str]) -> list[float]:
        return self._scores[: len(candidates)]


def _hits(n: int) -> list[SearchHit]:
    return [
        SearchHit(
            course=Course(
                course_id=f"c-{i}", primary_code=f"CS 580{i}",
                primary_name=f"Course {i}",
            ),
            score=1.0 / (i + 1),
        )
        for i in range(n)
    ]


def test_gate_fn_overrides_threshold_gate() -> None:
    """With gate_fn provided, the threshold parameter must be ignored:
    sigmoids are all ABOVE the 0.05 threshold, yet the custom gate
    rejects — gate_fn wins."""
    out, meta = rerank_blend_with_rejection(
        "q", _hits(3), _FakeReranker([0.9, 0.8, 0.7]),
        fetch_text=lambda cid: "text",
        blend_alpha=0.4,
        reject_threshold=0.05,
        top_k=3,
        gate_fn=lambda sigmoids: (True, "custom gate says no"),
    )
    assert out == []
    assert meta["rejected"] is True
    assert meta["reason"] == "custom gate says no"


def test_gate_fn_accept_path_still_blends() -> None:
    out, meta = rerank_blend_with_rejection(
        "q", _hits(3), _FakeReranker([0.001, 0.002, 0.003]),  # below 0.05!
        fetch_text=lambda cid: "text",
        blend_alpha=0.4,
        reject_threshold=0.05,
        top_k=2,
        gate_fn=lambda sigmoids: (False, "accepted"),
    )
    assert meta["rejected"] is False
    assert len(out) == 2  # top_k truncation still applies


def test_no_gate_fn_keeps_adr_0016_threshold_behavior() -> None:
    out, meta = rerank_blend_with_rejection(
        "q", _hits(2), _FakeReranker([0.01, 0.02]),
        fetch_text=lambda cid: "text",
        blend_alpha=0.4,
        reject_threshold=0.05,
        top_k=2,
    )
    assert meta["rejected"] is True
    assert "max_reranker_sigmoid" in str(meta["reason"])


def test_gate_fn_exposes_last_probability() -> None:
    """Routes scope the ADR-0019 rescue on this attribute: defaults to 1.0
    (permissive) before any call, then tracks the latest decision's p."""
    fn = build_gate_fn(query="some query", bm25_top=0.0, vec_top=0.1)
    assert fn.last_p == 1.0
    fn([0.001])
    assert 0.0 < fn.last_p < 0.5  # weak-evidence query → low p recorded


def test_build_gate_fn_uses_leg_evidence() -> None:
    """Same low sigmoid: strong BM25+vector evidence accepts, zero
    evidence + code-pattern miss rejects — the exact q018-vs-q040 split
    the scalar threshold cannot make."""
    strong = build_gate_fn(
        query="VC dimension PAC learning theory", bm25_top=18.0, vec_top=0.72,
    )
    weak = build_gate_fn(query="CS 0001", bm25_top=0.4, vec_top=0.35)

    low_sigmoids = [0.01, 0.005, 0.002]
    strong_reject, strong_reason = strong(low_sigmoids)
    weak_reject, _ = weak(low_sigmoids)

    assert strong_reject is False
    assert weak_reject is True
    assert "calibrated_gate" in strong_reason


def test_gate_goes_by_the_best_candidate_wherever_it_is() -> None:
    """Scores come in retrieval order, so the right course may well be last.
    中文：分数按粗排的次序给，对的那门常常不在第一个。"""
    gate = build_gate_fn(query="shortest route planning", bm25_top=0.5, vec_top=0.5)
    assert gate([0.01, 0.02, 0.9])[0] is False
    assert gate([0.01, 0.02, 0.02])[0] is True


def test_gate_does_not_hold_missing_word_matches_against_a_mixed_chinese_question() -> None:
    """A third of the characters being Chinese is enough: English course texts give it no words.
    中文：三分之一是汉字就算中文问句：课程正文是英文，对不上字词不能算它没有。"""
    evidence = {"bm25_top": 0.0, "vec_top": 0.6}
    assert build_gate_fn(query="推荐一门 deep learning 的课", **evidence)([0.05])[0] is False
    assert build_gate_fn(query="recommend deep learning", **evidence)([0.05])[0] is True
