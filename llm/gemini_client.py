"""Gemini client wrapper (google.genai SDK).

Migrated from `google.generativeai` (deprecated) per PLAN v2.3 §3.5.

从 `google.generativeai`(已废弃)迁移而来,依据 PLAN v2.3 §3.5。

Schema-stripping is still required:
The new SDK has its own bug — when you pass a Pydantic class as
`response_schema`, the SDK serializes it to a protobuf payload that
includes `additional_properties` (snake_case), and Gemini's API rejects
that field with INVALID_ARGUMENT. We sidestep this by going through a
dict path: `pydantic_to_gemini_schema(model)` returns a stripped dict
that the SDK ships verbatim (no re-serialization), so we control the
exact wire format. The strip list is the same as for the old SDK
(both surfaces reject OpenAPI-3-incompatible JSON-Schema-2020 keywords),
which is why the helper survives the migration.

仍然需要做 schema 剥离:
新 SDK 有自己的 bug —— 当你把一个 Pydantic 类作为 `response_schema`
传入时,SDK 会把它序列化成一个包含 `additional_properties`(下划线
命名)的 protobuf payload,而 Gemini 的 API 会以 INVALID_ARGUMENT 拒绝
这个字段。我们绕开这个问题的方式是走一条 dict 路径:
`pydantic_to_gemini_schema(model)` 返回一个剥离过的 dict,SDK 会原样
发送(不再重新序列化),这样我们就能完全掌控实际发出的格式。剥离
列表与旧 SDK 用的相同(新旧两个接口都会拒绝与 OpenAPI-3 不兼容的
JSON-Schema-2020 关键字),这正是这个辅助函数能在迁移后继续存活的
原因。

Design choice: generate_structured() accepts an explicit `client` parameter
so tests can pass a fake without monkey-patching globals. The default factory
_build_default_client() reads settings.gemini_api_key.

The model is not fixed: a call that names no `model_name` uses settings.gemini_model
(setting GEMINI_MODEL), read when the call is made; its default is DEFAULT_MODEL.
The chat answer (generate_text_stream) has settings of its own: gemini_answer_model
and gemini_answer_thinking.

设计选择:generate_structured() 接受一个显式的 `client` 参数,这样测试
可以直接传入一个假实现,而不需要 monkey-patch 全局对象。默认的工厂
函数 _build_default_client() 读取 settings.gemini_api_key。

模型不是写死的:没给 `model_name` 的调用用 settings.gemini_model(环境变量
GEMINI_MODEL),在调用时读取;它的默认值就是 DEFAULT_MODEL。聊天回答
(generate_text_stream)另有自己的设置:gemini_answer_model 和
gemini_answer_thinking。

Cost discipline (PLAN §8 budget): caller is responsible for managing prompt
length + retries. This wrapper does NOT auto-retry on quota errors — Gemini
quota retries cost real money. Caller logs + decides.

成本纪律(PLAN §8 预算):调用方负责管理 prompt 长度和重试。这个包装类
不会在配额错误上自动重试 —— Gemini 的配额重试是真金白银的开销。由
调用方记录日志并自行决定。
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterator
from functools import lru_cache
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

# The model a call falls back to when settings.gemini_model is at its default; the setting (GEMINI_MODEL) can
# name another. 中文：调用没给模型、且 settings.gemini_model 还是默认值时用的模型；这个设置（GEMINI_MODEL）
# 可以换成别的。
DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_TEMPERATURE = 0.2  # low for extraction; high for creative tasks
# 中文:提取任务用低温;创造性任务用高温。
# Gemini 3.5 and later ignore a temperature from 0 to 2, without a warning, so today it changes nothing. It counts again
# if a setting names an older model, and Google says a future model may refuse it. 中文:Gemini 3.5 起的模型不理会 0 到 2
# 之间的温度,也不提醒,所以现在它不起作用;设置换成更早的模型时才又算数。谷歌说以后的模型可能一给就报错。
DEFAULT_MAX_OUTPUT_TOKENS = 16384  # Week 7 §3.2: 8192 truncated CS 5800 mid-JSON
# 中文:第 7 周 §3.2:8192 曾把 CS 5800 截断在 JSON 中间。


class GeminiError(Exception):
    """Wrapped error from Gemini API call or response parsing.

    The message keeps upstream text (exception text, response excerpts) for operators running
    scripts. Anything shown to clients or written to the API log uses `kind` and
    error_log_fields() instead: that text can carry URLs, request or response bodies.

    中文:包装 Gemini API 调用或响应解析过程中的错误。
    消息里保留上游文字(异常原文、响应片段),供跑脚本的人排查。发给客户端或写进 API 日志的
    只用 `kind` 和 error_log_fields():那段文字可能带着网址、请求或响应正文。
    """

    def __init__(
        self, message: str, *, kind: str = "error", finish_reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.finish_reason = finish_reason


# A status name such as RESOURCE_EXHAUSTED. google.genai puts the HTTP reason phrase ("Bad Gateway")
# in the same attribute when the body is not JSON; that one is not logged.
# 中文:RESOURCE_EXHAUSTED 这样的状态名。响应体不是 JSON 时,google.genai 会在同一个属性里放
# HTTP 原因短语("Bad Gateway"),那种不记。
_UPSTREAM_REASON = re.compile(r"[A-Z_]{1,40}")


def _attr(obj: Any, name: str) -> Any:
    """getattr that never raises: a property on a third-party error object can fail by itself.

    中文:永不抛异常的 getattr:第三方错误对象上的属性本身就可能出错。
    """
    try:
        return getattr(obj, name, None)
    except Exception:  # noqa: BLE001
        return None


def _status_code(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def error_log_fields(exc: BaseException) -> dict[str, Any]:
    """Facts about a failure that are safe to log: the exception types, the GeminiError kind, and
    the upstream HTTP status and status name. Never the message. Never raises either: it runs inside
    except blocks, where a second error would cut the chat stream off.

    中文:可以安全写进日志的失败信息:异常类型、GeminiError 的 kind、上游 HTTP 状态码和状态名。
    从不包含消息原文;也从不抛异常:它在 except 块里运行,再出一个错会把聊天流截断。
    """
    fields: dict[str, Any] = {"exc_type": type(exc).__name__}
    if isinstance(exc, GeminiError):
        kind = _attr(exc, "kind")
        fields["error_kind"] = kind if isinstance(kind, str) else "error"
        finish = _attr(exc, "finish_reason")
        if isinstance(finish, str) and _UPSTREAM_REASON.fullmatch(finish):
            fields["finish_reason"] = finish
    cause = exc.__cause__
    if cause is not None:
        fields["cause_type"] = type(cause).__name__
        # google.genai's APIError keeps the HTTP status in .code and its name in .status; httpx
        # errors keep the status on .response.
        # 中文:google.genai 的 APIError 把 HTTP 状态码放在 .code、状态名放在 .status;httpx 的
        # 错误把状态码放在 .response 上。
        status = _status_code(_attr(cause, "code"))
        if status is None:
            status = _status_code(_attr(_attr(cause, "response"), "status_code"))
        if status is not None:
            fields["upstream_status"] = status
        reason = _attr(cause, "status")
        if isinstance(reason, str) and _UPSTREAM_REASON.fullmatch(reason):
            fields["upstream_reason"] = reason
    return fields


class _ModelsLike(Protocol):
    """Subset of google.genai client.models we need.

    中文:我们需要用到的 google.genai client.models 子集。
    """

    def generate_content(
        self,
        *,
        model: str,
        contents: Any,
        config: Any | None = ...,
    ) -> Any: ...

    def generate_content_stream(
        self,
        *,
        model: str,
        contents: Any,
        config: Any | None = ...,
    ) -> Any: ...


class _ClientLike(Protocol):
    models: _ModelsLike


# Hard ceiling on any single Gemini HTTP round-trip (milliseconds — the SDK's
# HttpOptions unit). Without it a hung call holds the request slot forever;
# /chat streams stay well under this, and extraction calls that exceed it are
# better surfaced as GeminiError than waited on.
# 中文:对单次 Gemini HTTP 往返的硬性上限(单位毫秒 —— SDK 的 HttpOptions
# 用的单位)。没有它,一次卡住的调用会永远占着请求名额;/chat 的流式
# 输出远低于这个值,而超出它的抽取调用最好是被抛出 GeminiError,而不是
# 被一直等下去。
DEFAULT_HTTP_TIMEOUT_MS = 120_000


@lru_cache(maxsize=4)
def _build_client_with_timeout(timeout_ms: int) -> _ClientLike:
    """Lazy: import SDK + build Client on first use; one cached client per
    distinct timeout (the SDK sets timeout at client construction, not per
    call). maxsize=4 — in practice two values exist: the 120s default and
    the short rescue budget.

    中文:懒加载:首次使用时才 import SDK 并构建 Client;每个不同的
    timeout 值缓存一个 client(SDK 在构造 client 时设置超时,而不是
    按次调用设置)。maxsize=4 —— 实践中只会出现两个值:120 秒的默认值
    和 rescue 用的短预算。
    """
    from google import genai  # noqa: PLC0415
    from google.genai import types  # noqa: PLC0415

    from config import settings  # noqa: PLC0415

    return genai.Client(  # type: ignore[return-value]
        api_key=settings.gemini_api_key,
        http_options=types.HttpOptions(timeout=timeout_ms),
    )


def _build_default_client() -> _ClientLike:
    return _build_client_with_timeout(DEFAULT_HTTP_TIMEOUT_MS)


def _resolve_model_name(model_name: str | None) -> str:
    """Which model a call uses: the `model_name` the caller gave, otherwise settings.gemini_model read at call time
    (not at import), whose default is DEFAULT_MODEL. config is imported here, not at module level, so importing this
    module still needs no GEMINI_API_KEY.

    中文：一次调用用哪个模型：调用方给了 `model_name` 就用它，否则用 settings.gemini_model —— 在调用时读，不是
    import 时读，它的默认值就是 DEFAULT_MODEL。config 在这里 import，不在模块顶层，这样 import 本模块仍然不需要
    GEMINI_API_KEY。
    """
    if model_name is not None:
        return model_name
    from config import settings  # noqa: PLC0415

    return settings.gemini_model


# Schema keywords Gemini's Schema proto doesn't accept. Pydantic v2's
# model_json_schema() emits these for Field(min_length=...) / Field(pattern=...)
# / nested-model $refs / etc — passing them through trips
# `Unknown name "<key>": Cannot find field` from the API (or its protobuf layer).
# Both google.generativeai (old) and google.genai (new) reject the same set
# at the wire level, so the strip list survives the SDK migration.
# 中文:Gemini 的 Schema proto 不接受这些 schema 关键字。Pydantic v2 的
# model_json_schema() 会为 Field(min_length=...) / Field(pattern=...) /
# 嵌套模型的 $ref 等生成这些关键字 —— 直接透传会触发 API(或其 protobuf
# 层)报错 `Unknown name "<key>": Cannot find field`。google.generativeai
# (旧)和 google.genai(新)在协议层拒绝的是同一批关键字,所以这份剥离
# 列表能在 SDK 迁移后继续沿用。
_GEMINI_UNSUPPORTED_SCHEMA_KEYS = frozenset({
    "minLength", "maxLength", "pattern",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "additionalProperties", "propertyNames", "patternProperties",
    "uniqueItems", "contains", "minContains", "maxContains",
    "$schema", "$id", "title",  # title harmless but cleaner to drop at top level
    # 中文:title 本身无害,但在顶层丢弃更干净。
    "const", "default",  # Gemini Schema doesn't model these
    # 中文:Gemini 的 Schema 模型不支持这两个概念。
})


def _resolve_refs(node: Any, defs: dict[str, Any]) -> Any:
    """Inline Pydantic's $ref pointers using its $defs table.

    Pydantic v2 emits `{"$ref": "#/$defs/Name"}` for nested-model references.
    Gemini's Schema proto has no $ref concept; it requires fully-inlined trees.
    Cycles aren't expected for the schemas we send (Course / Alias / Coop are
    DAGs); we don't guard against them here.

    中文:用 $defs 表把 Pydantic 的 $ref 指针内联展开。
    Pydantic v2 为嵌套模型引用生成 `{"$ref": "#/$defs/Name"}`。Gemini 的
    Schema proto 没有 $ref 概念,要求完全内联的树。我们发送的 schema
    (Course / Alias / Coop 都是 DAG)预期不会出现环,这里没有做防护。
    """
    if isinstance(node, dict):
        if "$ref" in node and len(node) == 1:
            ref_name = node["$ref"].split("/")[-1]
            return _resolve_refs(defs.get(ref_name, {}), defs)
        return {k: _resolve_refs(v, defs) for k, v in node.items() if k != "$defs"}
    if isinstance(node, list):
        return [_resolve_refs(x, defs) for x in node]
    return node


def _strip_unsupported(node: Any, *, in_properties_map: bool = False) -> Any:
    """Drop schema keywords Gemini doesn't accept; collapse Pydantic-style
    union encodings into Gemini's `nullable` form.

    Three Pydantic patterns we normalize:
      - `Optional[T]` → `{anyOf: [{type:T}, {type:"null"}]}` → `{type:T, nullable:True}`
      - JSON-Schema-2020 nullable → `{type:["foo","null"]}` → `{type:"foo", nullable:True}`
      - Multiple non-null variants in `anyOf` → first one (lossy; our schemas
        don't actually use sum types beyond Optional, so this branch is
        defensive rather than load-bearing).

    Context-aware: when `in_properties_map=True`, dict keys are property
    NAMES (e.g. a Textbook model has a property literally called `title`),
    not schema keywords — so the keyword blacklist is suppressed at that
    level. Without this, stripping `title` as metadata also nuked the
    `title` data field, leaving `required: ["title"]` dangling and Gemini
    complaining `property is not defined`.

    After the per-node strip, we also prune `required` entries that no
    longer have a corresponding `properties` key (defense in depth).

    中文:丢弃 Gemini 不接受的 schema 关键字;把 Pydantic 风格的联合类型
    编码折叠成 Gemini 的 `nullable` 形式。
    我们规范化的三种 Pydantic 模式:
      - `Optional[T]` → `{anyOf: [{type:T}, {type:"null"}]}` →
        `{type:T, nullable:True}`
      - JSON-Schema-2020 的 nullable → `{type:["foo","null"]}` →
        `{type:"foo", nullable:True}`
      - `anyOf` 里有多个非 null 变体 → 取第一个(有损;我们的 schema
        除 Optional 外实际不用 sum type,所以这个分支是防御性的,而非
        承重的)。

    有上下文感知:当 `in_properties_map=True` 时,dict 的键是属性名
    (比如 Textbook 模型可能就有一个叫 `title` 的属性),而不是 schema
    关键字 —— 所以这一层会暂停关键字黑名单。没有这个判断,把 `title`
    当元数据剥离时也会连带干掉 `title` 这个数据字段,留下悬空的
    `required: ["title"]`,Gemini 会报错 `property is not defined`。

    对每个节点做完剥离后,我们还会修剪掉那些不再有对应 `properties`
    键的 `required` 条目(纵深防御)。
    """
    if isinstance(node, dict):
        # Collapse `anyOf` BEFORE generic recursion. Both old and new Gemini
        # Schema surfaces reject `anyOf` outright.
        # 中文:在通用递归之前先折叠 `anyOf`。新旧两个 Gemini Schema 接口
        # 都会直接拒绝 `anyOf`。
        if "anyOf" in node and not in_properties_map:
            variants = node["anyOf"]
            non_null = [
                v for v in variants
                if not (isinstance(v, dict) and v.get("type") == "null")
            ]
            has_null = len(non_null) < len(variants)
            if non_null:
                base = _strip_unsupported(non_null[0])
                if not isinstance(base, dict):
                    base = {"type": "string"}
                if has_null:
                    base["nullable"] = True
                if "description" in node and "description" not in base:
                    base["description"] = node["description"]
                return base
            return {"type": "string", "nullable": True}

        cleaned: dict[str, Any] = {}
        for k, v in node.items():
            # Inside a properties map, k is a property name — don't blacklist.
            # 中文:身处 properties 映射内部时,k 是属性名 —— 不做黑名单过滤。
            if not in_properties_map and k in _GEMINI_UNSUPPORTED_SCHEMA_KEYS:
                continue
            if not in_properties_map and k == "type" and isinstance(v, list):
                non_null_types = [t for t in v if t != "null"]
                cleaned["type"] = non_null_types[0] if non_null_types else "string"
                if "null" in v:
                    cleaned["nullable"] = True
                continue
            cleaned[k] = _strip_unsupported(
                v, in_properties_map=(k == "properties" and not in_properties_map),
            )

        # Prune dangling `required` entries (defense: should be moot now that
        # properties keys aren't blacklisted, but a Pydantic schema with
        # exclude_*-style trickery could still produce this gap).
        # 中文:修剪悬空的 `required` 条目(防御性的:既然属性名已经不再
        # 被拉黑,理论上不该再出现这个缺口,但用了 exclude_* 之类技巧的
        # Pydantic schema 仍可能产生这种情况)。
        if "required" in cleaned and "properties" in cleaned:
            valid = set(cleaned["properties"].keys())
            cleaned["required"] = [r for r in cleaned["required"] if r in valid]
            if not cleaned["required"]:
                del cleaned["required"]

        return cleaned
    if isinstance(node, list):
        return [_strip_unsupported(x) for x in node]
    return node


def pydantic_to_gemini_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Convert a Pydantic model class into a dict the Gemini SDK accepts as
    `response_schema`.

    Why not pass the Pydantic class directly: both old and new SDKs
    re-serialize Pydantic schemas in ways the API rejects (old SDK chokes
    on `minLength`/`pattern`/etc inside its Schema proto; new SDK emits
    `additional_properties` (snake_case) at the protobuf layer that the
    API rejects with INVALID_ARGUMENT). Going through a stripped dict
    bypasses both bugs.

    The returned dict still validates the LLM's reply via
    `schema.model_validate_json` downstream, so the constraints we strip
    here from the prompt schema are still enforced when we PARSE the response.

    中文:把一个 Pydantic 模型类转换成 Gemini SDK 能接受的 `response_schema`
    dict。
    为什么不直接传 Pydantic 类:新旧两个 SDK 都会以 API 拒绝的方式重新
    序列化 Pydantic schema(旧 SDK 在其 Schema proto 内部处理
    `minLength`/`pattern` 等时会出问题;新 SDK 会在 protobuf 层生成
    `additional_properties`(下划线命名),API 会以 INVALID_ARGUMENT
    拒绝)。走一个剥离过的 dict 能绕开这两个 bug。
    返回的 dict 不影响下游通过 `schema.model_validate_json` 校验 LLM 的
    回复 —— 我们在这里从 prompt schema 中剥离的约束,在我们解析响应时
    依然会被强制执行。
    """
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})
    inlined = _resolve_refs(raw, defs)
    return _strip_unsupported(inlined)


def _build_config(
    *,
    temperature: float,
    max_output_tokens: int,
    response_schema: dict[str, Any] | None = None,
    thinking_budget: int | None = None,
    thinking_level: str | None = None,
) -> Any:
    """Construct GenerateContentConfig with our defaults.

    When response_schema is set, also forces JSON mime so Gemini emits
    structured output validating the schema. Schema must be the
    pre-stripped dict (cf. pydantic_to_gemini_schema), not a Pydantic class.

    thinking_level: how much the model thinks before it writes ("minimal",
    "low", "medium" or "high"); more thinking takes longer and costs more.
    thinking_budget: the older way to say it, in tokens; Gemini 3.x still
    takes it. Mechanical tasks (batch extraction/expansion) set 0. One
    request may carry only one of the two. Neither keeps the model's own
    default: "minimal" on gemini-3.5-flash-lite, "medium" on
    gemini-3.8-flash.

    中文:用我们的默认值构造 GenerateContentConfig。
    设置了 response_schema 时,同时强制 JSON mime,让 Gemini 输出满足
    schema 校验的结构化结果。schema 必须是预先剥离过的 dict(参见
    pydantic_to_gemini_schema),而不是 Pydantic 类。
    thinking_level:模型动笔前想多少("minimal"、"low"、"medium"、
    "high");想得越多越慢、越贵。thinking_budget:按 token 数说的老写法,
    Gemini 3.x 仍然认,机械性任务(批量抽取/扩写)设为 0。一次请求只能带
    其中一个。都不给就按模型自己的默认:gemini-3.5-flash-lite 是
    "minimal",gemini-3.8-flash 是 "medium"。
    """
    from google.genai import types  # noqa: PLC0415

    kwargs: dict[str, Any] = {
        "temperature": temperature,
        "max_output_tokens": max_output_tokens,
    }
    if response_schema is not None:
        kwargs["response_mime_type"] = "application/json"
        kwargs["response_schema"] = response_schema
    if thinking_budget is not None:
        kwargs["thinking_config"] = types.ThinkingConfig(
            thinking_budget=thinking_budget
        )
    if thinking_level is not None:
        kwargs["thinking_config"] = types.ThinkingConfig(
            thinking_level=thinking_level
        )
    return types.GenerateContentConfig(**kwargs)


def generate_structured(
    prompt: str,
    *,
    schema: type[T],
    client: _ClientLike | None = None,
    model_name: str | None = None,
    temperature: float = DEFAULT_TEMPERATURE,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    thinking_budget: int | None = None,
) -> T:
    """Call Gemini, parse JSON response, validate against `schema`.

    Caller may inject `client` for testing. Otherwise uses cached default
    (lazy SDK import + config from settings.gemini_api_key). `model_name`
    names the model; left None it uses settings.gemini_model (GEMINI_MODEL).

    Raises GeminiError on:
      - API call failure (network / quota / auth)
      - Response not valid JSON
      - JSON not matching `schema`

    中文:调用 Gemini,解析 JSON 响应,并按 `schema` 校验。
    调用方可以注入 `client` 用于测试;否则使用缓存的默认值(懒加载 SDK
    + 来自 settings.gemini_api_key 的配置)。`model_name` 指定模型;不给
    就用 settings.gemini_model(GEMINI_MODEL)。
    以下情况会抛出 GeminiError:
      - API 调用失败(网络 / 配额 / 鉴权)
      - 响应不是合法 JSON
      - JSON 不满足 `schema`
    """
    if client is None:
        client = _build_default_client()

    response_schema = pydantic_to_gemini_schema(schema)
    config = _build_config(
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        response_schema=response_schema,
        thinking_budget=thinking_budget,
    )

    try:
        response = client.models.generate_content(
            model=_resolve_model_name(model_name),
            contents=prompt,
            config=config,
        )
    except Exception as e:
        raise GeminiError(f"Gemini API call failed: {type(e).__name__}: {e}", kind="call_failed") from e

    response_text = _extract_text(response)
    try:
        return schema.model_validate_json(response_text)
    except Exception as e:
        raise GeminiError(
            f"Response failed schema validation against {schema.__name__}: "
            f"{type(e).__name__}: {e}\nResponse text: {response_text[:500]}",
            kind="invalid_response",
        ) from e


def generate_text(
    prompt: str,
    *,
    client: _ClientLike | None = None,
    model_name: str | None = None,
    temperature: float = DEFAULT_TEMPERATURE,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    timeout_ms: int | None = None,
) -> str:
    """Plain text response (no JSON schema). Use for prompts that don't need
    structured output — e.g., quick summary or paraphrase tasks.

    model_name: the model to call; left None it uses settings.gemini_model
    (GEMINI_MODEL), read when the call is made.
    timeout_ms: per-call HTTP budget override. Latency-sensitive callers
    (the HyDE rescue sits INSIDE a /search request) must not inherit the
    120s default — a hung Gemini call would pin a threadpool worker and
    the user for two minutes.

    中文:返回纯文本响应(没有 JSON schema)。用于不需要结构化输出的
    prompt —— 比如快速摘要或改写任务。
    model_name:要调用的模型;不给就用 settings.gemini_model(GEMINI_MODEL),
    在调用时读取。
    timeout_ms:按次调用覆盖 HTTP 预算。对延迟敏感的调用方(HyDE 的
    rescue 就运行在一个 /search 请求内部)不能继承 120 秒的默认值 ——
    一次卡住的 Gemini 调用会把一个线程池 worker 和用户一起拖住两分钟。
    """
    if client is None:
        client = (
            _build_client_with_timeout(timeout_ms)
            if timeout_ms is not None
            else _build_default_client()
        )

    config = _build_config(
        temperature=temperature,
        max_output_tokens=max_output_tokens,
    )

    try:
        response = client.models.generate_content(
            model=_resolve_model_name(model_name),
            contents=prompt,
            config=config,
        )
    except Exception as e:
        raise GeminiError(f"Gemini API call failed: {type(e).__name__}: {e}", kind="call_failed") from e

    return _extract_text(response)


_MODEL_VERSION = re.compile(r"[A-Za-z0-9._/-]{1,100}")


def _note_model(chunk: Any, log_fields: dict[str, Any]) -> None:
    """Which model wrote the answer and how much it thought, when the response says so: Google can change the model
    behind a name. Never raises, and takes a plain version name only, so no text can reach the log this way.
    中文：回应里写了的话，记下是哪个型号写的、想了多少：谷歌可能换掉一个名字背后的模型。从不抛异常；只收像型号的字，别的
    文字进不了日志。"""
    version = _attr(chunk, "model_version")
    if isinstance(version, str) and _MODEL_VERSION.fullmatch(version):
        log_fields["model_version"] = version
    # Every chunk counts the answer so far, so the last one stands. 中文：每块的用量都是累计的，以最后一块为准。
    thinking = _attr(_attr(chunk, "usage_metadata"), "thoughts_token_count")
    if type(thinking) is int:
        log_fields["thinking_tokens"] = thinking


class AnswerStream(Iterator[str]):
    """An answer's text chunks; `log_fields` fills in as they are read (see _note_model). 中文：回答的文字片段；边读边把
    关于模型的几项填进 `log_fields`（见 _note_model）。"""

    def __init__(self, chunks: Iterator[str], log_fields: dict[str, Any]) -> None:
        self._chunks, self.log_fields = chunks, log_fields

    def __next__(self) -> str:
        return next(self._chunks)

    def close(self) -> None:  # `yield from` calls it when the reader goes away. 中文：读的人走了，`yield from` 会调它。
        self._chunks.close()


def generate_text_stream(
    prompt: str,
    *,
    client: _ClientLike | None = None,
    model_name: str | None = None,
    temperature: float = DEFAULT_TEMPERATURE,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
) -> AnswerStream:
    """Yield text chunks as Gemini produces them.

    Used by /chat to stream the answer token by token to the front end.
    `model_name` names the model; left None it uses the answer's own setting,
    settings.gemini_answer_model (GEMINI_ANSWER_MODEL). How much the model
    thinks first is settings.gemini_answer_thinking (GEMINI_ANSWER_THINKING),
    sent with every call. Both are read when the call is made.
    Caller must consume the iterator promptly — Gemini disconnects idle
    streams after a few seconds.

    GeminiError surfaces if the SDK raises during stream init OR if the
    response has no non-whitespace text (safety block, empty completion). Per-chunk
    errors mid-stream propagate as GeminiError too — the partial output up
    to that point is what the caller already received. The SDK sends the
    request only on the first iteration, so any failure before the first
    text has kind "stream_init_failed": from the call, or while iterating
    before any chunk carried text. "stream_interrupted" means some text had
    already been yielded. "incomplete_stream" means the SDK ended normally but the model
    did not finish its answer.

    中文:随 Gemini 产出逐块 yield 文本。
    供 /chat 把回答逐 token 流式送给前端。
    `model_name` 指定模型;不给就用回答自己的设置
    settings.gemini_answer_model(GEMINI_ANSWER_MODEL)。模型先想多少由
    settings.gemini_answer_thinking(GEMINI_ANSWER_THINKING)定,每次调用都发。
    两个都在调用时读取。
    调用方必须及时消费这个迭代器 —— Gemini 会在闲置几秒后断开流。
    如果 SDK 在流初始化时抛错,或响应从未产出非空白文本(安全拦截、空
    completion),都会抛出 GeminiError。流中途逐块出现的错误也会作为
    GeminiError 向外传播 —— 调用方在那之前已经收到的部分输出不受影响。
    SDK 要到第一次迭代才发请求,所以在第一段文字之前的任何失败,kind 都是
    "stream_init_failed":来自调用,或在还没有 chunk 带文字时的迭代中。
    "stream_interrupted" 表示已经 yield 过一些文字。"incomplete_stream" 表示 SDK 正常结束迭代,
    但模型没有答完。
    """
    log_fields: dict[str, Any] = {}
    chunks = _text_chunks(prompt, client, model_name, temperature, max_output_tokens, log_fields)
    return AnswerStream(chunks, log_fields)


def _text_chunks(prompt: str, client: _ClientLike | None, model_name: str | None, temperature: float,
                 max_output_tokens: int, log_fields: dict[str, Any]) -> Iterator[str]:
    from google.genai.types import FinishReason

    from config import settings  # noqa: PLC0415

    if client is None:
        client = _build_default_client()

    config = _build_config(
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        thinking_level=settings.gemini_answer_thinking,
    )

    try:
        stream = client.models.generate_content_stream(
            model=model_name if model_name is not None else settings.gemini_answer_model,
            contents=prompt,
            config=config,
        )
    except Exception as e:
        raise GeminiError(
            f"Gemini stream init failed: {type(e).__name__}: {e}", kind="stream_init_failed"
        ) from e

    saw_any_text = False
    saw_nonblank = False
    finish_reason = None
    try:
        for chunk in stream:
            _note_model(chunk, log_fields)
            text = getattr(chunk, "text", None)
            # .text uses candidate zero. None means still generating. A later chunk can
            # carry the reason with or without text, followed by usage alone.
            # 中文:.text 取首个候选。None 表示仍在生成。后续块可能只报原因,也可能同时
            # 带字,之后还可能有只报用量的块。
            candidates = _attr(chunk, "candidates")
            if isinstance(candidates, list) and candidates:
                with contextlib.suppress(Exception):
                    reason = candidates[0].finish_reason
                    if reason is None and text and finish_reason is None:
                        finish_reason = "MISSING_FINISH_REASON"
                    elif isinstance(reason, str) and reason:
                        # The SDK also creates enum values for unknown strings. Never log them.
                        # 中文:SDK 也会把未知字符串转成枚举。不能把它们写进日志。
                        known = FinishReason.__members__.get(reason)
                        finish_reason = known.name if known else "FINISH_REASON_UNSPECIFIED"
            if text:
                # Forward whitespace immediately. Only at EOF can we tell if it was all we got.
                # 中文:空白也立即发出。直到流结束才能确定是否只有空白。
                saw_any_text = True
                text = str(text)
                saw_nonblank = saw_nonblank or not text.isspace()
                yield text
    except Exception as e:
        # A reader who went away ends in the `finally` below. 中文：读的人走了，直接到下面的 finally。
        if saw_any_text:
            raise GeminiError(
                f"Gemini stream interrupted: {type(e).__name__}: {e}", kind="stream_interrupted"
            ) from e
        raise GeminiError(
            f"Gemini stream init failed: {type(e).__name__}: {e}", kind="stream_init_failed"
        ) from e
    finally:
        # A plain iterator has no close, and one that fails must not spoil an answer already given.
        # 中文：普通迭代器没有 close；关的时候出错，也不能弄坏已经给出去的回答。
        with contextlib.suppress(Exception):
            stream.close()

    if not saw_nonblank:
        raise GeminiError(
            "Gemini stream produced no text chunks (safety block or empty completion)",
            kind="empty_stream",
            finish_reason=finish_reason,
        )
    if finish_reason not in (None, "STOP", "FINISH_REASON_UNSPECIFIED"):
        raise GeminiError(
            "Gemini did not finish the answer",
            kind="incomplete_stream",
            finish_reason=finish_reason,
        )


def _extract_text(response: Any) -> str:
    """Pull the text out of a Gemini response. response.text is a property
    that auto-concatenates parts; falls back to candidates path if empty.

    中文:从 Gemini 响应中取出文本。response.text 是一个会自动拼接各
    part 的属性;为空时回退到 candidates 路径。
    """
    text = getattr(response, "text", None)
    if text:
        return str(text)

    # Fallback: dig through candidates path (defensive — covers safety-blocked
    # responses where .text returns None but parts may still have content).
    # 中文:回退方案:深入 candidates 路径查找(防御性的 —— 覆盖被安全
    # 拦截的响应:.text 返回 None,但 parts 里可能仍有内容)。
    candidates = getattr(response, "candidates", None) or []
    for candidate in candidates:
        parts = getattr(getattr(candidate, "content", None), "parts", None) or []
        for part in parts:
            part_text = getattr(part, "text", None)
            if part_text:
                return str(part_text)

    raise GeminiError(
        "Gemini response had no text content. "
        f"Possible safety block or empty completion. Response: {response!r}",
        kind="empty_response",
    )


__all__ = [
    "DEFAULT_MAX_OUTPUT_TOKENS",
    "DEFAULT_MODEL",
    "DEFAULT_TEMPERATURE",
    "GeminiError",
    "error_log_fields",
    "generate_structured",
    "generate_text",
    "generate_text_stream",
    "pydantic_to_gemini_schema",
]
