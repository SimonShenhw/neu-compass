"""Three-step retriever: SQLite hard filter -> FAISS vector search -> rehydrate.

Implements PLAN §1.2 query path. ADR-0013 invariant enforced via
status='indexed' filter — pending courses cannot be returned.

实现 PLAN §1.2 的查询路径。通过 status='indexed' 过滤强制满足 ADR-0013
不变量 —— 未完成入库的课程不会被返回。

Hard filters supported (PLAN metadata JSON1 indexes):
  term, credits, delivery_mode  (exact match)
  professor                     (LIKE substring, optional)

支持的硬过滤条件(PLAN 元数据 JSON1 索引):
  term、credits、delivery_mode(精确匹配)
  professor(LIKE 子串匹配,可选)

Hybrid search (BM25 + vector) and HyDE expansion live in separate modules
under rag/ later (Week 5). This file is the canonical "default" retriever.

混合检索(BM25 + 向量)和 HyDE 扩写后续(第 5 周)放在 rag/ 下的独立模块
中。本文件是规范的"默认"检索器。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from db.repository import CourseRepository
from rag.embedder import EmbedderProtocol
from rag.filters import ELIGIBLE_STATUS, filter_course_ids
from rag.index import FaissIndex
from rag.profiling import profiled, stage
from schemas.course import Course

# Upper bound on the `course_id IN (...)` placeholder lists the unfiltered
# status lookups build; stays under SQLite's legacy 999-parameter limit.
# 中文:无过滤状态查询构造的 `course_id IN (...)` 占位符数量上限,刻意低于
# SQLite 旧版 999 的参数上限。
_IN_CLAUSE_CHUNK = 400


@dataclass
class SearchHit:
    """One result with similarity score + Course payload.

    中文:一条检索结果,携带相似度分数 + Course 数据体。
    """

    course: Course
    score: float


class Retriever:
    """Composes embedder + FAISS index + SQLite hard filter.

    中文:组合 embedder + FAISS 索引 + SQLite 硬过滤的检索器。
    """

    def __init__(
        self,
        *,
        embedder: EmbedderProtocol,
        index: FaissIndex,
        course_repo: CourseRepository,
        sqlite_conn: sqlite3.Connection,
    ) -> None:
        self._embedder = embedder
        self._index = index
        self._course_repo = course_repo
        self._conn = sqlite_conn

    def search(
        self,
        query: str,
        *,
        hard_filters: dict[str, Any] | None = None,
        k: int = 10,
    ) -> list[SearchHit]:
        """Run the three-step pipeline. Returns top-k hits sorted by score.

        Every returned hit is status='indexed' (ADR-0013), whether or not
        hard_filters were given — see search_ids() for how the unfiltered
        path enforces that.
        中文:无论是否给出 hard_filters,返回的每条命中都是 status='indexed'
        (ADR-0013)—— 无过滤路径如何实现,见 search_ids()。
        """
        top = self.search_ids(query, hard_filters=hard_filters, k=k)
        if not top:
            return []
        # Batch hydrate — one SELECT + one Pydantic parse per hit, instead of
        # the N+1 per-row get() this used to do (k*3=60 SELECTs per /search
        # via HybridRetriever's candidate pool).
        # 中文:批量回填 —— 每条命中只需一次 SELECT + 一次 Pydantic 解析,
        # 取代旧版逐行 get() 的 N+1 查询(经 HybridRetriever 候选池,相当于
        # 每次 /search 发出 k*3=60 条 SELECT)。
        with stage('vector_hydrate'):
            courses = self._course_repo.get_batch([cid for cid, _ in top])
        return [
            SearchHit(course=courses[cid], score=score)
            for cid, score in top
            if cid in courses
        ]

    @profiled('vector_retrieval')
    def search_ids(
        self,
        query: str,
        *,
        hard_filters: dict[str, Any] | None = None,
        k: int = 10,
    ) -> list[tuple[str, float]]:
        """ID-only variant of search(): (course_id, score) pairs, no SQLite
        rehydration. HybridRetriever uses this for its vector leg — it only
        needs IDs for RRF fusion and hydrates once on the fused top-k.

        中文:search() 的纯 ID 版本:返回 (course_id, score) 对,不做 SQLite
        回填。HybridRetriever 的向量路用这个方法 —— RRF 融合只需要 ID,
        回填只在融合后的 top-k 上做一次。
        """
        # Only hit SQLite for the hard filter when filters actually narrow
        # the pool. The old unconditional call fetched all ~6.5k indexed ids
        # on EVERY unfiltered search and then threw the list away — pure
        # waste on the common path. The unfiltered path still consults SQLite,
        # but only about the ids FAISS actually handed back (see
        # _search_ids_indexed), never the full indexed list.
        # 中文:只有过滤条件真正会缩小候选池时才为硬过滤查 SQLite。旧版无条件
        # 调用会在每次无过滤搜索时都取出全部约 6.5k 个 indexed id 再整体丢弃
        # —— 在最常见的路径上纯属浪费。无过滤路径同样会查 SQLite,但只查
        # FAISS 真正返回的那几个 id(见 _search_ids_indexed),绝不查全量列表。
        if hard_filters:
            candidate_ids = self.filter_ids(hard_filters)
            # Empty candidate set after filter -> no results possible
            # 中文:过滤后候选集为空 -> 不可能有结果。
            if not candidate_ids:
                return []
            candidates: list[str] | None = candidate_ids
        else:
            candidates = None  # "search the whole index" — the cheap path
            # 中文:即"搜索整个索引"—— 最便宜的路径。

        with stage('embedding'):
            query_vec = self._embedder.encode([query])[0]
        with stage('vector_search'):
            if candidates is not None:
                return self._index.search(
                    query_vec, k=k, candidate_course_ids=candidates,
                )
            return self._search_ids_indexed(query_vec, k=k)

    def _search_ids_indexed(
        self, query_vec: np.ndarray, *, k: int,
    ) -> list[tuple[str, float]]:
        """Unfiltered FAISS search, restricted to status='indexed' (ADR-0013).

        Why this is needed at all: FAISS is only refreshed by the ingest
        pipeline, so it can still hold the vector of a course that
        CourseRepository.upsert() put back to 'pending' (re-ingestion) or that
        later ended up 'failed'. Before this method the filtered path honoured
        ADR-0013 while the unfiltered path happily returned those stale rows —
        the two paths could disagree on the same query.

        How it stays cheap: FAISS is asked for a window of candidates, only
        the statuses of the ids in that window are looked up (one
        bound-parameter `status = ? AND course_id IN (...)` per chunk of NEW
        ids, never the ~6.5k indexed list), and the window doubles only when
        excluded courses actually pushed indexed ones out of the top k — so a
        clean search is one FAISS pass + one small status query. The result is
        the true top-k among indexed courses with the same scores and order a
        filtered search (whose filter every course passes) would produce.

        中文:无过滤的 FAISS 搜索,限定在 status='indexed' 内(ADR-0013)。
        为什么必须有这一步:FAISS 只由入库流水线刷新,因此它可能仍留着被
        CourseRepository.upsert() 改回 'pending'(重新入库)、或后来变成
        'failed' 的那门课的向量。在此之前,过滤路径遵守 ADR-0013 而无过滤
        路径却照单返回这些过期行 —— 同一个查询两条路径答案可能不一致。
        为什么它依然便宜:先让 FAISS 给出一个候选窗口,只查这个窗口里 id 的
        status(每批"新 id"一条参数绑定的 `status = ? AND course_id IN (...)`,
        绝不取约 6.5k 的 indexed 全量列表),只有当被排除的课程确实把 indexed
        课程挤出了 top k 时,窗口才翻倍 —— 干净的一次搜索就是一次 FAISS +
        一次小状态查询。最终结果就是 indexed 课程中的真实 top-k,分数与顺序
        与"所有课程都能通过的过滤搜索"完全一致。
        """
        if k <= 0:
            return []
        total = self._index.count
        if total == 0:
            return []

        known: dict[str, bool] = {}  # id -> indexed, for ids already checked
        window = k
        while True:
            batch = self._index.search(query_vec, k=window)
            if not batch:
                break
            fresh = [cid for cid, _ in batch if cid not in known]
            if fresh:
                indexed = self._indexed_subset(fresh)
                known.update((cid, cid in indexed) for cid in fresh)
            kept = [(cid, score) for cid, score in batch if known[cid]]
            if len(kept) >= k:
                return kept[:k]
            # batch shorter than the window => the index is exhausted; there
            # is nothing left to widen into.
            # 中文:batch 比窗口短 => 索引已取尽,再放大也没有新结果。
            if len(batch) < window or window >= total:
                return kept
            window = min(total, window * 2)

    def _indexed_subset(self, course_ids: Sequence[str]) -> set[str]:
        """Status check for just these ids: one bound-parameter query per chunk.

        Reuses the exact same filter contract as the filtered path
        (rag.filters.filter_course_ids with an empty filter dict → the
        status='indexed' clause only), so both paths agree by construction.
        Chunked so a wide candidate window can never exceed SQLite's bound
        parameter limit.

        中文:只查这些 id 的状态:每块一条参数绑定的查询。复用与过滤路径完全
        相同的过滤契约(rag.filters.filter_course_ids 传空过滤字典 → 只剩
        status='indexed' 条件),因此两条路径天然一致。分块以免宽的候选窗口
        撞上 SQLite 参数数量上限。
        """
        ids = list(course_ids)
        found: set[str] = set()
        for start in range(0, len(ids), _IN_CLAUSE_CHUNK):
            chunk = ids[start : start + _IN_CLAUSE_CHUNK]
            found.update(
                filter_course_ids(self._conn, {}, candidate_course_ids=chunk)
            )
        return found

    # === Hard filter ===
    # 中文:=== 硬过滤 ===

    @profiled('sqlite_filter')
    def filter_ids(self, filters: dict[str, Any]) -> list[str]:
        """Public access to the SQLite hard-filter step. HybridRetriever uses
        this to scope its BM25 leg to the same allowed set as the vector leg
        (instead of intersecting with the vector top-k, which silently
        dropped BM25-only hits that passed the filter).

        中文:对外暴露 SQLite 硬过滤这一步。HybridRetriever 用它把 BM25 路
        限定在与向量路相同的允许集合内(而不是与向量 top-k 求交 —— 那样会
        悄悄丢掉"通过了过滤、但只在 BM25 路命中"的结果)。
        """
        return self._sqlite_filter(filters)

    def _sqlite_filter(self, filters: dict[str, Any]) -> list[str]:
        """Apply WHERE on courses table; only return status='indexed' rows.

        中文:对 courses 表施加 WHERE 条件;只返回 status='indexed' 的行。
        """
        return filter_course_ids(self._conn, filters)


__all__ = ["ELIGIBLE_STATUS", "Retriever", "SearchHit"]
