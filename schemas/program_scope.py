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
    # Not sure a plan was asked for: offer the course search beside the plans, never answer from one unasked.
    # 中文：看不准是不是在问方案。选方案的按钮旁边多给一个「搜课」，不直接照方案答。
    tentative: bool = False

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


# A plan also records total credits, directions, electives, the exit project and the GPA. Each row: the fact, words
# showing that the program is asked about, and what is enough when nothing else is left ("#" is a named program).
# 中文：方案里还写着总学分、方向、选修、毕业项目、GPA。每行依次是：说的哪一样；说明在问整个项目的词；整句不剩别的时，有什么就够
# （# 代表点名的项目）。
_PLAN_FACTS = tuple(tuple(re.compile(part, re.I | re.ASCII) for part in row) for row in (
    # A price is not a plan fact. 中文：问钱的不算。
    (r"学分|\b(?:(?:credit|semester) hours?|credits?)\b",
     r"^(?!.*\b(?:how much (?:is|are|for)|costs?|per credit|tuition)\b).*?(?:毕业|总学分|一共|总共|整个|全部|读完|读下来|"
     r"[修读]满|修完|要修|项目|专业|学位|硕士|\b(?:degree|graduat\w*|master['’]?s?|ms|mps|programs?|earn|whole|total)\b)",
     r"#"),
    # A counted or chosen direction, not a topic: 「数据库方向的课」 stays a search. 中文：数得出、选得了的方向才算，主题词后面的不算。
    (r"(?:^|(?<=[个些么啥分选定的有种条,，]))方向(?!的?(?:课|选修))|\b(?:concentrations?|speciali[sz]ations?|tracks?)\b",
     r"几个|哪些|哪几|什么|啥|[分选定]|有|必须|一定|"
     r"\b(?:list|names?|what|which|have|has|is there|are there|declar\w+|without|options?)\b", r"(?!)"),
    (r"(?:选修|限选|任选)(?:课程?)?|\belectives?\b",
     r"[修选上]几门|几个?学分|多少|几选几|最少|至少|最多|上限|名单|清单|必须|一定|能不能|各|认|算|抵|"
     r"\b(?:count|list|how many|each|approved|free|open|have to)\b", r"#|哪|什么|啥|几|有|\b(?:what|which|any)\b"),
    (r"论文", r"毕业|硕士|学位|专业|项目", r"(?!)"),
    (_RULES.pattern, r"(?!)", r""),
    (r"capstone|毕业(?:项目|设计|论文)|毕设|硕士论文|\bthesis\b",
     r"必|要|得|需|选|不写|还是|代替|顶|抵|几个?学分|多少|哪门|课号|是什么|有|"
     r"\b(?:mandatory|required?|options?|track|need|have to|instead|which|what|credits?|or|is there)\b", r"(?!)"),
    # Admission is not graduation. 中文：问录取的不算。
    (r"gpa|绩点", r"^(?!.*\bget in(?:to)?\b).*?(?:毕业|学位|拿证|读完|最低|要求|"
     r"\b(?:degree|graduat\w*|programs?|minimum|requirements?)\b)", r"(?!)"),
))
# Function words. With the facts and names removed, a question made only of these asks about the plan and nothing else.
# 中文：虚词。去掉上面几样和项目名以后，整句只剩这些词，才算看得准。漏了哪个词，最多是多给一个「搜课」按钮。
_PLAN_REST = re.compile(
    r"(?:这|本|该)个?(?=\s*(?:项目|专业|学位|硕士))|\bthis(?= (?:program|degree|major|master))|"
    r"你好|您好|请问|想问|问一下|想知道|知道|告诉我|帮我|麻烦|谢谢|查一下|看一下|一下|我们|我|你们|你|"
    r"有没有|是不是|能不能|可不可以|要不要|需不需要|哪几个|哪几门|哪些|哪个|哪门|哪几|哪|什么|啥|多少|几个|几门|几|是否|"
    r"一共|总共|共|总|全部|整个|至少|最低|最少|一般(?!是|几|多少)|都|才能|才|就|还|再|和|以及|及|跟|对|在|里面|里|从|"
    r"需要|要求|必须|应该|可以|要|得|能|会|有|是|算|(?<!多少)(?<!几)分|"
    r"修满|修完|读完|达到|拿到|选择|修|选|上|读|学|拿|满|完|写|做|到|"
    # 「做项目」 and 「有项目」 are projects inside a course. 中文：「做项目」「有项目」说的是课里的项目，留下来。
    r"毕业|(?<![做有])(?<!做[个的])项目|专业|学位|硕士|研究生|培养方案|方案|课程|课|学生|的话|的|了|吗|呢|啊|呀|么|嘛|吧|个|门|种|"
    r"\b(?:hi|hello|hey|please|pls|thanks|thank you|tell|know|i['’]?m|i|we|you|my|our|me|(?-i:a)|an|the|and|or|if|so|"
    # The "it" of "it takes to graduate" or "to finish my degree" points at nothing. With any other object, such as
    # "to earn credit for the course", it may be the last course. 中文：毕业、读完学位或项目，这种 it 不指任何东西；
    # to 后面的宾语是别的，比如「earn credit for the course」，就可能在说上一门课。
    r"is|are|was|be|do|does|did|can|could|should|would|will|must|have to|have|has|get|there|any|all|"
    r"it(?=\s+takes?\b[^.?!]*\bto\s+(?:graduate\b|(?:finish|complete|earn|get)\s+(?:(?:an?|the|my|our|this)\s+)?"
    r"(?:#|(?:degree|programs?|masters?|ms|mps)\b)))|"
    r"how|many|much(?! (?:is|are|for)\b)|what|what['’]?s|which|where|to|for|of|in|from|at|with|by|"
    r"needs?|needed|required?|requires|requirements?|takes?|taking|choose|pick|offered|offers?|available|options?|list|"
    r"graduat\w+|finish|complete|completing|earn|total|overall|minimum|min|at least|"
    r"programs?|degree|master['’]?s|masters?|ms|mps|major|students?|courses?|class(?:es)?|plan)\b|"
    r"[\s#?？!！,，。.、~…:：;；()（）/&+'’\"“”-]+", re.I | re.ASCII)


# A topic needs a role before its possible meanings matter.
# 中文：方向词只有承担项目、路径或开课方角色时才需要消歧。
_TOPICS = {
    "ai": "ai", "人工智能": "ai", "artificial intelligence": "ai",
    "机器学习": "ml", "machine learning": "ml", "align": "align",
    "计算机": "computing", "computing": "computing",
}
# Widening this to any 「Align方向的」 misreads 「Align方向的课能算进 DS 的毕业学分吗」.
# 中文：只认后面跟规则词的；全放开会把「Align方向的课能算进 DS 的毕业学分吗」带错。
_ALIGN_RULES = re.compile(r"方向的\s*(?:必修|核心|必选|选修|限选|毕业|培养|学分)")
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
            (self.codes or _PROGRAM.match(self.right))
            and (_NEED_BEFORE.search(self.left) or _NEED_AFTER.match(self.right))
        )

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(name for name in self.names if name in KNOWN_PROGRAM_PREFIXES)


def _unique(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def _groups(text: str) -> list[_Group]:
    # Mask, rather than delete, references so separate phrases cannot become adjacent.
    # 中文：用等长占位保护课号和位置，避免两边本来分开的词拼在一起。
    masked = _ANSWER_CODE_RE.sub(lambda m: "#" * len(m[0]), text)
    # Names of other programs are masked too, so ours is never cut out of them.
    # 中文：别的项目名也这样打码，不从中截出本站名称。
    masked = _OTHER_NAME.sub(lambda m: "#" * len(m[0]), masked)
    # 「Align方向的必修课」 names the pathway only when no other program is named. 中文：句子里有别的项目名时，Align 照旧当修饰语。
    align_alone = not _OTHER_NAME.search(text) and all(
        _NAMES.get(m[0].lower()) in (None, "CS") for m in _NAME_RE.finditer(masked)
        if not (m[0].upper() in AMBIGUOUS_PREFIXES and not m[0].isupper()))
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
            # Keep an attributive topic inside the modifier, not a separate provider. Align before rules is the
            # pathway asked about; only before 「课」 is it still a modifier.
            # 中文：「机器学习方向的」修饰后面的课，不单独切出一个开课方。Align 后面跟必修、核心、毕业这类时说的是走哪条路。
            after = clause[0][match.end():].lstrip()
            if (match[0].lower() in _TOPICS and after.startswith("方向的")
                    and not (align_alone and match[0].lower() == "align" and _ALIGN_RULES.match(after))):
                continue
            # Keep a named pathway attached to its target in both languages.
            # 中文：CS Align 共用同一组左右谓词，不能只留下 CS。
            previous = chains[-1][-1] if chains else None
            gap = clause[0][previous.end():match.start()] if previous else ""
            pathway = (previous and _NAMES.get(previous[0].lower()) == "CS"
                       and gap.isspace() and match[0].lower() == "align")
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


# "connect" is also a verb. A separate layer over the decision above answers only when certain and
# otherwise offers buttons. 中文：connect 也是普通动词。在上面的结果外单独加一层：看得准才答，看不准给按钮。
_CONNECT = re.compile(r"(?<![a-z])connect(?![a-z])", re.I)
_AAI_ROW = PROGRAM_NAMES["AAI"]
_AAI_NAMES = "|".join(map(re.escape, sorted(
    {"AAI", _AAI_ROW.zh, _AAI_ROW.en, *_AAI_ROW.variants, *_AAI_ROW.degrees}, key=len, reverse=True)))
_AFTER_AAI = re.compile(rf"(?<![a-z])(?:{_AAI_NAMES})\s*(?:[-–—(]|的|里的?)?\s*$", re.I)
_CONNECT_ASKS = re.compile(r"\s*(?:how|why|do|does|did|which|can|could|will|would|should)\b", re.I)
_CONNECT_JOINED = re.compile(
    r"(?:\b(?:in|for|of|into|at|about|from|the|than|vs|or|on|starting|joined|got into|"
    r"(?:admitted|accepted|switching|transferring|applying) to)|是|读的?|选[了的]?|在|录了?|进了|报了|被|走的?|转到|转去|换到|"
    r"申请|写着)\s*$", re.I)
_CONNECT_VERB = re.compile(
    r"\s*(?:起来|在一起|一?下(?![个学])|几个|一些|学长|学姐|同学|校友|老师|教授|大家|别人)"
    r"|\s+(?:with|together|me|us|them)\b|\s+to\b(?!\s+(?:graduate|finish|complete|earn)\b)", re.I)
_CONNECT_SUBJECT = re.compile(
    r"(?:\b(?:i|we|you|they|me|us|to|can|could|should|would|will|help|let|courses|classes|electives|requirements)"
    r"|怎么|咋|如何|能|会|可以|想|要|先|帮我|帮忙|互相|之间|来|去|[找和跟的]人|(?:跟|和)\s*\S[^,]{0,7})\s*$", re.I)
_CONNECT_PROGRAM = r"路径|路线|方向|版|专业|方案|项目|(?:program|pathway|track)\b"
_CONNECT_NOUN = re.compile(
    rf"\s*(?:{_CONNECT_PROGRAM}|的(?=\s*\S)|这边|那边|有(?:哪些|那些|什么|几)|需要|要[修上选]|核心|必修|毕业|培养|新生|学生|"
    r"(?:下个?|这个?|第.)学期|(?:path|plan|students?|degree|required|core|courses?|class(?:es)?|"
    r"curriculum|electives?|first|fall|spring|semester|have|has|includes?|requires?|needs?|offers?)\b)", re.I)
_CONNECT_ALONE = re.compile(
    r"\s*(?:$|[^\w\s]|['’]s\b|(?!学长|学姐|同学|校友|老师|教授|人|几个|一些|大家)[\u3400-\u9fff])")
# Both paths named, or unsure which one. 中文：两条路径都说到，或拿不准自己是哪条。
_CONNECT_OTHER = re.compile(
    r"普通|标准|常规|直录|直接录取|两条路|两条线|两个版本|另一套|另一条|standard|regular|direct (?:entry|admit)|"
    r"both (?:versions|paths|pathways|tracks|plans)|非\s*connect|non-?\s*connect", re.I)
_GAP = r"[^,;。.!?\d]*?"  # Same clause, no course number. 中文：同一分句，中间没有课号。
_CONNECT_DOUBT = re.compile(
    rf"(?:不确定|不知道|不清楚|没搞清|搞不清|拿不准|分不清|not sure|unsure|don['’]t know|no idea){_GAP}"
    rf"(?:是不是|是否|算不算|还是|\bif\b){_GAP}connect|\bwhether\b{_GAP}connect|"
    rf"(?:(?:我|自己){_GAP}(?:是不是|是否|算不算)|(?:是不是|是否|算不算){_GAP}(?:我|自己)){_GAP}connect|"
    rf"(?:代表|说明|意味着|\bmeans?\b|怎么知道|怎么看|how can i tell|how do i know){_GAP}connect|"
    r"可能是[^,;。.!?\d]{0,8}?connect|\bmaybe\b[^,;。.!?\d]{0,12}?connect", re.I)
# A negation just before it asks too. 中文：前面 12 个字以内有否定，也要问。
_CONNECT_NOT = re.compile(
    r"(?<!是)不是|没进|没选|没录|没写|没提|不读|不走|不选|除了|\b(?:not|nothing|without|except)\b|n['’]t\b", re.I)
# A lone Connect set against an AAI name in its clause. 中文：单独的 Connect 跟同一分句里的 AAI 之间有连接或比较的词。
_AAI_WORD = re.compile(rf"(?<![a-z])(?:{_AAI_NAMES})(?![a-z]|\s*\d)", re.I)
_CONNECT_LINK = re.compile(r"和|跟|与|还是|或|比|、|/|&|\b(?:and|or|vs|versus|than|from|to|compared)\b", re.I)
_REQUIRED_FOR = re.compile(r"\brequired\b.*\bfor(?:\s+(?:the|my|an?))?\s*$", re.I)


def _connect_kind(clause: str, match: re.Match[str]) -> tuple[str, int]:
    """name, verb or unsure, and where the name starts. 中文：判成路径名、动词或拿不准；先中先算。"""
    word, before, after = match[0], clause[:match.start()], clause[match.end():]
    if aai := _AFTER_AAI.search(before):
        # Capitalised, hyphenated or bracketed, or the object of "required for". 中文：大写、连字符、括号，或 required for 后面。
        if (not word.islower() or re.search(r"[-–—(]\s*$", before)
                or _NEED_BEFORE.search(before[:aai.start()])):
            return "name", aai.start()
        if re.match(r"\s*(?:起来|在一起|一下)", after):
            return "verb", aai.start()
        if re.match(r"\s+(?:(?:program|pathway|track|path|plan|degree|curriculum|required|requirements)\b"
                    r"|students\b(?!\s+(?:with|to)\b))", after, re.I):
            return "name", aai.start()
        # A verb needs a subject other than the speaker before it. 中文：只看 connect 前面有没有 i／we／you。
        if ((_CONNECT_ASKS.match(clause) or re.match(r"\s+(?:with|to|together|well)\b", after, re.I))
                and not re.search(r"\b(?:i|we|you)\b", before, re.I)):
            return "unsure", aai.start()
        return "name", aai.start()
    if _CONNECT_JOINED.search(before):
        return "name", match.start()
    if _CONNECT_VERB.match(after):
        return "verb", match.start()
    if _CONNECT_SUBJECT.search(before):
        if re.match(rf"\s*(?:{_CONNECT_PROGRAM})", after, re.I):
            return "name", match.start()
        unsure = re.match(r"\s*students?\b", after, re.I) or (word[0].isupper() and not word.isupper())
        return ("unsure" if unsure else "verb"), match.start()
    if _CONNECT_NOUN.match(after) or (not before.strip() and _CONNECT_ALONE.match(after)):
        return "name", match.start()
    if before.strip() and word[0].isupper() and not word.isupper():
        return "name", match.start()
    return "unsure", match.start()


def _connect_doubted(text: str) -> bool:
    """_CONNECT_DOUBT, clause by clause and only up to the last connect: without one, its gaps would try every way to
    split the clause. 中文：一句一句看，只看到最后一个 connect；没有 connect 的句子不看，免得把每种断法都试一遍。"""
    return any(_CONNECT_DOUBT.search(text, clause.start(), clause.start() + last.end())
               for clause in re.finditer(r"[^,;。.!?\d]+", text)
               for last in list(re.finditer("connect", clause[0], re.I))[-1:])


def _connect_words(text: str) -> list[tuple[str, str, str, int, int]]:
    """Each connect not read as a verb: kind, clause text before and after, and its span.
    中文：句中不当动词的 connect：判法、分句里前后的字、位置（紧跟 AAI 时从 AAI 算起）。
    """
    words = []
    for clause in re.finditer(r"[^,;。.!?；！？\n\r]+", text):
        for match in _CONNECT.finditer(clause[0]):
            kind, head = _connect_kind(clause[0], match)
            if kind != "verb":
                words.append((kind, clause[0][:head], clause[0][match.end():],
                              clause.start() + head, clause.start() + match.end()))
    return words


def _with_connect(decision: ScopeDecision, text: str, roles: list[tuple[_Group, _Role]],
                  selected: str | None, intent: Intent | None) -> ScopeDecision:
    words = _connect_words(text)
    if not words:
        return decision
    if not intent and decision.action != "plan":
        if not any(_NEED_BEFORE.search(left) or _NEED_AFTER.match(right) or _REQUIRED_FOR.search(left)
                   for _, left, right, _, _ in words):
            # A course search: 「AAI Connect 的课」 reads like 「AAI 的课」. 中文：只搜课时，跟在 AAI 后面的 Connect 当没写。
            spans = [(start + re.match(_AAI_NAMES, text[start:], re.I).end(), end) for kind, _, _, start, end in words
                     if kind == "name" and start < end - len("connect")]
            if not spans:
                return decision
            for start, end in spans:
                text = text[:start] + " " * (end - start) + text[end:]
            return _decide(text, [(g, _role(g)) for g in _groups(text)], selected, None)
        intent = "requirements"
        decision = _decide(text, roles, selected, intent)
    # Another program asked about stays as it was; a topic or the student's identity is not one.
    # 中文：句子里问了别的项目就照旧；方向词、自述的身份不算。
    if decision.action == "no_plan" or any(
        role == "target" and (set(g.codes) - {"AAI"} or "align" in g.names) for g, role in roles
    ):
        return decision
    intent = decision.intent or intent
    two = replace(_clarify(("plan:AAI-standard", "plan:AAI-Connect"), intent),
                  course_focus=decision.course_focus, exclude=decision.exclude)
    on_aai = decision.action == "plan" and decision.program == "AAI"
    named = [span for g, role in roles if "AAI" in g.codes for span in g.known_spans
             if _NAMES.get(text[span[0]:span[1]].lower()) == "AAI" and role != "identity"]
    attached = [(start, end) for _, _, _, start, end in words if start < end - len("connect")]
    # Both paths: 「AAI Connect」 plus another AAI, or a lone Connect linked to an AAI in its clause.
    # 中文：两条都说到——「AAI Connect」外另提 AAI；或单独的 Connect 跟同分句的 AAI 之间有连接、比较的词。
    other_aai = attached and any(not any(start <= s < end for start, end in attached) for s, _ in named)
    linked = any(_CONNECT_LINK.search(gap) for _, left, right, start, end in words if start == end - len("connect")
                 for gap in [left[m.end():] for m in list(_AAI_WORD.finditer(left))[-1:]]
                 + [right[:m.start()] for m in [_AAI_WORD.search(right)] if m])
    negated = any(m.end() > len(left) - 12 for _, left, _, _, _ in words for m in _CONNECT_NOT.finditer(left))
    both = other_aai or linked or negated or _CONNECT_OTHER.search(text) or _connect_doubted(text)
    if both and (on_aai or any("AAI" in g.codes for g, _ in roles)):
        return two
    if on_aai:
        return replace(decision, pathway="connect") if any(w[0] == "name" for w in words) else two
    return replace(_clarify(("plan:AAI-Connect", "other_program"), intent),
                   course_focus=decision.course_focus, exclude=decision.exclude)


def _choose(decision: ScopeDecision, choice: str, seen: set[str]) -> ScopeDecision:
    """Replay exactly one offered choice. 中文：只接受本轮实际给出的候选编号。"""
    if decision.action != "clarify" or choice not in decision.candidates:
        raise ValueError("choice was not offered")
    if choice == "other_search":
        return ScopeDecision("search")
    if choice in ("other_program", "other_department"):
        # An earlier page must not reappear after a second "other" click.
        # 中文：逐步重放已展示的编号，继续翻页时不重复前面的选项。
        seen.update(item.split(":")[1].split("-")[0] for item in decision.candidates if ":" in item)
        if choice == "other_program":
            options = (*(f"program:{p}" for p in PLAN_PROGRAMS if p not in seen),
                       *(("other_search",) if decision.tentative else ()))
        else:
            options = (f"department:{p}" for p in PROGRAM_NAMES if p not in seen)
        return replace(_clarify(options, decision.intent), course_focus=decision.course_focus, exclude=decision.exclude,
                       tentative=decision.tentative)
    kind, value = choice.split(":", 1)
    if kind == "department":
        return ScopeDecision("filter", include=(value,))
    program, _, pathway = value.partition("-")
    return ScopeDecision(
        "plan", program=program, pathway=pathway.lower() or None,
        intent=decision.intent, course_focus=decision.course_focus, exclude=decision.exclude,
    )


_NOTICE_PUNCTUATION = str.maketrans({"，": "。", "（": "【", "…": "。。。"})


# NFKC writes a few characters as up to 18 others, after the request's 500 were counted, and the patterns below take time
# with the third power of the length, over line breaks with the fourth: 247 characters could stop the server for 5 s. A
# real question grows by a few characters, so the cut takes nothing from it, and one line break says what several do.
# 中文：有的字归一化后一个变十几个，而请求的 500 字是先数的。下面的正则耗时按长度的三次方涨，碰上一串换行是四次方，247 个
# 字就能让服务停 5 秒。真的问题只会多出几个字，截不到；几个换行跟一个是一个意思，所以并成一个。
_NORMALIZED_MAX = 1_000


def _normalized_query(query: str) -> str:
    text = re.sub(r"[^\S\r\n]+", " ", unicodedata.normalize("NFKC", query)[:_NORMALIZED_MAX])
    return re.sub(r"\s*[\r\n]\s*", "\n", text).strip()


def _plan_fact(text: str, roles: list[tuple[_Group, _Role]]) -> Literal["sure", "maybe"] | None:
    """Is this about something the plan records? 中文：问的是不是方案里写着的东西：看得准、看不准、不是。"""
    # Two programs with plans named (Align is CS): which one is unclear, so stay a search.
    # 中文：点到两个以上有方案的项目（Align 算 CS），问的是哪个说不准，照旧搜课。
    named = {name for g, _ in roles for name in g.names if name in PLAN_PROGRAMS}
    if any(m[0].lower() == "align" for m in _NAME_RE.finditer(text)):
        named.add("CS")
    if len(named) > 1:
        return None
    if _ANSWER_CODE_RE.search(text) or any(
            role not in ("target", "identity") or set(g.names) - {*PLAN_PROGRAMS, "align"}
            and not (set(g.names) <= set(_TOPICS.values()) and _PROGRAM.match(g.right)) for g, role in roles):
        return None
    spans = [(g.start, g.end) for g, _ in roles]
    spans += [(start, end) for kind, _, _, start, end in _connect_words(text) if kind == "name"]
    bare = text
    for start, end in spans:
        bare = bare[:start] + "#" * (end - start) + bare[end:]
    parts = re.split(r"[。!?！？\n]|\.(?!\d)", bare)
    cued = [fact for fact, cue, _ in _PLAN_FACTS if any(fact.search(part) and cue.search(part) for part in parts)]
    asked = cued + [fact for fact, _, enough in _PLAN_FACTS if fact.search(bare) and enough.search(bare)]
    for fact in asked:
        bare = fact.sub(" ", bare)
    return "sure" if asked and not _PLAN_REST.sub("", bare) else "maybe" if cued else None


# "INFO Bridge" is INFO plus a pathway. 中文：「INFO Bridge」就是 INFO 外加一条路径。
_BRIDGE = re.compile(r"(?<![a-z])bridge(?![a-z])", re.I)
_AFTER_NAME = re.compile(r"\s*(?:的|项目的?|[-–—(（])?\s*")
# Not, compared with, or unsure about Bridge: read as before. 中文：不是、比较、拿不准的，照旧。
_BRIDGE_NOT = re.compile(
    r"(?<!是)不是|[不没][读走选上报进修]|要不要[读走选]|普通|常规|区别|差别|不同|一样|不确定|拿不准|不清楚|"
    r"除外|以外|之外|"
    r"\b(?:not|non|standard|regular|vs|versus|than|compared?|difference|whether|unsure)\b", re.I)
# Negated or excluded earlier in its clause; 是不是, 有没有 and the like only ask.
# 中文：同一小句里前面有否定或除外；「是不是」「有没有」这类只是在问。
_ASKS_WHETHER = re.compile(r"([是能会算可用有])[不没]\1")
_BRIDGE_WITHOUT = re.compile(
    r"[不没]|非(?!常)|无需|免|除|n['’]t\b|"
    r"\b(?:no|without|skip\w*|exempt\w*|except|exclud\w*|besides|instead|apart)\b", re.I)
_BRIDGE_VERB = re.compile(
    r"\s*(?:一下|起来|到(?!底|毕业))|"
    r"\s+(?:the|a|an|between|from|into|over|my|your|our|their|these|those|pattern|loan|this\s+gap)\b", re.I)


def _bridge(text: str, roles: list[tuple[_Group, _Role]], selected: str | None) -> tuple[int, int, bool] | None:
    """Where a Bridge names INFO's pathway, and whether it follows INFO's name.

    中文：说 INFO 路径的 Bridge 在哪，是不是紧跟在 INFO 的名字后面。
    """
    if _BRIDGE_NOT.search(text):
        return None
    info = [g for g, _ in roles if "INFO" in g.codes]
    # Alone it counts on an INFO page when the sentence names no program, past study aside.
    # 中文：单独的，要页面是 INFO、句中没点任何项目才算；以前学的不管。
    alone = selected == "INFO" and not _OTHER_NAME.search(text) and all(
        role == "background" or not (g.codes or "align" in g.names) for g, role in roles)
    for clause in re.finditer(r"[^,;。.!?；！？\n\r]+", text):
        for m in _BRIDGE.finditer(clause[0]):
            start, end = clause.start() + m.start(), clause.start() + m.end()
            before, after = clause[0][:m.start()], clause[0][m.end():]
            if _BRIDGE_WITHOUT.search(_ASKS_WHETHER.sub("", before)) or _BRIDGE_VERB.match(after):
                continue
            # The re-read drops what is not a plan question. 中文：重判出来不是问方案的，本来就照旧。
            named = any(g.end <= start and _AFTER_NAME.fullmatch(text[g.end:start]) for g in info)
            if named or alone and not _CONNECT_SUBJECT.search(before):
                return start, end, named
    return None


def _read(text: str, selected_program: str | None) -> tuple[ScopeDecision, list[tuple[_Group, _Role]], Intent | None]:
    roles = [(group, _role(group)) for group in _groups(text)]
    intent = _intent(text, has_provider=any(role in ("provider", "exclude") for _, role in roles))
    decision = _with_connect(_decide(text, roles, selected_program, intent), text, roles, selected_program, intent)
    # Only a question that is a plain search today can change. 中文：只看现在判成普通搜课的，已经认得出的一律不动。
    asked = _plan_fact(text, roles) if decision.action == "search" else None
    # An unsure one may be about a program without a plan here. 中文：看不准的也可能在说本站没有方案的项目，照旧。
    if asked == "maybe" and (intent or find_unlisted(
            text, [span for g, _ in roles for span in g.known_spans], selected_program)):
        asked = None
    if asked:
        found = _with_connect(_decide(text, roles, selected_program, "requirements"), text, roles, selected_program,
                              "requirements")
        if asked == "sure" and found.action == "search":
            # No program named: ask which; the last page of programs keeps a way back to the search.
            # 中文：没说是哪个项目就先问；项目的最后一页留「搜课」，别的项目的学生还能退回去。
            decision = replace(_clarify((f"program:{code}" for code in PLAN_PROGRAMS), "requirements"),
                               tentative=True)
        elif asked == "sure":
            decision = found
        elif found.action == "plan":
            decision = replace(found, tentative=True)
        elif found.action == "clarify":
            options = (*(c for c in found.candidates if not c.startswith("other_")), "other_search")
            # Never more than three buttons; otherwise stay a search. 中文：按钮最多 3 个，放不下就照旧搜课。
            if len(options) <= 3:
                decision = replace(found, candidates=options, tentative=True)
    return decision, roles, intent


# One word names each pathway besides the ordinary one. 中文：普通方向以外，每条路各有一个名字。
_PATHWAY_PROGRAMS = {"bridge": "INFO", "align": "CS", "connect": "AAI"}
_PATHWAY_WORD = re.compile(rf"(?<![a-z])(?:{'|'.join(_PATHWAY_PROGRAMS)})(?![a-z])", re.I)
_PATHWAY_NEXT = re.compile(_AFTER_NAME.pattern + _PATHWAY_WORD.pattern, re.I)
# Someone's program or major. Not the pathway's own (「bridge program」, 「students in Align」), nor a clause on earlier
# study. 中文：某个专业、项目、学生。这条路自己的（「bridge 项目」）和说以前学什么的分句不算。
_PATHWAY_MARKER = re.compile(rf"(?<!转){PROGRAM_MARKER}|(?<![a-z])(?:master['’]?s|ms?ba)(?![a-z])", re.I)
_PATHWAY_OWN_MARKER = re.compile(
    rf"{_PATHWAY_WORD.pattern}\s*(?:的|['’]s)?\s*(?:{PROGRAM_MARKER})|(?:{PROGRAM_MARKER})\s+(?:in|of|from)\s+"
    rf"(?:[a-z]+\s+){{0,3}}?{_PATHWAY_WORD.pattern}|专业课|"
    r"[^,;。.!?；！？\n\r]*(?:本科|大学|以前|之前|(?<![a-z])(?:undergrad\w*|bachelor\w*))[^,;。.!?；！？\n\r]*", re.I)
# Its own program's name right before it. 中文：紧挨在前面的本项目名字。
_PATHWAY_OWNER = {word: re.compile("(?<![a-z])(?:" + "|".join(re.escape(name) for name in sorted(
    {code, row.zh, row.en, *row.variants, *row.degrees}, key=len, reverse=True)) + f"){_AFTER_NAME.pattern}$", re.I)
    for word, code in _PATHWAY_PROGRAMS.items() for row in [PROGRAM_NAMES[code]]}
# 「Align bridge courses」 are Align's own. 中文：Align 自己的衔接课，不是另一条路。
_BRIDGE_COURSES = re.compile(r"(?<=align)(\s*(?:['’]s|的)?\s*)bridge(?=\s*(?:courses?|class(?:es)?|coursework|课))", re.I)
# Any of these, anywhere, makes the sentence unclear. Coarse on purpose: a page's plan kept by mistake is only what
# happened before, a wrong switch is new. 中文：句子里有这些就算拿不准。故意放粗：错留页面方案只是跟以前一样，换错才是新毛病。
_PATHWAY_UNCLEAR = re.compile(
    # Set against another plan. 中文：跟别的方案比。
    r"普通|常规|标准(?=[的版方项路])|直录|直接录取|两条[路线]|两个版本|另一[套条]|以外|之外|除外|区别|差别|不同|一样|[照按]哪|"
    r"比(?!较|如|例)|对比|纠结|犹豫|二选一|(?<![a-z])(?:standard|regular|direct (?:entry|admit)|both|vs|versus|compared?|"
    r"differen(?:t|ce)|same|than|between|rather|prefer|deciding|torn)(?![a-z])|"
    # Unsure it is theirs. 中文：拿不准自己是不是。
    r"(?:我|自己)[^,;。.!?；！？\n\r]{0,8}(?:是不是|是否)|(?:我|自己)(?:到底|现在|这样)?算(?![下一算])|(?:是不是|是否)[^,;。.!?；！？\n\r]{0,4}"
    r"(?:录|走的|读的)|怎么(?:知道|看|判断|确认)|可能[是在]|(?<![a-z])(?:whether|maybe|means? i|think i|(?:can|do) i "
    r"(?:tell|know|check)|(?:am|was|did) i(?! (?:able|allowed|required|supposed|eligible))|"
    r"(?<=[a-z] )if i(?:['’]m| am| was| got))(?![a-z])|"
    # Left it, was in it before, or wants it left out. McGraw Hill Connect is a homework site. 中文：已经出来了、以前是，
    # 或者叫别列它；McGraw Hill Connect 是交作业的网站。
    r"退出|退了|转出|转走|离开|放弃|从[^,;。.!?；！？\n\r]{0,15}(?:转|换|退|出来)|(?:之前|以前|原来|曾经)(?:读|是|在|走|选)|"
    r"(?<![a-z])(?:left|leav(?:e|ing)|quit|drop(?:ped|ping)? (?:out|from)|(?:switch|transferr?|mov|chang)(?:e|ed|ing)? "
    r"(?:out|from)|used to|formerly|previously|filter\w* out|avoid\w*|ignor\w*|remov\w*|hid(?:e|ing)|mcgraw)(?![a-z])",
    re.I)
_PATHWAY_NEGATED = re.compile(rf"{_BRIDGE_WITHOUT.pattern}|{_BIE}|(?<![a-z])(?:not|non|never)(?![a-z])", re.I)
# Only asking, not denying. 中文：只是在问，不是否定。
_PATHWAY_ASKING = re.compile(rf"{_ASKS_WHETHER.pattern}|不太?(?:知道|清楚|了解|懂)")
# Turned down, or asked whether it is theirs, right after its name. 中文：名字后面紧接着说不要，或者在问自己是不是。
_PATHWAY_REFUSED = re.compile(
    r"\s*(?:的?课程?|的)?\s*(?:我们?\s*(?:先|就|都|还|已经|暂时)?\s*[不没](?:要(?!求)|想|考虑|选|读|走|上|去|看|打算|申|进|报|被?录)|"
    r"(?:我们?|先|就|都|暂时)?\s*(?:不要(?!求)|不用|不想|不考虑|不感兴趣|算了|跳过|排除|去掉|别(?![的人处])))|"
    r"\s*(?:courses?|class(?:es)?)?\s*(?:is|are|was|were|do|does|did)(?:n['’]t| not)\b", re.I)
_PATHWAY_MINE = re.compile(r"(?:我|自己)[^,;。.!?；！？\n\r]*$"), re.compile(r"\s*(?:的(?:学生|同学)?|学生)?\s*了?\s*[吗么嘛没]")
# Joined to something it is weighed against. 中文：跟别的东西连着，而且在挑。
_PATHWAY_JOINED = (r"\s*(?:的\s*(?:课程?|学生|同学))?\s*,?\s*(?:(?P<either>还是|或者?|(?<![a-z])or(?![a-z]))|"
                   r"[和跟与、/&]|(?<![a-z])and(?![a-z]))\s*[读走选去上学]?\s*")
_PATHWAY_JOINED_BEFORE, _PATHWAY_JOINED_AFTER = (re.compile(_PATHWAY_JOINED + end, re.I) for end in ("$", ""))
# Verbs: 「align my classes with」, 「跟我的兴趣 align 的课」, 「courses that bridge business and tech」.
# 中文：当动词用的：后面跟着宾语、with，或者前面有「跟……」「that」。
_PATHWAY_VERB = re.compile(
    rf"{_BRIDGE_VERB.pattern}|\s*模式|\s+(?:(?!course|class|elective|student)[a-z]+\s+){{0,3}}with\b|"
    r"\s+(?:[a-z]+\s+){1,3}with\s+(?:my|our|your|their|the)\b", re.I)
_ALIGN_WITH = re.compile(r"(?:[跟和与]|同(?!学)|(?<![a-z])with(?![a-z]))\s*[^\s,].*$", re.I)
_THAT_BRIDGE = re.compile(r"(?<![a-z])(?:that|which)\s*$", re.I)


def named_pathway(query: str, selected_program: str | None) -> tuple[str, str] | None:
    """The one pathway a sentence clearly asks about, as (program, pathway). None when it names none or two, or is
    unclear: the page's plan then stays. A pathway's word counts right after its own program's name, or alone on
    that program's page.

    中文：句子明白只问一条路时返回（项目代号，路径）。没点、点了两条、拿不准，都返回 None，照旧用页面的方案。路名要么紧跟自己
    项目的名字，要么页面选的就是那个项目、又是当名字用。
    """
    text = _BRIDGE_COURSES.sub(lambda m: m[1] + " " * len("bridge"), _normalized_query(query))
    words = [(clause, m) for clause in re.finditer(r"[^,;。.!?；！？\n\r]+", text)
             for m in _PATHWAY_WORD.finditer(clause[0])]
    if (len({m[0].lower() for _, m in words}) != 1 or _PATHWAY_UNCLEAR.search(text) or _OTHER_NAME.search(text)
            or _PATHWAY_MARKER.search(_PATHWAY_OWN_MARKER.sub("", text))
            or any(_PATHWAY_NEGATED.search(_PATHWAY_ASKING.sub("", clause[0][:m.start()]))
                   or _PATHWAY_REFUSED.match(clause[0], m.end())
                   or _PATHWAY_MINE[0].search(clause[0][:m.start()]) and _PATHWAY_MINE[1].match(clause[0], m.end())
                   for clause, m in words)):
        return None
    pathway = words[0][1][0].lower()
    program = _PATHWAY_PROGRAMS[pathway]
    groups = _groups(text)
    # Another program, or its own without the pathway: asked about, or listed beside it. Another department's courses
    # or past study alone do not count. 中文：还单独提到别的项目或者本项目，问的就是它，或者跟这条路并列；只是提到它开的
    # 课、以前学过的不算。
    apart = [g for g in groups if g.codes and (
        set(g.codes) - {program} or any(not _PATHWAY_NEXT.match(text, end) for _, end in g.known_spans))]
    if any(_role(g) in ("target", "identity")
           or any(g.start <= clause.start() + m.start() < g.end for clause, m in words) for g in apart):
        return None
    for clause, m in words:
        before, after = clause[0][:m.start()], clause[0][m.end():]
        owner = _PATHWAY_OWNER[pathway].search(before)
        lead = clause.start() + (owner.start() if owner else len(before))
        joined = (_PATHWAY_JOINED_BEFORE.search(text, 0, lead),
                  _PATHWAY_JOINED_AFTER.match(text, clause.start() + m.end()))
        if any(j and (j["either"] or apart or re.search(r"哪[个条边种]", text)) for j in joined):
            return None
        if not owner and selected_program != program or _PATHWAY_VERB.match(after):
            continue
        if pathway == "connect":  # 「is Connect hard」, 「how long does AAI Connect take」 name it too. 中文：这两种也是当名字用。
            kind = _connect_kind(clause[0], m)[0]
            verb = kind != "name" and not (
                kind == "unsure" and re.match(r"\s*(?:$|(?:take|last|cost|hard|easy|worth)\b)", after, re.I)
                and (owner or re.search(r"(?<![a-z])(?:is|does)\s*$", before, re.I)))
        elif owner or _CONNECT_JOINED.search(before):
            verb = False
        elif pathway == "bridge":
            verb = not _CONNECT_NOUN.match(after) and (_CONNECT_SUBJECT.search(before) or _THAT_BRIDGE.search(before))
        else:
            verb = _ALIGN_WITH.search(before)
        if not verb:
            return program, pathway
    return None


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
    decision, roles, intent = _read(text, selected_program)
    # Read again without Bridge, same length so positions hold; keep that only if it answers from INFO's plan or
    # offers INFO as a choice. 中文：去掉 Bridge（等长，位置不变）再判一遍；照 INFO 的方案答，或者按钮里有 INFO，才用。
    bridge = _bridge(text, roles, selected_program)
    if bridge:
        start, end, named = bridge
        again = _read(text[:start] + ("" if named else "INFO").ljust(end - start) + text[end:], selected_program)
        if again[0].action == "plan" and again[0].program == "INFO" or "program:INFO" in again[0].candidates:
            decision, roles, intent = again
    # Past study is useful context but cannot supply a current program or provider.
    # 中文：过去的学习经历只记背景，不参与开课方、当前项目和冲突判断。
    background = _unique(code for g, role in roles if role in ("background", "identity") for code in g.codes)
    # A clicked program settles it: `_choose` returns a plan that is no longer tentative.
    # 中文：点了项目就算认定是问方案，`_choose` 给出的结果不再带「看不准」。
    seen: set[str] = set()
    for choice in choices:
        decision = _choose(decision, choice, seen)
    if bridge and decision.action == "plan" and decision.program == "INFO" and not decision.pathway:
        decision = replace(decision, pathway="bridge")
    # Only annotate the final decision. Topic-only groups leave degree names such as MS in AI free.
    # 中文：点选重放完才加注记。单独的方向词不占位，保留 MS in AI 这样的学位写法。Connect、Bridge 也占位。
    occupied = [*(span for group, _ in roles for span in group.known_spans),
                *((start, end) for _, _, _, start, end in _connect_words(text)), *([bridge[:2]] if bridge else [])]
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
