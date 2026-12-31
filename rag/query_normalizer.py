"""Query -> [course_id] via alias resolution.

Used by the API layer (Week 6) BEFORE semantic search. If the user types
'5800' or 'Applied AI', we resolve directly via v_course_lookup and can
return that course without LLM/vector cost. Falls through to retriever
when no alias match.

由 API 层(第 6 周)在语义搜索之前调用。如果用户输入 '5800' 或
'Applied AI',我们直接通过 v_course_lookup 解析,不花 LLM/向量的开销
就能返回那门课。没有别名命中时,落回到 retriever。

Three extraction patterns:
  1. Full code 'CS 5800' / 'AAI6600' (regex normalized to canonical)
  2. Bare 4-digit '5800' (slang for course number)
  3. Whole-query exact match (for 'Applied AI', 'Algo', '应用 AI')

三种提取模式:
  1. 完整代码 'CS 5800' / 'AAI6600'(正则归一化为规范形式)
  2. 裸 4 位数字 '5800'(课程号的口语说法)
  3. 整个查询精确匹配(用于 'Applied AI'、'Algo'、'应用 AI')

`resolve_course_ref` is the deep-link (`?course=`) sibling of the query
path: same alias tier, but the input is a SHARED REFERENCE rather than a
sentence, so it tries the internal course_id first and undoes the
separator mangling a URL inflicts on a code.

`resolve_course_ref` 是查询路径在深链(`?course=`)场景下的兄弟函数:
用的是同一套别名层,但输入是一个被分享出去的引用而非一句话,因此它
先试内部 course_id,并还原 URL 对课程代码造成的分隔符改写。
"""

from __future__ import annotations

import re

from db.alias_repository import AliasRepository
from db.repository import CourseRepository
from rag.profiling import profiled

# Same as schemas.course COURSE_CODE_PATTERN but case-insensitive + free in text.
# `re.ASCII` makes \b respect ASCII word boundaries only — without it Python 3
# treats CJK characters as word chars, so '那aai' has no boundary between '那'
# and 'a' and the regex misses 'aai 6640' inside Chinese-mixed NL queries like
# '那aai 6640这门课能给我说说吗'. (Bilingual NEU users hit this constantly.)
# 中文:与 schemas.course 的 COURSE_CODE_PATTERN 相同,但大小写不敏感、
# 且可以出现在文本任意位置。`re.ASCII` 让 \b 只按 ASCII 词边界处理 ——
# 不加这个,Python 3 会把 CJK 字符也当作词字符,于是 '那aai' 里 '那' 和
# 'a' 之间没有边界,导致正则在 '那aai 6640这门课能给我说说吗' 这类中英
# 混排的自然语言查询里漏掉 'aai 6640'。(双语 NEU 用户经常踩到这个坑。)
_FULL_CODE_RE = re.compile(r"\b([A-Za-z]{2,4})\s?(\d{4}[A-Za-z]?)\b", re.ASCII)
_ANY_CODE_RE = re.compile(
    r"\b(?:([A-Za-z]{2,4})\s*(?:[-_+‐‑‒–—−]+\s*)?)?(\d{4,5}[A-Za-z]?)\b", re.ASCII,
)
_NUMERIC_CODE_RE = re.compile(r"\b(\d{4})\b", re.ASCII)
# Departments of the catalog that are also English words people write before a number. Check when the catalog changes.
# 中文：目录里跟英文词重名、又常写在号码前面的院系。换了目录要重看一遍。
_WORD_DEPARTMENTS = {"IS", "OR", "ME", "GET", "MET", "MUST"}
# Fullwidth letters, digits, '+', '-' and '_', and two spaces that are not ASCII. One character stays one character.
# 中文：全角的字母、数字、加号、横线、下划线，和两种不是 ASCII 的空格。一个字符还是换成一个字符。
_NARROW = {0x3000: " ", 0xA0: " "} | {
    n: n - 0xFEE0
    for n in (0xFF0B, 0xFF0D, 0xFF3F, *range(0xFF10, 0xFF1A), *range(0xFF21, 0xFF3B), *range(0xFF41, 0xFF5B))
}


def _is_year(number: str) -> bool:
    return len(number) == 4 and 1900 <= int(number) <= 2099


def plain_course_codes(query: str, *, alias_repo: AliasRepository) -> str:
    """The question with 'DS-5800', 'DS  5800' and 'ＤＳ５８００' written 'DS 5800', for recognizing codes only.

    Letters that are no department of the catalog keep their separator: 'Algo-5800' still means the number. A date
    ('May-2026') stays as typed, and so does 'CS-2026', unless that course exists.
    中文：把 DS-5800、全角等写法改成 DS 5800，只用来认课号。字母不是目录里的院系就留着分隔符：Algo-5800 照旧按数字查。
    日期（May-2026）原样留着；CS-2026 除非真有这门课，也当日期。
    """
    def plain(m: re.Match[str]) -> str:
        if not m[1]:
            return m[0]
        dept, number = m[1].upper(), m[2].upper()
        year = _is_year(number)
        known = alias_repo.resolve(f"{dept} {number}") if year else alias_repo.has_department(dept)
        if known:
            return f"{m[1]} {m[2]}"
        return query[m.start():m.end()] if year else m[0]

    return _ANY_CODE_RE.sub(plain, query.translate(_NARROW))


# Cap candidate-text length so we don't try to resolve "the entire essay" against aliases.
# 中文:限制候选文本长度,避免把"整篇作文"都拿去和别名做匹配。
MAX_WHOLE_QUERY_LEN = 30

# Separators a URL leaves where a course code has a space. '+' is the
# form-encoded space; '-' and '_' are what a human types when hand-writing a
# link. Undone before the alias tier sees the ref (v_course_lookup stores
# the canonical 'CS 5800', so 'CS-5800' would miss).
# 中文:URL 里代替课程代码中空格的分隔符。'+' 是表单编码的空格;'-' 和 '_'
# 是人手写链接时的习惯写法。在别名层看到这个 ref 之前先还原它们
# (v_course_lookup 存的是规范形式 'CS 5800',所以 'CS-5800' 会查不到)。
_REF_SEPARATOR_RE = re.compile(r"[-_+]+")

# "courses like CS 5800" / "和 CS 5800 类似的课": the code is an ANCHOR for
# OTHER courses, not the course being asked about. Used to stop an explicit
# filter that excludes the anchor from turning such a question into an empty
# answer (the retrieval routes fall back to hybrid instead).
# 中文:"courses like CS 5800" / "和 CS 5800 类似的课":这里的课号是寻找
# 其他课程的锚点,而不是被询问的那门课。用来避免"显式筛选恰好排除了锚点课"
# 时把这类问题变成空结果(检索路由会改为回退到 hybrid)。
_ALTERNATIVES_RE = re.compile(
    r"\blike\b|\bsimilar\b|\balternatives?\b|\binstead of\b|\bbesides\b|\bother than\b|\bexcept\b|"
    r"类似|相似|相近|差不多|替代|代替|平替|除了|别的|其他|其它|同类",
    re.IGNORECASE | re.ASCII,
)


def asks_for_alternatives(query: str) -> bool:
    """True when a mentioned course is an anchor for OTHER courses.
    中文:提到的课程是用来找"其他课程"的锚点时返回 True。"""
    return bool(_ALTERNATIVES_RE.search(query or ""))


# Deep-link refs are codes/slang, not prose. Longer than this and it's junk
# (or someone probing) — reject before touching the DB.
# 中文:深链 ref 是代码或俗称,不是散文。超过这个长度就是垃圾输入
# (或有人在探测)—— 碰数据库之前直接拒掉。
MAX_COURSE_REF_LEN = 64


@profiled('alias_resolution')
def normalize_query_to_course_ids(
    query: str,
    *,
    alias_repo: AliasRepository,
    allow_prose: bool = True,
) -> list[str]:
    """Extract course mentions from a user query and resolve via aliases.

    Returns deduplicated course_ids in the order they were resolved (stable
    enough for tests; production callers should treat as a set).

    中文:从用户查询里提取课程提及,再通过别名解析。
    按解析顺序返回去重后的 course_id 列表(顺序足够稳定、可用于测试;
    生产环境的调用方应当把它当作集合来看待)。
    """
    if not query or not query.strip():
        return []

    if allow_prose:
        resolved = resolve_course_codes(query, alias_repo=alias_repo)
    else:
        plain = plain_course_codes(query, alias_repo=alias_repo)
        resolved = {code: alias_repo.resolve(code) for code in course_code_candidates(plain)}
    # Only questions and links can be whole-query aliases, never plan comparisons.
    # 中文：搜课和分享链接才查整句别名，方案比较只看课号。
    stripped = query.strip()
    if 1 < len(stripped) <= MAX_WHOLE_QUERY_LEN and stripped not in resolved:
        resolved[stripped] = alias_repo.resolve(stripped)
    return list(dict.fromkeys(cid for ids in resolved.values() for cid in ids))


def resolve_course_codes(query: str, *, alias_repo: AliasRepository) -> dict[str, list[str]]:
    """Resolve full codes before numbers, retaining missing codes for plan comparisons.
    中文：先列完整课号再列裸数字，方案比较还需要未收录的完整课号。"""
    full: dict[str, list[str]] = {}
    numbers: dict[str, list[str]] = {}
    found: set[str] = set()
    text = query.translate(_NARROW)
    for m in _ANY_CODE_RE.finditer(text):
        word, number = m[1], m[2].upper()
        if len(number) > 4 and number[4].isdigit():
            continue
        if word:
            dept = word.upper()
            code = f"{dept} {number}"
            known = alias_repo.has_department(dept)
            gap = text[m.end(1):m.start(2)]
            # A suffix like 5800A is never a numeric nickname. 中文：带字母后缀的号码不作数字俗称。
            exact = word.isupper() or len(number) > 4
            if known or not gap or (exact and gap == " "):
                ids = alias_repo.resolve(code)
                if ids:
                    full[code] = ids
                    found.add(number)
                    continue
                if exact or not known or dept not in _WORD_DEPARTMENTS:
                    if not _is_year(number):
                        full[code] = []
                    continue
        # Suppress only later repetitions of a number that actually resolved in full.
        # 中文：只有前面写全且查到的课，后面再提同一个裸号才跳过。
        if len(number) == 4 and not _is_year(number) and number not in found:
            numbers[number] = alias_repo.resolve(number)
    return full | numbers


def course_code_candidates(query: str) -> list[str]:
    """List literal codes then uncovered numbers for links, chat course lists and credit-hour questions.
    中文：分享链接、聊天课号清单和“算几个学分”的判断都先取完整课号，再取裸数字。"""
    matches = list(_FULL_CODE_RE.finditer(query))
    covered = {m.start(2) for m in matches}
    codes = [f"{m[1]} {m[2]}".upper() for m in matches]
    codes.extend(m[0] for m in _NUMERIC_CODE_RE.finditer(query) if m.start() not in covered)
    return list(dict.fromkeys(codes))


def resolve_course_ref(
    ref: str,
    *,
    alias_repo: AliasRepository,
    course_repo: CourseRepository,
) -> list[str]:
    """Resolve a deep-link `?course=` reference to course_ids.

    Two tiers, most-specific first:
      0. The ref IS an internal course_id ('neu-cs-5800') — someone copied
         it out of an API response or a log. Catalog ids are lowercase, so
         a ref that only differs in case still lands.
      1. The alias tier, same v_course_lookup the query path uses. Handles
         'CS-5800' / 'CS_5800' / 'cs5800' / 'CS 5800' via separator
         normalization, and slang ('Algo') via the whole-query candidate.

    Returns [] for junk, over-length, and never-matched refs — a bad deep
    link is an ordinary outcome the caller renders as a notice, not an
    error. Multiple ids come back as a list (a ref can be ambiguous, e.g.
    a slang term shared by two cross-listed courses); the caller decides
    whether to auto-pick the first or disambiguate.

    中文:把深链 `?course=` 的引用解析为 course_id。

    两层,从最具体开始:
      0. ref 本身就是内部 course_id('neu-cs-5800')—— 有人从 API 响应或
         日志里复制出来的。目录里的 id 都是小写,所以只是大小写不同的
         ref 依然能命中。
      1. 别名层,与查询路径用的是同一个 v_course_lookup。通过分隔符归一化
         覆盖 'CS-5800' / 'CS_5800' / 'cs5800' / 'CS 5800',通过整串候选
         覆盖俗称('Algo')。

    垃圾输入、超长、以及查无此项的 ref 都返回 [] —— 一条失效的深链是很
    普通的结果,调用方渲染成一句提示即可,不是错误。命中多个 id 时按列表
    返回(ref 可能有歧义,例如两门交叉列课共用的俗称);由调用方决定是
    自动选第一个还是让用户消歧。
    """
    cleaned = (ref or "").strip()
    if not cleaned or len(cleaned) > MAX_COURSE_REF_LEN:
        return []

    # Tier 0 — raw internal id.
    # 中文:第 0 层 —— 原始内部 id。
    for candidate in (cleaned, cleaned.translate(_NARROW).lower()):
        if course_repo.exists(candidate):
            return [candidate]

    # Tier 1 — alias tier. The de-separated form is tried first; the raw
    # form is a fallback for aliases that legitimately contain a hyphen.
    # 中文:第 1 层 —— 别名层。先试去分隔符的形式;原始形式作为兜底,
    # 用于那些本身就含连字符的别名。
    for candidate in _ref_candidates(cleaned):
        ids = normalize_query_to_course_ids(candidate, alias_repo=alias_repo, allow_prose=False)
        if ids:
            return ids
    return []


def ref_course_codes(ref: str) -> list[str]:
    """The course codes a deep-link ref or a message spells, with a space or as an address does ("CS-5800"), known to the
    catalog or not. 中文：深链 ref 或一句话里写的课号，不管目录里有没有；网址里的写法（CS-5800）也认。"""
    return course_code_candidates(_ref_candidates(ref)[0])


def _ref_candidates(cleaned: str) -> list[str]:
    """Ordered alias-tier probes for a deep-link ref (de-separated first).
    中文:深链 ref 在别名层的候选探测串(去分隔符的形式排在前面)。"""
    text = cleaned.translate(_NARROW) if any(c.isdigit() for c in cleaned) else cleaned
    spaced = _REF_SEPARATOR_RE.sub(" ", text).strip()
    return [spaced] if spaced == cleaned else [spaced, cleaned]


__all__ = [
    "MAX_COURSE_REF_LEN",
    "MAX_WHOLE_QUERY_LEN",
    "asks_for_alternatives",
    "course_code_candidates",
    "normalize_query_to_course_ids",
    "plain_course_codes",
    "ref_course_codes",
    "resolve_course_codes",
    "resolve_course_ref",
]
