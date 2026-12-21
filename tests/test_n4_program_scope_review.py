"""Review regressions for resolve_scope only, runnable against the original resolver.

中文：审查回归表只调第一批已有的纯函数，不依赖接口、评测投影或数据库。
"""

import pytest

from schemas.program_scope import resolve_scope

SEARCH = {"action": "search"}
EXCLUDE_CS = {"action": "filter", "exclude": ("CS",)}
PAST_CS = {"action": "search", "background": ("CS",)}
DS_SCHEDULE = {"action": "plan", "program": "DS", "intent": "schedule"}
DS_RULES = {"action": "plan", "program": "DS", "intent": "requirements"}
CONFLICT = {
    "action": "clarify",
    "reason": "program_conflict",
    "candidates": ("program:CS", "program:DS"),
}

# Each row includes the page selection. Absent fields must stay empty.
# 中文：每行给出原问、页面项目和应得结果，没列出的范围字段也要断言为空。
REVIEW_CASES = [
    # 1. A negated provider can never become an inclusion. 中文：否定隔词也不能正筛。
    ("I don't want to take CS courses", None, EXCLUDE_CS),
    ("I don't want any CS courses", None, EXCLUDE_CS),
    ("non-CS courses", None, EXCLUDE_CS),
    ("other than CS courses", None, EXCLUDE_CS),
    ("不想再上 CS 的课了", None, EXCLUDE_CS),
    ("我不要再选 CS 的课", None, EXCLUDE_CS),
    ("非 CS 的课", None, EXCLUDE_CS),
    # 2. Widen across clauses. 中文：逗号后的院系也不能单独限系。
    ("不要只看 CS 的课，也看看 DS 的课", None, SEARCH),
    ("Not only CS courses, but also DS courses", None, SEARCH),
    # 3. Do not split a topic at its final word. 中文：不能从复合主题里截短名。
    ("有哪些数据分析的课？", None, SEARCH),
    ("离散数学的课", None, SEARCH),
    ("概率统计的课", None, SEARCH),
    ("电子信息专业的课", None, SEARCH),
    # 4. Past study cannot override the current program. 中文：本科背景不能决定现项目。
    ("我本科是计算机科学的，第一学期该选什么课？", None, PAST_CS),
    ("我本科是计算机科学的，第一学期该选什么课？", "DS", {**DS_SCHEDULE, "background": ("CS",)}),
    ("I did my undergrad in CS, what should I take first semester?", None, PAST_CS),
    ("I did my undergrad in CS, what should I take first semester?", "DS", {**DS_SCHEDULE, "background": ("CS",)}),
    # 5. Ask only if the named program conflicts with the page. 中文：明确项目和页面冲突时才问。
    ("数据科学专业要修哪些课？", None, DS_RULES),
    ("数据科学专业要修哪些课？", "CS", {**CONFLICT, "intent": "requirements"}),
    ("DS 的核心课有哪些", None, DS_RULES),
    ("DS 的核心课有哪些", "CS", {**CONFLICT, "intent": "requirements"}),
    ("What courses do I need for MSDS?", None, DS_RULES),
    ("What courses do I need for MSDS?", "CS", {**CONFLICT, "intent": "requirements"}),
    ("DS 新生选什么课", None, DS_SCHEDULE),
    ("DS 新生选什么课", "CS", {**CONFLICT, "intent": "schedule"}),
]

CONTROLS = [
    ("不要 CS 的课", None, EXCLUDE_CS),
    ("除了 CS 的课还有什么", None, EXCLUDE_CS),
    ("我是 CS 专业，想选 DS 的课", None, {"action": "filter", "include": ("DS",), "background": ("CS",)}),
    ("分析的课", None, {"action": "filter", "include": ("ALY",)}),
    ("数学系的课", None, {"action": "filter", "include": ("MATH",)}),
    ("机器学习要上哪些课", None, SEARCH),
    ("机器学习要上哪些课", "CS", SEARCH),
    ("I don't know if I want CS courses", None, SEARCH),
    ("不想随便挑 CS 的课", None, SEARCH),
    ("I do not want any CS courses", None, EXCLUDE_CS),
    ("不要机器学习方向的 CS 的课", None, SEARCH),
    ("不要 CS 的课，只看 DS 的课", None, {"action": "filter", "include": ("DS",), "exclude": ("CS",)}),
    # A2: suppress the list, keep the missing-plan notice. 中文：不列参考也要说明缺方案。
    ("IE 必修课有哪些？给点参考，但不要 IE 的课", None, {
        "action": "no_plan", "missing_plan_for": "IE", "notices": ("no_plan_only",),
    }),
    ("我以前学计算机科学，第一学期选什么？", None, PAST_CS),
    ("我之前是 CS 专业，第一学期选什么？", "DS", {**DS_SCHEDULE, "background": ("CS",)}),
    ("我是 CS 本科，第一学期选什么？", None, PAST_CS),
    ("CS 是我的本科专业，第一学期选什么？", None, PAST_CS),
    ("With a CS background, what should I take first semester?", None, PAST_CS),
    ("My bachelor's degree was in CS. What should I take first semester?", None, PAST_CS),
    ("I was a CS undergraduate. What should I take first semester?", None, PAST_CS),
    ("CS was my undergraduate major. What should I take first semester?", None, PAST_CS),
    ("我本科是 CS，现在读 MSDS，第一学期选什么？", None, {**DS_SCHEDULE, "background": ("CS",)}),
    ("DS 要上哪些课？", "DS", DS_RULES),
    ("What courses are required for MSDS?", "CS", {**CONFLICT, "intent": "requirements"}),
]


CS_COURSES = {"action": "filter", "include": ("CS",)}
DS_COURSES = {"action": "filter", "include": ("DS",)}
DS_CONFLICT = {**CONFLICT, "intent": "requirements"}
DS_AFTER_CS = {**DS_SCHEDULE, "background": ("CS",)}

# The second review checks the role of each name, including what was *not*
# requested. 中文：第二轮同时核对身份、方案归属和课程来源，未指定的字段应为空。
SECOND_REVIEW = [
    # A short name after a boundary is still a name. 中文：虚词和连词可紧接短名。
    ("有哪些数学系的课？", None, {"action": "filter", "include": ("MATH",)}),
    ("不要数学系的课", None, {"action": "filter", "exclude": ("MATH",)}),
    ("CS 和数学系的课", None, {"action": "filter", "include": ("CS", "MATH")}),
    ("我是信息专业的，必修课有哪些？", "CS", {
        **CONFLICT, "candidates": ("program:CS", "program:INFO"),
        "background": ("INFO",), "intent": "requirements",
    }),
    # Whole words, not substrings. 中文：疑问和复合词里的字不做否定。
    ("这门课是不是 DS 的课？", None, DS_COURSES),
    ("是不是 DS 专业的核心课？", "CS", DS_CONFLICT),
    ("还有别的 DS 的课吗？", None, DS_COURSES),
    ("按级别选 CS 的课", None, CS_COURSES),
    ("图像识别 CS 的课", None, CS_COURSES),
    # Negative scope ends with its name. 中文：不向后传递，否认身份也不排除课。
    ("不要 CS 的课只看 DS 的课", None, {**DS_COURSES, "exclude": ("CS",)}),
    ("我不是 CS 专业，能选哪些 CS 的课？", "DS", {
        "action": "plan", "program": "DS", "intent": "eligibility", "course_focus": ("CS",),
    }),
    ("I'm not a CS major, what courses do I need for MSDS?", None, DS_RULES),
    ("I'm not a CS major, what courses do I need for MSDS?", "CS", DS_CONFLICT),
    ("我不是学 CS 的，DS 新生选什么课？", None, DS_SCHEDULE),
    ("我不是学 CS 的，DS 新生选什么课？", "CS", {**CONFLICT, "intent": "schedule"}),
    ("非 CS 本科读 DS 要修哪些课？", None, DS_RULES),
    ("非 CS 本科读 DS 要修哪些课？", "CS", DS_CONFLICT),
    # A question or a wider search does not cancel a plan. 中文：疑问、放宽都不吞方案题。
    ("第一学期要不要选基础课？", "DS", DS_SCHEDULE),
    ("我不确定这门课是否计入 CS 学分", "CS", {"action": "plan", "program": "CS", "intent": "credit"}),
    ("DS 专业毕业要不要修核心课？", "CS", DS_CONFLICT),
    ("What are the graduation requirements for MSDS, not just core courses?", None, DS_RULES),
    ("What are the graduation requirements for MSDS, not just core courses?", "CS", DS_CONFLICT),
    # A generic need requires its own target. 中文：泛问法看目标，强意图可以用页面项目。
    ("我是 CS 专业，机器学习要上哪些课？", None, PAST_CS),
    ("我是 CS 专业，机器学习要上哪些课？", "DS", PAST_CS),
    ("I'm a CS major, what courses do I need for machine learning?", None, PAST_CS),
    ("I'm a CS major, what courses do I need for machine learning?", "DS", PAST_CS),
    ("What courses do I need to take for MSDS?", None, DS_RULES),
    ("What courses do I need to take for MSDS?", "CS", DS_CONFLICT),
    ("数据科学专业要选哪些课？", None, DS_RULES),
    ("数据科学专业要选哪些课？", "CS", DS_CONFLICT),
    ("核心课有哪些？", "DS", DS_RULES),
    ("新生选什么课？", "DS", DS_SCHEDULE),
    # Level versus personal history. 中文：课程层级和学生经历分开。
    ("undergraduate CS courses", None, CS_COURSES),
    ("我本科是学计算机科学的，第一学期选什么", "DS", DS_AFTER_CS),
]

SECOND_CONTROLS = [
    ("特别推荐 CS 的课", None, CS_COURSES),
    ("怎么区别 CS 的课和 DS 的课？", None, {"action": "filter", "include": ("CS", "DS")}),
    ("非常想选 CS 的课", None, CS_COURSES),
    ("别选 CS 的课", None, EXCLUDE_CS),
    ("我不是 CS 专业，能选哪些课？", "DS", {"action": "plan", "program": "DS", "intent": "eligibility"}),
    ("不想随便挑 CS 的课只看 DS 的课", None, DS_COURSES),
    ("不太想要 CS 的课", None, SEARCH),
    ("不只看 CS 的课，也想看 DS 的课", None, SEARCH),
    ("不仅看 CS 的课，也看看 DS 的课", None, SEARCH),
    ("Don’t show only CS courses", None, SEARCH),
    ("Not just CS courses, but also DS courses", None, SEARCH),
    ("不要只看 CS 的课，DS 的毕业要求是什么？", "CS", DS_CONFLICT),
    ("不要只看 CS 的课，第一学期选什么？", "DS", DS_SCHEDULE),
    ("第一学期怎么选 CS 的课？", "DS", {**DS_SCHEDULE, "course_focus": ("CS",)}),
    ("只看 CS 开的入门课", "DS", CS_COURSES),
    ("不要只看 CS 开的入门课", "DS", SEARCH),
    ("要选哪些课？", "DS", SEARCH),
    ("What courses do I need for machine learning?", "DS", SEARCH),
    ("Which core courses are there?", "DS", DS_RULES),
    ("Which are the required courses?", "DS", DS_RULES),
    ("What are the graduation requirements?", "DS", DS_RULES),
    ("What should I take first semester?", "DS", DS_SCHEDULE),
    ("我本科学的是 CS，第一学期选什么？", "DS", DS_AFTER_CS),
    ("我本科读的 CS，第一学期选什么？", "DS", DS_AFTER_CS),
    ("My undergrad was CS. What should I take first semester?", "DS", DS_AFTER_CS),
    ("I majored in CS in undergrad. What should I take first semester?", "DS", DS_AFTER_CS),
]


ALIGN_QUESTION = {
    "action": "clarify", "reason": "program_ambiguous", "intent": "requirements",
    "candidates": ("plan:CS-Align", "other_program"),
}
CS_RULES = {"action": "plan", "program": "CS", "intent": "requirements"}
INFO_CREDIT = {**CONFLICT, "candidates": ("program:CS", "program:INFO"), "intent": "credit"}

# Closing review, in reproduction order. 中文：收口回归按八类复现的原顺序排列。
THIRD_REVIEW = [
    ("最好别选 CS 的课", None, EXCLUDE_CS),
    ("千万别选 CS 的课", None, EXCLUDE_CS),
    ("最好别只看 CS 的课", None, SEARCH),
    ("推荐一些机器学习的课，不要 CS", None, EXCLUDE_CS),
    ("除了 CS 还有哪些课？", None, EXCLUDE_CS),
    ("recommend ML courses, exclude CS", None, EXCLUDE_CS),
    ("只搜数学系的课", None, {"action": "filter", "include": ("MATH",)}),
    ("除了数学系的课还有什么？", None, {"action": "filter", "exclude": ("MATH",)}),
    ("CS 或者数学系的课", None, {"action": "filter", "include": ("CS", "MATH")}),
    ("有没有数学系的课？", None, {"action": "filter", "include": ("MATH",)}),
    ("这门课计入信息专业的学分吗？", "CS", INFO_CREDIT),
    ("不太想再选 CS 的课", None, SEARCH),
    ("不一定想选 CS 的课", None, SEARCH),
    ("要不要只看 CS 的课", None, SEARCH),
    ("不知道想不想选 CS 的课", None, SEARCH),
    ("不要 Python 相关的 CS 的课", None, SEARCH),
    ("不要 5000 级的 CS 的课", None, SEARCH),
    ("I don't want entry-level CS courses", None, SEARCH),
    ("I have a bachelor's degree in CS, what should I take first semester?", "DS", DS_AFTER_CS),
    ("With a background in CS, what should I take first semester?", "DS", DS_AFTER_CS),
    ("我本科学过 CS，第一学期选什么？", "DS", DS_AFTER_CS),
    ("数据科学专业需要修哪些课？", None, DS_RULES),
    ("DS 专业一共要修几门课？", "CS", DS_CONFLICT),
    ("What courses are required for graduation?", "CS", CS_RULES),
    ("What courses are required for a CS degree?", None, CS_RULES),
    ("What courses do I need for an MSDS?", None, DS_RULES),
    ("What courses are required for CS Align?", None, ALIGN_QUESTION),
    ("CS Align 要修哪些课？", None, ALIGN_QUESTION),
    ("第一学期不想选 CS 的课", "CS", EXCLUDE_CS),
    ("刚入学不要 CS 的课", "DS", EXCLUDE_CS),
]

THIRD_CONTROLS = [
    ("这学期别选 CS 的课", None, EXCLUDE_CS),
    ("这门课算进信息专业学分吗？", "CS", INFO_CREDIT),
    ("不知道是否要选 CS 的课", None, SEARCH),
    ("不要 AI 方向的 CS 的课", None, SEARCH),
    ("DS 专业学生要修哪些课？", None, DS_RULES),
    ("What courses do I need for CS Align?", None, ALIGN_QUESTION),
    ("深入分析的课", None, SEARCH),
    ("计算数学的课", None, SEARCH),
    ("不要 Python 相关的 CS 的课，只看 DS 的课", None, DS_COURSES),
    ("DS 能选哪些课，不要 CS 的课", None, {
        "action": "plan", "program": "DS", "intent": "eligibility", "exclude": ("CS",),
    }),
]

# Scope boundaries in ordinary student questions. 中文：这些输入只约束可观察的结果。
DS_CREDIT = {"action": "plan", "program": "DS", "intent": "credit"}
BOUNDARY_CASES = [
    # Alternatives and hesitation. 中文：另找、犹豫、放宽是三种不同的请求。
    ("换些别的 CS 的课吧", None, CS_COURSES),
    ("要不要看 CS 的课？", None, SEARCH),
    ("我需要哪些基础课，要不要选 CS 的课？", "DS", DS_SCHEDULE),
    ("别只看 CS 的课，也看看 DS 的课", None, SEARCH),
    # Short names and ordinary words. 中文：助词后的短名照认，英文普通词首字母大写仍是主题。
    ("推荐本学期的数学系的课", None, {"action": "filter", "include": ("MATH",)}),
    ("Math courses for beginners", None, SEARCH),
    ("Info courses for beginners", None, SEARCH),
    ("INFO courses for beginners", None, {"action": "filter", "include": ("INFO",)}),
    # A student can name a background, then ask about a different program.
    # 中文：在读身份、已有背景和本问目标分开记录。
    ("我在读 CS，想学机器学习", None, PAST_CS),
    ("有 CS 背景，第一学期选什么？", "DS", DS_AFTER_CS),
    ("我在读 CS，MSDS 有哪些必修课？", None, {**DS_RULES, "background": ("CS",)}),
    ("不确定该看 CS 还是 MSDS 的必修课", None, {
        "action": "clarify", "reason": "program_ambiguous", "intent": "requirements",
        "candidates": ("program:CS", "program:DS"),
    }),
    # Counting towards a requirement is a credit question, even if rules are mentioned.
    # 中文：计入毕业要求按学分判。泛问需求要看所需的对象是不是项目。
    ("CS 5800 能计入 MSDS 毕业要求吗？", None, DS_CREDIT),
    ("Does CS 5800 count for MSDS?", None, DS_CREDIT),
    ("Does CS 5800 count towards MSDS?", None, DS_CREDIT),
    ("What do I need for an internship after MSDS?", None, SEARCH),
    # Four possible programs still fit a three-button page. 中文：四选一时首屏只露两个项目和翻页。
    ("CS、DS、AAI 和 INFO 的必修课，我拿不准该看哪个？", None, {
        "action": "clarify", "reason": "program_ambiguous", "intent": "requirements",
        "candidates": ("program:CS", "program:DS", "other_program"),
    }),
]

EECE_REFERENCE = {
    "action": "filter", "include": ("EECE",), "missing_plan_for": "EECE", "notices": ("no_plan_reference",),
}
NO_PLAN_ONLY = {"action": "no_plan", "notices": ("no_plan_only",)}
FOURTH_REVIEW = [
    # A1. An outside qualifier can reverse the meaning. 中文：不把“以外／之外”解释成排除该系。
    ("不要 CS 以外的课", None, SEARCH),
    ("除了 CS 以外的课都不要", None, SEARCH),
    ("别推荐 CS 或 DS 以外的课", None, SEARCH),
    ("除了 CS 以外的课", None, SEARCH),
    ("不要 CS 系之外的课", None, SEARCH),
    ("除了 CS 专业以外的课", None, SEARCH),
    ("别选 CS 学院之外的课", None, SEARCH),
    # A2. An unsafe reference must not turn into unrestricted search. 中文：保险挡下列表时仍保留缺口。
    ("不了解 EECE 必修课有哪些，给点参考", None, {
        "action": "no_plan", "missing_plan_for": "EECE", "notices": ("no_plan_only",),
    }),
    # A3. Questions and lack of knowledge. 中文：正反问和“不知道”仍可指定开课方。
    ("能不能推荐几门 CS 系的课", None, CS_COURSES),
    ("可不可以推荐几门 CS 系的课", None, CS_COURSES),
    ("会不会有 CS 系开的课", None, CS_COURSES),
    ("适不适合选 CS 系的课", None, CS_COURSES),
    ("不知道 EECE 必修课有哪些，给点参考", None, EECE_REFERENCE),
]
FOURTH_CONTROLS = [
    # A generic X不X would hide these. 中文：通配正反问会跨词吞掉的真否定和放过的犹豫，仍不限。
    ("选修不修 CS 的课", None, SEARCH),
    ("开学不学 CS 的课", None, SEARCH),
    ("晚上不上 CS 的课", None, SEARCH),
    ("我可能不能选 CS 的课", None, SEARCH),
    ("选不选 CS 的课", None, SEARCH),
    ("不知道选不选 CS 的课", None, SEARCH),
    ("看不看 CS 的课", None, SEARCH),
    # Requirement questions stay on the plan path. 中文：问必修仍走方案或缺方案说明，不变成限系找课。
    ("EECE 系有哪些课是必修", None, {**NO_PLAN_ONLY, "missing_plan_for": "EECE"}),
    ("IE 系有什么课是必须修的", None, {**NO_PLAN_ONLY, "missing_plan_for": "IE"}),
    ("DS 系有哪些课是必修", None, DS_RULES),
    ("能不能不选 CS 的课", None, EXCLUDE_CS),
    ("是不是不要选 CS 系的课", None, SEARCH),
    ("要不要选 CS 的课", None, SEARCH),
    ("可不可以别推荐 CS 系的课", None, EXCLUDE_CS),
    ("除了 CS 的课都行", None, EXCLUDE_CS),
    ("不要 CS 的课", None, EXCLUDE_CS),
    ("EECE 必修课有哪些，给点参考", None, EECE_REFERENCE),
    # A negated degree name is about the program, not that department's courses. 中文：否定学位名不排除该系的课。
    ("我不选 MSCS 了，想看 MSDS 必修课", None, DS_RULES),
]

REVIEW_TABLE = (
    REVIEW_CASES + CONTROLS + SECOND_REVIEW + SECOND_CONTROLS + THIRD_REVIEW + THIRD_CONTROLS + BOUNDARY_CASES
    + FOURTH_REVIEW + FOURTH_CONTROLS
)


@pytest.mark.parametrize("left", [
    "不", "最好别选", "没", "非", "无", "勿", "排除", "no", "NOT", "non-", "don't", "don’t",
    "never", "without", "except", "exclude", "avoid", "不太想再选", "不一定", "要不要",
    "选不选", "选修不修", "可能不能",
])
def test_include_guard_vetoes_unclear_modifiers(left):
    from schemas.program_scope import _safe_to_include

    assert not _safe_to_include(f"{left} Python 5000-level ")


@pytest.mark.parametrize("left", [
    "别的", "识别", "级别", "特别", "区别", "分别", "类别", "性别", "是不是", "不同", "不错", "不仅", "有没有",
    "不知道", "能不能", "可不可以", "会不会", "适不适合",
])
def test_include_guard_allows_whole_words(left):
    from schemas.program_scope import _safe_to_include

    assert _safe_to_include(left)
    assert not _safe_to_include(left + " 不想选 ")


@pytest.mark.parametrize(("query", "selected", "expected"), REVIEW_TABLE)
def test_review_scope(query, selected, expected):
    result = resolve_scope(query, selected_program=selected)
    assert result.action == expected["action"]
    assert result.include == expected.get("include", ())
    assert result.exclude == expected.get("exclude", ())
    assert result.background == expected.get("background", ())
    assert result.program == expected.get("program")
    assert result.intent == expected.get("intent")
    assert result.reason == expected.get("reason")
    assert result.candidates == expected.get("candidates", ())
    assert result.course_focus == expected.get("course_focus", ())
    assert result.missing_plan_for == expected.get("missing_plan_for")
    assert result.notices == expected.get("notices", ())
    assert result.pathway is None
    assert result.retrieval_query not in {"", "我", "了", "I"}
