"""FastAPI app factory + lifespan pre-warm.

FastAPI 应用工厂 + lifespan 预热。

The pre-warm hook addresses docs/PLAN_v2.0.md §2.5: bge-m3 cold start is
~70s the first time `BGEM3FlagModel.encode()` is called. If the API
receives a user request before that completes, the request hangs until
the model loads. The lifespan calls `embedder.encode(["warmup"])` so the
load happens during startup, not under user latency.

预热钩子解决的是 docs/PLAN_v2.0.md §2.5 里的问题：首次调用
`BGEM3FlagModel.encode()` 时 bge-m3 冷启动约需 70 秒。如果 API 在此完成前
收到用户请求，该请求就会一直挂起直到模型加载完毕。lifespan 会调用
`embedder.encode(["warmup"])`，让加载发生在启动阶段，而不是拖慢用户请求
延迟。

ADR-0013 invariant: BM25 corpus and FAISS index are derived from SQLite.
Lifespan reads SQLite once at startup to build the BM25 in-memory; if
courses change at runtime (Week 6 has none — courses come from offline
seeds), restart the API to refresh.

ADR-0013 不变式：BM25 语料与 FAISS 索引都是从 SQLite 派生出来的。lifespan
在启动时读一次 SQLite 来构建内存版 BM25；若运行期间课程发生变化
（Week 6 阶段不存在这种情况 —— 课程都来自离线种子数据），需要重启 API
才能刷新。

Test path: `create_app(run_startup=False)` skips the heavy lifespan;
tests populate app.state with fakes manually. See tests/_api_helpers.py.

测试路径：`create_app(run_startup=False)` 会跳过这个重量级 lifespan；
测试代码手动往 app.state 填充假对象。参见 tests/_api_helpers.py。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import anyio
import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api.admission import AdmissionGuard, AdmissionMiddleware, AdmissionPolicy
from api.body_limit import BodyLimitMiddleware
from api.csrf import MARKER_HEADER, CsrfMiddleware
from api.dependencies import quota_user
from api.exceptions import register_exception_handlers
from api.logging import RequestLogMiddleware, configure_logging
from api.private_cache import PrivateCacheMiddleware
from api.routes import auth, chat, coop, course, feedback, health, program, public, resolve, search
from config import settings
from db.connection import connect
from rag.embedder import BGEM3Embedder
from rag.hybrid import BM25Corpus
from rag.index import FaissIndex
from rag.reranker import CrossEncoderReranker


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Heavy startup: load FAISS, build BM25, warm embedder + reranker.

    重量级启动流程：加载 FAISS、构建 BM25、预热嵌入器 + reranker。

    Inference backend dispatch (PLAN Week 9 Day 1):
      - settings.inference_backend == 'pytorch' (default) → PyTorch path
        (FlagEmbedding bge-m3 + transformers cross-encoder), ~70s cold start.
      - settings.inference_backend == 'onnx' → ONNX Runtime path with
        auto-detected execution provider (TensorRT > CUDA > OpenVINO > CPU).
        Requires `uv sync --extra onnx` + `scripts/export_models_onnx.py` run.
        ~3x speedup on RTX 5090 with TRT EP; viable on Intel iGPU NAS via
        OpenVINO EP. See docs/tensorrt_runbook.md.

    推理后端分发（PLAN Week 9 Day 1）：
      - settings.inference_backend == 'pytorch'（默认）→ PyTorch 路径
        （FlagEmbedding bge-m3 + transformers 交叉编码器），冷启动约 70 秒。
      - settings.inference_backend == 'onnx' → ONNX Runtime 路径，自动探测
        执行提供者（TensorRT > CUDA > OpenVINO > CPU）。需要先跑
        `uv sync --extra onnx` + `scripts/export_models_onnx.py`。在 RTX
        5090 上用 TRT EP 约有 3 倍加速；在 Intel 集显 NAS 上可通过
        OpenVINO EP 使用。详见 docs/tensorrt_runbook.md。

    Reranker is optional (settings.enable_reranker=False saves ~600 MB RAM
    for NAS deploy). /search degrades to bare hybrid+RRF when reranker is
    None — rejection layer (ADR-0016) becomes inactive in that mode.

    Reranker 是可选的（settings.enable_reranker=False 可为 NAS 部署省下
    约 600 MB 内存）。reranker 为 None 时，/search 会降级为纯
    hybrid+RRF —— 该模式下拒答层（ADR-0016）会失效。
    """
    log = configure_logging()
    log.info(
        "api.startup.begin",
        sqlite_path=settings.sqlite_path,
        faiss_index_path=settings.faiss_index_path,
        inference_backend=settings.inference_backend,
        enable_reranker=settings.enable_reranker,
    )

    # 1) FAISS — cheap (read from disk).
    # 中文：1）FAISS —— 代价很低（从磁盘读取）。
    # Enforce the manifest (08A): a vector set built with another embedding
    # model, or a torn publish (new index + old id_map), must refuse to serve
    # instead of returning silently wrong neighbours. Legacy manifest-less
    # indexes still load, with a warning.
    # 中文：强制校验清单（08A）：用别的嵌入模型建的向量集、或一次撕裂的发布
    # （新索引 + 旧 id_map），必须拒绝服务，而不是静默返回错误的近邻。
    # 没有清单的旧索引照常加载，但记一条警告。
    faiss_index = FaissIndex.load(
        settings.faiss_index_path,
        expected_model=settings.embedding_model,
        verify_checksums=True,
    )
    log.info(
        "api.startup.faiss_loaded",
        count=faiss_index.count,
        manifest_verified=faiss_index.manifest is not None,
    )
    if faiss_index.manifest is None:
        log.warning("api.startup.faiss_manifest_missing", detail="legacy index; model and integrity unverified")

    # 2) BM25 corpus from SQLite snapshot — cheap (≤1k docs in ~10ms).
    # 中文：2）从 SQLite 快照构建 BM25 语料 —— 代价很低（≤1000 篇文档约 10ms）。
    conn = connect(settings.sqlite_path)
    try:
        bm25_corpus = BM25Corpus.from_db(conn)
        log.info("api.startup.bm25_loaded", count=bm25_corpus.count)
    finally:
        conn.close()

    _log_course_id_mismatch(log, faiss_index, bm25_corpus)

    # 3) Embedder + (optional) reranker — backend-dispatched.
    # 中文：3）嵌入器 +（可选）reranker —— 按后端分发构建。
    embedder, reranker = _build_inference_stack(log)

    app.state.embedder = embedder
    app.state.faiss_index = faiss_index
    app.state.bm25_corpus = bm25_corpus
    app.state.reranker = reranker
    app.state.ready = True
    log.info("api.startup.ready")

    # 4) query_log retention (batch T, P3): once now, then daily; off unless QUERY_LOG_RETENTION_DAYS is set.
    # 中文：4）query_log 到期清理（T 批，P3）：现在跑一次，之后每天一次；没设 QUERY_LOG_RETENTION_DAYS 就不跑。
    from api import query_log_retention_task  # noqa: PLC0415

    stop_retention = query_log_retention_task.start(
        connect=connect, db_path=settings.sqlite_path, secret=settings.session_secret,
        days=settings.query_log_retention_days, log=log,
    )

    try:
        yield
    finally:
        stop_retention()
        log.info("api.shutdown")


def _log_course_id_mismatch(log: Any, index: FaissIndex, corpus: BM25Corpus) -> None:
    # BM25 already read every indexed course from SQLite. Compare once, off the /ready path.
    # 中文:BM25 已从 SQLite 读出所有 indexed 课程。只在启动时比一次。/ready 不参与。
    index_ids = getattr(index, "course_ids", None)
    if not index_ids:
        return
    db_ids = corpus.course_ids
    index_only, db_only = index_ids - db_ids, db_ids - index_ids
    if index_only or db_only:
        log.error(
            "api.startup.course_id_mismatch",
            index_only=len(index_only),
            db_only=len(db_only),
            index_only_sample=sorted(index_only)[:3],
            db_only_sample=sorted(db_only)[:3],
        )


def _build_inference_stack(log: Any) -> tuple[Any, Any]:
    """Construct (embedder, reranker) per settings.inference_backend.

    按 settings.inference_backend 构建 (embedder, reranker)。

    Returns (embedder, reranker | None). Both are warmed once (a dummy
    encode/score call) so the first user request doesn't pay the JIT/load
    cost. PyTorch path is the established 70s cold-start; ONNX path is
    typically faster but TRT EP first-build is one-off ~30-60s.

    返回 (embedder, reranker | None)。两者都会预热一次（跑一次假的
    encode/score 调用），这样第一个真实用户请求就不用承担 JIT/加载开销。
    PyTorch 路径是已知的 70 秒冷启动；ONNX 路径通常更快，但 TRT EP 首次
    构建有一次性的约 30-60 秒开销。
    """
    if settings.inference_backend == "onnx":
        return _build_onnx_stack(log)
    if settings.inference_backend == "openvino":
        return _build_openvino_stack(log)
    return _build_pytorch_stack(log)


def _build_pytorch_stack(log: Any) -> tuple[Any, Any]:
    """PyTorch inference path. Optionally wraps both models with
    torch.compile (Week 9 Day 2) when settings.enable_torch_compile
    is set. Compilation cost (~5-30s extra cold start) is paid in the
    lifespan warmup loop below.

    PyTorch 推理路径。当 settings.enable_torch_compile 打开时，可选择用
    torch.compile 包一层两个模型（Week 9 Day 2）。编译开销（额外约
    5-30 秒冷启动）在下面的 lifespan 预热循环里付掉。
    """
    compile_mode = (
        settings.torch_compile_mode if settings.enable_torch_compile else None
    )

    embedder = BGEM3Embedder(
        model_name=settings.embedding_model,
        device=settings.embedding_device,
        compile_mode=compile_mode,
    )
    # Two warmup encodes when compiling: first triggers the JIT, second
    # exercises the compiled path so subsequent /search requests are fast.
    # 中文：开启编译时做两次预热 encode：第一次触发 JIT，第二次跑一遍已编译
    # 路径，这样后续 /search 请求才会是快的。
    embedder.encode(["warmup"])
    if compile_mode:
        embedder.encode(["warmup pass two"])
    log.info(
        "api.startup.embedder_warm",
        backend="pytorch",
        torch_compile=compile_mode or "off",
    )

    if not settings.enable_reranker:
        log.info("api.startup.reranker_disabled", backend="pytorch")
        return embedder, None

    reranker = CrossEncoderReranker(compile_mode=compile_mode)
    reranker.score("warmup", ["warmup"])
    if compile_mode:
        reranker.score("warmup", ["warmup pass two"])
    log.info(
        "api.startup.reranker_warm",
        backend="pytorch",
        torch_compile=compile_mode or "off",
    )
    return embedder, reranker


def _build_onnx_stack(log: Any) -> tuple[Any, Any]:
    """ONNX Runtime backend — requires `uv sync --extra onnx` + exported models.

    ONNX Runtime 后端 —— 需要先 `uv sync --extra onnx` 并导出好模型。

    Fails loudly (RuntimeError) if ONNX_MODEL_DIR is unset or models missing —
    silently falling back to PyTorch would mask a config error and ship the
    slow path to production.

    若 ONNX_MODEL_DIR 未设置或模型缺失，直接大声报错（RuntimeError）——
    悄悄退回 PyTorch 会掩盖配置错误，还会把慢速路径带上生产环境。
    """
    from pathlib import Path  # noqa: PLC0415

    from rag.onnx_backend import (  # noqa: PLC0415
        OnnxEmbedder,
        OnnxReranker,
        default_providers,
    )

    if not settings.onnx_model_dir:
        raise RuntimeError(
            "INFERENCE_BACKEND=onnx but ONNX_MODEL_DIR not set. "
            "Run `uv run python scripts/export_models_onnx.py` and set "
            "ONNX_MODEL_DIR=<output path> in .env. "
            "See docs/tensorrt_runbook.md."
        )

    onnx_dir = Path(settings.onnx_model_dir).expanduser()
    embedder_path = onnx_dir / "embedder" / "model.onnx"
    reranker_path = onnx_dir / "reranker" / "model.onnx"

    if not embedder_path.exists():
        raise RuntimeError(
            f"ONNX embedder not found at {embedder_path}. "
            "Run `uv run python scripts/export_models_onnx.py` first."
        )

    providers = (
        default_providers()
        if settings.onnx_providers == "auto"
        else [p.strip() for p in settings.onnx_providers.split(",") if p.strip()]
    )
    log.info("api.startup.onnx_providers", providers=providers)

    embedder = OnnxEmbedder.from_path(
        str(embedder_path),
        tokenizer_id=settings.embedding_model,
        providers=providers,
    )
    embedder.encode(["warmup"])
    log.info("api.startup.embedder_warm", backend="onnx")

    if not settings.enable_reranker:
        log.info("api.startup.reranker_disabled", backend="onnx")
        return embedder, None

    if not reranker_path.exists():
        raise RuntimeError(
            f"ONNX reranker not found at {reranker_path}. "
            "Either run the exporter again or set ENABLE_RERANKER=false."
        )

    reranker = OnnxReranker.from_path(
        str(reranker_path),
        providers=providers,
    )
    reranker.score("warmup", ["warmup"])
    log.info("api.startup.reranker_warm", backend="onnx")
    return embedder, reranker


def _build_openvino_stack(log: Any) -> tuple[Any, Any]:
    """OpenVINO IR backend via optimum-intel — Intel iGPU friendly path.

    经 optimum-intel 的 OpenVINO IR 后端 —— 对 Intel 核显友好的路径。

    Loads models exported by `scripts/export_openvino.py` (`optimum-cli
    export openvino`) and runs them through `OVModelForFeatureExtraction`
    / `OVModelForSequenceClassification`. Targets Intel iGPU by default
    (Iris Xe on NAS); override via OPENVINO_DEVICE env var.

    加载由 `scripts/export_openvino.py`(`optimum-cli export openvino`)
    导出的模型，通过 `OVModelForFeatureExtraction` /
    `OVModelForSequenceClassification` 运行。默认目标是 Intel 核显（NAS
    上的 Iris Xe）；可通过 OPENVINO_DEVICE 环境变量覆盖。

    Why a separate backend from ONNX:
      bge-m3's ONNX export has u8 GatherND that Intel GPU plugin can't
      compile (`No layout format available`). The optimum-intel direct
      export uses int64 indices and compiles cleanly. See
      rag/openvino_backend.py docstring + ravi9's BGE recipe gist.

    为什么要单独做一个后端而不是复用 ONNX：
      bge-m3 的 ONNX 导出里有 u8 类型的 GatherND，Intel GPU 插件编译不了
      (报 `No layout format available`)。optimum-intel 的直接导出用的是
      int64 索引，能干净地编译通过。详见 rag/openvino_backend.py 的
      docstring 以及 ravi9 的 BGE 配方 gist。
    """
    from pathlib import Path  # noqa: PLC0415

    from rag.openvino_backend import OvEmbedder, OvReranker  # noqa: PLC0415

    if not settings.openvino_model_dir:
        raise RuntimeError(
            "INFERENCE_BACKEND=openvino but OPENVINO_MODEL_DIR not set. "
            "Run `uv run python scripts/export_openvino.py` and set "
            "OPENVINO_MODEL_DIR=<output path> in .env."
        )

    ov_dir = Path(settings.openvino_model_dir).expanduser()
    embedder_dir = ov_dir / "embedder"
    reranker_dir = ov_dir / "reranker"

    if not (embedder_dir / "openvino_model.xml").exists():
        raise RuntimeError(
            f"OpenVINO embedder IR not found at {embedder_dir}/openvino_model.xml. "
            "Run `uv run python scripts/export_openvino.py` first."
        )

    log.info(
        "api.startup.openvino_config",
        device=settings.openvino_device,
        cache_dir=settings.openvino_cache_dir or "(none)",
    )

    embedder = OvEmbedder.from_path(
        str(embedder_dir),
        tokenizer_id=settings.embedding_model,
        device=settings.openvino_device,
        cache_dir=settings.openvino_cache_dir,
    )
    embedder.encode(["warmup"])
    log.info("api.startup.embedder_warm", backend="openvino", device=settings.openvino_device)

    if not settings.enable_reranker:
        log.info("api.startup.reranker_disabled", backend="openvino")
        return embedder, None

    if not (reranker_dir / "openvino_model.xml").exists():
        raise RuntimeError(
            f"OpenVINO reranker IR not found at {reranker_dir}/openvino_model.xml. "
            "Either run the exporter again or set ENABLE_RERANKER=false."
        )

    reranker = OvReranker.from_path(
        str(reranker_dir),
        device=settings.openvino_device,
        cache_dir=settings.openvino_cache_dir,
        max_length=settings.reranker_max_length,
    )
    reranker.score("warmup", ["warmup"])
    log.info("api.startup.reranker_warm", backend="openvino", device=settings.openvino_device)
    return embedder, reranker


@asynccontextmanager
async def _worker_timeout(deadline):
    # Let a synchronous worker return before FastAPI closes its dependencies (including its connection).
    # 中文：让同步工作线程先返回，FastAPI 再关闭它用的依赖和数据库连接。
    with anyio.CancelScope(deadline=deadline):
        yield


def create_app(*, run_startup: bool = True, admission_guard: AdmissionGuard | None = None) -> FastAPI:
    """Build the FastAPI app. `run_startup=False` skips lifespan for tests
    that populate app.state with fakes.
    构建 FastAPI 应用。`run_startup=False` 会跳过 lifespan，供那些手动往
    app.state 填充假对象的测试使用。"""
    app = FastAPI(
        title="NEU-Compass API",
        version="0.1.0",
        description="Course RAG + Co-op API. Internal MVP — not commercial.",
        lifespan=lifespan if run_startup else None,
        # R2a: a JSON body needs a JSON Content-Type, which another origin can only send after a CORS preflight. This is
        # the first barrier against cross-site writes that ride on the session cookie; api/csrf.py is the second. It is
        # FastAPI's default, written out so that no upgrade or edit turns it off unnoticed (A25 L2).
        # 中文：R2a：JSON 请求体要有 JSON 的 Content-Type，别的来源要发它得先过 CORS 预检。这是挡借会话 cookie 的跨站
        # 写请求的第一道，api/csrf.py 是第二道。FastAPI 默认就是这样，这里明写出来，免得升级或改动时悄悄关掉。
        strict_content_type=True,
    )

    app.state.exchange_slots = asyncio.Semaphore(4)
    if admission_guard is None and settings.request_guard_enabled:
        guest = user = None
        if settings.request_guard_guest_capacity is not None:
            guest = AdmissionPolicy(settings.request_guard_guest_capacity,
                                    settings.request_guard_guest_refill_per_second,
                                    settings.request_guard_guest_max_inflight)
        if settings.request_guard_user_capacity is not None:
            user = AdmissionPolicy(settings.request_guard_user_capacity,
                                   settings.request_guard_user_refill_per_second,
                                   settings.request_guard_user_max_inflight)
        admission_guard = AdmissionGuard(AdmissionPolicy(
            capacity=settings.request_guard_capacity,
            refill_per_second=settings.request_guard_refill_per_second,
            max_inflight=settings.request_guard_max_inflight,
        ), guest_policy=guest, user_policy=user)
    app.state.admission_guard = admission_guard
    if admission_guard is not None:
        app.add_middleware(AdmissionMiddleware, guard=admission_guard,
                           identify=quota_user if admission_guard.split else None,
                           max_seconds=settings.request_guard_max_seconds, timeout_at=_worker_timeout,
                           logger=structlog.get_logger("neu_compass.admission"))
    # Quota denials can depend on the session just as much as a successful answer.
    # 中文：按身份拒绝的响应和正常回答一样都不能进共享缓存。
    app.add_middleware(PrivateCacheMiddleware)
    # R2a: a write that carries the session cookie must come from WEB_ORIGINS. Outside the guard, so a refused request
    # takes no place. 中文：带会话 cookie 的写请求必须来自 WEB_ORIGINS；放在门禁外面，被拒的请求不占名额。
    app.add_middleware(CsrfMiddleware, origins=tuple(settings.web_origins))
    # A body that is too large is refused before any code reads it, and takes no place in the guard.
    # 中文：太大的请求体，在任何代码去读以前就拒收，也不占门禁的名额。
    app.add_middleware(BodyLimitMiddleware)
    # Access logging wraps all of these so refused requests also get x-request-id.
    # 中文：日志包住它们，拒绝响应也有既有 request-id；不新增 query_log。
    app.add_middleware(RequestLogMiddleware)
    if settings.web_origins:
        # R2a, outermost: the guard's 429/503, the CSRF 403 and the logging's last-resort 500 all carry CORS headers,
        # so the web front end can read them. Without WEB_ORIGINS there is no CORS at all, as before.
        # 中文：R2a，放在最外层：门禁的 429/503、跨站防护的 403、日志兜底的 500 都带 CORS 头，新前端读得到。
        # 没设 WEB_ORIGINS 就完全不加 CORS，和以前一样。
        app.add_middleware(CORSMiddleware, allow_origins=list(settings.web_origins), allow_credentials=True,
                           allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Content-Type", MARKER_HEADER],
                           expose_headers=["x-request-id", "Retry-After"], max_age=600)
    register_exception_handlers(app)

    app.include_router(health.router)
    app.include_router(search.router)
    app.include_router(course.router)
    app.include_router(coop.router)
    app.include_router(chat.router)
    app.include_router(feedback.router)
    app.include_router(auth.router)
    app.include_router(program.router)
    app.include_router(resolve.router)
    app.include_router(public.router)

    return app


# Module-level instance for `uvicorn api.main:app` runs.
# 中文：模块级实例，供 `uvicorn api.main:app` 这种启动方式使用。
app = create_app()


__all__ = ["app", "create_app", "lifespan"]
