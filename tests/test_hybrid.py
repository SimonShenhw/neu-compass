"""Tests for rag.hybrid — BM25Corpus + RRF + HybridRetriever."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

import pytest

from db.repository import CourseRepository
from rag.hybrid import (
    BM25Corpus,
    DEFAULT_RRF_K,
    HybridRetriever,
    STOPWORDS,
    reciprocal_rank_fusion,
    tokenize,
)
from rag.retriever import SearchHit
from schemas.course import Course


# === tokenize ===

def test_tokenize_lowercase_and_alnum() -> None:
    assert tokenize("Hello, World 123!") == ["hello", "world", "123"]


def test_tokenize_handles_punctuation_aggressively() -> None:
    """Apostrophes / dashes split on alnum boundary; the 1-letter residues
    'a' and 's' then drop out via STOPWORDS."""
    assert tokenize("Dr. Zhang's class — A+") == ["dr", "zhang", "class"]


def test_tokenize_emits_cjk_bigrams() -> None:
    """ADR-0020: CJK runs become char bigrams (segmentation-free indexing);
    formerly Chinese chars were silently dropped."""
    assert tokenize("应用 AI fundamentals") == ["ai", "fundamentals", "应用"]
    assert tokenize("机器学习") == ["机器", "器学", "学习"]
    assert tokenize("学 AI") == ["ai", "学"]  # lone CJK char kept as-is


def test_tokenize_empty() -> None:
    assert tokenize("") == []


def test_tokenize_filters_stopwords() -> None:
    """Function words like 'and'/'the'/'of' must be dropped; without the
    filter, adversarial queries inflate BM25 mass via shared stopwords
    (docs/rag_smoke_results.md §7)."""
    # Standard high-noise tokens
    assert "the" not in tokenize("the algorithm")
    assert "and" not in tokenize("graph and algorithms")
    assert "of" not in tokenize("study of math")
    # All-stopwords query collapses to empty, signalling "no lexical signal"
    assert tokenize("the and of") == []


def test_tokenize_keeps_content_terms() -> None:
    """Domain terms (course codes, ML jargon) must survive the filter."""
    out = tokenize("AI fundamentals and search algorithms")
    # 'and' dropped; 'ai' / 'fundamentals' / 'search' / 'algorithms' kept
    assert out == ["ai", "fundamentals", "search", "algorithms"]


def test_stopwords_are_lowercase() -> None:
    """Filter is applied AFTER lowercasing; STOPWORDS entries must be lower."""
    assert all(s == s.lower() for s in STOPWORDS)


# === reciprocal_rank_fusion ===

def test_rrf_single_ranking_decreases_with_rank() -> None:
    fused = reciprocal_rank_fusion([["a", "b", "c"]], k=10)
    assert fused["a"] > fused["b"] > fused["c"]


def test_rrf_combines_two_rankings() -> None:
    """An item ranked 1st by both should beat one ranked 1st by only one."""
    fused = reciprocal_rank_fusion([["a", "b"], ["a", "c"]], k=60)
    # 'a' appears at rank 1 in both -> strongest
    assert fused["a"] > fused["b"]
    assert fused["a"] > fused["c"]


def test_rrf_fairness_across_k() -> None:
    """Larger k makes rank differences smaller; smaller k amplifies them."""
    small_k = reciprocal_rank_fusion([["a", "b"]], k=1)
    big_k = reciprocal_rank_fusion([["a", "b"]], k=1000)
    # rank gap matters more with small k
    assert (small_k["a"] - small_k["b"]) > (big_k["a"] - big_k["b"])


def test_rrf_default_k_is_60() -> None:
    """Standard RRF param from Cormack et al. — sanity-check exposed constant."""
    assert DEFAULT_RRF_K == 60


# === BM25Corpus ===

def test_bm25_empty_corpus_returns_empty() -> None:
    corpus = BM25Corpus({})
    assert corpus.search("anything", k=5) == []


def test_bm25_finds_exact_term() -> None:
    """Use 4 docs to avoid BM25 IDF=0 degeneracy at N=2."""
    corpus = BM25Corpus({
        "c1": "graph algorithms BFS DFS shortest paths",
        "c2": "k-means clustering dimensionality reduction",
        "c3": "neural network training backpropagation",
        "c4": "convex optimization Lagrangian duality",
    })
    hits = corpus.search("BFS DFS", k=5)
    assert hits[0][0] == "c1"


def test_bm25_unmatched_query_returns_empty() -> None:
    """Vocab-overlap check rejects zero-overlap queries cleanly."""
    corpus = BM25Corpus({"c1": "graph algorithms",
                          "c2": "neural networks",
                          "c3": "linear algebra"})
    assert corpus.search("xylophone giraffe quantum", k=5) == []


def test_bm25_handles_empty_doc() -> None:
    """Course with no raw_text shouldn't crash BM25Okapi or be returned."""
    corpus = BM25Corpus({
        "c-empty": "",
        "c-algo": "graph algorithms BFS DFS",
        "c-ml": "neural network training",
        "c-stats": "linear algebra eigenvalues",
    })
    hits = corpus.search("graph algorithms", k=5)
    assert hits[0][0] == "c-algo"


def test_bm25_from_db(empty_db: sqlite3.Connection) -> None:
    course_repo = CourseRepository(empty_db)
    courses = [
        ("c-algo",  "CS 5800",  "Algos",   "graph algorithms BFS DFS shortest paths"),
        ("c-ml",    "DS 5220",  "ML",      "neural network training backpropagation"),
        ("c-stats", "MATH 7243","Stats",   "linear algebra eigenvalues SVD"),
        ("c-eng",   "INFO 6105","Data Eng","Apache Spark distributed pipelines"),
    ]
    for cid, code, name, text in courses:
        course_repo.insert(
            Course(course_id=cid, primary_code=code, primary_name=name),
            raw_text=text,
        )
        course_repo.mark_indexed(cid)

    corpus = BM25Corpus.from_db(empty_db)
    assert corpus.count == 4

    hits = corpus.search("graph algorithms", k=4)
    assert hits[0][0] == "c-algo"


def test_bm25_from_db_filters_pending(empty_db: sqlite3.Connection) -> None:
    """ADR-0013: only status=indexed rows go into the BM25 corpus."""
    course_repo = CourseRepository(empty_db)
    seeds = [
        ("c-i1",       "CS 5800",  True),
        ("c-i2",       "DS 5220",  True),
        ("c-i3",       "DS 5230",  True),
        ("c-pending",  "MATH 7243", False),
    ]
    for cid, code, indexed in seeds:
        course_repo.insert(
            Course(course_id=cid, primary_code=code, primary_name="x"),
            raw_text=f"raw text for {cid}",
        )
        if indexed:
            course_repo.mark_indexed(cid)

    corpus = BM25Corpus.from_db(empty_db)
    assert corpus.count == 3  # c-pending excluded


# === HybridRetriever ===

@dataclass
class _FakeVecRetriever:
    """Returns a fixed ranking of courses for any query. Lets us test RRF
    behavior independently from real embeddings."""
    course_repo: CourseRepository
    ranking: list[str]
    last_filters: dict | None = None
    last_k: int | None = None

    def search(self, query, *, hard_filters=None, k=10):
        self.last_filters = hard_filters
        self.last_k = k
        # Apply hard_filters by treating as "intersect with allowed" set —
        # mimics Retriever.search semantics for the test
        ids = self.ranking
        if hard_filters and "_allowed_ids" in hard_filters:
            ids = [c for c in ids if c in hard_filters["_allowed_ids"]]
        return [
            SearchHit(course=self.course_repo.get(cid), score=1.0 / (i + 1))
            for i, cid in enumerate(ids[:k])
        ]


@pytest.fixture
def hybrid_setup(empty_db: sqlite3.Connection):
    course_repo = CourseRepository(empty_db)
    courses = [
        Course(course_id="c-algo", primary_code="CS 5800", primary_name="Algos"),
        Course(course_id="c-ml", primary_code="DS 5220", primary_name="ML"),
        Course(course_id="c-stats", primary_code="MATH 7243",
               primary_name="Stats"),
    ]
    raw_texts = {
        "c-algo": "graph algorithms BFS DFS shortest paths NP completeness",
        "c-ml": "neural network training backpropagation gradient descent",
        "c-stats": "linear algebra eigenvalues SVD convex optimization",
    }
    for c in courses:
        course_repo.insert(c, raw_text=raw_texts[c.course_id])
        course_repo.mark_indexed(c.course_id)

    bm25 = BM25Corpus.from_db(empty_db)
    return course_repo, bm25, raw_texts


def test_hybrid_returns_search_hits(hybrid_setup) -> None:
    course_repo, bm25, _ = hybrid_setup
    fake_vec = _FakeVecRetriever(course_repo, ["c-algo", "c-ml", "c-stats"])
    hybrid = HybridRetriever(
        vector_retriever=fake_vec,
        bm25_corpus=bm25,
        course_repo=course_repo,
    )
    hits = hybrid.search("graph algorithms", k=3)
    assert len(hits) >= 1
    assert all(isinstance(h, SearchHit) for h in hits)


def test_hybrid_promotes_dual_winner(hybrid_setup) -> None:
    """If vector AND BM25 both rank c-algo first, c-algo must be #1 in fused."""
    course_repo, bm25, _ = hybrid_setup
    fake_vec = _FakeVecRetriever(course_repo, ["c-algo", "c-ml", "c-stats"])
    hybrid = HybridRetriever(
        vector_retriever=fake_vec,
        bm25_corpus=bm25,
        course_repo=course_repo,
    )
    hits = hybrid.search("graph algorithms BFS", k=3)
    assert hits[0].course.course_id == "c-algo"


def test_hybrid_compensates_when_vector_misranks(hybrid_setup) -> None:
    """Vector ranks c-stats #1 (wrong); BM25 ranks c-algo #1 (right).
    RRF should pull c-algo above c-stats because its rank-1 BM25 + rank-2
    vector beats c-stats's rank-1 vector + missing-from-BM25."""
    course_repo, bm25, _ = hybrid_setup
    fake_vec = _FakeVecRetriever(
        course_repo, ["c-stats", "c-algo", "c-ml"],
    )
    hybrid = HybridRetriever(
        vector_retriever=fake_vec,
        bm25_corpus=bm25,
        course_repo=course_repo,
    )
    hits = hybrid.search("graph algorithms BFS DFS", k=3)
    # c-algo has both BM25 #1 (strong lexical match) and vector #2;
    # c-stats has only vector #1, no BM25 hit
    assert hits[0].course.course_id == "c-algo"


def test_hybrid_no_bm25_match_falls_back_to_vector(hybrid_setup) -> None:
    """Pure-Chinese / out-of-vocab query has no BM25 hits; should still
    return the vector ranking."""
    course_repo, bm25, _ = hybrid_setup
    fake_vec = _FakeVecRetriever(course_repo, ["c-stats", "c-algo"])
    hybrid = HybridRetriever(
        vector_retriever=fake_vec,
        bm25_corpus=bm25,
        course_repo=course_repo,
    )
    hits = hybrid.search("xyz unknown words", k=2)
    # vector ranking preserved
    assert [h.course.course_id for h in hits] == ["c-stats", "c-algo"]


def test_hybrid_passes_hard_filters_to_vector(hybrid_setup) -> None:
    course_repo, bm25, _ = hybrid_setup
    fake_vec = _FakeVecRetriever(course_repo, ["c-algo", "c-ml"])
    hybrid = HybridRetriever(
        vector_retriever=fake_vec, bm25_corpus=bm25, course_repo=course_repo,
    )
    hybrid.search("graph", hard_filters={"term": "Spring 2026"}, k=3)
    assert fake_vec.last_filters == {"term": "Spring 2026"}


def test_hybrid_widens_candidate_pool(hybrid_setup) -> None:
    """HybridRetriever asks vector for k * multiplier candidates so the
    BM25 leg has room to surface alternatives."""
    course_repo, bm25, _ = hybrid_setup
    fake_vec = _FakeVecRetriever(course_repo, ["c-algo", "c-ml", "c-stats"])
    hybrid = HybridRetriever(
        vector_retriever=fake_vec, bm25_corpus=bm25, course_repo=course_repo,
        candidate_multiplier=4,
    )
    hybrid.search("graph", k=2)
    assert fake_vec.last_k == 8  # 2 * 4


# === BM25 zero-overlap filtering + allowed_ids scoping ===


def test_bm25_excludes_zero_overlap_docs() -> None:
    """argsort used to pad results to k with docs sharing NO query token —
    those then siphoned RRF mass from genuine hits during fusion. Only
    docs containing ≥1 query token may be returned."""
    corpus = BM25Corpus({
        "c1": "graph algorithms BFS DFS shortest paths",
        "c2": "k-means clustering dimensionality reduction",
        "c3": "neural network training backpropagation",
        "c4": "convex optimization Lagrangian duality",
    })
    hits = corpus.search("BFS DFS", k=5)
    assert [cid for cid, _ in hits] == ["c1"]  # no zero-overlap padding


def test_bm25_keeps_token_match_despite_degenerate_idf() -> None:
    """At N=2 with the term in 1 doc, BM25 IDF degenerates to 0 — the match
    scores 0.0 but IS a genuine token hit and must not be filtered."""
    corpus = BM25Corpus({
        "c1": "graph algorithms",
        "c2": "neural networks",
    })
    hits = corpus.search("graph", k=5)
    assert [cid for cid, _ in hits] == ["c1"]


def test_bm25_allowed_ids_restricts_before_topk() -> None:
    """A doc that passes the hard filter must make the within-filter top-k
    even when it would miss the global top-k."""
    corpus = BM25Corpus({
        "c1": "graph algorithms graph theory graph traversal",
        "c2": "graph algorithms graph theory",
        "c3": "graph algorithms",
        "c4": "neural networks",
    })
    hits = corpus.search("graph", k=1, allowed_ids={"c3"})
    assert [cid for cid, _ in hits] == ["c3"]


@dataclass
class _FakeVecRetrieverWithIds(_FakeVecRetriever):
    """Fake exposing the Retriever fast paths (search_ids + filter_ids) so
    the hybrid leg exercises them instead of the SearchHit fallback."""

    allowed: list[str] | None = None

    def search_ids(self, query, *, hard_filters=None, k=10):
        return [
            (h.course.course_id, h.score)
            for h in self.search(query, hard_filters=hard_filters, k=k)
        ]

    def filter_ids(self, filters):
        return list(self.allowed or [])


def test_hybrid_bm25_leg_uses_filter_ids_not_vector_topk(hybrid_setup) -> None:
    """With hard filters active, the BM25 leg is scoped to the SQLite-filtered
    id set — NOT intersected with the vector top-k. A course the vector leg
    missed entirely must still surface via BM25 if it passes the filter."""
    course_repo, bm25, _ = hybrid_setup
    # Vector leg returns nothing relevant; filter allows c-algo.
    fake_vec = _FakeVecRetrieverWithIds(
        course_repo, ranking=["c-ml"], allowed=["c-algo", "c-ml"],
    )
    hybrid = HybridRetriever(
        vector_retriever=fake_vec, bm25_corpus=bm25, course_repo=course_repo,
    )
    hits = hybrid.search(
        "graph algorithms BFS DFS", hard_filters={"term": "Spring 2026"}, k=3,
    )
    assert "c-algo" in [h.course.course_id for h in hits]


@pytest.mark.parametrize(("query", "algo_score"), [("graph", 0.475), ("the and", 0.175)])
def test_convex_search_weights_a_lone_keyword_match_and_accepts_none(
    hybrid_setup, query, algo_score,
):
    repo, corpus, _ = hybrid_setup
    # Scores 1, 1/2, 1/3 scale to 1, 1/4, 0. 中文：向量分归一化后为 1、1/4、0。
    vec = _FakeVecRetrieverWithIds(repo, ["c-ml", "c-algo", "c-stats"])
    hybrid = HybridRetriever(vector_retriever=vec, bm25_corpus=corpus, course_repo=repo,
                             fusion_mode="convex", fusion_weight=0.7)
    hits = hybrid.search(query)
    assert [h.course.course_id for h in hits] == ["c-ml", "c-algo", "c-stats"]
    assert [h.score for h in hits] == pytest.approx([0.7, algo_score, 0.0])
    assert hybrid.last_diagnostics["vec_top"] == 1.0


def test_an_empty_filter_blocks_even_an_exact_keyword_match(hybrid_setup):
    repo, corpus, _ = hybrid_setup
    hybrid = HybridRetriever(vector_retriever=_FakeVecRetrieverWithIds(repo, [], allowed=[]),
                             bm25_corpus=corpus, course_repo=repo, fusion_mode="convex")
    assert hybrid.search("graph", hard_filters={"term": "Fall 2030"}) == []
    assert hybrid.last_diagnostics == {"vec_top": 0.0, "bm25_top": 0.0}


def test_the_rejection_gate_is_given_the_best_keyword_score(hybrid_setup):
    """Not the weakest course's: that would turn away an exact jargon match.
    中文：不能拿最差那门的分去判，不然术语对得一字不差也会被当成没有。"""
    repo, corpus, _ = hybrid_setup
    query = "graph algorithms shortest paths neural"
    scores = [score for _, score in corpus.search(query)]
    assert len(scores) == 2 and scores[0] > scores[1]
    hybrid = HybridRetriever(vector_retriever=_FakeVecRetrieverWithIds(repo, ["c-ml"]),
                             bm25_corpus=corpus, course_repo=repo)
    hybrid.search(query)
    assert hybrid.last_diagnostics["bm25_top"] == scores[0]


def test_keyword_search_replaces_a_stale_first_match_without_vector_hits(hybrid_setup):
    repo, _, _ = hybrid_setup
    corpus = BM25Corpus({"gone": "graph", "c-algo": "graph", "c-ml": "neural"})
    vec = _FakeVecRetrieverWithIds(repo, [])
    hybrid = HybridRetriever(vector_retriever=vec, bm25_corpus=corpus, course_repo=repo,
                             fusion_mode="convex", fusion_weight=0.7, candidate_multiplier=1)
    hits = hybrid.search("graph", k=1)
    assert [h.course.course_id for h in hits] == ["c-algo"]
    assert hits[0].score == pytest.approx(0.3)


def test_a_legacy_repository_keeps_vector_ids_up_to_the_requested_limit(hybrid_setup):
    from types import SimpleNamespace  # noqa: PLC0415

    repo, corpus, _ = hybrid_setup
    vec = SimpleNamespace(search_ids=lambda *a, **kw: [("c-ml", 0.8)])
    hybrid = HybridRetriever(vector_retriever=vec, bm25_corpus=corpus,
                             course_repo=SimpleNamespace(get_batch=repo.get_batch))
    assert hybrid._indexed_ids([]) == set()
    assert [h.course.course_id for h in hybrid.search("unknown")] == ["c-ml"]
    assert hybrid.search("unknown", k=0) == []
