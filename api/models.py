"""API transport models — request/response shapes.

API 传输模型 —— 请求/响应形状。

Kept distinct from schemas/* (the domain layer). The API models control
the public contract for user input and course details.

与 schemas/*（领域层）保持区分。用户输入和课程详情的对外契约由 API 模型控制。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    StringConstraints,
    field_serializer,
    field_validator,
    model_validator,
)

from schemas.answer_evidence import CourseAnswerEvidence, PlanContext
from schemas.coop import Industry
from schemas.class_schedule import CourseScheduleOut
from schemas.course import Course, InstructorContact
from schemas.course_program_context import CoursePlacement
from schemas.course_requisite_document import CourseRequisiteListing
from schemas.plan_selection import PlanSelection


# === /search ===


class ScopeChoice(BaseModel):
    """One click, replayed in order. 中文：原问下按次序重放的一次选择。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=180)
    plan: PlanSelection | None = None


class ScopeCandidate(ScopeChoice):
    type: Literal["program", "department", "plan", "other"]
    label: str = Field(min_length=1, max_length=300)


class ScopeConfirmation(BaseModel):
    status_code: Literal[409]
    error_type: Literal["conflict"]
    reason: Literal["program_conflict", "program_ambiguous"]
    detail: str
    result: Literal["needs_confirmation"]
    lang: Literal["zh", "en"]
    candidates: list[ScopeCandidate] = Field(min_length=2, max_length=3)


class PlanRefusal(BaseModel):
    status_code: Literal[409]
    error_type: Literal["conflict"]
    reason: Literal["plan_missing", "plan_stale", "plan_draft", "plan_unusable", "plan_unavailable"]
    detail: str


class ScopeConflict(RootModel[ScopeConfirmation | PlanRefusal]):
    """Shared 409 schema, without a wrapper on the wire. 中文：共用 409 模型，不增加外层字段。"""


SCOPE_CONFLICT_RESPONSE = {
    "model": ScopeConflict,
    "description": "Confirm this question's scope or resolve an invalid page plan (reason).",
}


class ScopeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    program_id: str | None = Field(default=None, min_length=1, max_length=64)
    plan: PlanSelection | None = None
    scope_choices: list[ScopeChoice] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def plan_family_matches(self):
        if self.plan is not None and self.program_id != self.plan.program_id:
            raise ValueError("A plan requires its matching program_id")
        return self


class ScopeInfo(BaseModel):
    """Effective scope for this question only. 中文：仅供本次回答使用，不写回页面。"""

    action: Literal["filter", "plan", "no_plan"]
    program_id: str | None = None
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    missing_plan_for: str | None = None
    course_focus: list[str] = Field(default_factory=list)
    omitted: int = Field(default=0, ge=0)
    legacy_seed: bool = False


# Like query, constrained strings reject lone surrogates during body validation.
# 中文：和 query 一样，带长度约束的字符串在请求体验证时就会拒绝孤立代理字符。
TermFilter = Annotated[str, Field(max_length=64)]
DeliveryModeFilter = Annotated[str, Field(max_length=32)]
ProfessorFilter = Annotated[str, Field(max_length=128)]


class SearchRequest(ScopeRequest):
    """Search query body. Filters are optional; all combine with AND.
    搜索请求体。过滤条件均为可选，多个条件之间以 AND 组合。"""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=500)
    k: int = Field(default=10, ge=1, le=50)
    term: TermFilter | None = None
    credits: int | None = Field(default=None, ge=0, le=12)
    delivery_mode: DeliveryModeFilter | None = None  # Checked against DeliveryMode in the route. 中文：路由检查枚举。
    professor: ProfessorFilter | None = None


class SearchHitOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    course_id: str
    primary_code: str
    primary_name: str
    score: float
    matched_via: Literal["alias", "hybrid", "program", "department"]


class SearchPlanContext(PlanContext):
    # Search accepts 50 results. Keep the chat prompt's 20-course budget intact.
    # 中文：搜索可取 50 门课，聊天的 20 门课上限保持不变。
    placements: dict[str, list[CoursePlacement]] = Field(max_length=50)
    placements_omitted: dict[str, int] = Field(max_length=50)


class SearchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    k: int
    matched_via: Literal["alias", "hybrid", "program", "department", "empty", "rejected"]
    results: list[SearchHitOut]
    latency_ms: float
    rejection_reason: str | None = None
    scope: ScopeInfo | None = None
    notices: list[str] = Field(default_factory=list)
    plan_context: SearchPlanContext | None = None


# === /course/{id} ===


class CourseProgramEdgeOut(BaseModel):
    """How a course fits into one seeded program (Layer 3 ontology).
    一门课程如何嵌入某个预置培养方案（Layer 3 本体）。"""

    model_config = ConfigDict(extra="forbid")

    program_id: str
    program_name: str
    requirement_type: str
    semester_recommended: int | None = None


class CoursePrereqOut(BaseModel):
    """A prerequisite edge with the prereq's display fields resolved.
    code/name are None when the prereq course isn't in the catalog
    (dangling seed edge) — the UI then shows the raw course_id.
    一条先修边，先修课程的显示字段已解析。当先修课程不在目录中时
    （悬空的种子边），code/name 为 None —— 此时 UI 会直接显示原始
    course_id。"""

    model_config = ConfigDict(extra="forbid")

    course_id: str
    primary_code: str | None = None
    primary_name: str | None = None
    requirement: str
    codes: list[str] = Field(default_factory=list)


class InstructorNameOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)


class CourseDetailOut(Course):
    """Course + program-ontology context. Only the name is public in instructor_contact.

    课程详情和培养方案本体上下文。instructor_contact 只公开姓名。

    Subclass instead of wrapper so existing /course/{id} consumers keep
    their flat field access; the two new lists default to empty for
    courses outside any seeded program.

    用子类而不是包装类，这样 /course/{id} 现有的消费方仍能保持扁平的
    字段访问方式；对不属于任何预置培养方案的课程，这两个新列表默认
    为空。"""

    program_context: list[CourseProgramEdgeOut] = Field(default_factory=list)
    prerequisites: list[CoursePrereqOut] = Field(default_factory=list)
    answer_evidence: CourseAnswerEvidence = Field(default_factory=CourseAnswerEvidence)
    course_requisites: CourseRequisiteListing = Field(default_factory=CourseRequisiteListing)
    # None: this site has no class schedule at the moment, which says nothing about the course.
    # 中文：None 是本站现在没有课表，不说明这门课开不开。
    class_schedule: CourseScheduleOut | None = None

    @field_serializer("instructor_contact")
    def public_instructor(self, contact: InstructorContact | None) -> InstructorNameOut | None:
        return InstructorNameOut(name=contact.name) if contact is not None else None


# === /resolve/course ===


class ResolvedCourseOut(BaseModel):
    """One course a deep-link ref resolved to. Code + name ride along with
    the id so an ambiguous ref can be disambiguated in the UI without N
    follow-up /course calls.
    深链 ref 解析出的一门课程。code + name 与 id 一起返回，这样 UI 在遇到
    有歧义的 ref 时无需再发 N 次 /course 请求就能做消歧。"""

    model_config = ConfigDict(extra="forbid")

    course_id: str
    primary_code: str
    primary_name: str


class ScheduledCourseOut(BaseModel):
    """A course this site's catalog lacks but the class schedule lists. `name`: null when each class has its own title.
    中文：本站目录里没有、课表上却有的课。各班题目不同时 `name` 为 null。"""

    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)

    code: str
    name: str | None
    class_schedule: CourseScheduleOut


class ResolveCourseResponse(BaseModel):
    """`matches` is empty when nothing resolved — a dead deep link is a
    normal outcome, not a 404. Clients treat ApiError as "API is down",
    so surfacing "no such course" as an exception would misreport it.
    没解析出任何结果时 `matches` 为空 —— 失效的深链是正常结果，不是 404。
    客户端把 ApiError 一律理解为「API 挂了」，若把「查无此课」抛成异常
    就会误报。`scheduled` only when `matches` is empty.
    `scheduled` 只在 `matches` 为空时才可能有。"""

    model_config = ConfigDict(extra="forbid")

    ref: str
    matches: list[ResolvedCourseOut]
    scheduled: ScheduledCourseOut | None = None


# === /chat ===


class ChatTurn(BaseModel):
    """One prior conversation turn (client-supplied — /chat is stateless;
    the front end owns the transcript and sends a recent window).
    一轮此前的对话（由客户端提供 —— /chat 本身是无状态的；由前端保管完整
    记录，只发送最近的一段窗口）。"""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class ChatRequest(ScopeRequest):
    """Body for POST /chat. Filters mirror /search for re-use.

    POST /chat 的请求体。过滤字段与 /search 保持一致，便于复用。

    Conversation continuity (2026-06): `history` reaches the answer prompt
    (reference resolution + tone); `context_course_ids` are the previous
    turn's evidence — when the new query is a follow-up ("这门课作业量大吗"),
    retrieval short-circuits to those courses instead of searching a query
    that carries no course signal of its own.

    对话连续性（2026-06）：`history` 会传到回答用的 prompt 里（用于指代
    消解 + 语气延续）；`context_course_ids` 是上一轮的证据 —— 当新查询是
    追问（如"这门课作业量大吗"）时，检索直接短路到这些课程，而不是去
    搜索一个本身不带任何课程信号的查询。"""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=500)
    k: int = Field(default=5, ge=1, le=20)
    term: TermFilter | None = None
    credits: int | None = Field(default=None, ge=0, le=12)
    delivery_mode: DeliveryModeFilter | None = None
    professor: ProfessorFilter | None = None
    history: list[ChatTurn] = Field(default_factory=list, max_length=12)
    context_course_ids: list[Annotated[str, Field(max_length=200)]] = Field(default_factory=list, max_length=10)
    # Only a JSON boolean; omitted/false preserves legacy no-answer-storage.
    # 中文：技术保存许可，不是身份／法律同意凭证；不得将字符串转成 true。
    allow_feedback_capture: bool = Field(default=False, strict=True)


# === /coop ===


class CoopUploadRequest(BaseModel):
    """Body for POST /coop. visibility_level is set server-side from content
    presence (interview / technical / salary), so clients don't pick their
    own tier.
    POST /coop 的请求体。visibility_level 由服务端根据内容是否存在
    （interview / technical / salary）来设定，客户端无法自选分层。"""

    model_config = ConfigDict(extra="forbid")

    # Length caps count characters after leading and trailing whitespace is stripped: the validators below strip
    # company, role and coop_term, and each related course is stripped before its own cap. Only this upload body is
    # capped; the stored CoopExperience is not.
    # 中文：长度上限数的是去掉两端空白以后的字符：company、role、coop_term 由下面的校验器去掉两端空白，
    # related_courses 的每一项先去掉两端空白再查上限。只有这个上传请求体有上限，存储用的 CoopExperience 没有。
    company: str = Field(min_length=1, max_length=200)
    role: str = Field(min_length=1, max_length=200)
    coop_term: str | None = Field(default=None, max_length=40)
    industry: Industry | None = None
    duration_months: int | None = Field(default=None, ge=1, le=8)
    related_courses: list[Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)]] = Field(
        default_factory=list, max_length=20,
    )
    interview_summary: str | None = Field(default=None, max_length=10_000)
    technical_questions: str | None = Field(default=None, max_length=10_000)
    salary_range_usd: str | None = Field(default=None, max_length=10_000)

    @field_validator("company", "role", mode="before")
    @classmethod
    def strip_required_fields(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("coop_term", "interview_summary", "technical_questions", "salary_range_usd", mode="before")
    @classmethod
    def strip_optional_fields(cls, value):
        return (value.strip() or None) if isinstance(value, str) else value


class CoopUploadResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    coop_id: str
    accepted: bool
    visibility_level: int
    status: Literal["pending", "approved", "rejected", "published"]
    duplicate: bool
    contribution_credited: bool
    contribution_count: int


class CoopOut(BaseModel):
    """Co-op view returned by GET /coop. Mirrors CoopExperience minus
    contributor_user_id / redaction_audit (internal audit fields, not for
    end users).
    GET /coop 返回的 Co-op 视图。与 CoopExperience 一致，但去掉了
    contributor_user_id / redaction_audit（内部审计字段，不面向终端
    用户）。"""

    model_config = ConfigDict(extra="forbid")

    coop_id: str
    company: str
    role: str
    industry: str | None
    coop_term: str | None
    duration_months: int | None
    related_courses: list[str]
    interview_summary: str | None
    technical_questions: str | None
    salary_range_usd: str | None
    visibility_level: int


# === /auth/callback ===


class OAuthCallbackRequest(BaseModel):
    """Body for POST /auth/callback: the `code` query param Google sent the
    browser back with.
    POST /auth/callback 的请求体：Google 把浏览器送回来时带的 `code` 查询参数。"""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=2048)
    redirect_uri: str | None = None
    # R2a: "cookie" puts the session token in the API's HttpOnly cookie instead of the body (the web front end);
    # "token", the default, returns it in the body (scripts; the Streamlit page until R8). 中文：R2a：cookie 模式把令牌
    # 放进 API 的 HttpOnly cookie，不放在返回体里（新前端用）；默认的 token 模式放在返回体里（脚本用；R8 以前还有
    # Streamlit 页）。
    session: Literal["token", "cookie"] = "token"


class LoginUrlResponse(BaseModel):
    """GET /auth/login-url: where to send the browser to log in with Google (R2a). 中文：去 Google 登录的地址。"""

    model_config = ConfigDict(extra="forbid")

    url: str


class PrivacySectionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    heading: str
    sentences: list[str]


class PrivacyResponse(BaseModel):
    """GET /privacy (R2a): the 数据与隐私 page, built from the API's own settings, plus the two notices shown next to
    the ask box. 中文：「数据与隐私」页，按 API 自己的设置生成，外加提问框旁边的两段说明。"""

    model_config = ConfigDict(extra="forbid")

    intro: str
    sections: list[PrivacySectionOut]
    delete_what: str
    query_log_notice: str
    capture_notice: str | None  # None while answer feedback is off. 中文：回答反馈关着时是 None。


class PublicConfigResponse(BaseModel):
    """GET /config (R2a): what the web front end needs to know about this API. 中文：新前端要知道的公开设置。"""

    model_config = ConfigDict(extra="forbid")

    answer_feedback_enabled: bool
    # Google's client ID and secret and a SESSION_SECRET are all set (auth.login_configured). 中文：三样都配了才能登录。
    login_available: bool


class OAuthCallbackResponse(BaseModel):
    """Sanitized identity persisted server-side.

    经清洗、已持久化到服务端的身份信息。

    session_token (ADR-0021): signed bearer credential for subsequent API
    calls (`Authorization: Bearer <token>`). None when the server runs
    without SESSION_SECRET (dev degraded mode), and None in the cookie mode
    (R2a), where the token is in the HttpOnly cookie instead.

    session_token（ADR-0021）：供后续 API 调用使用的签名 bearer 凭证
    （`Authorization: Bearer <token>`）。服务端未配置 SESSION_SECRET 时
    （开发降级模式）为 None；cookie 模式（R2a）下也是 None，令牌在 HttpOnly
    cookie 里。"""

    model_config = ConfigDict(extra="forbid")

    user_id: str
    email: str
    display_name: str | None = None
    contribution_count: int = 0
    session_token: str | None = None


class DeleteAccountRequest(BaseModel):
    """The word `delete`, so a stray POST never deletes an account (batch T, P4). 中文：要写明 `delete`。"""

    model_config = ConfigDict(extra="forbid")

    confirm: Literal["delete"]


class DeleteAccountResponse(BaseModel):
    """Rows removed per kind; no identity. 中文：各类删了几行，不带身份。"""

    model_config = ConfigDict(extra="forbid")

    deleted: Literal[True] = True
    published_experiences: int
    unlocks_of_those: int
    own_unlocks: int
    submissions: int
    credits: int
    planned_courses: int
    withdrawn_from_groups: int  # Others' items taken back so no group stays public alone. 中文：撤回的别人的内容。


class AuthMeResponse(BaseModel):
    """Identity behind a Bearer session token (GET /auth/me). Lets the UI
    restore login state from a persisted cookie without re-running OAuth —
    and re-reads contribution_count from the DB, so it's also the cheap
    "refresh my profile" call.
    Bearer 会话令牌背后的身份（GET /auth/me）。让 UI 能从持久化的 cookie
    恢复登录状态而无需重新走一遍 OAuth —— 同时会从数据库重读
    contribution_count，因此它也是一个低成本的"刷新我的资料"调用。"""

    model_config = ConfigDict(extra="forbid")

    user_id: str
    email: str
    display_name: str | None = None
    contribution_count: int = 0


# === /health, /ready ===


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"


class ReadyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ready", "warming"]
    courses_indexed: int
    bm25_corpus: int


__all__ = [
    "AuthMeResponse",
    "ChatRequest",
    "ChatTurn",
    "CoopOut",
    "CoopUploadRequest",
    "CoopUploadResponse",
    "CourseDetailOut",
    "CoursePrereqOut",
    "CourseProgramEdgeOut",
    "HealthResponse",
    "InstructorNameOut",
    "LoginUrlResponse",
    "OAuthCallbackRequest",
    "OAuthCallbackResponse",
    "PrivacyResponse",
    "PrivacySectionOut",
    "PublicConfigResponse",
    "ReadyResponse",
    "ResolveCourseResponse",
    "ResolvedCourseOut",
    "SearchHitOut",
    "SearchRequest",
    "SearchResponse",
]
