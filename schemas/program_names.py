"""Names used for scope decisions and the shared 4.8 course-code pattern.

中文：范围判断用的专业名称和回答语言 4.8 共用的课号正则。
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProgramName:
    zh: str
    en: str
    variants: tuple[str, ...] = ()
    degrees: tuple[str, ...] = ()
    marked: tuple[str, ...] = ()  # Require an adjacent marker. 中文：须紧跟院系或课程标记。


# Each key is a subject. Only rows with degree names also identify a program page.
# 中文：每行都能指开课院系，只有列出学位简称的行才有项目页。
PROGRAM_NAMES = {
    "AAI": ProgramName(
        "应用人工智能", "Applied Artificial Intelligence",
        variants=("应用 AI", "应用AI", "Applied AI"),
        degrees=("MPS Applied AI", "MPS Applied Artificial Intelligence"),
    ),
    "CS": ProgramName(
        "计算机科学", "Computer Science", degrees=("MSCS", "MS CS", "MS in Computer Science"),
    ),
    "CSYE": ProgramName("计算机系统工程", "Computer Systems Engineering"),
    "DS": ProgramName("数据科学", "Data Science", degrees=("MSDS", "MS DS", "MS in Data Science")),
    "EECE": ProgramName(
        "电气与计算机工程", "Electrical and Computer Engineering",
        variants=("电气和计算机工程", "Electrical & Computer Engineering"),
    ),
    "INFO": ProgramName(
        "信息系统", "Information Systems",
        degrees=("MSIS", "MS IS", "MS in Information Systems"), marked=("信息",),
    ),
    "ALY": ProgramName("分析学", "Analytics", marked=("分析",)),
    "BINF": ProgramName("生物信息学", "Bioinformatics"),
    "MATH": ProgramName("数学", "Mathematics", marked=("数学",)),
    "MGSC": ProgramName("管理科学", "Management Science"),
    "STAT": ProgramName("统计学", "Statistics", marked=("统计",)),
    "IE": ProgramName("工业工程", "Industrial Engineering"),
}

# Display names for the direction codes stored in plans. A code without a row is shown as it is.
# "general" is our own tag for the ordinary MSIS, not an official concentration.
# 中文：方案里方向代号的显示名，没登记的照代号显示。general 是本地标识，不是官方方向名。
DIRECTION_NAMES = {
    "computer-science": ProgramName("计算机科学方向", "Computer Science"),
    "data-design-visualization": ProgramName("数据设计与可视化方向", "Data Design and Visualization"),
    "engineering-theory-modeling": ProgramName("工程理论与建模方向", "Engineering Theory and Modeling"),
    "general": ProgramName("通用方向", "General"),
}

# Other programs whose names contain one of ours. List only names that were actually misread.
# 中文：包着本站名称的别的项目名，只列真会认错的，免得被截成本站的项目或院系。
OTHER_PROGRAM_NAMES = (
    "地理信息系统", "Geographic Information Systems", "Business Analytics", "Data Analytics",
    "Marketing Analytics", "Urban Analytics", "Cybersecurity Align",
)

# Words after a name that make it a program rather than a subject. Both scope and notice use this.
# 中文：名字后面跟这些字才算在说项目，范围判断和未收录提醒共用。
PROGRAM_MARKER = r"专业|项目(?!实践)|硕士|学位|(?:program|majors?|degree|students?)\b"

KNOWN_PROGRAM_PREFIXES: frozenset[str] = frozenset(PROGRAM_NAMES)
PLAN_PROGRAMS = tuple(code for code, row in PROGRAM_NAMES.items() if row.degrees)

# These codes are common English words in lower case. Keep their original case guard.
# 中文：这些代码小写时常是普通英文单词，沿用仅接受全大写的限制。
AMBIGUOUS_PREFIXES: frozenset[str] = frozenset({"INFO", "IE", "MATH", "STAT"})

# Use on NFKC text. Keep "or 6140" and "Fall 2026" as words when deciding the answer language.
# 中文：只在 NFKC 副本上匹配。保留 "or 6140" 和 "Fall 2026" 中影响回答语言的单词。
_ANY_CASE_SUBJECTS = "|".join(sorted(KNOWN_PROGRAM_PREFIXES - AMBIGUOUS_PREFIXES, key=len, reverse=True))
_ANSWER_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Z]{2,4}[\s_-]*|(?i:" + _ANY_CASE_SUBJECTS + r")[\s_-]*|[A-Za-z]{2,4}[_-]?)"
    r"[0-9]{4}[A-Za-z]?(?![A-Za-z0-9])")
