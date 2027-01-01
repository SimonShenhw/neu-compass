"""POST /chat — streamed grounded course advisor (Week 6 PLAN §4.1).

POST /chat —— 流式输出、基于检索证据的选课顾问（Week 6 PLAN §4.1）。

Pipeline:
  query → prepare_scope → confirmation, plan lookup or fixed answer when applicable
    → query_normalizer → AliasRepository.resolve  (cheap exact path)
    → HybridRetriever.search (k=5 by default)     (semantic fallback)
    → llm.prompts.chat_v4.build_prompt (history + explicit provenance/gaps)
    → Gemini stream (token-by-token)

流水线：先确认范围，按需取方案或发固定回答。普通查询依次经过 query_normalizer → AliasRepository.resolve（低成本的
精确匹配路径），再到 HybridRetriever.search（默认 k=5，语义兜底路径），
然后交给 llm.prompts.chat_v4.build_prompt（感知历史、区分来源与缺失值），
最后由 Gemini 逐 token 流式输出。

Wire format: NDJSON. One JSON object per line, chunks of:
  {"type": "meta",  "matched_via": "context|alias|program|department|hybrid|empty|rejected",
                    "results": [{"course_id", "primary_code", "primary_name", "score"}]}
  {"type": "token", "text": "..."}     (zero or more)
  {"type": "error", "error_type": "upstream_error|no_answer|internal_error|daily_limit", "detail": "..."}
                                       (only on stream failure, or daily_limit instead of tokens when
                                        a site, guest or account allowance is exhausted)
  {"type": "done", "feedback": {...}}  (optional receipt, last when present)
  An answer the model cut short, or one that meets the guard deadline, ends after the last token
  without error or done.

线路格式：NDJSON。每行一个 JSON 对象，依次是：meta（携带 matched_via 与
results，供前端先渲染证据）、零到多个 token（逐字输出的文本片段）、
可选的 error（流失败或每日名额用尽，detail 不带异常原文）、以及正常结束时最后出现的 done。
模型回答被截断、或者到了门禁的时限时，流在最后一个 token 后结束，不发 error 或 done。
done.feedback 仅在服务端启用、本请求明确允许保存、完整非空回答及关联存储
都成功时出现；凭证不放入 meta。默认不新增完整回答保存，原查询日志仍记录。

The web front end reads it with fetch and a stream reader (web/src/api/chatStream.ts).

新前端用 fetch 和流读取器消费这个流（web/src/api/chatStream.ts）。
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import unicodedata
from collections.abc import Iterator as _Iter
from typing import Annotated, Any, Callable, Iterator

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from api.dependencies import (
    DbConn,
    get_alias_repo,
    get_chat_stream_fn,
    get_class_schedule,
    get_course_repo,
    get_hybrid_retriever,
    get_hyde_rescue_fn,
    get_model_budget,
    get_program_repo,
    get_reranker,
    quota_user,
)
from api.eval_marker import eval_user_id
from api.exceptions import ErrorResponse
from api.models import SCOPE_CONFLICT_RESPONSE, ChatRequest
from api.program_scope import (
    RequestScope,
    fixed_answer,
    named_paragraph,
    notice_paragraph,
    plan_selection,
    prepare_scope,
    program_shortcut,
    resolve_ambiguous_program,
    search_note,
)
from api.query_fields import query_fields
from api.routes.common import (
    BLEND_ALPHA,
    RERANK_POOL_SIZE,
    RERANKER_REJECT_THRESHOLD,
    build_hard_filters,
    error_frames,
    filter_courses,
    log_query,
    rerank_with_gate_and_rescue,
)
from api.model_budget import Exhausted
from config import settings
from db.alias_repository import AliasRepository
from db.program_repository import ProgramAmbiguous, ProgramRepository
from db.repository import CourseRepository
from llm.gemini_client import GeminiError, error_log_fields
from llm.prompts.chat_v4 import PROMPT_VERSION, build_prompt
from rag.answer_evidence import build_answer_evidence, build_plan_context
from rag.filters import scope_filters
from rag.followup import is_followup_query
from rag.hybrid import HybridRetriever
from rag.query_normalizer import (
    asks_for_alternatives,
    normalize_query_to_course_ids,
    plain_course_codes,
    ref_course_codes,
)
from rag.rejection import build_gate_fn
from rag.reranker import CrossEncoderReranker
from rag.retriever import SearchHit
from schemas.class_schedule import ClassSchedule
from schemas.course import DeliveryMode
from schemas.program_scope import _FOUNDATIONAL_INTENT_RE as _FOUNDATIONAL_INTENT_RE
from schemas.unlisted_program import NOTICE

router = APIRouter(prefix="/chat", tags=["chat"])

log = structlog.get_logger("neu_compass.chat")

# Shown to the student after the partial answer. Fixed text: the exception message can carry
# upstream URLs or request/response bodies, so it reaches neither the client nor the log.
# 中文：接在部分回答后面给学生看。固定文字：异常消息里可能有上游网址、请求或响应正文，
# 所以既不发给客户端，也不写进日志。
STREAM_ERROR_DETAIL = {
    "upstream_error": "模型服务暂时出错，这条回答没有完成。请稍后再问一次。",
    # Empty completion or safety block: asking the same way again rarely helps.
    # 中文：空回答或被安全规则拦下：照原样再问一次多半没用。
    "no_answer": "这次模型没有给出回答，可能被它的安全规则拦下了。换个问法再试试。",
    "internal_error": "服务内部出错，这条回答没有完成。请稍后再问一次。",
    # Batch T (P5): today's model places are used up; retrieval still ran and its results are in meta.
    # 中文：T 批（P5）：今天的模型名额用完了；检索照常做了，结果在 meta 里。
    "daily_limit": ("今天的回答次数已经用完，这次没有生成回答；检索到的课程照常列出。"
                    "次数在 UTC 零点恢复，也就是波士顿时间晚上 8 点（冬令时晚上 7 点）。"),
}
_NO_ANSWER_KINDS = frozenset({"empty_stream", "empty_response"})


def _daily_detail(reason, budget) -> str:
    if reason is Exhausted.GUEST:
        # The page asks who is signed in only when it loads, so an expired login still shows a name there.
        # 中文：网页只在加载时问现在是谁，登录过期以后名字还在。
        return ("今天免登录的回答次数用完了，检索到的课程照常列出。登录的人每人另有名额；"
                "要是页面上还显示着你的名字，先刷新网页再登录。")
    if reason is Exhausted.USER:
        return (f"你今天的名额用完了（每人每天 {budget.user_limit} 次，有的问题要用两次），检索到的课程照常列出。"
                "波士顿时间晚上 7 点恢复（夏令时晚上 8 点）。")
    return STREAM_ERROR_DETAIL["daily_limit"]


def _stream_error_event(error_type: str, detail: str | None = None) -> bytes:
    payload = {"type": "error", "error_type": error_type, "detail": detail or STREAM_ERROR_DETAIL[error_type]}
    return (json.dumps(payload) + "\n").encode("utf-8")


def _log_chat_timing(
    started: float,
    retrieval_ms: float | None,
    first_token_at: float | None,
    failed_stage: str | None,
    error_type: str | None,
    model: dict[str, Any] | None = None,
) -> None:
    """One line per /chat answer: how long retrieval and the first token took, how long the whole
    answer took, and in which stage it failed (if it failed at all). `model`: which model answered and how much it
    thought; null when it did not say. Logs only — nothing is stored.

    中文：每次 /chat 回答记一行：检索耗时、首字耗时、整体耗时，以及在哪一阶段失败（若失败）；`model` 是哪个型号答的、想了
    多少，模型没说就是空。只写日志，不进数据库。
    """
    now, model = time.perf_counter(), model or {}
    log.info(
        "chat.timing",
        retrieval_ms=None if retrieval_ms is None else round(retrieval_ms, 2),
        first_token_ms=None if first_token_at is None else round((first_token_at - started) * 1000, 2),
        total_ms=round((now - started) * 1000, 2),
        failed_stage=failed_stage,
        error_type=error_type,
        model_version=model.get("model_version"),
        thinking_tokens=model.get("thinking_tokens"),
    )


@router.post(
    "",
    summary="Streamed grounded course advisor (NDJSON)",
    description=(
        "Streams a grounded answer or a fixed notice when no program plan is available.\n\n"
        "**Wire format**: `application/x-ndjson` — one JSON object per "
        "newline. Object types in order:\n\n"
        "1. `{\"type\": \"meta\", \"matched_via\": \"context|alias|program|department|hybrid|empty|rejected\", "
        "\"retrieval_ms\": float, \"results\": [{course_id, primary_code, "
        "primary_name, score, answer_evidence}, ...], prompt_version, scope?, plan_context?, notices?}` "
        "— emitted first so the client can "
        "render evidence bubbles before tokens land. `notices` appears only when "
        "non-empty, e.g. `program_schedule_unverified`: a first-semester/foundational "
        "question for a family whose version-scoped rules carry no verified schedule "
        "was answered from hybrid retrieval instead of a guessed sequence.\n"
        "2. `{\"type\": \"token\", \"text\": \"...\"}` — zero or more, "
        "model chunks or fixed no-plan text.\n"
        "3. `{\"type\": \"error\", \"error_type\": \"upstream_error|no_answer|internal_error|daily_limit\", "
        "\"detail\": \"...\"}` — only on stream failure, or `daily_limit` instead of tokens when "
        "the site, guest or personal UTC-day allowance is exhausted. `detail` is server-defined text, never the "
        "exception; the server log line carries the same `x-request-id`.\n"
        "4. `{\"type\": \"done\", \"feedback\": {answer_id, answer_sha256, feedback_token}}` "
        "— last when present. An answer the model cut short, or one that meets the guard deadline, "
        "ends after the last token without error or done. Feedback is optional and issued only after a "
        "complete, non-empty answer and successful private storage. Never in meta. "
        "Receipt authorizes only this answer's latest vote via `POST /feedback`.\n\n"
        "Context, exact aliases, and program shortcuts apply explicit filters "
        "before top-k. Hybrid candidates use the same reranker/rejection "
        "policy as `/search`, including queries with a program prefix."
        " Answer evidence distinguishes archived catalog snapshots, extracted "
        "field quotes, unverified provenance and explicit data gaps; it is not "
        "a live catalog verification."
    ),
    responses={
        200: {
            "description": "NDJSON event stream. See description for shape.",
            "content": {"application/x-ndjson": {}},
        },
        404: {"model": ErrorResponse, "description": "Selected program_id not found."},
        409: SCOPE_CONFLICT_RESPONSE,
        429: {"model": ErrorResponse, "description": "Rate limit (guest_rate_limited or rate_limited). Retry-After."},
        503: {"model": ErrorResponse, "description": "Busy (guest_busy or service_busy) or service_unavailable."},
        504: {"model": ErrorResponse, "description": "Guard deadline before response start (request_timeout)."},
        422: {"model": ErrorResponse, "description": "Invalid request or unoffered scope choice."},
    },
)
def chat(
    req: ChatRequest,
    request: Request,
    alias_repo: Annotated[AliasRepository, Depends(get_alias_repo)],
    course_repo: Annotated[CourseRepository, Depends(get_course_repo)],
    hybrid: Annotated[HybridRetriever, Depends(get_hybrid_retriever)],
    reranker: Annotated[CrossEncoderReranker | None, Depends(get_reranker)],
    program_repo: Annotated[ProgramRepository, Depends(get_program_repo)],
    conn: DbConn,
    stream_fn: Annotated[
        Callable[[str], _Iter[str]],
        Depends(get_chat_stream_fn),
    ],
    rescue_fn: Annotated[
        Callable[[str], str | None] | None, Depends(get_hyde_rescue_fn)
    ] = None,
    x_eval_run: Annotated[str | None, Header()] = None,
    budget: Annotated[Any, Depends(get_model_budget)] = None,
    schedule: Annotated[ClassSchedule | None, Depends(get_class_schedule)] = None,
) -> StreamingResponse:
    """Stream a Gemini-generated answer grounded in the retrieved courses.

    流式输出由 Gemini 生成、基于检索课程的回答。

    Sync `def` on purpose (mirrors /search): retrieval + rerank run for
    100ms-to-seconds and would otherwise block the event loop. The NDJSON
    generator below stays a sync generator — Starlette already iterates
    those in the threadpool.

    此处故意用同步 def（与 /search 一致）：检索 + 重排耗时从 100ms 到数秒
    不等，否则会阻塞事件循环。下面的 NDJSON 生成器也保持同步生成器 ——
    Starlette 本就会把它们放进线程池里迭代。
    """
    # Pre-ready gate: /chat invokes Gemini lazy-init via stream_fn. If hit
    # during lifespan warmup (~70s bge-m3 cold start), the SDK lazy-import
    # would block the request indefinitely. Refuse fast with 503 instead.
    # 中文：预就绪门禁 —— /chat 通过 stream_fn 触发 Gemini 的惰性初始化。若在
    # lifespan 预热期间（bge-m3 冷启动约 70s）命中，SDK 的惰性 import 会让
    # 请求无限期挂起。这里改为快速返回 503。
    if not getattr(request.app.state, "ready", False):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service warming up. Check /ready and retry shortly.",
        )

    if req.delivery_mode is not None:
        try:
            DeliveryMode(req.delivery_mode)
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid delivery_mode",
            ) from e

    started = time.perf_counter()
    retrieval_ms: float | None = None
    try:
        scope = prepare_scope(req, program_repo, conn, alias_repo)
        program, plan = scope.program, scope.plan
        try:
            hits, matched_via, hard_filters, notices = _retrieve(
                req, alias_repo, course_repo, hybrid, reranker, conn, scope,
            )
        except ProgramAmbiguous as exc:
            # Late repository failures use the same safe 409 as scope resolution.
            # 中文：检索阶段仍可能报同前缀歧义，复用安全的 409，不泄露异常文本。
            resolve_ambiguous_program(scope.decision, exc.programs, [])
            raise  # Unreachable without a choice. 无选择时上面必定抛出 409。
        retrieval_ms = (time.perf_counter() - started) * 1000

        # Prefixes scope candidates, not relevance; keep the /search gate policy.
        # 中文：专业前缀只缩小候选池，不能证明相关性；与 /search 使用同一拒答策略。
        rejection_reason: str | None = None
        was_rescued = False
        if matched_via == "hybrid" and reranker is not None and hits:
            decision = rerank_with_gate_and_rescue(
                query=plain_course_codes(req.query, alias_repo=alias_repo), hits=hits, conn=conn, hybrid=hybrid,
                reranker=reranker, diagnostics=getattr(hybrid, "last_diagnostics", None),
                hard_filters=hard_filters or None, rescue_fn=rescue_fn,
                pool_size=max(req.k, RERANK_POOL_SIZE), blend_alpha=BLEND_ALPHA,
                reject_threshold=RERANKER_REJECT_THRESHOLD, top_k=req.k,
                gate_builder=build_gate_fn,
            )
            hits = decision.hits
            was_rescued = decision.rescued
            rejection_reason = decision.rejection_reason
            if was_rescued:
                log.info("chat.hyde_rescued", **query_fields(req.query), count=len(hits))
            if decision.rejected:
                matched_via = "rejected"

        log.info(
            "chat.retrieved",
            **query_fields(req.query),
            matched_via=matched_via,
            count=len(hits),
            rejection_reason=rejection_reason,
            retrieval_ms=round(retrieval_ms, 2),
        )
        query_log_id = log_query(
            conn, route="chat", query=req.query,
            # Telemetry-only distinction (response keeps "hybrid"): ADR-0019
            # rescue-rate measurement mines query_log for hyde_rescued rows.
            # 中文：仅遥测层面区分（响应本身仍是 "hybrid"）：ADR-0019 的救援率
            # 度量会从 query_log 中挖掘 hyde_rescued 记录。
            matched_via="hyde_rescued" if was_rescued else matched_via,
            k=req.k, latency_ms=round(retrieval_ms, 2),
            result_course_ids=[h.course.course_id for h in hits],
            rejection_reason=rejection_reason,
            # Same eval-vs-organic split as /search: NULL = organic; a malformed
            # label becomes 'eval:invalid' (api/eval_marker.py, N22).
            # 中文：与 /search 相同的评测 vs 真实用户区分：NULL = 真实用户；格式
            # 不对的 label 记成 'eval:invalid'（见 api/eval_marker.py，N22）。
            user_id=eval_user_id(x_eval_run),
        )

        tokens = fixed_answer(scope, hits)
        notice = notice_paragraph(scope)
        # 4.11: a named pathway's plan is never the no-plan case, so the two never meet.
        # 中文：换了方案就一定不会有「没用到方案」那句。
        note = search_note(scope, hits, req.scope_choices, matched_via)
        prefix = (notice + named_paragraph(scope)) or note
        prefix = prefix if tokens is None else ""
        answer_evidence = {} if tokens is not None and not hits else build_answer_evidence(
            conn, [hit.course for hit in hits], program_seed=scope.legacy_seed, schedule_known=schedule is not None,
            **({"selected_year": plan.catalog_year} if plan is not None else {}),
        )
        # One placement result feeds the prompt and the meta, so the model and the evidence panel get the same positions.
        # 中文：提示词和 meta 用同一份课程位置结果，模型和证据面板拿到的位置相同。
        plan_context = build_plan_context(plan, [hit.course for hit in hits]) if plan is not None else None
        # Codes in the question that the catalog lacks; the prompt gives the classes of those on the schedule (new
        # courses, special topics). 中文：问题里写了、本站目录却没有的课号；课表上有的（新课、专题课），提示词里给出它的班。
        asked_codes = [code for code in ref_course_codes(unicodedata.normalize("NFKC", req.query))
                       if schedule is not None and not normalize_query_to_course_ids(code, alias_repo=alias_repo)]
        prompt = None if tokens is not None else build_prompt(
            req.query, hits,
            history=[t.model_dump() for t in req.history],
            evidence=answer_evidence, retrieval_mode=matched_via,
            notices=[code for code in notices if code != NOTICE],
            plan=plan, plan_context=plan_context, plan_origin=scope.plan_origin,
            program_name=program.full_name if program else None,
            program_prefix=scope.decision.program if scope.decision.action == "plan" else None,
            # 4.10: the model is told only when that no-plan sentence is what goes above the answer.
            # 中文：只有回答前面加的就是「没用到培养方案」那句时，才告诉模型。
            search_note_shown=bool(note) and not notice,
            schedule=schedule, asked_codes=asked_codes,
        )

        # Meta first so the client can render evidence bubbles before LLM tokens land. It is built
        # before the response starts, so a failure here is still the middleware's safe 500 rather than
        # an exception after the headers (which uvicorn would print as a full traceback).
        # 中文：先发 meta，让客户端能在 LLM token 到达前先渲染证据气泡。它在响应开始前就构造好，
        # 出错时仍走 middleware 的安全 500，而不是在流头之后抛出（uvicorn 会打印完整 traceback）。
        meta_payload: dict[str, Any] = {
            "type": "meta",
            "matched_via": matched_via,
            "retrieval_ms": round(retrieval_ms, 2),
            "prompt_version": PROMPT_VERSION,
            "results": [
                {
                    "course_id": h.course.course_id,
                    "primary_code": h.course.primary_code,
                    "primary_name": h.course.primary_name,
                    "score": float(h.score),
                    "answer_evidence": answer_evidence[h.course.course_id].model_dump(mode="json"),
                }
                for h in hits
            ],
        }
        if rejection_reason is not None:
            meta_payload["rejection_reason"] = rejection_reason
        # Only present when non-empty, so the legacy meta shape is unchanged.
        # 中文：仅在非空时出现，旧的 meta 形状保持不变。
        if notices:
            meta_payload["notices"] = list(notices)
        info = scope.info()
        if info is not None:
            meta_payload["scope"] = info.model_dump(mode="json", exclude_unset=True)
        if plan_context is not None:
            meta_payload["plan_context"] = plan_context.model_dump(mode="json")
        meta_line = (json.dumps(meta_payload) + "\n").encode("utf-8")
    except HTTPException:
        # A refusal on purpose (404 / 409 / 503 / 422) is not a failed stage: no timing line.
        # 中文：有意的拒绝（404／409／503／422）不算失败的阶段：不记 timing 行。
        raise
    except Exception:
        # Retrieval, reranking, the query log, evidence or the meta JSON broke: name the stage,
        # then re-raise unchanged so the middleware still answers with its safe 500.
        # 中文：检索、重排、查询日志、证据或 meta JSON 出错：记下阶段，然后原样抛出，
        # 让 middleware 照常返回安全的 500。
        _log_chat_timing(started, retrieval_ms, None, "retrieval", "internal_error")
        raise

    user_id = quota_user(request.scope) if getattr(budget, "split", False) else None
    stream: Iterator[str] | None = None

    def answer_chunks() -> Iterator[str]:
        nonlocal stream
        if tokens is not None:
            yield from tokens
            return
        if prefix:
            yield prefix
        assert prompt is not None
        stream = stream_fn(prompt)
        yield from stream

    def event_stream() -> Iterator[bytes]:
        yield meta_line

        # One place right before the model call; none left means no call today (batch T, P5).
        # 中文：调用模型之前占一个名额；没有名额今天就不调用（T 批，P5）。
        place = budget.acquire(user_id) if tokens is None and budget is not None else True
        if not place:
            yield _stream_error_event("daily_limit", _daily_detail(place, budget))
            _log_chat_timing(started, retrieval_ms, None, "first_token", "daily_limit")
            yield (json.dumps({"type": "done"}) + "\n").encode("utf-8")
            return

        # Bound memory and issue a receipt only after normal upstream completion.
        from schemas.answer_feedback import MAX_ANSWER_CHARS
        answer_parts: list[str] = []
        answer_chars = 0
        capture_answer = (query_log_id is not None and req.allow_feedback_capture
                          and settings.answer_feedback_enabled is True)
        feedback_receipt = None
        tokens_sent = 0  # Logged on failure: nothing sent vs cut off mid-answer. / 失败时记录：一字未出还是中途断开。
        first_token_at: float | None = None  # perf_counter right before the first token line.
        # 中文：首字那行发出前的 perf_counter 读数。
        failed_stage: str | None = None
        failure_type: str | None = None
        try:
            for index, chunk in enumerate(answer_chunks()):
                if not isinstance(chunk, str):
                    raise TypeError('Chat tokens must be text')
                if capture_answer and chunk:
                    answer_chars += len(chunk)
                    if answer_chars <= MAX_ANSWER_CHARS:
                        answer_parts.append(chunk)
                    else:
                        capture_answer = False
                        answer_parts.clear()
                payload = {"type": "token", "text": chunk}
                # Capture and stream the paragraph without starting the model clock.
                # 中文：首段计入保存正文，不计入模型首字耗时和片段数。
                is_notice = bool(prefix) and index == 0
                if not is_notice and first_token_at is None:
                    first_token_at = time.perf_counter()
                yield (json.dumps(payload) + "\n").encode("utf-8")
                if not is_notice:
                    tokens_sent += 1
        except GeminiError as e:
            fields = error_log_fields(e)  # Never raises; error_kind is always a str here.
            log.warning("chat.stream_failed", tokens_sent=tokens_sent, **fields)
            failed_stage = "first_token" if tokens_sent == 0 else "answer"
            if fields["error_kind"] == "incomplete_stream":
                # EOF alone tells the web reader to keep the partial answer and warn the student.
                # 中文:网页读到流结束却没收到 error 或 done 时会保留部分回答并提示学生。
                failure_type = "incomplete_stream"
            else:
                no_answer = fields["error_kind"] in _NO_ANSWER_KINDS
                if no_answer:
                    # Whitespace may already have gone out, but there was no first answer token.
                    # 中文:空白可能已发出,但回答没有首字。
                    first_token_at = None
                    failed_stage = "first_token"
                failure_type = "no_answer" if no_answer else "upstream_error"
                yield _stream_error_event(failure_type)
        except Exception as e:  # defensive — never crash the stream / 防御性：绝不能让流崩溃
            # Frames instead of log.exception: a rendered traceback ends with the message.
            # 中文：记录调用位置而不是 log.exception：渲染出的 traceback 末尾就是消息原文。
            log.error("chat.stream_unhandled", tokens_sent=tokens_sent, frames=error_frames(e),
                      **error_log_fields(e))
            failure_type = "internal_error"
            failed_stage = "first_token" if tokens_sent == 0 else "answer"
            yield _stream_error_event("internal_error")

        else:
            answer = "".join(answer_parts)
            if capture_answer and answer[len(prefix):].strip():
                # Only the effective selection belongs to this answer. Never overwrite the page request.
                # 中文：反馈只关联本问有效的项目和方案，页面请求保持原样。
                effective = req.model_copy(update={
                    "program_id": program.program_id if program else None,
                    "plan": plan_selection(plan) if plan else None,
                })
                feedback_receipt = _store_completed_answer(conn, query_log_id, answer, effective)
        _log_chat_timing(started, retrieval_ms, first_token_at, failed_stage, failure_type,
                         getattr(stream, "log_fields", None))
        if failure_type == "incomplete_stream":
            return
        done: dict[str, Any] = {"type": "done"}
        if feedback_receipt is not None:
            done['feedback'] = feedback_receipt
        yield (json.dumps(done) + "\n").encode("utf-8")

    return StreamingResponse(event_stream(), media_type="application/x-ndjson",
        headers={'Cache-Control':'no-store'})


def _store_completed_answer(conn, query_log_id, text, req):
    """Best effort after query commit. Failure never publishes a receipt."""
    # Recheck at completion: a disabled operator gate cannot publish a receipt.
    if settings.answer_feedback_enabled is not True or req.allow_feedback_capture is not True:
        return None
    from db.answer_feedback_repository import AnswerFeedbackRepository
    try:
        repo = AnswerFeedbackRepository(conn)
        if not repo.schema_available():
            return None
        context = req.model_dump(include={'k','term','credits','delivery_mode','professor',
            'program_id','context_course_ids'})
        context['history_turn_count'] = len(req.history)
        if req.plan is not None:
            context.update(plan_id=req.plan.plan_id, plan_content_sha256=req.plan.plan_content_sha256)
        receipt = repo.store_completed(query_log_id=query_log_id, answer_text=text,
            prompt_version=PROMPT_VERSION, request_context=context)
        conn.commit()
        return receipt.model_dump(mode='json')
    except Exception as exc:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        # Never print token, answer, raw query, or exception detail.
        log.warning('chat.feedback_capture_failed', exc_type=type(exc).__name__)
        return None


def _names_numeric_course(query: str, alias_repo: AliasRepository) -> bool:
    """Only a known number next to a course noun overrides context, so prices stay in context.
    中文：只有后接课程指称且能查到的数字才切换课程，金额仍沿用上文。"""
    numbers = re.findall(r"\b(\d{4})(?=\s*(?:课|这门|那门))", query, re.ASCII)
    return any(alias_repo.resolve(n) for n in numbers)


def _retrieve(
    req: ChatRequest,
    alias_repo: AliasRepository,
    course_repo: CourseRepository,
    hybrid: HybridRetriever,
    reranker: CrossEncoderReranker | None,
    conn: sqlite3.Connection,
    scope: RequestScope,
) -> tuple[list[SearchHit], str, dict[str, object], list[str]]:
    """Resolve the target before shortcuts. Return effective filters for the same HyDE retry.
    中文：确认后才取课，所有入口在截断前用同一组条件，重试仍用这组条件。
    """
    d = scope.decision
    hard_filters = {**build_hard_filters(req), **scope_filters(d)}
    notices = scope.notices
    query = plain_course_codes(req.query, alias_repo=alias_repo)
    if (req.context_course_ids and not d.missing_plan_for and scope.codes is None
            and (d.action != "plan" or d.intent == "credit") and is_followup_query(query)
            and not _names_numeric_course(query, alias_repo)):
        ctx_courses = course_repo.get_batch(req.context_course_ids)
        if ctx_courses:
            courses = filter_courses(conn, [
                ctx_courses[cid] for cid in req.context_course_ids if cid in ctx_courses
            ], hard_filters)
            ctx_hits = [SearchHit(course=course, score=1.0) for course in courses[: req.k]]
            log.info("chat.context_path", **query_fields(req.query), count=len(ctx_hits))
            return ctx_hits, ("context" if ctx_hits else "empty"), hard_filters, notices

    shortcut = program_shortcut(req, scope, hard_filters, course_repo, conn)
    if shortcut is not None:
        hits, via = shortcut
        return hits, via, hard_filters, notices

    # Exact references obey filters without becoming unrelated semantic searches.
    # 中文：精确课程引用也遵守筛选，不将排除的课程替换成语义检索结果。
    alias_ids = [] if d.action == "plan" or d.missing_plan_for else normalize_query_to_course_ids(
        req.query, alias_repo=alias_repo,
    )
    if alias_ids:
        alias_courses = course_repo.get_batch(alias_ids)
        if alias_courses:
            courses = filter_courses(conn, [
                alias_courses[cid] for cid in alias_ids if cid in alias_courses
            ], hard_filters)
            hits = [SearchHit(course=course, score=1.0) for course in courses[: req.k]]
            # Anchor exception, same rule as /search: "courses like X" whose X
            # the filters exclude is a question about OTHER courses -> hybrid.
            # 中文：锚点例外，与 /search 同规则：问"类似 X 的课"而 X 被筛掉时，
            # 问的是其他课程 -> 走 hybrid。
            if hits or not (hard_filters and asks_for_alternatives(req.query)):
                return hits, ("alias" if hits else "empty"), hard_filters, notices
            log.info("chat.alias_anchor_filtered_fallback", **query_fields(req.query))

    # The original text remains available to the gate and prompt.
    # 中文：只有检索使用去掉范围短语的副本，拒答门和提示词保留原问。
    retrieval_query = d.retrieval_query
    if d.action == "filter":
        log.info(
            "chat.prefilter_applied",
            program_prefix=hard_filters.get("primary_code_prefix"),
            **query_fields(retrieval_query, "sanitized_query"),
        )
    pool_size = max(req.k, RERANK_POOL_SIZE) if reranker is not None else req.k
    hits = hybrid.search(retrieval_query, hard_filters=hard_filters or None, k=pool_size)
    return hits, ("hybrid" if hits else "empty"), hard_filters, notices
