"""Resolve course scope from text and confirmed choices, with no I/O.

中文：仅凭原问、已选项目和本问的确认记录决定范围，不读库、不调用模型。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from schemas.program_names import (
    _ANSWER_CODE_RE,
    AMBIGUOUS_PREFIXES,
    KNOWN_PROGRAM_PREFIXES,
    PLAN_PROGRAMS,
    PROGRAM_NAMES,
)

Intent = Literal["schedule", "requirements", "eligibility", "credit"]


@dataclass(frozen=True, slots=True)
class ScopeDecision:
    """Program and department are different roles. A no_plan result stops retrieval.

    中文：方案归属与开课方分开。no_plan 只显示说明，不发起课程检索。
    """

    action: Literal["search", "filter", "plan", "clarify", "no_plan"]
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    background: tuple[str, ...] = ()
    program: str | None = None
    intent: Intent | None = None
    pathway: str | None = None
    course_focus: tuple[str, ...] = ()
    reason: Literal["program_ambiguous", "program_conflict"] | None = None
    candidates: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()
    missing_plan_for: str | None = None
    retrieval_query: str = ""
    lang: str = "zh"


# Keep the same-sentence test during the transition from the chat route.
# 中文：第一批不改路由，暂时保留相同的基础课同句判断，接线时由路由导入这里的定义。
_SAME_SENTENCE = r"[^。！？!?\r\n]*"
_ZH_BASICS = r"(?:基础|入门)"
_ZH_CHOOSING = r"(?:选|推荐|哪些|有没有)"
_FOUNDATIONAL_INTENT_RE = re.compile(
    r"(?:first[- ]?semester|foundational|core course|"
    r"第一(?:个)?学期|第一年|first[- ]?year|recommended for new|刚入学|"
    rf"{_ZH_BASICS}(?:一点|一些|点|些)?(?:级|类)?的?课|"
    rf"{_ZH_CHOOSING}{_SAME_SENTENCE}{_ZH_BASICS}|"
    rf"{_ZH_BASICS}{_SAME_SENTENCE}{_ZH_CHOOSING})",
    re.IGNORECASE,
)

_CREDIT = re.compile(
    r"(?:计入|计进|算入|算进|抵扣|算不算|(?<!计)算(?!法)).{0,8}(?:学分|毕业|要求)|"
    r"\b(?:count(?:s|ed)? (?:for|towards?)|transfer credit|apply towards?)\b", re.I,
)
_RULES = re.compile(
    r"必修|必选课|必须(?:选|修)|(?:培养|毕业|学位|项目)(?:方案|要求)|"
    r"\b(?:(?:degree|graduation|program|core) requirements?|(?:core|required) (?:courses?|classes)|"
    r"requirements? for|required for|curriculum|degree plan)\b", re.I,
)
_ELIGIBILITY = re.compile(
    r"(?<!都)能选(?:哪些|什么|哪几)|可以(?:选|修)(?:哪些|什么|哪几)|可选课程|"
    r"\b(?:can (?:i|we) take (?:in|for|as)|eligible (?:for|to take)|"
    r"(?:majors?|students?) (?:can|may) take|can .{1,35} (?:majors?|students?) take)\b", re.I,
)


def _intent(text: str) -> Intent | None:
    if _CREDIT.search(text):
        return "credit"
    if _RULES.search(text):
        return "requirements"
    if _ELIGIBILITY.search(text):
        return "eligibility"
    if _FOUNDATIONAL_INTENT_RE.search(text):
        return "schedule"
    return None


# A topic needs a role before its possible meanings matter.
# 中文：方向词只有承担项目、路径或开课方角色时才需要消歧。
_TOPICS = {
    "ai": "ai", "人工智能": "ai", "artificial intelligence": "ai",
    "机器学习": "ml", "machine learning": "ml", "align": "align",
    "计算机": "computing", "computing": "computing",
}
_NAMES = {
    name.lower(): code
    for code, row in PROGRAM_NAMES.items()
    for name in (code, row.zh, row.en, *row.variants, *row.degrees, *row.marked)
}
_DEGREES = {name.lower() for row in PROGRAM_NAMES.values() for name in row.degrees}
_MARKED = {name for row in PROGRAM_NAMES.values() for name in row.marked}
_COMMON_WORDS = {PROGRAM_NAMES[code].en.lower() for code in ("MATH", "ALY", "STAT")}


def _pattern(name: str) -> str:
    # ASCII edges allow Chinese next to a code, but never extract CS from CSYE or MSCS.
    # 中文：英文边界允许紧邻汉字，不能从 CSYE 或 MSCS 中截出 CS。
    left = r"\b" if name[0].isascii() else ""
    right = r"\b" if name[-1].isascii() else ""
    if name in _MARKED:
        right = r"(?=\s*(?:系|专业|的课))"
    if name == "计算机":
        right = r"(?!视觉)"
    if name == "align":
        right += r"(?!\s+with\b)"
    return left + re.escape(name) + right


_NAME_RE = re.compile(
    "|".join(_pattern(name) for name in sorted({**_NAMES, **_TOPICS}, key=len, reverse=True)),
    re.I | re.ASCII,
)
_JOIN = re.compile(r"\s*(?:和|与|跟|或(?:者)?|还是|以及|及|、|[/&+]|and|or)\s*", re.I)
_IDENTITY = re.compile(
    r"(?:我是|我在读|我读(?:的)?(?:是)?|我的专业是|我主修|"
    r"\bi(?:'m|’m| am| study| major in)(?: (?:an?|in|in the))?)\s*$", re.I,
)
_PROGRAM = re.compile(r"^\s*(?:专业|项目(?!实践)|硕士|学位|(?:program|majors?|degree|students?)\b)", re.I)
_OFFER = re.compile(
    r"\b(?:(?:(?:courses?|classes|labs?|electives?) )?(?:offered|taught|run)(?: only)? by|"
    r"(?:courses?|classes|labs?|electives?) (?:from|by))"
    r"(?: (?:the|either|one|only))*\s*$", re.I,
)
_DEPT = re.compile(
    r"^\s*(?:(?:专业|系|学院|那边)\s*)?(?:开(?:设|了|的|出|哪些)|的(?:入门|基础|专业)?课|"
    r"都能选(?:的|哪些|什么)课|(?:department\s+)?offers?\b)", re.I,
)
_COURSES = re.compile(r"^\s*(?:课(?:程)?|(?:department )?(?:courses?|classes|labs?|electives?)\b)", re.I)
_ONLY = re.compile(r"(?:只(?:想)?(?:看(?:看)?|选|要|找|搜)|\bonly)\s*$", re.I)
_NEGATIVE = re.compile(
    r"(?:不要|不想(?:要|选|看|上|学)|不(?:选|看)|别(?:选|看|推荐)|排除|除了|"
    r"\b(?:no|not|exclude|excluding|except|without|avoid|(?:don't|do not) (?:want|show|include)))\s*$", re.I,
)
_POST_NEGATIVE = re.compile(r"^\s*(?:的课(?:程)?|课程?)\s*我?(?:不要|不选|不看)\s*$")
_WIDEN = re.compile(
    r"(?:不(?:要|想|能)?|别)\s*(?:只|仅|光|限|局限)|要不要|不一定|不排除|不太想|不是不要|"
    r"(?:不确定|拿不准|不知道).{0,10}(?:想不想|想要|是不是要|是否|不要|要选|要看)|"
    r"\b(?:not|don't|never)\s+(?:(?:want|show|include|limit to)\s+)?"
    r"(?:only|just|limited to|necessarily|sure if)\b", re.I,
)
_UNSURE = re.compile(r"不确定|可能是|不清楚|拿不准|到底是|还是|\b(?:unsure|not sure|uncertain|whether)\b", re.I)


@dataclass(frozen=True, slots=True)
class _Group:
    """Adjacent names with a shared predicate. 中文：共享同一谓词的并列名称。"""

    start: int
    end: int
    names: tuple[str, ...]
    left: str
    right: str
    degree: bool

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(name for name in self.names if name in KNOWN_PROGRAM_PREFIXES)


def _unique(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def _groups(text: str) -> list[_Group]:
    # Mask, rather than delete, references so separate phrases cannot become adjacent.
    # 中文：用等长占位保护课号和位置，避免两边本来分开的词拼在一起。
    masked = _ANSWER_CODE_RE.sub(lambda m: "#" * len(m[0]), text)
    groups = []
    for clause in re.finditer(r"[^,;。.!?；！？\n\r]+", masked):
        # "Not only X but also Y" widens this entire clause, not just the first name.
        # 中文：「不只看 X 也看 Y」整段都不作硬过滤，下一分句仍可单独指定院系。
        if _WIDEN.search(clause[0]):
            continue
        chains: list[list[re.Match[str]]] = []
        for match in _NAME_RE.finditer(clause[0]):
            if match[0].upper() in AMBIGUOUS_PREFIXES and not match[0].isupper():
                continue
            if not chains or not _JOIN.fullmatch(clause[0][chains[-1][-1].end():match.start()]):
                chains.append([])
            chains[-1].append(match)
        for i, chain in enumerate(chains):
            start, end = chain[0].start(), chain[-1].end()
            prev = chains[i - 1][-1].end() if i else 0
            following = chains[i + 1][0].start() if i + 1 < len(chains) else len(clause[0])
            keys = [m[0].lower() for m in chain]
            left, right = clause[0][prev:start], clause[0][end:following]
            # Studying statistics does not imply enrollment in that program.
            # 中文：普通学科词需明确表明身份或开课方，不能把学习主题当项目。
            if all(key in _COMMON_WORDS for key in keys) and not (
                _OFFER.search(left) or _IDENTITY.search(left) or _ONLY.search(left)
                or _PROGRAM.match(right) or _DEPT.match(right) or re.match(r"\s*department\b", right, re.I)
            ):
                continue
            groups.append(_Group(
                clause.start() + start, clause.start() + end,
                _unique(_NAMES.get(key) or _TOPICS[key] for key in keys),
                left, right, any(k in _DEGREES for k in keys),
            ))
    return groups


def _department(group: _Group) -> bool:
    left, right = group.left, group.right
    if _OFFER.search(left):
        return True
    if _DEPT.match(right):
        # "Machine learning courses" can be a topic. Ask only for an actual provider.
        # 中文：方向词修饰课程时仍可能只是主题，指定了开课方才问。
        return bool(group.codes or re.search(r"开|系|department", right, re.I))
    if _ONLY.search(left):
        if not right.strip():
            return bool(group.codes)
        if re.match(r"\s*(?:系|那边|department)", right, re.I):
            return True
    return bool(group.codes and _COURSES.match(right))


def _clarify(ids: Iterable[str], intent: Intent | None = None) -> ScopeDecision:
    options = _unique(ids)
    if len(options) > 3:
        more = "other_department" if options[0].startswith("department:") else "other_program"
        options = (*options[:2], more)
    return ScopeDecision("clarify", reason="program_ambiguous", candidates=options, intent=intent)


_REFERENCE = re.compile(
    r"(?:给|作|供|做|当|可以|接受)[^。!?！？\n]{0,12}参考|参考(?:也行|也可以)|"
    r"(?:没有|没|无)(?:培养)?方案.{0,10}(?:推荐|列出|建议)|"
    r"\b(?:suggestions?|recommendations?|alternatives?) (?:are |would be |is )?(?:fine|ok(?:ay)?|welcome)|"
    r"\b(?:you can (?:suggest|recommend)|(?:suggest|recommend|list) .{0,30}\b(?:instead|as a reference))\b", re.I,
)
_REFUSE_REFERENCE = re.compile(
    r"(?:不要|不想|不用|不接受|不需要|不可以|无需|别).{0,10}(?:参考|建议|推荐|列课)|"
    r"\b(?:no|not|don't|do not) (?:want |need |give |any )*(?:suggest|recommend|alternative)", re.I,
)


def _no_plan(text: str, code: str) -> ScopeDecision:
    # Keep the provisional opt-in policy in one place.
    # 中文：没有方案时是否列参考课的临时规则集中在这里。
    if _REFERENCE.search(text) and not _REFUSE_REFERENCE.search(text):
        return ScopeDecision("filter", include=(code,), missing_plan_for=code, notices=("no_plan_reference",))
    return ScopeDecision("no_plan", missing_plan_for=code, notices=("no_plan_only",))


def _plan(
    text: str, intent: Intent, groups: list[_Group], selected: str | None,
    background: tuple[str, ...], focus: tuple[str, ...],
) -> ScopeDecision | None:
    # Bind a degree or explicit plan target before falling back to the student's identity.
    # 中文：先找被问到的学位，再考虑自述或页面身份。课程来源不决定学分归属。
    names = _unique(name for group in groups for name in group.names)
    programs = tuple(name for name in names if name in PLAN_PROGRAMS)
    if "align" in names:
        if "CS" in programs and (_UNSURE.search(text) or re.search(r"普通|standard", text, re.I)):
            return _clarify(("plan:CS-standard", "plan:CS-Align"), intent)
        return _clarify(("plan:CS-Align", "other_program"), intent)
    if len(programs) > 1 and _UNSURE.search(text):
        return _clarify((f"program:{p}" for p in programs), intent)

    explicit = [g for g in groups if not _IDENTITY.search(g.left)]
    targets = [g for g in explicit if g.degree or _PROGRAM.match(g.right)]
    codes = _unique(code for group in (targets or explicit) for code in group.codes)
    if not codes:
        for group in groups:
            if not _PROGRAM.match(group.right) and not _IDENTITY.search(group.left):
                continue
            if "ai" in group.names:
                return _clarify(("program:AAI", "other_program"), intent)
            if "ml" in group.names:
                return _clarify(("program:CS", "program:DS", "other_program"), intent)
            if "computing" in group.names:
                return _clarify(("program:CS", "other_program"), intent)
        codes = background
    if len(codes) > 1:
        if all(code in PLAN_PROGRAMS for code in codes):
            return _clarify((f"program:{code}" for code in codes), intent)
        return None
    target = codes[0] if codes else selected
    if target is None:
        return None
    if target not in PLAN_PROGRAMS:
        return _no_plan(text, target)
    if selected and target != selected:
        return ScopeDecision(
            "clarify", reason="program_conflict", intent=intent,
            candidates=(f"program:{selected}", f"program:{target}"),
        )
    return ScopeDecision("plan", program=target, intent=intent, course_focus=focus)


# Remove only the matched provider phrase from the retrieval copy. Offsets refer
# to a same-length mask, so the original course numbers survive unchanged.
# 中文：只去掉已绑定的范围短语。位置按等长掩码计算，课号依然留在检索文本里。
_PROVIDER_SUFFIX = re.compile(
    r"^\s*(?:(?:专业|系|学院|那边)\s*)?(?:(?:开(?:设)?的|的|都能选的)?课程?|"
    r"(?:department\s+)?(?:courses?|classes|labs?|electives?)\b|department\b)", re.I,
)
_FILLER = re.compile(
    r"(?:\s|[,。.!?；！？]|的|只|想|看|找|有|哪|些|什么|"
    r"\b(?:show|me|only|list|the|please|which|are|what|courses?|classes)\b)*", re.I,
)


def _retrieval_text(text: str, scopes: list[_Group]) -> str:
    for group in reversed(scopes):
        start, end = group.start, group.end
        left = group.left
        if offer := _OFFER.search(left):
            left = left[:offer.start()]
        if modifier := _NEGATIVE.search(left) or _ONLY.search(left):
            left = left[:modifier.start()]
        start -= len(group.left) - len(left)
        if suffix := _POST_NEGATIVE.match(group.right) or _PROVIDER_SUFFIX.match(group.right):
            end += suffix.end()
        text = text[:start] + " " + text[end:]
    text = " ".join(text.split()).strip(" ,。.!?；！？")
    return "" if _FILLER.fullmatch(text) else text


def _decide(
    text: str, groups: list[_Group], selected: str | None, background: tuple[str, ...],
) -> ScopeDecision:
    negative = [
        g for g in groups
        if _NEGATIVE.search(_OFFER.sub("", g.left)) or _POST_NEGATIVE.match(g.right)
    ]
    sources = [g for g in groups if g not in negative and _department(g)]
    include = _unique(code for g in sources for code in g.codes)
    exclude = _unique(code for g in negative for code in g.codes)
    others = [g for g in groups if g not in sources and g not in negative]
    intent = _intent(text)
    if intent and not (intent == "schedule" and (sources or negative)):
        plan = _plan(text, intent, others, selected, background, include)
        if plan is not None:
            return replace(plan, course_focus=include) if plan.action == "clarify" else plan

    # Explicit alternatives under uncertainty are choices, otherwise use a union.
    # 中文：明确表示拿不准时给候选，其余并列开课方取并集。
    if sources and _UNSURE.search(text):
        options = _unique(
            code for g in groups if g not in negative and not _IDENTITY.search(g.left) for code in g.codes
        )
        if len(options) > 1:
            return _clarify(f"department:{code}" for code in options)
        if len(options) == 1 and any(_UNSURE.search(g.left) for g in sources):
            return ScopeDecision("search")
    for group in sources:
        if "computing" in group.names:
            return _clarify(("department:CS", "department:CSYE"))
        if "ai" in group.names:
            return _clarify(("department:AAI", "other_department"))
        if "ml" in group.names:
            return _clarify(("department:CS", "department:DS", "other_department"))

    if set(include) & set(exclude) or not (include or exclude):
        return ScopeDecision("search")
    scopes = [g for g in groups if g in sources or g in negative]
    return ScopeDecision(
        "filter", include=include, exclude=exclude,
        retrieval_query=_retrieval_text(text, scopes),
    )


def _choose(decision: ScopeDecision, choice: str, seen: set[str]) -> ScopeDecision:
    """Replay exactly one offered choice. 中文：只接受本轮实际给出的候选编号。"""
    if decision.action != "clarify" or choice not in decision.candidates:
        raise ValueError("choice was not offered")
    if choice in ("other_program", "other_department"):
        # An earlier page must not reappear after a second "other" click.
        # 中文：逐步重放已展示的编号，继续翻页时不重复前面的选项。
        seen.update(item.split(":")[1].split("-")[0] for item in decision.candidates if ":" in item)
        if choice == "other_program":
            options = (f"program:{p}" for p in PLAN_PROGRAMS if p not in seen)
        else:
            options = (f"department:{p}" for p in PROGRAM_NAMES if p not in seen)
        return replace(_clarify(options, decision.intent), course_focus=decision.course_focus)
    kind, value = choice.split(":", 1)
    if kind == "department":
        return ScopeDecision("filter", include=(value,))
    program, _, pathway = value.partition("-")
    return ScopeDecision(
        "plan", program=program, pathway=pathway.lower() or None,
        intent=decision.intent, course_focus=decision.course_focus,
    )


def resolve_scope(
    query: str, *, selected_program: str | None = None, lang: str | None = None,
    choices: Sequence[str] = (),
) -> ScopeDecision:
    """Use a verified family prefix and ordered choice IDs. Versions belong to the caller.

    中文：输入已核对的项目前缀和依次点过的编号，具体方案版本留给调用方。
    """
    if selected_program is not None and selected_program not in PLAN_PROGRAMS:
        raise ValueError("unknown selected program")
    text = re.sub(r"[^\S\r\n]+", " ", unicodedata.normalize("NFKC", query)).strip()
    groups = _groups(text)
    background = _unique(code for g in groups if _IDENTITY.search(g.left) for code in g.codes)
    decision = _decide(text, groups, selected_program, background)
    seen: set[str] = set()
    for choice in choices:
        decision = _choose(decision, choice, seen)
    return replace(
        decision, background=background, retrieval_query=decision.retrieval_query or query,
        lang=lang or ("zh" if re.search(r"[\u3400-\u9fff]", text) else "en"),
    )
