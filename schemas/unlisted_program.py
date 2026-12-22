"""Find explicit degree names for a server notice only. 中文：只为服务端说明识别带标记的项目名。"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Literal

from schemas.program_names import (
    _ANSWER_CODE_RE,
    OTHER_PROGRAM_NAMES,
    PROGRAM_MARKER,
    PROGRAM_NAMES,
)

NOTICE = "program_not_recorded"
EN_FALLBACK = "the program in your question"
ZH_FALLBACK = "问题里提到的项目"

_ALIASES = {"comp": "computer", "sci": "science", "info": "information", "sys": "system"}


def _normalize(name: str) -> str:
    """Only compare spellings here. 中文：只为防误报归一，保留原文供回显。"""
    words = []
    for word in name.lower().split():
        if len(word) > 3 and not word.endswith("ss"):
            word = word.removesuffix("s")
        words.append(_ALIASES.get(word, word))
    return " ".join(words)


_KNOWN = {
    _normalize(name)
    for code, row in PROGRAM_NAMES.items()
    for name in (code, row.zh, row.en, *row.degrees, *row.variants, *row.marked)
}
_TOPICS = {"ai", "artificial intelligence", "machine learning", "computing"}
_JOIN = re.compile(r"\s*(?:&|\band\b)\s*", re.ASCII)

# Only spelled-out heads and "in" ignore case. Keep ms (milliseconds) out.
# 中文：仅学位全称和 in 忽略大小写，避免把毫秒 ms 当成学位。
_HEAD = (
    r"\b(?:MS|M\.S\.|MSc|M\.Sc\.|MEng|M\.Eng\.|MPS|MBA|PhD|Ph\.D\.|(?i:Graduate Certificate|"
    r"Master of (?:Science|Engineering|Professional Studies|Arts|Business Administration)))"
)
_DEGREE = re.compile(_HEAD + r" (?i:in) ", re.ASCII)
_NEXT_DEGREE = re.compile(_HEAD + r"(?!\w)", re.ASCII)
_ACRONYM = re.compile(r"\b(?:MSAI|MSBA|MSCE|MSECE|MSEE|MSEM|MSFE|MSPM)\b", re.ASCII)
_WORD = re.compile(r"[A-Z](?:[A-Za-z0-9+]|(?<=[A-Za-z0-9])-(?=[A-Za-z0-9]))*")
_GAP = re.compile(r" (?:(?:and|of|&) )?")
_POSSESSIVE = re.compile(r"['’]s?", re.I)
_SPACE = re.compile(r"\s+")
_CONNECTOR = re.compile(r"(?:and|or|of|for|with|&)(?!\w)", re.I | re.ASCII)
_LOWER = re.compile(r"[a-z]+(?![A-Za-z])")
_CJK = re.compile(
    r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af\u3040-\u30ff\u31f0-\u31ff"
    r"\u1100-\u11ff\u3130-\u318f\uac00-\ud7af，。！？；：、（）【】《》…]"
)

# A language or region may complete the title, as in Teaching English or Modern Europe.
# 中文：语言和地区等可能是名称的一部分，例如 Teaching English 和 Modern Europe。
_TITLE_QUALIFIERS = set("""
english chinese mandarin cantonese spanish french german japanese korean hindi arabic portuguese italian russian
us usa united states america canada china india uk europe asia japan korea taiwan hong singapore germany france
australia mexico brazil england britain ireland italy spain pakistan vietnam indonesia thailand malaysia africa
north south west northwest british stem curriculum
""".split())
_LOWER_SUBJECTS = set("""
engineering science sciences studies intelligence learning analytics management technology technologies
systems design administration informatics security health education policy communication communications
mathematics statistics physics chemistry biology biotechnology bioinformatics economics finance accounting
marketing psychology planning development networks networking computing media history law nursing therapy
sustainability energy materials operations logistics business architecture literature linguistics philosophy
sociology research mechanical electrical civil chemical industrial environmental biomedical computer software
data information applied artificial machine
""".split())
_AMBIGUOUS = _TITLE_QUALIFIERS | set("""
in
research new city field college school student students institute program programs programme
university department study exchange general traditional remote credit
""".split())
_END_WORDS = set("""
course courses classes class core require requires required requirements requirement mandatory elective electives
degree major credits at for first second third semester year
plan plans track concentration is are was were do does did can could should would will need needs needed take
taking i we you what which how why when where who my our this that these those from on to vs versus or but if
as by about like have has had be get than then so also only please prerequisites here there
pathway list show tell give anymore with part counts count
a an the your any each every graduate undergraduate
master masters bachelor co-op coop online accelerated certificate
on-campus hybrid in-person person
doctoral dual joint current same other another different full-time part-time
plusone bridge align selected chosen abroad honors their standard minimum overall
month campus regular
january february march april may june july august september october november december
jan feb mar apr jun jul aug sep sept oct nov dec summer fall autumn spring winter
zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen
seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand
fourth fifth sixth seventh eighth ninth tenth half several few

alabama alaska arizona arkansas california colorado connecticut delaware florida georgia hawaii idaho illinois
indiana iowa kansas kentucky louisiana maine maryland massachusetts michigan minnesota mississippi missouri
montana nebraska nevada ohio oklahoma oregon pennsylvania rhode tennessee texas utah vermont
virginia washington wisconsin wyoming dc district
alberta manitoba newfoundland nova nunavut ontario prince quebec saskatchewan yukon
boston seattle vancouver toronto silicon san oakland portland arlington charlotte london miami burlington nahant
bay cambridge dedham fort roxbury
gre gmat toefl ielts opt cpt sat act duolingo
northeastern neu nu khoury coe bouve roux cps damore-mckim camd cssh cos dmsb
""".split())
# Keep the full span through a second "In" for overlap checks, then reject it as a whole.
# 中文：先保留含第二个 In 的整段供区间核对，再整体放弃，避免暴露其中的缩写。
_STOP = (_AMBIGUOUS - {"in"}) | _END_WORDS
_IN_SUBJECT = re.compile(r"(?:^| )in(?:[- ]|$)", re.I | re.ASCII)
_MPS = re.compile(r"(?:mps|master of professional studies) ", re.I)
_AI = {"ai", "artificial intelligence", "applied ai", "applied artificial intelligence"}

# A bare subject is not a program. Only a following marker makes it one; the span stops before the marker.
# ASCII edges also hold where Chinese touches the name without a space.
# 中文：光说学科不算项目，后面紧跟项目标记才算；回显只取名字，不带标记。英文名前后紧挨汉字、不空格也认。
_OTHER = re.compile(rf"(?:{'|'.join(OTHER_PROGRAM_NAMES)})(?=\s*(?:{PROGRAM_MARKER}))", re.I | re.ASCII)

_CLAUSE = re.compile(r"[,;。.!?；！？\r\n]")
_COMPLETED = r"(?:have|hold|earned|completed|finished|got)"
_PAST = re.compile(
    r"本科|以前|之前|曾经|已经(?:有|拿到|获得|读完)|\b(?:undergrad|bachelor|background|previously|used to)"
    rf"|\bi(?:['’]ve)? (?:{_COMPLETED} (?:an?|my)|already {_COMPLETED}(?: (?:an?|my))?) $",
    re.I | re.ASCII,
)
_UNCERTAIN = re.compile(r"是不是|能不能|可不可以|有没有|不确定|不清楚|不知道|说不定|不同|非常|\bnot sure\b", re.I)
# "做某某项目" is a class project, not a degree. 中文：「做某某项目」是做课题，不是读学位。
_NO = re.compile(
    r"(?:不|没|非|别|除了|排除).{0,6}$|(?<![叫称])做[过了完的]?(?:一?[个些])? ?$|"
    r"(?:\b(?:not|no|without|except|other than|excluding)\b|n['’]t)(?: +\S+){0,3} *$", re.I | re.ASCII,
)
_PLAN_WORDS = re.compile(
    r"需?要[修上选]\s*(?:哪些|什么|哪几|几门|多少|的课)|"
    r"\b(?:need to take|have to take|should i take|required|requirements?|part of)\b", re.I,
)


def asks_about_plan(text: str) -> bool:
    """Extra cues for search only. 中文：补充未绑定已知项目的问法，不改变原来的检索意图。"""
    return bool(_PLAN_WORDS.search(text))


def _known(name: str, phrase: str, program: str | None) -> bool:
    key = _normalize(name)
    if key in _KNOWN or (_MPS.match(phrase) and key in _AI):
        return True
    parts = _JOIN.split(key)
    if all(p in _KNOWN or p in _TOPICS for p in parts):
        # MS in AI is distinct from the recorded MPS, even on the AAI page.
        # 中文：即使页面选了 AAI，MS in AI 仍与本站收录的 MPS 不同。
        return any(p in _KNOWN for p in parts)
    if not program:
        return False
    row = PROGRAM_NAMES[program]
    words = set(key.split()) - {"and", "of", "&"}
    return key in row.zh or bool(words and words.issubset(_normalize(row.en).split()))


def _subject_boundary(text: str, end: int) -> Literal["clean", "skip", "reject"]:
    """Skip unmatched phrases. Reject the entire notice if an otherwise eligible name is truncated.

    中文：未匹配的短语照常跳过。原本能回显的名字若有截断风险，放弃整条说明。
    """
    possessive = _POSSESSIVE.match(text, end)
    pos = possessive.end() if possessive else end
    if pos == len(text) or text[pos] in "?!;:)" or _CJK.match(text, pos):
        return "clean"
    if text[pos] == ".":
        return "clean" if not text[pos + 1:].strip() else "skip"
    space = _SPACE.match(text, pos)
    if not space:
        return "skip"
    pos = space.end()
    if pos == len(text) or _CJK.match(text, pos) or text[pos].isdigit() or text[pos] == "#":
        return "clean"
    connector = _CONNECTOR.match(text, pos)
    if connector:
        gap = _SPACE.match(text, connector.end())
        return "clean" if gap and _NEXT_DEGREE.match(text, gap.end()) else "skip"
    if _NEXT_DEGREE.match(text, pos):
        return "clean"
    lower = _LOWER.match(text, pos)
    word = lower or _WORD.match(text, pos)
    if not word:
        return "skip"
    key = word[0].lower()
    prefix = key.split("-", 1)[0]
    if lower:
        if key in _LOWER_SUBJECTS:
            return "reject"
    elif prefix in _TITLE_QUALIFIERS:
        return "reject"
    elif key not in _END_WORDS and prefix not in _END_WORDS:
        return "skip"
    # Keep the existing dotted-initial exclusion. I/O, A/B and I-O are not standalone words either.
    # 中文：带点的单字母仍跳过。I/O、A/B 和 I-O 里的首字母也不能作为独立词收尾。
    if len(prefix) == 1:
        if not lower and text.startswith(".", pos + 1):
            return "skip"
        if pos + 1 < len(text) and not text[pos + 1].isspace():
            return "reject"
    return "clean"


def _degree_end(text: str, start: int) -> int | None:
    """Keep connectors only between accepted words. 中文：连接词两边都认出学科词才保留。"""
    # A listed name is whole in any case, and may end in a word that stops the scan, as Align does.
    # 中文：名单里的名字整段取，不受大小写影响，也不在 Align 这类收尾词前截断。
    if other := _OTHER.match(text, start):
        return other.end()
    pos = start
    end = None
    for _ in range(4):
        word = _WORD.match(text, pos)
        if not word or _NEXT_DEGREE.match(text, pos) or _CONNECTOR.match(text, pos):
            break
        field = word[0]
        key = field.lower()
        if key in _STOP or key.split("-", 1)[0] in _STOP:
            break
        # Preserve AI and Applied AI for the MS/MPS distinction before stopping at other acronyms.
        # 中文：保留 AI 和 Applied AI 供 MS、MPS 判别，其他大写缩写结束学科名。
        if field.isupper() and not (field == "AI" and text[start:pos] in ("", "Applied ")):
            break
        # Reject the whole candidate rather than quote the first part of "Comp. Sci.".
        # 中文：遇到 Comp. Sci. 这类带点缩写，放弃整段，避免只回显前半截。
        if key in _ALIASES and text.startswith(".", word.end()):
            return None
        end = word.end()
        gap = _GAP.match(text, end)
        if not gap:
            break
        pos = gap.end()
    return end


def _candidates(text: str) -> Iterator[tuple[int, int, str, bool]]:
    for match in _DEGREE.finditer(text):
        end = _degree_end(text, match.end())
        if end is not None:
            boundary = _subject_boundary(text, end)
            if boundary != "skip":
                name = text[match.end():end]
                yield match.start(), end, name, boundary == "clean" and not _IN_SUBJECT.search(name)
    for match in _ACRONYM.finditer(text):
        yield match.start(), match.end(), match[0], True
    # After degree phrases, so "MS in Business Analytics" keeps its full span.
    # 中文：排在学位短语之后，重叠时保留 "MS in Business Analytics" 整段。
    for match in _OTHER.finditer(text):
        yield match.start(), match.end(), match[0], True


def find_unlisted(
    text: str, occupied: Iterable[tuple[int, int]], program: str | None = None,
) -> tuple[str, ...]:
    """Offsets refer to N4's normalized text. 中文：用 N4 归一化原问和已知名称区间，按出现顺序去重。"""
    masked = _ANSWER_CODE_RE.sub(lambda m: "#" * len(m[0]), text)
    claimed = list(occupied)
    found = {}
    for start, end, name, complete in _candidates(masked):
        if any(start < right and end > left for left, right in claimed):
            continue
        claimed.append((start, end))
        left = _CLAUSE.split(masked[:start])[-1]
        if (_known(name, text[start:end], program) or _PAST.search(left)
                or _NO.search(_UNCERTAIN.sub(" ", left))):
            continue
        # Removing one eligible name could change the list, pronoun or fallback for the others.
        # 中文：只去掉一个原本能回显的名字，会改写其余名字的列表、代词或兜底句。
        if not complete:
            return ()
        found[start] = text[start:end]
    unique: dict[str, str] = {}
    for i in sorted(found):
        unique.setdefault(found[i].casefold(), found[i])
    return tuple(unique.values())


def clean_name(name: str) -> str:
    """Bound the quoted text independently of recognition. 中文：回显单独清洗和限长。"""
    value = re.sub(r"[^a-zA-Z0-9\u3400-\u9fff &'’.+-]", "", name)
    value = " ".join(value.split())
    return value if len(value) <= 40 and re.search(r"[a-zA-Z\u3400-\u9fff]", value) else ""


def echo_names(names: tuple[str, ...], zh: bool) -> str:
    clean = [clean_name(n) for n in names]
    if not clean or not all(clean):
        if zh:
            return ZH_FALLBACK
        return "the programs in your question" if len(names) > 1 else EN_FALLBACK
    if zh:
        return "、".join(clean[:2]) + (" 等" if len(names) > 2 else "")
    if len(names) > 2:
        return ", ".join(clean[:2]) + ", and others"
    return " and ".join(clean)
