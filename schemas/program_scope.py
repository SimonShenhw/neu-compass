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
    OTHER_PROGRAM_NAMES,
    PLAN_PROGRAMS,
    PROGRAM_MARKER,
    PROGRAM_NAMES,
)
from schemas.unlisted_program import asks_about_plan, find_unlisted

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
    unlisted_names: tuple[str, ...] = ()
    program_from_page: bool = False
    plan_question: bool = False

    @property
    def notice_line(self) -> Literal["P", "S"] | None:
        if not self.unlisted_names or self.missing_plan_for:
            return None
        if self.action == "plan":
            return "P"
        if self.action in ("search", "filter") and self.plan_question:
            return "S"
        return None


# Both routes use this same-sentence test. The chat module re-exports it for compatibility.
# 中文：两端共用基础课的同句判断，聊天路由保留原导入名。
_SAME_SENTENCE = r"[^。！？!?\r\n]*"
_ZH_BASICS = r"(?:基础|入门)"
_ZH_CHOOSING = r"(?:选|推荐|哪些|有没有)"
_TERM = r"first[- ]?semester|第一(?:个)?学期|第一年|first[- ]?year|recommended for new|刚入学"
_FOUNDATIONAL_INTENT_RE = re.compile(
    rf"(?:{_TERM}|foundational|core course|"
    rf"{_ZH_BASICS}(?:一点|一些|点|些)?(?:级|类)?的?课|"
    rf"{_ZH_CHOOSING}{_SAME_SENTENCE}{_ZH_BASICS}|"
    rf"{_ZH_BASICS}{_SAME_SENTENCE}{_ZH_CHOOSING})",
    re.IGNORECASE,
)

_CREDIT = re.compile(
    r"(?:计入|计进|算入|算进|抵扣|算不算|(?<!计)算(?!法)).{0,8}(?:学分|毕业|要求)|"
    r"\b(?:count(?:s|ed)? (?:for|towards?)|transfer credit|apply towards?)\b", re.I,
)
# Strong plan questions can use the page program. Generic needs must bind to a
# named target on the appropriate side, never just the speaker's identity.
# 中文：方案专用问法可用页面项目。泛问法必须在目标位置点名项目，不能拿自述身份补位。
_RULES = re.compile(
    r"核心课|必修|必选课|必须(?:选|修)|(?:培养|毕业|学位|项目)(?:方案|要求)|"
    r"\b(?:(?:degree|graduation|program|core) requirements?|(?:core|required) (?:courses?|classes)|"
    r"required for (?:(?:the|my|this|an?) )?(?:degree|program|major|graduation)|"
    r"requirements? for|curriculum|degree plan)\b", re.I,
)
_NEED_AFTER = re.compile(
    r"^\s*(?:的?(?:专业|项目|硕士|学位)\s*)?(?:的?学生\s*)?(?:毕业)?"
    r"(?:一般|一共|总共|至少|主要|分别|都)?需?要[修上选]\s*(?:哪些|什么|哪几|几门|多少|的课)",
)
_NEED_BEFORE = re.compile(r"\b(?:need(?:ed)?(?: to take)?|required) for(?: the| my| an?)?\s*$", re.I)
_SCHEDULE = re.compile(
    rf"{_TERM}|新生\s*(?:(?:该|应该|一般|怎么|如何|要|能|可以)\s*)?(?:选|修|上|推荐)", re.I,
)
_ELIGIBILITY = re.compile(
    r"(?<!都)能选(?:哪些|什么|哪几)|可以(?:选|修)(?:哪些|什么|哪几)|可选课程|"
    r"\b(?:can (?:i|we) take (?:in|for|as)|eligible (?:for|to take)|"
    r"(?:majors?|students?) (?:can|may) take|can .{1,35} (?:majors?|students?) take)\b", re.I,
)


def _intent(text: str, *, has_provider: bool) -> Intent | None:
    if _CREDIT.search(text):
        return "credit"
    if _RULES.search(text):
        return "requirements"
    if _ELIGIBILITY.search(text):
        return "eligibility"
    # Introductory courses from a department can be a plain search. An explicit
    # semester still needs the plan. 中文：「某系入门课」可直接搜，明问学期安排则查方案。
    if _SCHEDULE.search(text) or (not has_provider and _FOUNDATIONAL_INTENT_RE.search(text)):
        return "schedule"
    return None


# A topic needs a role before its possible meanings matter.
# 中文：方向词只有承担项目、路径或开课方角色时才需要消歧。
_TOPICS = {
    "ai": "ai", "人工智能": "ai", "artificial intelligence": "ai",
    "机器学习": "ml", "machine learning": "ml", "align": "align", "connect": "connect",
    "计算机": "computing", "computing": "computing",
}
_NAMES = {
    name.lower(): code
    for code, row in PROGRAM_NAMES.items()
    for name in (code, row.zh, row.en, *row.variants, *row.degrees, *row.marked)
}
_DEGREES = {name.lower() for row in PROGRAM_NAMES.values() for name in row.degrees}
_MARKED = {name for row in PROGRAM_NAMES.values() for name in row.marked}
# A short marked name may follow a function word, verb or conjunction. A noun
# stem usually forms a compound instead. 中文：汉字紧邻短名时，只放行虚词、动词和连词。
_SHORT_BOUNDARIES = frozenset("是些和与及跟或者看找选要读学上修在的个不没除了只都对从搜有么荐于下进扣")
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
_OTHER_NAME = re.compile("|".join(map(_pattern, OTHER_PROGRAM_NAMES)), re.I | re.ASCII)
_JOIN = re.compile(r"\s*(?:和|与|跟|或(?:者)?|还是|以及|及|、|[/&+]|and|or)\s*", re.I)
_IDENTITY = re.compile(
    r"(?:我是|我在读|我读(?:的)?(?:是)?|我的专业是|我主修|"
    r"\bi(?:'m|’m| am| study| major in)(?: (?:an?|in|in the))?)\s*$", re.I,
)
# Match a statement of past study. A course level ("undergraduate CS courses")
# is not a student identity. 中文：只认学习经历句式，本科课程的层级不能充当学生背景。
_PRIOR_STUDY = r"(?:undergrad(?:uate)?|bachelor(?:['’]s)?)\b"
_PRIOR_LEFT = re.compile(
    r"(?:本科\s*(?:(?:专业|主修)?是[学读]?|[学读](?:过|的)(?:是)?|主修)|我本科[学读]|"
    r"(?:以前|之前)\s*(?:是|主修|[学读](?:过|的)?(?:是)?)|"
    rf"\b(?:(?:my|an?) )?(?:{_PRIOR_STUDY}|background)(?: (?:degree|major|studies))?"
    r"(?: (?:was|is)(?: in)?| in))\s*$", re.I,
)
_PRIOR_RIGHT = re.compile(
    rf"^\s*(?:是我(?:的)?本科|背景|background\b|(?:was my|as an?) {_PRIOR_STUDY})", re.I,
)
_PAST_IDENTITY = re.compile(r"(?:我是|我读的是|\bi was(?: an?)?|\bi majored in)\s*$", re.I)
_PAST_LEVEL = re.compile(rf"^\s*(?:本科|(?:in )?{_PRIOR_STUDY})", re.I)
_PROGRAM = re.compile(rf"^\s*(?:{PROGRAM_MARKER})", re.I)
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
# Bind a whole negative word to the nearest name, within its own left gap.
# Only known links to a provider justify exclusion. Other short gaps are uncertain.
# 中文：否定只看紧邻名字的完整词，中间至多几个字或一个短修饰语，不跨名称传递。
# 「是不是」不是「不是」，单字「别」须有词界，不能从「识别」「级别」「别的」截出。
_BIE = r"(?<![特分级识区类个性差判辨鉴甄国职告离派])别(?![的人处])"
_NEGATIVE = re.compile(
    rf"(?:(?<!要)不要|(?<!想)不想|(?<!选)不选|(?<!看)不看|{_BIE}|非(?!常)|(?<!是)不是|排除|除了|"
    r"\bnon-|\b(?:don['’]t|do not|not|no|other than|exclude|excluding|except|without|avoid)\b)"
    r"(?P<gap>(?:\s*[\u3400-\u9fff]){0,4}|[\u3400-\u9fff]{1,6}的|(?: [a-z]+){1,4})\s*$", re.I,
)
_NEGATIVE_LINK = re.compile(
    r"(?:再\s*)?(?:要|选|看|上|学|修|推荐)?|(?:want(?: to take)?|take|show|include)(?: any| the| more)?|"
    r"any|the|more|for", re.I,
)
_HESITATION = re.compile(r"(?:要不要|不一定|不太想|不排除|不是不要)\s*(?:要|选|看|上|修)?\s*$")
_POST_NEGATIVE = re.compile(r"^\s*(?:的课(?:程)?|课程?)\s*我?(?:不要|不选|不看)\s*$")
_WIDEN = re.compile(
    rf"(?:不(?:要|想|能)?|{_BIE})\s*(?:只|仅|光|限|局限)|"
    r"\b(?:not|don['’]t|never)\s+(?:(?:want|show|include|limit to)\s+)?(?:only|just|limited to)\b", re.I,
)
_UNSURE = re.compile(r"不确定|可能是|不清楚|拿不准|到底是|还是|\b(?:unsure|not sure|uncertain|whether)\b", re.I)

# Independent last check for positive filters. Do not try to parse the modifier:
# mixed scripts, digits and punctuation inside it must not reverse a negative.
# 中文：正筛前独立把关，不猜中间的修饰语。只阻止纳入，绝不据此推断排除。
# Named yes/no forms only: a generic X不X also spans words (选修不修) and hides hesitation (选不选).
# 中文：只列常见正反问。通配的「X不X」会跨词吞掉真否定，也会放过「选不选」这类犹豫。
_NON_NEGATIVE = re.compile(
    r"是不是|(?<!可)能不能|可不可以|会不会|适不适合|好不好|值不值得|行不行|不知道(?!是否)|有没有|不同|不错|不仅|非常"
)
_INCLUDE_RISK = re.compile(
    rf"不|{_BIE}|没|非|无|勿|除|\bnon-|\b(?:no|not|don['’]t|never|without|except|exclude|excluding|avoid)\b",
    re.I | re.ASCII,
)


def _safe_to_include(left: str) -> bool:
    """Inspect the local gap only. 中文：左侧已按分句和前一个名称切开，只看邻近的 48 字符。"""
    return not _INCLUDE_RISK.search(_NON_NEGATIVE.sub(" ", left[-48:]))


@dataclass(frozen=True, slots=True)
class _Group:
    """Adjacent names with a shared predicate. 中文：共享同一谓词的并列名称。"""

    start: int
    end: int
    names: tuple[str, ...]
    left: str
    right: str
    degree: bool
    known_spans: tuple[tuple[int, int], ...]

    @property
    def prior_study(self) -> bool:
        return bool(
            _PRIOR_LEFT.search(self.left) or _PRIOR_RIGHT.match(self.right)
            or (_PAST_IDENTITY.search(self.left) and _PAST_LEVEL.match(self.right))
        )

    @property
    def need_target(self) -> bool:
        return bool(
            (self.codes or "connect" in self.names or _PROGRAM.match(self.right))
            and (_NEED_BEFORE.search(self.left) or _NEED_AFTER.match(self.right)
                 # 中文：「X required or optional for Connect」也是问方案。
                 or ("connect" in self.names and re.search(r"\brequired\b.*\bfor\s*$", self.left, re.I)))
        )

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(name for name in self.names if name in KNOWN_PROGRAM_PREFIXES)


# "connect" is also an ordinary verb. Decide each occurrence from its neighbours; a verb is simply not seen.
# 中文：connect 也是普通动词。按前后的词逐个判断，当动词的就当没看见，结果跟以前一样。
_AAI_JOINER = re.compile(r"\s*(?:[-–—(（]|的)?\s*")
_CONNECT_VERB = re.compile(
    r"\s*(?:起来|到(?!底)|上(?!什么|哪|几|多少|的|课|学期)|着|了(?!解)|在一起|一?下(?!学期|面|列))"
    r"|\s+(?:with|together)\b|\s+to\b(?!\s+(?:graduate|finish|complete|earn|get)\b)"
)
_CONNECT_ALONE = re.compile(r"\s*(?:$|[:：—–]|['’]s\b)|\s+-\s")
_CONNECT_QUESTION = re.compile(r"\s*(?i:how|why)\s+(?i:do|does|did|can|could|should|would|will)\s+"
                               r"(?!(?i:i|we|you|students)\b)")
_CONNECT_AFTER = re.compile(r"(?:\b(?i:in|for|of|from|at|about|into|the|a|an|than|vs|or|is|does"
                            r"|(?:switch|transferr?|apply|mov|chang)(?:e|es|ed|ing)?\s+to)"
                            r"|是|在|读|选|了|到|转|进|申请|录取|和|还是)\s*$")
_CONNECT_SUBJECT = re.compile(r"(?:\b(?i:i|we|you|they|to|can|could|should|would|will|help|let|courses|classes"
                              r"|electives)|想|能|会|可以|怎么|如何|来|去|帮我|互相|之间)\s*$")
_CONNECT_PLAN = re.compile(r"\s*(?:路径|路线|方向|版|专业|方案|的|(?i:program|pathway|track|path|plan)\b)")
_CONNECT_NOUN = re.compile(r"\s*(?:(?!学长|学姐|同学|校友|老师|几个|一些)[\u3400-\u9fff]|(?i:program|pathway|track|path|plan"
                           r"|required|requirements?|core|courses?|classes|curriculum|degree|electives?|students?|first"
                           r"|mps|have|has|includes?|requires?|needs?|offers?)\b)")
# Unsure or comparing the two AAI paths. 中文：拿不准或比较两条路径；「不确定……Connect」要 Connect 在分句末尾。
_CONNECT_UNSURE = re.compile(
    r"普通|常规|standard|regular|一样|差几|差多少|差别|区别|对比|\bvs\b|difference|\bdiffers?\b|compare|"
    r"(?:还是|\bor)\s*(?:AAI\s*)?connect|connect\s*(?:还是|or\b)|(?:不知道|不清楚|不确定|拿不准|可能|到底|not sure|unsure|whether)"
    r"[^，,。.?？!！;；]{0,12}?(?:AAI\s*)?connect\s*(?:$|[，,。.?？!！;；])", re.I)


def _connect_is_name(clause: str, match: re.Match[str], after_aai: bool) -> bool:
    """First rule that applies wins; anything else is the verb. 中文：从上往下，先中的算数，其余都是动词。"""
    word, before, after = match[0], clause[:match.start()], clause[match.end():]
    if _CONNECT_VERB.match(after):
        return False
    if after_aai:
        # "How do the core courses in AAI connect ...": a lowercase verb. 中文：How/Why do 开头的小写 connect 是动词。
        return not (word.islower() and _CONNECT_QUESTION.match(clause))
    if not before.strip() and _CONNECT_ALONE.match(after):
        return True
    if _CONNECT_AFTER.search(before) or (before.strip() and word[0].isupper() and not word.isupper()):
        return True
    if _CONNECT_SUBJECT.search(before):
        return bool(_CONNECT_PLAN.match(after))
    return bool(_CONNECT_NOUN.match(after))


def _unique(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def _groups(text: str) -> list[_Group]:
    # Mask, rather than delete, references so separate phrases cannot become adjacent.
    # 中文：用等长占位保护课号和位置，避免两边本来分开的词拼在一起。
    masked = _ANSWER_CODE_RE.sub(lambda m: "#" * len(m[0]), text)
    # Names of other programs are masked too, so ours is never cut out of them.
    # 中文：别的项目名也这样打码，不从中截出本站名称。
    masked = _OTHER_NAME.sub(lambda m: "#" * len(m[0]), masked)
    groups = []
    for clause in re.finditer(r"[^,;。.!?；！？\n\r]+", masked):
        chains: list[list[re.Match[str]]] = []
        for match in _NAME_RE.finditer(clause[0]):
            if match[0].upper() in AMBIGUOUS_PREFIXES and not match[0].isupper():
                continue
            if match[0] in _MARKED and match.start():
                before = clause[0][match.start() - 1]
                if ("\u3400" <= before <= "\u9fff" and before not in _SHORT_BOUNDARIES
                        and not clause[0][:match.start()].endswith(("计入", "算入", "算不算"))):
                    continue
            # Keep an attributive topic inside the modifier, not a separate provider. Connect is a pathway, not a topic.
            # 中文：「机器学习方向的」修饰后面的课，不单独切出一个开课方；Connect 是路径名，不在此列。
            if (match[0].lower() in _TOPICS and match[0].lower() != "connect"
                    and clause[0][match.end():].lstrip().startswith("方向的")):
                continue
            # Keep a named pathway attached to its target in both languages.
            # 中文：CS Align、AAI Connect 共用同一组左右谓词，不能只留下 CS 或 AAI。
            previous = chains[-1][-1] if chains else None
            gap = clause[0][previous.end():match.start()] if previous else ""
            after_aai = bool(previous and _NAMES.get(previous[0].lower()) == "AAI" and _AAI_JOINER.fullmatch(gap))
            if match[0].lower() == "connect" and not _connect_is_name(clause[0], match, after_aai):
                continue
            pathway = previous and (
                (_NAMES.get(previous[0].lower()) == "CS" and gap.isspace() and match[0].lower() == "align")
                or (after_aai and match[0].lower() == "connect"))
            if not pathway and not _JOIN.fullmatch(gap):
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
                tuple((clause.start() + m.start(), clause.start() + m.end())
                      for m in chain if m[0].lower() in _NAMES),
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


_Role = Literal["ignore", "background", "exclude", "provider", "identity", "target"]


def _role(group: _Group) -> _Role:
    """Assign one local role before combining names. 中文：先逐个判角色，再合并范围。"""
    if re.match(r"\s*(?:(?:系|专业|学院)\s*)?(?:以外|之外)", group.right):
        return "ignore"
    provider = _department(group)
    if _POST_NEGATIVE.match(group.right):
        return "exclude"
    left = _OFFER.sub("", group.left)
    if provider and _HESITATION.search(left):
        return "ignore"
    cue = _NEGATIVE.search(left)
    if cue and not _WIDEN.match(left, cue.start()):
        # A denied identity is neither background nor an excluded department.
        # 中文：否定身份不等于排除课。否认的身份、拿不准的否定都只丢掉当前名称。
        gap = cue["gap"].strip()
        # "Exclude CS" can stand alone, but "not a CS major" cannot exclude courses.
        # 中文：明确的排除指令可省略“的课”，否认身份时仍须有开课证据。
        bare_exclusion = (
            group.codes and not group.degree and not _PROGRAM.match(group.right)
            and not _PAST_LEVEL.match(group.right)
            and not re.match(r"非|不是|non-|(?:not|no|without)\b", cue[0], re.I)
        )
        if not (provider or bare_exclusion) or not _NEGATIVE_LINK.fullmatch(gap):
            return "ignore"
        return "exclude"
    if group.prior_study:
        return "background"
    if provider:
        return "provider"
    return "identity" if _IDENTITY.search(group.left) else "target"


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
    # Only explicit consent permits a department listing.
    # 中文：没有方案时，学生明确接受参考才列课。
    if _REFERENCE.search(text) and not _REFUSE_REFERENCE.search(text):
        return ScopeDecision("filter", include=(code,), missing_plan_for=code, notices=("no_plan_reference",))
    return ScopeDecision("no_plan", missing_plan_for=code, notices=("no_plan_only",))


def _plan(
    text: str, intent: Intent, groups: list[tuple[_Group, _Role]], selected: str | None,
    focus: tuple[str, ...],
) -> ScopeDecision | None:
    """Settle the program first, then the Connect pathway. 中文：先照原来的办法定项目，再看是不是 Connect。"""
    decision = _program_plan(text, intent, groups, selected, focus)
    if not any("connect" in g.names for g, _ in groups):
        return decision
    # Another program asked about. A topic (「机器学习方向」) or the student's own identity is not one.
    # 中文：句子里还问了别的项目；方向词、学生自述的身份都不算。
    others = any(role == "target" and (set(g.codes) - {"AAI"} or "align" in g.names) for g, role in groups)
    on_aai = decision is not None and decision.action == "plan" and decision.program == "AAI"
    named_aai = any("AAI" in g.codes for g, _ in groups)
    if _CONNECT_UNSURE.search(text) and (on_aai or (named_aai and not others)):
        return _clarify(("plan:AAI-standard", "plan:AAI-Connect"), intent)
    if on_aai:
        return replace(decision, pathway="connect")
    if not others:
        return _clarify(("plan:AAI-Connect", "other_program"), intent)
    return decision


def _program_plan(
    text: str, intent: Intent, groups: list[tuple[_Group, _Role]], selected: str | None,
    focus: tuple[str, ...],
) -> ScopeDecision | None:
    # Bind a degree or explicit plan target before falling back to the student's identity.
    # 中文：先找被问到的学位，再考虑自述或页面身份。课程来源不决定学分归属。
    names = _unique(name for group, _ in groups for name in group.names)
    programs = tuple(name for name in names if name in PLAN_PROGRAMS)
    if "align" in names:
        if "CS" in programs and (_UNSURE.search(text) or re.search(r"普通|standard", text, re.I)):
            return _clarify(("plan:CS-standard", "plan:CS-Align"), intent)
        return _clarify(("plan:CS-Align", "other_program"), intent)
    if len(programs) > 1 and _UNSURE.search(text):
        return _clarify((f"program:{p}" for p in programs), intent)

    explicit = [g for g, role in groups if role == "target"]
    targets = [g for g in explicit if g.degree or _PROGRAM.match(g.right)]
    codes = _unique(code for group in (targets or explicit) for code in group.codes)
    if not codes:
        for group, role in groups:
            if not _PROGRAM.match(group.right) and role != "identity":
                continue
            if "ai" in group.names:
                return _clarify(("program:AAI", "other_program"), intent)
            if "ml" in group.names:
                return _clarify(("program:CS", "program:DS", "other_program"), intent)
            if "computing" in group.names:
                return _clarify(("program:CS", "other_program"), intent)
        codes = _unique(code for group, role in groups if role == "identity" for code in group.codes)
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
    return ScopeDecision("plan", program=target, intent=intent, course_focus=focus,
                         program_from_page=not codes)


# Remove only the matched provider phrase from the retrieval copy. Offsets refer
# to a same-length mask, so the original course numbers survive unchanged.
# 中文：只去掉已绑定的范围短语。位置按等长掩码计算，课号依然留在检索文本里。
_PROVIDER_SUFFIX = re.compile(
    r"^\s*(?:(?:专业|系|学院|那边)\s*)?(?:(?:开(?:设)?的|的|都能选的)?课程?|"
    r"(?:department\s+)?(?:courses?|classes|labs?|electives?)\b|department\b)", re.I,
)
_FILLER = re.compile(
    r"(?:\s|[,。.!?；！？]|我|了|的|只|想|看|找|有|哪|些|什么|"
    r"\b(?:i|show|me|only|list|the|please|which|are|what|courses?|classes)\b)*", re.I,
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


def _decide(text: str, roles: list[tuple[_Group, _Role]], selected: str | None,
            intent: Intent | None) -> ScopeDecision:
    # Widening spans clauses but clears only provider limits. It cannot cancel
    # a plan, credit or conflict check. 中文：放宽只撤整问的限系，不跳过方案、学分和冲突。
    scopes = [(g, role) for g, role in roles if role in ("provider", "exclude")]
    if _WIDEN.search(text):
        scopes = []
    sources = [g for g, role in scopes if role == "provider" and _safe_to_include(g.left)]
    include = _unique(code for g in sources for code in g.codes)
    exclude = _unique(code for g, role in scopes if role == "exclude" for code in g.codes)

    programs = [(g, role) for g, role in roles if role in ("target", "identity")]
    if intent is None:
        programs = [(g, role) for g, role in programs if role == "target" and g.need_target]
        if programs:
            intent = "requirements"
    # An exclusion alone is a course search even when the semester is named.
    # 中文：只有学期背景和排除条件时保留排除，不回退到页面项目。
    if intent and not (intent == "schedule" and exclude and not programs):
        plan = _plan(text, intent, programs, selected, include)
        if plan is not None:
            # Even an opt-in reference list cannot reintroduce an excluded provider.
            # 中文：同意参考也不能让缺方案的院系重新进入已否定的范围。
            if set(plan.include).intersection(exclude) or any(
                set(g.codes).intersection(plan.include) and not _safe_to_include(g.left) for g, _ in programs
            ):
                if plan.missing_plan_for:
                    return replace(plan, action="no_plan", include=(), notices=("no_plan_only",))
                return ScopeDecision("search")
            if plan.action in ("plan", "clarify"):
                return replace(plan, course_focus=include, exclude=exclude)
            return plan

    # Explicit alternatives under uncertainty are choices, otherwise use a union.
    # 中文：明确表示拿不准时给候选，其余并列开课方取并集。
    if set(include) & set(exclude):
        return ScopeDecision("search")
    if sources and _UNSURE.search(text):
        options = _unique(code for g, role in roles if role in ("provider", "target") for code in g.codes)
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

    if not (include or exclude):
        return ScopeDecision("search")
    return ScopeDecision(
        "filter", include=include, exclude=exclude,
        retrieval_query=_retrieval_text(text, [g for g, _ in scopes]),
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
        return replace(_clarify(options, decision.intent), course_focus=decision.course_focus, exclude=decision.exclude)
    kind, value = choice.split(":", 1)
    if kind == "department":
        return ScopeDecision("filter", include=(value,))
    program, _, pathway = value.partition("-")
    return ScopeDecision(
        "plan", program=program, pathway=pathway.lower() or None,
        intent=decision.intent, course_focus=decision.course_focus, exclude=decision.exclude,
    )


_NOTICE_PUNCTUATION = str.maketrans({"，": "。", "（": "【", "…": "。。。"})


def _normalized_query(query: str) -> str:
    return re.sub(r"[^\S\r\n]+", " ", unicodedata.normalize("NFKC", query)).strip()


def resolve_scope(
    query: str, *, selected_program: str | None = None, lang: str | None = None,
    choices: Sequence[str] = (),
) -> ScopeDecision:
    """Use a verified family prefix and ordered choice IDs. Versions belong to the caller.

    中文：输入已核对的项目前缀和依次点过的编号，具体方案版本留给调用方。
    """
    if selected_program is not None and selected_program not in PLAN_PROGRAMS:
        raise ValueError("unknown selected program")
    text = _normalized_query(query)
    roles = [(group, _role(group)) for group in _groups(text)]
    # Past study is useful context but cannot supply a current program or provider.
    # 中文：过去的学习经历只记背景，不参与开课方、当前项目和冲突判断。
    background = _unique(code for g, role in roles if role in ("background", "identity") for code in g.codes)
    intent = _intent(text, has_provider=any(role in ("provider", "exclude") for _, role in roles))
    # In a plan question 「AAI Connect 的课」 names the Connect plan, as plain AAI before 「Connect」 did in main.
    # 中文：问方案的句子里，「AAI Connect 的课」指 Connect 方案（main 里 AAI 后面隔着 Connect，本来就当目标）；只搜课时照旧按院系。
    if intent:
        roles = [(g, "target" if role == "provider" and "connect" in g.names else role) for g, role in roles]
    decision = _decide(text, roles, selected_program, intent)
    seen: set[str] = set()
    for choice in choices:
        decision = _choose(decision, choice, seen)
    # Only annotate the final decision. Topic-only groups leave degree names such as MS in AI free.
    # 中文：点选重放完才加注记。单独的方向词不占位，保留 MS in AI 这样的学位写法。
    occupied = (span for group, _ in roles for span in group.known_spans)
    # A verified page plan can settle a path choice without replay. Clicks recompute this guard.
    # 中文：页面已核验的方案可以直接确认路径。点候选时会用本问最终项目重算。
    program = selected_program if decision.action == "clarify" else decision.program
    # Only the notice distinguishes these Chinese boundaries from their ASCII forms.
    # Use NFKC-stable punctuation of the same folded width so occupied spans still line up.
    # 中文：仅认名区分这些中文标点和英文写法。替代标点归一后宽度相同，已知名称下标不变。
    marked = query.translate(_NOTICE_PUNCTUATION)
    names = find_unlisted(text if marked == query else _normalized_query(marked), occupied, program)
    return replace(
        decision, background=background, retrieval_query=decision.retrieval_query or query,
        unlisted_names=names, plan_question=bool(intent or decision.intent or asks_about_plan(text)),
        lang=lang or ("zh" if re.search(r"[\u3400-\u9fff]", text) else "en"),
    )
