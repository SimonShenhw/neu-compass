"""An unfiltered search leaves out courses that are not indexed, the same way
a filtered search already does (ADR-0013).

The scene is a running server. FAISS and the BM25 corpus were built while every
course was indexed. Afterwards one course was re-ingested (upsert puts it back
to 'pending') and another was re-ingested and then marked 'failed'. Their old
vectors and their BM25 text are still in the in-memory indexes, and both rank
above every indexed course for the query.

The reference behaviour is the filtered path: every course here is a Spring
2026 course, so the filter {"term": "Spring 2026"} lets every indexed course
through, and the unfiltered search must give the same answer.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from db.repository import _IN_CLAUSE_CHUNK, CourseRepository
from rag.embedder import EMBEDDING_DIM
from rag.filters import ELIGIBLE_STATUS
from rag.hybrid import BM25Corpus, HybridRetriever
from rag.index import FaissIndex
from rag.retriever import Retriever
from schemas.course import Course

QUERY = "graph algorithms"
TERM = "Spring 2026"
MATCH_ALL = {"term": TERM}
NOT_INDEXED = {"c-stale", "c-failed"}

# (course_id, course number, cosine with the query, raw_text)
SMALL = [
    ("c-stale", 5001, 0.95, "graph algorithms graph algorithms shortest paths"),
    ("c-failed", 5002, 0.90, "graph algorithms network flow"),
    ("c-a", 5003, 0.80, "graph theory and algorithms"),
    ("c-b", 5004, 0.70, "algorithms design"),
    ("c-c", 5005, 0.60, "relational databases"),
]
N_INDEXED = 300


def _axis(i: int) -> np.ndarray:
    v = np.zeros(EMBEDDING_DIM, dtype=np.float32)
    v[i] = 1.0
    return v


def _vector(similarity: float, axis: int) -> np.ndarray:
    """Unit vector whose cosine with the query vector (axis 0) is `similarity`."""
    return similarity * _axis(0) + math.sqrt(1.0 - similarity * similarity) * _axis(axis)


class _QueryEmbedder:
    """Every text embeds to axis 0, so a course's vector score is its cosine above."""

    def encode(self, texts, *, normalize=True):
        return np.vstack([_axis(0) for _ in texts]).astype(np.float32)


def _course(course_id: str, number: int) -> Course:
    return Course(
        course_id=course_id, primary_code=f"CS {number}",
        primary_name=f"Course {course_id}", credits=4, term=TERM,
    )


def _build(conn, rows):
    """Index every course, build FAISS and BM25 from them, then re-ingest
    c-stale (back to pending) and c-failed (pending, then failed)."""
    repo = CourseRepository(conn)
    for course_id, number, _, raw_text in rows:
        repo.insert(_course(course_id, number), raw_text=raw_text)
        repo.mark_indexed(course_id)
    index = FaissIndex()
    index.add(
        np.vstack([_vector(sim, axis) for axis, (_, _, sim, _) in enumerate(rows, start=1)]).astype(np.float32),
        [course_id for course_id, _, _, _ in rows],
    )
    bm25 = BM25Corpus.from_db(conn)
    numbers = {course_id: number for course_id, number, _, _ in rows}
    repo.upsert(_course("c-stale", numbers["c-stale"]))
    repo.upsert(_course("c-failed", numbers["c-failed"]))
    repo.mark_failed("c-failed")
    assert repo.get_status("c-stale") == "pending"
    assert repo.get_status("c-failed") == "failed"
    return index, bm25


def _retriever(index, conn) -> Retriever:
    return Retriever(
        embedder=_QueryEmbedder(), index=index,
        course_repo=CourseRepository(conn), sqlite_conn=conn,
    )


def _ids(hits) -> list[str]:
    return [hit.course.course_id for hit in hits]


class _RowCountingCursor:
    def __init__(self, cursor, owner) -> None:
        self._cursor = cursor
        self._owner = owner

    def execute(self, *args, **kwargs):
        self._cursor.execute(*args, **kwargs)
        return self

    def executemany(self, *args, **kwargs):
        self._cursor.executemany(*args, **kwargs)
        return self

    def fetchone(self):
        row = self._cursor.fetchone()
        if row is not None:
            self._owner.rows += 1
        return row

    def fetchmany(self, *args, **kwargs):
        rows = self._cursor.fetchmany(*args, **kwargs)
        self._owner.rows += len(rows)
        return rows

    def fetchall(self):
        rows = self._cursor.fetchall()
        self._owner.rows += len(rows)
        return rows

    def __iter__(self):
        return self

    def __next__(self):
        row = next(self._cursor)
        self._owner.rows += 1
        return row

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class _RowCountingConnection:
    """A sqlite3 connection that counts the rows it hands back to Python."""

    def __init__(self, conn) -> None:
        self._conn = conn
        self.rows = 0

    def execute(self, *args, **kwargs):
        return _RowCountingCursor(self._conn.execute(*args, **kwargs), self)

    def executemany(self, *args, **kwargs):
        return _RowCountingCursor(self._conn.executemany(*args, **kwargs), self)

    def cursor(self, *args, **kwargs):
        return _RowCountingCursor(self._conn.cursor(*args, **kwargs), self)

    def __enter__(self):
        self._conn.__enter__()
        return self

    def __exit__(self, *exc):
        return self._conn.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def test_unfiltered_vector_search_leaves_out_pending_and_failed_courses(empty_db) -> None:
    index, _ = _build(empty_db, SMALL)
    hits = _retriever(index, empty_db).search(QUERY, k=10)
    assert _ids(hits) == ["c-a", "c-b", "c-c"]


def test_unfiltered_vector_search_still_returns_the_top_k_indexed_courses(empty_db) -> None:
    index, _ = _build(empty_db, SMALL)
    retriever = _retriever(index, empty_db)
    filtered = retriever.search(QUERY, hard_filters=MATCH_ALL, k=2)
    unfiltered = retriever.search(QUERY, k=2)
    assert _ids(filtered) == ["c-a", "c-b"]
    assert _ids(unfiltered) == _ids(filtered)
    assert [hit.score for hit in unfiltered] == pytest.approx([hit.score for hit in filtered])


def test_unfiltered_hybrid_search_matches_the_filtered_search(empty_db) -> None:
    index, bm25 = _build(empty_db, SMALL)
    hybrid = HybridRetriever(
        vector_retriever=_retriever(index, empty_db), bm25_corpus=bm25,
        course_repo=CourseRepository(empty_db),
    )
    filtered = hybrid.search(QUERY, hard_filters=MATCH_ALL, k=2)
    filtered_diagnostics = dict(hybrid.last_diagnostics)
    unfiltered = hybrid.search(QUERY, k=2)
    assert _ids(filtered) == ["c-a", "c-b"]
    assert _ids(unfiltered) == _ids(filtered)
    assert [hit.score for hit in unfiltered] == pytest.approx([hit.score for hit in filtered])
    # The rejection gate reads these per-leg top scores: the scores of the
    # courses that are not indexed must not leak into them either.
    assert hybrid.last_diagnostics == pytest.approx(filtered_diagnostics)


def test_get_batch_still_returns_courses_of_any_status_by_default(empty_db) -> None:
    _build(empty_db, SMALL)
    out = CourseRepository(empty_db).get_batch(["c-stale", "c-failed", "c-a"])
    assert set(out) == {"c-stale", "c-failed", "c-a"}


def test_unfiltered_search_does_not_read_every_indexed_course(empty_db) -> None:
    rows = [
        ("c-stale", 4001, 0.99, "graph algorithms graph algorithms"),
        ("c-failed", 4002, 0.98, "graph algorithms graph algorithms"),
    ] + [
        (f"c-{i:04d}", 5000 + i, 0.9 - 0.002 * i, f"graph algorithms elective {i}")
        for i in range(N_INDEXED)
    ]
    index, bm25 = _build(empty_db, rows)

    conn = _RowCountingConnection(empty_db)
    hits = _retriever(index, conn).search(QUERY, k=3)
    assert _ids(hits) == ["c-0000", "c-0001", "c-0002"]
    assert conn.rows < N_INDEXED

    conn.rows = 0
    hybrid = HybridRetriever(
        vector_retriever=_retriever(index, conn), bm25_corpus=bm25,
        course_repo=CourseRepository(conn),
    )
    hits = hybrid.search(QUERY, k=2)
    assert len(hits) == 2
    assert NOT_INDEXED.isdisjoint(_ids(hits))
    assert conn.rows < N_INDEXED


# === Extra coverage of the same contract ===


def test_search_ids_without_filters_returns_only_indexed_ids(empty_db) -> None:
    """The ID-only fast path HybridRetriever uses obeys ADR-0013 too."""
    index, _ = _build(empty_db, SMALL)
    pairs = _retriever(index, empty_db).search_ids(QUERY, k=10)
    assert [cid for cid, _ in pairs] == ["c-a", "c-b", "c-c"]


def test_unfiltered_search_widens_until_k_indexed_courses_are_back(empty_db) -> None:
    """Excluded courses sitting on top of the index must not shrink the result:
    asking FAISS for more recovers the missing hits."""
    rows = [
        ("c-stale", 4101, 0.99, "graph algorithms graph algorithms"),
        ("c-failed", 4102, 0.98, "graph algorithms graph algorithms"),
        ("c-stale2", 4103, 0.97, "graph algorithms graph algorithms"),
    ] + [
        (f"c-{i:04d}", 6000 + i, 0.9 - 0.002 * i, f"graph algorithms seminar {i}")
        for i in range(10)
    ]
    index, _ = _build(empty_db, rows)
    # A third course was re-ingested too, so three stale vectors sit above the
    # indexed ones and k=5 cannot be filled from the first FAISS window.
    # 中文:第三门课也被重新入库,于是有三个过期向量压在 indexed 课程之上,
    # 首个 FAISS 窗口填不满 k=5。
    CourseRepository(empty_db).upsert(_course("c-stale2", 4103))
    hits = _retriever(index, empty_db).search(QUERY, k=5)
    assert _ids(hits) == ["c-0000", "c-0001", "c-0002", "c-0003", "c-0004"]


def test_hybrid_without_filters_drops_non_indexed_bm25_only_courses(empty_db) -> None:
    """A course that only the BM25 leg knows about is still dropped when it is
    no longer indexed — the BM25 corpus was built while it was."""
    rows = [
        ("c-stale", 4201, 0.10, "graph algorithms graph algorithms graph algorithms"),
        ("c-failed", 4202, 0.85, "graph algorithms network flow"),
        ("c-a", 4203, 0.80, "graph theory"),
        ("c-b", 4204, 0.70, "algorithms design"),
    ]
    index, bm25 = _build(empty_db, rows)
    hybrid = HybridRetriever(
        vector_retriever=_retriever(index, empty_db), bm25_corpus=bm25,
        course_repo=CourseRepository(empty_db),
    )
    filtered = hybrid.search(QUERY, hard_filters=MATCH_ALL, k=3)
    filtered_diagnostics = dict(hybrid.last_diagnostics)
    hits = hybrid.search(QUERY, k=3)
    assert NOT_INDEXED.isdisjoint(_ids(filtered))
    assert _ids(hits) == _ids(filtered) == ["c-a", "c-b"]
    assert [h.score for h in hits] == pytest.approx([h.score for h in filtered])
    assert hybrid.last_diagnostics == pytest.approx(filtered_diagnostics)


def test_indexed_ids_reports_only_indexed_of_the_given_ids(empty_db) -> None:
    _build(empty_db, SMALL)
    repo = CourseRepository(empty_db)
    assert repo.indexed_ids(["c-stale", "c-failed", "c-a", "c-nope"]) == {"c-a"}
    assert repo.indexed_ids([]) == set()


def test_indexed_ids_adds_up_every_batch_of_a_wide_pool(empty_db) -> None:
    """While a re-ingest runs the pool widens past one SQL batch; courses in the earlier ones
    must not be lost. 中文：重新入库期间候选会放宽到一批装不下，前面几批里的课不能丢。"""
    repo = CourseRepository(empty_db)
    size = _IN_CLAUSE_CHUNK
    ids = [f"c-{i:04d}" for i in range(2 * size + 1)]
    for i, course_id in enumerate(ids):
        repo.insert(_course(course_id, 1000 + i))
    # Include both ends of each full batch. 中文：每个整批的首尾都要保留。
    expected = {ids[0], ids[size - 1], ids[size], ids[2 * size - 1], ids[-1]}
    for course_id in expected:
        repo.mark_indexed(course_id)
    assert repo.indexed_ids(ids) == expected


def test_get_batch_opt_in_status_filter_narrows_the_read(empty_db) -> None:
    _build(empty_db, SMALL)
    repo = CourseRepository(empty_db)
    out = repo.get_batch(["c-stale", "c-failed", "c-a"], status=ELIGIBLE_STATUS)
    assert set(out) == {"c-a"}
    # The default call is untouched: same ids, all statuses.
    assert set(repo.get_batch(["c-stale", "c-failed", "c-a"])) == {
        "c-stale", "c-failed", "c-a",
    }


def test_unfiltered_hybrid_checks_statuses_in_a_few_queries_not_one_per_candidate(empty_db) -> None:
    """At the API's pool size (k=20, so 60 candidates per leg) the unfiltered
    path sends a handful of status queries, not one per candidate."""
    rows = [
        ("c-stale", 4301, 0.99, "graph algorithms graph algorithms"),
        ("c-failed", 4302, 0.98, "graph algorithms graph algorithms"),
    ] + [
        (f"c-{i:04d}", 7000 + i, 0.9 - 0.005 * i, f"graph algorithms lab {i}")
        for i in range(100)
    ]
    index, bm25 = _build(empty_db, rows)
    hybrid = HybridRetriever(
        vector_retriever=_retriever(index, empty_db), bm25_corpus=bm25,
        course_repo=CourseRepository(empty_db),
    )
    statements: list[str] = []
    empty_db.set_trace_callback(statements.append)
    try:
        hits = hybrid.search(QUERY, k=20)
    finally:
        empty_db.set_trace_callback(None)
    assert len(hits) == 20
    assert NOT_INDEXED.isdisjoint(_ids(hits))
    assert len(statements) < 20
