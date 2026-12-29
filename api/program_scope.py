"""Request-local scope shared by search and chat. No model or session state.

中文：搜索和聊天共用的本问范围。只读页面选择，不调用模型，不改会话。
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Literal, NoReturn

import structlog
from fastapi import HTTPException

from api.exceptions import ChatConflict
from api.models import (
    ChatRequest,
    ScopeCandidate,
    ScopeChoice,
    ScopeConfirmation,
    ScopeInfo,
    SearchRequest,
)
from db.alias_repository import AliasRepository
from db.program_plan_repository import ProgramPlanRepository, content_hash
from db.program_repository import ProgramAmbiguous, ProgramNotFound, ProgramRepository
from db.repository import CourseRepository
from rag.filters import filter_course_ids
from rag.followup import is_followup_query
from rag.query_normalizer import (
    course_code_candidates,
    normalize_query_to_course_ids,
    plain_course_codes,
)
from rag.retriever import SearchHit
from schemas.course import canonical_course_code
from schemas.course_program_context import course_placements
from schemas.plan_selection import PLAN_SELECTION_MESSAGES, PlanSelection
from schemas.program import Program
from schemas.program_names import _ANSWER_CODE_RE, DIRECTION_NAMES, PLAN_PROGRAMS, PROGRAM_NAMES
from schemas.program_plan import ProgramPlan, RequirementNode
from schemas.program_scope import ScopeDecision, _normalized_query, named_pathway, resolve_scope
from schemas.unlisted_program import EN_FALLBACK, NOTICE, ZH_FALLBACK, echo_names

log = structlog.get_logger("neu_compass.scope")
RequestBody = ChatRequest | SearchRequest

_CONFLICT_DETAIL = (
    "「项目」里选的项目与问题里的专业前缀不一致；请改回「不指定」或改写问题。"
    " (Selected program_id conflicts with the detected program prefix.)"
)


@dataclass
class RequestScope:
    """Derived once, before any course lookup. 中文：查课程前确定归属，截断数只在本次检索更新。"""

    decision: ScopeDecision
    program: Program | None = None
    plan: ProgramPlan | None = None
    versioned: bool = False
    plan_origin: Literal["student", "unique", "equivalent", "named"] = "student"
    # None: no exact request, or only bare numbers that name no course (the whole plan answers). A tuple names
    # the requested codes; a full code missing from the catalog stays in it and is never replaced.
    # 中文：None 表示非精确查课，或者只有查不到的裸数字（按整份方案答）；元组是问到的课号，未收录的完整课号也留着，不拿别的课替代。
    codes: tuple[str, ...] | None = None
    omitted: int = 0
    legacy_seed: bool = False
    legacy_ids: tuple[str, ...] = ()

    @property
    def notices(self) -> list[str]:
        notices = list(self.decision.notices)
        if self.versioned and self.decision.intent == "schedule":
            notices.append("program_schedule_unverified")
        if self.decision.notice_line:
            notices.append(NOTICE)
        return notices

    def info(self) -> ScopeInfo | None:
        d = self.decision
        if d.action == "search":
            return None
        info = ScopeInfo(action=d.action)
        if d.action == "plan" and self.program:
            info.program_id = self.program.program_id
        if d.include:
            info.include = list(d.include)
        if d.exclude:
            info.exclude = list(d.exclude)
        if d.missing_plan_for:
            info.missing_plan_for = d.missing_plan_for
        if d.course_focus:
            info.course_focus = list(d.course_focus)
        if self.omitted:
            info.omitted = self.omitted
        if self.legacy_seed:
            info.legacy_seed = True
        return info


def _invalid() -> NoReturn:
    raise HTTPException(status_code=422, detail="Invalid or expired scope choice. Retry the original question.")


def _confirm(d: ScopeDecision, candidates: list[ScopeCandidate], detail: str = "") -> NoReturn:
    reason = d.reason or "program_ambiguous"
    if reason == "program_conflict":
        detail = _CONFLICT_DETAIL
    if not detail:
        detail = "请确认本问的范围。" if d.lang == "zh" else "Please confirm the scope of this question."
    body = ScopeConfirmation(
        status_code=409, error_type="conflict", result="needs_confirmation",
        reason=reason, detail=detail, lang=d.lang, candidates=candidates,
    )
    log.info("scope.confirmation", reason=reason, candidate_count=len(candidates))
    raise ChatConflict(reason, detail, confirmation=body)


def _search_instead(zh: bool) -> ScopeCandidate:
    label = "不是问方案，搜课" if zh else "Not a plan question, search courses"
    return ScopeCandidate(id="other_search", type="other", label=label)


def _name_candidate(key: str, zh: bool) -> ScopeCandidate:
    if key == "other_search":
        return _search_instead(zh)
    if key in ("other_department", "other_program"):
        labels = ("其他项目", "Other program") if key == "other_program" else ("其他院系", "Other department")
        return ScopeCandidate(id=key, type="other", label=labels[0 if zh else 1])
    kind, code = key.split(":", 1)
    if kind == "plan":
        labels = {"CS-Align": ("CS Align",) * 2, "AAI-Connect": ("AAI Connect",) * 2,
                  "AAI-standard": ("普通 AAI", "Standard AAI")}.get(code, ("普通 MSCS", "Standard MSCS"))
        label = labels[0 if zh else 1]
    else:
        row = PROGRAM_NAMES[code]
        label = f"{row.zh}（{code}）" if zh else f"{row.en} ({code})"
    return ScopeCandidate(id=key, type=kind, label=label)


def _page(
    d: ScopeDecision, candidates: list[ScopeCandidate], clicks: list[ScopeChoice],
    *, detail: str = "",
) -> ScopeCandidate:
    """Only choices on the current page count. 中文：每一步仅接受当前页实际给出的按钮。"""
    plans = candidates[0].type == "plan"
    more = "other_plan" if plans else "other_program"
    labels = ("其他方案", "Other plan") if plans else ("其他项目", "Other program")
    while True:
        page = candidates
        if len(candidates) > 3:
            page = [*candidates[:2], ScopeCandidate(id=more, type="other", label=labels[0 if d.lang == "zh" else 1])]
        if not clicks:
            _confirm(d, page, detail)
        click = clicks.pop(0)
        offered = next((item for item in page if item.id == click.id), None)
        if offered is None or offered.plan != click.plan:
            # A revision may have changed since the buttons were rendered. Never
            # transfer that click to the new revision, even with the same plan ID.
            # 中文：按钮显示后版本可能更新，同一方案编号也不能沿用过期内容。
            if click.plan and click.id == _version_id(click.plan) and any(
                item.plan and item.plan.plan_id == click.plan.plan_id
                and item.plan.scope_key() == click.plan.scope_key()
                and item.plan.plan_content_sha256 != click.plan.plan_content_sha256 for item in page
            ):
                _confirm(d, page)
            _invalid()
        if offered.id != more:
            return offered
        candidates = candidates[2:]


def plan_selection(plan: ProgramPlan) -> PlanSelection:
    return PlanSelection(
        program_id=plan.program_id, plan_id=plan.plan_id, campus=plan.campus,
        catalog_year=plan.catalog_year, pathway=plan.pathway, concentration=plan.concentration,
        plan_content_sha256=content_hash(plan),
    )


def _version_id(selection: PlanSelection) -> str:
    return f"version:{selection.plan_id}:{selection.plan_content_sha256}"


# Pathway names in Chinese and English. 中文：路径的中英文名。
_PATHWAY_NAMES = {"standard": ("普通方向", "Standard"), "align": ("Align",) * 2, "bridge": ("Bridge",) * 2,
                  "connect": ("Connect",) * 2}


def _versions(plans: list[ProgramPlan], zh: bool) -> list[ScopeCandidate]:
    # Use just enough scope to distinguish repeated direction names.
    # 中文：优先显示方向名，只在重名时逐步补上年度、校区、路径。
    names = {key: pair[0 if zh else 1] for key, pair in _PATHWAY_NAMES.items()}
    directions = {code: row.zh if zh else row.en for code, row in DIRECTION_NAMES.items()}
    labels = [directions.get(p.concentration, p.concentration) or names[p.pathway] for p in plans]
    for parts in ([p.catalog_year for p in plans], [p.campus for p in plans], [names[p.pathway] for p in plans]):
        variants: dict[str, set[str]] = defaultdict(set)
        for label, part in zip(labels, parts, strict=True):
            variants[label].add(part)
        labels = [f"{label} · {part}" if len(variants[label]) > 1 else label
                  for label, part in zip(labels, parts, strict=True)]
    return [
        ScopeCandidate(id=_version_id(selection), type="plan", label=label, plan=selection)
        for selection, label in zip(map(plan_selection, plans), labels, strict=True)
    ]


_CATALOG_HOURS = re.compile(r"算\s*(?:多少|几)\s*个?\s*学分")
# In a yes/no question about a requirement the course must be the subject.
# 中文：问单课是否必修，只取判断句的主语，不把前一句已修的课带进来。
_REQUIRED_SUBJECT = re.compile(
    r"(?P<zh>[^,，。.!?！？;；]{1,40}?)(?:是不是|是否|算不算|是|属于)[^,，。.!?！？;；]{0,18}(?:必修|核心课)|"
    r"\b(?:is|are)\s+(?P<en>[^,.!?;]{1,40}?)\s+(?:required|mandatory|a core course)\b", re.I,
)


def _codes_by_id(conn: sqlite3.Connection, ids: list[str]) -> dict[str, str]:
    """The stored code of each course. 中文：每门课记录里的课号。"""
    codes: dict[str, str] = {}
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        placeholders = ",".join("?" for _ in batch)
        codes.update(conn.execute(
            f"SELECT course_id, primary_code FROM courses WHERE course_id IN ({placeholders})", batch,
        ))
    return codes


def _primary_codes(conn: sqlite3.Connection, ids: list[str]) -> tuple[str, ...]:
    """Only project identifiers before version confirmation. 中文：版本判断前只读编号映射，不取证据。"""
    codes = _codes_by_id(conn, ids)
    return tuple(dict.fromkeys(codes[cid] for cid in ids if cid in codes))


def _graduate_first(conn: sqlite3.Connection, ids: list[str]) -> list[str]:
    """Courses numbered 5000 and above, then the rest, each in code order. The number is the stored code's: an
    internal ID promises no order. 中文：课号 5000 以上的在前，其余在后，两组各按课号排。课号取自课程记录，内部编号不保证顺序。
    """
    codes = _codes_by_id(conn, ids)
    return sorted(codes, key=lambda cid: (codes[cid].partition(" ")[2] < "5000", codes[cid], cid))


def _requested_codes(
    query: str, decision: ScopeDecision, aliases: AliasRepository, conn: sqlite3.Connection,
) -> tuple[str, ...] | None:
    # A cited example or completed course does not narrow a request for the curriculum.
    # 中文：只有学分归属或单课是否必修才按课比较。举例、已修课不缩小整份方案的范围。
    if decision.intent not in ("credit", "requirements"):
        return None
    text = _normalized_query(query)
    if decision.intent == "requirements":
        subject = _REQUIRED_SUBJECT.search(text)
        if not subject:
            return None
        text = subject["zh"] or subject["en"]
    # Keep the language recognizer's hyphenated codes, then use the usual alias
    # path for lowercase codes, approved old names and unqualified numbers.
    # 中文：保留带连字符的课号，再复用常规解析处理小写、已核准旧号和裸数字。
    text = _ANSWER_CODE_RE.sub(
        lambda m: canonical_course_code("".join(ch for ch in m[0] if ch.isalnum())), text,
    )
    refs = course_code_candidates(text)
    if not refs:
        return None
    codes = []
    for ref in refs:
        ids = normalize_query_to_course_ids(ref, alias_repo=aliases)
        resolved = _primary_codes(conn, ids)
        if resolved:
            codes.extend(resolved)
        elif not ref.isdigit():
            # An unindexed full code may still have a placement in a checked plan.
            # 中文：未收录的完整课号仍可能在方案里有位置，不能换成其他课。
            codes.append(ref)
    # Unresolved bare numbers (a year, "5000 level") name no course: use the whole plan, never an empty set.
    # 中文：只有查不到的裸数字（年份、「5000 级」）时不算问了某门课，按整份方案答，不按空集合取证。
    return tuple(dict.fromkeys(codes)) or None


def _answer_key(plan: ProgramPlan, codes: tuple[str, ...]):
    # For a single code only its placement matters. A truncated placement list
    # cannot establish equivalence, so compare the full tree in that case.
    # 中文：单课按课程位置判差异，位置有截断时回到整棵规则树，不能据片段判相同。
    if len(codes) == 1:
        places, omitted = course_placements(plan.requirements, codes[0])
        if not omitted:
            return plan.coverage, places
    return plan.coverage, plan.requirements


def _as_search(d: ScopeDecision, query: str) -> ScopeDecision:
    """The same question without its plan. 中文：同一句话，不按方案、照普通搜课。"""
    return ScopeDecision("filter" if d.course_focus or d.exclude else "search",
                         include=d.course_focus, exclude=d.exclude, lang=d.lang, retrieval_query=query,
                         unlisted_names=d.unlisted_names, plan_question=d.plan_question)


def _checked_plan(
    scope: RequestScope, plans: ProgramPlanRepository, clicks: list[ScopeChoice], comparison_codes: tuple[str, ...],
    query: str,
) -> ProgramPlan | None:
    d = scope.decision
    program_id = scope.program.program_id
    checked = []
    for row in plans.list_for_program(program_id, pathway=d.pathway):
        result = plans.resolve_by_id(program_id, row.plan_id, content_hash(row))
        if result.outcome == "selected":
            checked.append(result.plan)
    if not checked:
        return None
    if len(checked) == 1 and not d.tentative:
        scope.plan_origin = "unique"
        return checked[0]
    # Schedules are never derived from these rules. Do not invent an edition
    # when all that can be said is that there is no verified schedule.
    # 中文：规则不含已核验的学期安排。仅问学期时不为相同的缺口追问版本。
    if d.intent == "schedule":
        return None
    first = _answer_key(checked[0], comparison_codes)
    if not d.tentative and all(_answer_key(plan, comparison_codes) == first for plan in checked[1:]):
        scope.plan_origin = "equivalent"
        return checked[0]
    zh = d.lang == "zh"
    picked = _page(d, [*_versions(checked, zh), *([_search_instead(zh)] if d.tentative else [])], clicks)
    if picked.plan is None:
        scope.decision = _as_search(d, query)
        return None
    resolution = plans.resolve_selection(picked.plan)
    if resolution.outcome != "selected":
        _invalid()
    return resolution.plan


def _identify(query: str, prefix: str | None, page_plan: ProgramPlan | None,
              clicks: list[ScopeChoice]) -> ScopeDecision:
    chosen = []
    while True:
        try:
            decision = resolve_scope(query, selected_program=prefix, choices=chosen)
        except ValueError:
            _invalid()
        if decision.action != "clarify":
            return decision
        # A verified selection already answers a same-family path question.
        # 中文：页面精确方案可以直接解决同一项目的路径问题。
        if (page_plan and prefix
                and all(key.startswith(f"plan:{prefix}-") or key == "other_program" for key in decision.candidates)
                and f"plan:{prefix}-{page_plan.pathway}".lower() in {key.lower() for key in decision.candidates}):
            return replace(decision, action="plan", program=prefix, pathway=page_plan.pathway,
                           program_from_page=True,
                           reason=None, candidates=())
        if not clicks:
            _confirm(decision, [_name_candidate(key, decision.lang == "zh") for key in decision.candidates])
        click = clicks.pop(0)
        if click.id not in decision.candidates or click.plan is not None:
            _invalid()
        chosen.append(click.id)


def resolve_ambiguous_program(
    decision: ScopeDecision, programs: list[Program], clicks: list[ScopeChoice],
) -> Program:
    """Use structured rows only, never the exception text. 中文：只用项目记录，不回显异常文本。"""
    ids = ", ".join(p.program_id for p in programs)
    detail = f"这个专业前缀对应多个项目，请先在「项目」里选择：{ids}。"
    # A legacy exception can carry fewer than two options. Do not invent a button.
    # 中文：旧入口可能只附一个项目，保留安全的旧提示，不虚构第二个候选。
    if len(programs) < 2:
        raise ChatConflict("program_ambiguous", detail)
    options = [ScopeCandidate(id=f"program_id:{p.program_id}", type="program", label=p.full_name[:300])
               for p in programs]
    selected = _page(decision, options, clicks, detail=detail)
    return next(p for p in programs if selected.id == f"program_id:{p.program_id}")


def _program_for_question(
    decision: ScopeDecision, programs: ProgramRepository, clicks: list[ScopeChoice],
) -> Program | None:
    try:
        return programs.find_by_prefix(decision.program)
    except ProgramAmbiguous as exc:
        return resolve_ambiguous_program(decision, exc.programs, clicks)


def prepare_scope(
    req: RequestBody, programs: ProgramRepository, conn: sqlite3.Connection, aliases: AliasRepository,
) -> RequestScope:
    """Validate the page and clicks before retrieval. Only resolve references needed for plan comparison.
    中文：检索前复核页面和点选，比较版本时仅解析所问课程的标识，不取课程正文、不调用模型。
    """
    try:
        page = programs.get_program(req.program_id) if req.program_id is not None else None
    except ProgramNotFound as exc:
        raise HTTPException(status_code=404, detail="Selected program_id not found") from exc
    plans = ProgramPlanRepository(conn)
    page_plan = None
    if req.plan is not None:
        result = plans.resolve_selection(req.plan)
        if result.outcome != "selected":
            if isinstance(req, ChatRequest):
                log.warning("chat.plan_selection", plan_outcome=result.outcome, plan_id=req.plan.plan_id)
            else:
                log.warning("search.plan_selection", plan_outcome=result.outcome)
            raise ChatConflict("plan_" + result.outcome, PLAN_SELECTION_MESSAGES[result.outcome])
        page_plan = result.plan

    prefix = page.prefix.upper() if page else None
    clicks = list(req.scope_choices)
    # One spelling of the codes for every question below: "DS—5220" must not be read as the program DS.
    # 中文：下面每一处判断都用同一种课号写法："DS—5220" 不能当成 DS 这个项目。
    query = plain_course_codes(req.query, alias_repo=aliases)
    d = _identify(query, prefix if prefix in PLAN_PROGRAMS else None, page_plan, clicks)
    # Course hours do not depend on where the course fits into a degree.
    # 中文：问课程本身几个学分，沿用普通查课入口，不据方案位置追问版本。
    if (d.action == "plan" and d.intent == "credit" and _CATALOG_HOURS.search(query)
            and course_code_candidates(unicodedata.normalize("NFKC", query))):
        d = _as_search(d, query)
    # Unsure questions stay searches when the page plan already rides along or they follow up on the last courses
    # (only if there are any). A path named other than the page plan's still gets the buttons.
    # 中文：看不准的句子，页面选好的方案本来就随搜课带上；接着问上一轮的课（得真有上一轮）也不改。
    # 句子点名的路径跟页面方案不同时照常给按钮。
    if d.tentative and d.action == "plan" and (
            page_plan and prefix == d.program and d.pathway in (None, page_plan.pathway)
            or isinstance(req, ChatRequest) and req.context_course_ids and is_followup_query(query)):
        d = _as_search(d, query)
    scope = RequestScope(d, page, page_plan)
    # A search that names another pathway of a site program uses that pathway's plan, if exactly one is verified.
    # 中文：搜课的句子点名了另一条路，那条路恰好有一份核得过的方案，就换成它，项目跟着换；否则照旧用页面的。
    if (page_plan and d.action in ("search", "filter") and not req.scope_choices
            and (named := named_pathway(query, prefix if prefix in PLAN_PROGRAMS else None))
            and named != (prefix, page_plan.pathway)):
        try:
            program = page if prefix == named[0] else programs.find_by_prefix(named[0])
        except ProgramAmbiguous:
            program = None
        checked = [result.plan for result in (
            plans.resolve_by_id(program.program_id, row.plan_id, content_hash(row))
            for row in plans.list_for_program(program.program_id, pathway=named[1])
        ) if result.outcome == "selected"] if program else []
        if len(checked) == 1:
            scope = RequestScope(d, program, checked[0], plan_origin="named")
    if d.missing_plan_for:
        scope = RequestScope(d)
    elif d.action == "plan":
        program = page if prefix == d.program else _program_for_question(d, programs, clicks)
        scope = RequestScope(d, program)
        if program:
            scope.codes = _requested_codes(query, d, aliases, conn)
        if program is None:
            scope.decision = replace(d, action="no_plan", program=None, missing_plan_for=d.program,
                                     notices=("program_unavailable",))
        elif page_plan and page_plan.program_id == program.program_id and (
            not d.pathway or d.pathway == page_plan.pathway
        ):
            scope.plan = page_plan
            scope.versioned = True
        else:
            scope.versioned = plans.has_records_for_program(program.program_id)
            if scope.versioned:
                comparison_codes = scope.codes or ()
                # A single antecedent narrows comparison, not the retrieval route.
                # 中文：唯一指代只缩小版本比较范围，后面仍走上下文检索。
                if (d.intent == "credit" and scope.codes is None and isinstance(req, ChatRequest)
                        and len(req.context_course_ids) == 1 and is_followup_query(query)):
                    comparison_codes = _primary_codes(conn, req.context_course_ids)
                scope.plan = _checked_plan(scope, plans, clicks, comparison_codes, query)
                if scope.decision.action != "plan":
                    # 「搜课」 clicked: the page's own program and plan, as for any search. 中文：点了「搜课」，跟直接搜课一样用页面的项目和方案。
                    scope = RequestScope(scope.decision, page, page_plan)
            # A click on 「搜课」 left the plan route on purpose. 中文：点了「搜课」是有意不走方案。
            if (scope.decision.action == "plan" and scope.plan is None and (scope.versioned or d.pathway)
                    and d.intent != "schedule"):
                scope.decision = replace(d, action="no_plan", program=None, missing_plan_for=d.program,
                                         notices=("program_unavailable",))
    if clicks:
        _invalid()
    if scope.decision.action == "plan" and not scope.versioned and scope.codes is None:
        edges = programs.list_required_courses(
            scope.program.program_id, semester=1 if d.intent == "schedule" else None,
        )
        scope.legacy_ids = tuple(dict.fromkeys(edge.course_id for edge in edges))
        # No document and no seed cannot prove a requirement.
        # 中文：既无方案也无旧课表，不能把空结果解释成没有必修要求。
        if not scope.legacy_ids and d.intent != "schedule":
            scope.decision = replace(d, action="no_plan", program=None, missing_plan_for=d.program,
                                     notices=("program_unavailable",))
    log.info("scope.resolved", action=scope.decision.action, include_count=len(d.include),
             exclude_count=len(d.exclude), choice_count=len(req.scope_choices),
             unlisted_count=len(d.unlisted_names))
    return scope


def _finite_codes(node: RequirementNode) -> Iterator[str]:
    # An exclusion belongs to its own group. Open pools are never enumerated.
    # 中文：排除项只作用于本组，开放前缀和区间不展开成必修课。
    if node.course_code:
        yield node.course_code
    for code in node.course_codes:
        if code not in node.excluded_course_codes:
            yield code
    for child in node.children:
        yield from _finite_codes(child)


def program_shortcut(
    req: RequestBody, scope: RequestScope, filters: dict[str, object],
    courses: CourseRepository, conn: sqlite3.Connection,
) -> tuple[list[SearchHit], str] | None:
    """None continues retrieval, an empty list stops it. 中文：None 继续检索，空列表明确停止。"""
    d = scope.decision
    if d.action == "no_plan":
        return [], "empty"
    if d.missing_plan_for:
        # This is a department listing, not a semantic recommendation. No embedder,
        # reranker, expansion or generation. Refuse to substitute when filters leave no rows.
        # The site serves graduate students, so the undergraduate courses come after theirs.
        # 中文：参考课按院系列出，不用向量、重排、扩写或生成模型。筛空不另找替代课程。
        # 网站是给研究生用的，本科课排在研究生课后面。
        ids = _graduate_first(conn, filter_course_ids(conn, filters))
        via = "department"
    elif d.action != "plan":
        return None
    elif scope.codes is not None:
        # A missing code must not become a different course or the entire curriculum.
        # 中文：单课计学分只取原课，未收录仍可按方案核对原问，不用相似课程替代。
        ids = filter_course_ids(conn, filters, primary_codes=scope.codes)
        via = "alias"
    elif scope.versioned and d.intent == "schedule":
        return None
    elif scope.plan:
        codes = list(dict.fromkeys(_finite_codes(scope.plan.requirements)))
        ids = filter_course_ids(conn, filters, primary_codes=codes)
        via = "program"
    else:
        if not scope.legacy_ids:
            return None
        ids = list(scope.legacy_ids)
        allowed = set(filter_course_ids(conn, filters, candidate_course_ids=ids))
        ids = [cid for cid in ids if cid in allowed]
        scope.legacy_seed = True
        via = "program"
    scope.omitted = max(0, len(ids) - req.k)
    batch = courses.get_batch(ids[:req.k]) if ids else {}
    hits = [SearchHit(course=batch[cid], score=1.0) for cid in ids[:req.k] if cid in batch]
    return hits, via if hits else "empty"


def notice_paragraph(scope: RequestScope) -> str:
    """Prefix for generated answers only. 中文：只在模型回答前加一段。"""
    d = scope.decision
    line = d.notice_line
    if not line:
        return ""
    zh = d.lang == "zh"
    name = echo_names(d.unlisted_names, zh)
    plural = len(d.unlisted_names) > 1
    if zh:
        if name != ZH_FALLBACK:
            name = f" {name}" if name.endswith(" 等") else f" {name} "
        lead = f"本站没有收录{name}的培养方案"
    else:
        plan = f"plan for {name}" if plural or name == EN_FALLBACK else f"{name} plan"
        lead = f"No {plan} is available here"
    if line == "S":
        if zh:
            return f"{lead}，下面的回答不代表{name}的要求。\n\n"
        pronoun = "their" if plural else "its"
        return f"{lead}, so the answer below does not describe {pronoun} requirements.\n\n"
    assert d.program is not None
    row = PROGRAM_NAMES[d.program]
    if zh:
        source = "你在页面上选的" if d.program_from_page else ""
        return f"{lead}。本问按{source}{row.zh}（{d.program}）项目回答，不代表{name}的要求。\n\n"
    source = "the program selected on this page, " if d.program_from_page else ""
    return f"{lead}. This answer follows {source}{row.en} ({d.program}), not {name}.\n\n"


def named_paragraph(scope: RequestScope) -> str:
    """Prefix for generated answers when the sentence's pathway replaced the page plan. 中文：句子点名的路换掉了页面方案时，
    在模型回答前加一段。"""
    if scope.plan_origin != "named":
        return ""
    zh = scope.decision.lang == "zh"
    name = f"{scope.program.prefix.upper()} {_PATHWAY_NAMES[scope.plan.pathway][0 if zh else 1]}"
    if zh:
        return f"你问的是 {name}，下面按这条路的方案答，不是页面上选的那份。\n\n"
    return f"You asked about {name}, so this answer uses that plan, not the one selected on this page.\n\n"


_NO_PLAN_USED = {
    "zh": "这次没有用到培养方案，下面是搜到的课，不是官方的必修课清单。\n\n",
    "en": "No program plan was used for this answer. The courses below come from a search, "
          "not from an official list of required courses.\n\n",
}


def search_note(scope: RequestScope, hits: list[SearchHit], clicks: list[ScopeChoice], via: str) -> str:
    """A plan question answered by a plain search: the model may still call what it found required courses.
    A plan sent with the search, a click on 「搜课」, or the last turn's courses (not found by a search) settle it.
    中文：问的是方案、实际只搜了课，模型会把搜到的课说成核心课，所以先说一句。附了方案、学生自己点了「搜课」、列的是上一轮的课，都不说。
    """
    d = scope.decision
    if (d.action != "search" or not d.plan_question or scope.plan is not None or not hits or via == "context"
            or any(click.id == "other_search" for click in clicks)):
        return ""
    return _NO_PLAN_USED[d.lang]


def fixed_answer(scope: RequestScope, hits: list[SearchHit]) -> list[str] | None:
    """Server-owned tokens, including the first sentence. 中文：服务端固定首句和课号，不经过生成。"""
    d = scope.decision
    code = d.missing_plan_for
    if not code:
        return None
    zh = d.lang == "zh"
    if "program_unavailable" in d.notices:
        return [f"本站暂时无法核对 {code} 的培养方案。" if zh else f"No verified {code} plan is available here."]
    lead = f"本站没有 {code} 培养方案。" if zh else f"No {code} plan is available here."
    if d.action == "no_plan":
        suggestion = (
            f"无法确认必修课。可以说「{code} 必修课，给点参考」，再看 {code} 开的课。" if zh else
            f" I cannot confirm requirements. Ask “{code} required courses, suggestions are fine” "
            f"to see courses offered by {code}."
        )
        return [lead, suggestion]
    if not hits:
        return [lead, "没有符合条件的参考课。" if zh else " No matching courses were found."]
    intro = f"以下仅列 {code} 开的课供参考。" if zh else f" These {code} courses are suggestions only."
    return [lead, intro, *[f"\n- {hit.course.primary_code}" for hit in hits]]
