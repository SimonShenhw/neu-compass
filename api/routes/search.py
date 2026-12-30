"""POST /search — alias-first → HybridRetriever → rerank+blend+reject.

POST /search —— 先走别名匹配 → HybridRetriever → 重排+融合+拒答。

Resolve the scope first. Confirmations and plan lookups can finish before the normal pipeline.
中文：先确认范围。需要确认或直接按方案取课时可以跳过普通检索。

Pipeline (PLAN v2.2 §1.2 query path + §3.4 rejection + §3.5 blending):
  1. query_normalizer: regex → AliasRepository.resolve via v_course_lookup
     (which excludes review_status='pending' aliases — ADR §3.2 boundary).
     If alias hit, return immediately (no LLM/vector cost).
  2. HybridRetriever: BM25 + vector, joined by RRF or a weighted sum
     (FUSION_MODE). Hard filters apply at the
     SQLite layer (Retriever._sqlite_filter) so pending courses can't leak
     (ADR-0013).
  3. Cross-encoder rerank + Z-score blend (ADR-0015) when reranker is loaded:
     - Score the candidate pool once per pass with bge-reranker-v2-m3.
     - In threshold mode (default), initially reject if `max(raw_sigmoid) < 0.05`.
       In calibrated mode, use the answerability gate instead.
     - An eligible rejection can be reversed by a successful HyDE rescue.
       Blend RRF and reranker scores for accepted results and keep up to req.k.

流水线（PLAN v2.2 §1.2 查询路径 + §3.4 拒答 + §3.5 融合）：
  1. query_normalizer：正则 → 经 v_course_lookup 调用 AliasRepository.resolve
     （该视图排除 review_status='pending' 的别名 —— ADR §3.2 边界）。
     命中别名则立即返回（不产生 LLM/向量开销）。
  2. HybridRetriever：BM25 + 向量，经 RRF 或加权融合（FUSION_MODE）。硬过滤在 SQLite 层生效
     （Retriever._sqlite_filter），待审核课程不会泄漏（ADR-0013）。
  3. 加载了 reranker 时，交叉编码器重排 + Z-score 融合（ADR-0015）：
     - 每轮用 bge-reranker-v2-m3 给候选池打一次分。
     - 默认 threshold 模式下，`max(raw_sigmoid) < 0.05` 时初判拒答。
       calibrated 模式改用可答概率门控。
     - 符合条件的初判拒答可由 HyDE 救援。救援成功就撤销拒答。
       对通过的结果融合 RRF 与重排分数，最多返回 req.k 条。

The alias path is keyed by exact text after light regex extraction. The
hybrid path handles natural-language and 中英 mix. Together they cover
"5800" / "Algo" / "应用 AI" / "course on backprop" without per-query
heuristics in the route.

别名路径以轻量正则抽取后的精确文本为键；混合路径处理自然语言与中英混合
输入。两者合力覆盖 "5800" / "Algo" / "应用 AI" / "course on backprop"
这类查询，路由里无需逐查询写特判逻辑。

If `app.state.reranker` is None (e.g. degraded environment without the
~600MB weights), the route falls back to bare hybrid output. Tests that
exercise rejection inject a deterministic stub via conftest.

若 `app.state.reranker` 为 None（例如降级环境缺少约 600MB 的权重文件），
路由退回纯 hybrid 输出。测试用例通过 conftest 注入确定性 stub 来演练拒答
逻辑。
"""

from __future__ import annotations

import time
from typing import Annotated, Callable

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, status

from api.dependencies import (
    DbConn,
    get_alias_repo,
    get_course_repo,
    get_hybrid_retriever,
    get_hyde_rescue_fn,
    get_program_repo,
    get_reranker,
)
from api.eval_marker import eval_user_id
from api.exceptions import ErrorResponse
from api.models import SCOPE_CONFLICT_RESPONSE, SearchHitOut, SearchPlanContext, SearchRequest, SearchResponse
from api.program_scope import prepare_scope, program_shortcut
from api.query_fields import query_fields
from api.routes.common import (
    BLEND_ALPHA,
    RERANK_POOL_SIZE,
    RERANKER_REJECT_THRESHOLD,
    build_hard_filters,
    filter_courses,
    log_query,
    rerank_with_gate_and_rescue,
)
from db.alias_repository import AliasRepository
from db.program_repository import ProgramRepository
from db.repository import CourseRepository
from rag.answer_evidence import build_plan_context
from rag.filters import scope_filters
from rag.hybrid import HybridRetriever
from rag.query_normalizer import asks_for_alternatives, normalize_query_to_course_ids, plain_course_codes
from rag.rejection import build_gate_fn
from rag.reranker import CrossEncoderReranker
from schemas.course import DeliveryMode

router = APIRouter(prefix="/search", tags=["search"])

log = structlog.get_logger("neu_compass.search")


def _elapsed_ms(started: float) -> float:
    """Elapsed time since `started` (perf_counter) in milliseconds, rounded.
    自 `started`（perf_counter）以来的耗时（毫秒），已四舍五入。"""
    return round((time.perf_counter() - started) * 1000, 2)


@router.post(
    "",
    response_model=SearchResponse,
    response_model_exclude_unset=True,
    summary="Course search (alias → hybrid → rerank+blend+reject)",
    description=(
        "Resolve the question scope first. Confirm ambiguous choices with a 409. "
        "Direct plan or department listings use indexed records. Other searches follow these steps.\n\n"
        "1. **Alias resolution** — `query_normalizer` strips/lowercases the "
        "query and looks it up in `v_course_lookup` (which excludes "
        "`review_status='pending'` aliases). On hit, returns immediately "
        "with `matched_via='alias'`, score=1.0. Covers `'CS 5800'` / "
        "`'cs5800'` / `'Algo'` / `'应用 AI'`.\n"
        "2. **Hybrid retrieval** — BM25 (110 stopwords filtered) + bge-m3 "
        "vector, joined by Reciprocal Rank Fusion (RRF, k=60) by default and by a "
        "weighted sum in production Compose (`FUSION_MODE=convex`, ADR-0022). Hard filters apply "
        "at SQLite layer; only `status='indexed'` rows surface (ADR-0013).\n"
        "3. **Rerank + Z-score blend + reject** (PLAN v2.2 §3.4 + §3.5) — "
        "With the reranker loaded, `REJECTION_MODE=threshold` (default) initially "
        "rejects when `max(raw_sigmoid) < 0.05` (ADR-0016). Production Compose uses "
        "the answerability gate (`REJECTION_MODE=calibrated`, ADR-0018) and "
        "`HYDE_RESCUE=true` (ADR-0019). A successful HyDE rescue reverses an "
        "eligible rejection. A final rejection returns "
        "`matched_via='rejected'`, empty results and a `rejection_reason`. "
        "Accepted results use the α=0.4 Z-score blend (ADR-0015) and return "
        "`matched_via='hybrid'`. Without a reranker, hybrid retrieval skips "
        "both blending and rejection.\n\n"
        "**Latency budget**: alias path ~3ms, hybrid+rerank ~50ms p50 "
        "post-warmup."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Selected program_id not found."},
        409: SCOPE_CONFLICT_RESPONSE,
        429: {"model": ErrorResponse, "description": "Rate limit (guest_rate_limited or rate_limited). Retry-After."},
        503: {"model": ErrorResponse, "description": "Busy (guest_busy or service_busy) or service_unavailable."},
        504: {"model": ErrorResponse, "description": "Guard deadline before response start (request_timeout)."},
        200: {
            "description": (
                "Search resolved. `matched_via` ∈ {alias, hybrid, program, department, empty, "
                "rejected}. `results=[]` when matched_via is empty or "
                "rejected; `rejection_reason` is non-null only when rejected."
            ),
        },
        422: {"model": ErrorResponse, "description": "Invalid request or unoffered scope choice."},
    },
)
def search(
    req: SearchRequest,
    alias_repo: Annotated[AliasRepository, Depends(get_alias_repo)],
    course_repo: Annotated[CourseRepository, Depends(get_course_repo)],
    hybrid: Annotated[HybridRetriever, Depends(get_hybrid_retriever)],
    reranker: Annotated[CrossEncoderReranker | None, Depends(get_reranker)],
    rescue_fn: Annotated[
        Callable[[str], str | None] | None, Depends(get_hyde_rescue_fn)
    ],
    conn: DbConn,
    program_repo: Annotated[ProgramRepository, Depends(get_program_repo)],
    x_eval_run: Annotated[str | None, Header()] = None,
) -> SearchResponse:
    # Sync `def` on purpose: FastAPI runs it in the threadpool. The embedder +
    # reranker forward passes here take 100ms (RTX 5090) to seconds (NAS Iris
    # Xe) — as `async def` they ran ON the event loop, starving every other
    # request including /health and /ready (whose failures can trigger Docker
    # healthcheck restarts). Model singletons hold their own locks.
    # 中文：此处故意用同步 def —— FastAPI 会把它丢进线程池执行。这里的嵌入器 +
    # reranker 前向计算耗时从 100ms（RTX 5090）到数秒（NAS Iris Xe）不等 ——
    # 若写成 `async def` 就会占住事件循环，拖慢包括 /health、/ready 在内的所有
    # 其他请求（它们一旦失败可能触发 Docker healthcheck 重启）。模型单例自带锁。
    started = time.perf_counter()

    # Eval-harness traffic (scripts/eval_via_api.py) self-identifies via
    # X-Eval-Run so query_log mining can separate it from organic users:
    # user_id IS NULL = organic, 'eval:<label>' = our own measurement runs. A
    # label outside the eval tools' format is stored as the placeholder
    # 'eval:invalid' (still eval traffic; api/eval_marker.py, N22).
    # 中文：评测脚手架（scripts/eval_via_api.py）的流量通过 X-Eval-Run 自报家门，
    # 这样挖掘 query_log 时能把它和真实用户区分开：user_id IS NULL = 真实用户，
    # 'eval:<label>' = 我们自己的测量跑。不合评测工具格式的 label 记成占位
    # 'eval:invalid'（照样算评测流量；见 api/eval_marker.py，N22）。
    telemetry_user = eval_user_id(x_eval_run)

    # Validate enum-typed filter early (FastAPI Pydantic accepts the str via
    # SearchRequest, but DeliveryMode would 500 if mistyped at the retriever).
    # 中文：提前校验枚举类型的过滤字段（FastAPI/Pydantic 在 SearchRequest 层
    # 只接受字符串；若拼错值，到检索器里用 DeliveryMode 转换就会 500）。
    if req.delivery_mode is not None:
        try:
            DeliveryMode(req.delivery_mode)
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid delivery_mode",
            ) from e

    scope = prepare_scope(req, program_repo, conn, alias_repo)
    d = scope.decision
    hard_filters = {**build_hard_filters(req), **scope_filters(d)}

    def extra(courses):
        # Omit unused extensions, retaining the original nullable rejection field.
        # 中文：未使用的扩展字段不发出，保留原来的拒答原因空值。
        fields = {}
        if info := scope.info():
            fields["scope"] = info
        if scope.notices:
            fields["notices"] = scope.notices
        if scope.plan is not None:
            fields["plan_context"] = build_plan_context(scope.plan, courses, context_type=SearchPlanContext)
        return fields

    shortcut = program_shortcut(req, scope, hard_filters, course_repo, conn)
    if shortcut is not None:
        hits, via = shortcut
        elapsed_ms = _elapsed_ms(started)
        log_query(
            conn, route="search", query=req.query, matched_via=via, k=req.k, latency_ms=elapsed_ms,
            result_course_ids=[hit.course.course_id for hit in hits], user_id=telemetry_user,
        )
        return SearchResponse(
            query=req.query, k=req.k, matched_via=via, latency_ms=elapsed_ms, rejection_reason=None,
            results=[SearchHitOut(course_id=h.course.course_id, primary_code=h.course.primary_code,
                                  primary_name=h.course.primary_name, score=h.score, matched_via=via) for h in hits],
            **extra([h.course for h in hits]),
        )

    # Exact references remain cheap but must obey the same metadata filters.
    # Filter before top-k; a filtered-out reference is empty, not a new search.
    # Exception: when the code is only an ANCHOR ("courses like CS 5800") and
    # the filters exclude it, the question was about OTHER courses — fall
    # through to hybrid (which applies the same filters) instead of "empty".
    # All-dangling resolution still falls through to hybrid.
    # 中文：精确引用先筛选再截断；排除的课程返回空结果，不另找无关课程替代。
    # 例外：课号只是锚点（"类似 CS 5800 的课"）且被筛选排除时，问的本来就是
    # 其他课程 —— 落到 hybrid（同样施加筛选），而不是返回空结果。
    alias_ids = [] if d.action == "plan" or d.missing_plan_for else normalize_query_to_course_ids(
        req.query, alias_repo=alias_repo,
    )
    if alias_ids:
        alias_courses = course_repo.get_batch(alias_ids)
        for cid in alias_ids:
            if cid not in alias_courses:
                log.warning("search.alias_dangling", course_id=cid)
        courses = filter_courses(conn, [
            alias_courses[cid] for cid in alias_ids if cid in alias_courses
        ], hard_filters)
        anchor_excluded = bool(alias_courses) and not courses and bool(hard_filters) \
            and asks_for_alternatives(req.query)
        if anchor_excluded:
            log.info("search.alias_anchor_filtered_fallback", **query_fields(req.query))
        if alias_courses and not anchor_excluded:
            results = [
                SearchHitOut(
                    course_id=course.course_id, primary_code=course.primary_code,
                    primary_name=course.primary_name, score=1.0, matched_via="alias",
                )
                for course in courses[: req.k]
            ]
            matched_via = "alias" if results else "empty"
            elapsed_ms = _elapsed_ms(started)
            log.info(
                "search.alias_hit" if results else "search.alias_filtered_empty",
                **query_fields(req.query), count=len(results), duration_ms=elapsed_ms,
            )
            log_query(
                conn, route="search", query=req.query, matched_via=matched_via,
                k=req.k, latency_ms=elapsed_ms,
                result_course_ids=[result.course_id for result in results],
                user_id=telemetry_user,
            )
            return SearchResponse(
                query=req.query, k=req.k, matched_via=matched_via,
                results=results, latency_ms=elapsed_ms, rejection_reason=None, **extra(courses[:req.k]),
            )

    # 2) Hybrid path — embedder + BM25 + RRF over a wider candidate pool
    #    so rerank has room to reorder.
    # 中文：2）混合路径 —— 在更大的候选池上跑嵌入器 + BM25 + RRF，
    #    给 rerank 留出重新排序的空间。

    retrieval_query = d.retrieval_query
    if d.action == "filter":
        log.info(
            "search.prefilter_applied",
            program_prefix=hard_filters.get("primary_code_prefix"),
            **query_fields(retrieval_query, "sanitized_query"),
        )
    pool_size = max(req.k, RERANK_POOL_SIZE) if reranker is not None else req.k
    hybrid_hits = hybrid.search(
        retrieval_query, hard_filters=hard_filters or None, k=pool_size,
    )

    if not hybrid_hits:
        elapsed_ms = _elapsed_ms(started)
        log.info(
            "search.hybrid_empty",
            **query_fields(req.query),
            duration_ms=elapsed_ms,
        )
        log_query(
            conn, route="search", query=req.query, matched_via="empty",
            k=req.k, latency_ms=elapsed_ms, user_id=telemetry_user,
        )
        return SearchResponse(
            query=req.query, k=req.k, matched_via="empty",
            results=[], latency_ms=round(elapsed_ms, 2), rejection_reason=None, **extra([]),
        )

    # 3) Rerank + Z-score blend + reject (PLAN v2.2 §3.4 + §3.5).
    #    If reranker isn't loaded, fall back to bare hybrid (degraded mode).
    # 中文：3）重排 + Z-score 融合 + 拒答（PLAN v2.2 §3.4 + §3.5）。
    #    若 reranker 未加载，退回纯 hybrid（降级模式）。
    was_rescued = False
    if reranker is None:
        final_hits = hybrid_hits[: req.k]
        rejection_reason: str | None = None
    else:
        decision = rerank_with_gate_and_rescue(
            query=plain_course_codes(req.query, alias_repo=alias_repo), hits=hybrid_hits, conn=conn, hybrid=hybrid,
            reranker=reranker, diagnostics=getattr(hybrid, "last_diagnostics", None),
            hard_filters=hard_filters or None, rescue_fn=rescue_fn,
            pool_size=pool_size, blend_alpha=BLEND_ALPHA,
            reject_threshold=RERANKER_REJECT_THRESHOLD, top_k=req.k,
            gate_builder=build_gate_fn,
        )
        if decision.rejected:
            elapsed_ms = _elapsed_ms(started)
            log.info(
                "search.rejected", **query_fields(req.query),
                max_sigmoid=decision.meta["max_sigmoid"],
                n_candidates=decision.meta["n_candidates"], duration_ms=elapsed_ms,
            )
            log_query(
                conn, route="search", query=req.query,
                matched_via="rejected", k=req.k, latency_ms=elapsed_ms,
                rejection_reason=decision.rejection_reason, user_id=telemetry_user,
            )
            return SearchResponse(
                query=req.query, k=req.k, matched_via="rejected",
                results=[], latency_ms=round(elapsed_ms, 2),
                rejection_reason=decision.rejection_reason, **extra([]),
            )
        final_hits = decision.hits
        rejection_reason = decision.rejection_reason
        was_rescued = decision.rescued
        if was_rescued:
            log.info("search.hyde_rescued", **query_fields(req.query), count=len(final_hits))

    results = [
        SearchHitOut(
            course_id=h.course.course_id,
            primary_code=h.course.primary_code,
            primary_name=h.course.primary_name,
            score=float(h.score),
            matched_via="hybrid",
        )
        for h in final_hits
    ]
    elapsed_ms = (time.perf_counter() - started) * 1000
    log.info(
        "search.hybrid",
        **query_fields(req.query),
        count=len(results),
        rerank_applied=reranker is not None,
        duration_ms=round(elapsed_ms, 2),
    )
    # Telemetry distinguishes hyde_rescued from organic hybrid (the API
    # response keeps "hybrid" — clients don't care HOW retrieval succeeded,
    # but ADR-0019 rescue-rate measurement mines query_log for it).
    # 中文：遥测层面区分 hyde_rescued 与普通 hybrid（API 响应本身仍统一显示
    # "hybrid" —— 客户端不关心检索具体是怎么成功的；但 ADR-0019 的救援率
    # 度量需要从 query_log 里挖出这个区分）。
    if was_rescued:
        telemetry_via = "hyde_rescued"
    else:
        telemetry_via = "hybrid" if results else "empty"
    log_query(
        conn, route="search", query=req.query,
        matched_via=telemetry_via,
        k=req.k, latency_ms=round(elapsed_ms, 2),
        result_course_ids=[r.course_id for r in results],
        user_id=telemetry_user,
    )
    return SearchResponse(
        query=req.query,
        k=req.k,
        matched_via="hybrid" if results else "empty",
        results=results,
        latency_ms=round(elapsed_ms, 2),
        rejection_reason=rejection_reason, **extra([h.course for h in final_hits]),
    )
