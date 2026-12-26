"""The class-schedule file and what the API says from it.

The university publishes which classes run each term. `scripts/class_schedule.py` turns those public pages into one
JSON file; the API only reads that file (rag/class_schedule.py), so new data means a new file, never a database change.
It holds the classes of one term (the "current" one, usually the next to start) and, for each earlier term it covers,
only where a course had classes.

A class on the schedule is not a promise: no seats, instructors or eligibility here, and "no class on the schedule"
is not "cancelled".

中文：课表文件，以及接口据此给出的内容。学校公开每学期有哪些班；`scripts/class_schedule.py` 把公开页整理成一个 JSON
文件，接口只读这个文件（rag/class_schedule.py），更新数据就是换文件，不动数据库。文件里有一个学期（「当前」学期，一般是
下一个要开学的）的班，以及更早各学期里每门课在哪儿开过。课表上有班不等于能选上：这里没有空位、任课老师和选课资格；
「课表上没有」也不等于「取消了」。
"""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, field_validator, model_validator

from schemas.course import canonical_course_code

Season = Literal["winter", "spring", "summer", "fall"]
# Where a class meets, seen from the Boston campus this site's plans are for. "arranged": no set time, and set up one
# student at a time (thesis, project, co-op) or without a campus. 中文：上课地点，以波士顿校区为准。arranged 是没有固定
# 时间、又是一对一安排（论文、项目、co-op）或者没写校区的。
Place = Literal["boston", "online", "elsewhere", "arranged"]
PLACES: tuple[Place, ...] = ("boston", "online", "elsewhere", "arranged")
# As the catalog defines them: hybrid meets mostly in the room, live_cast in the room with the instructor on video.
# 中文：照学校目录的定义：hybrid 大部分到教室、一部分线上；live_cast 人到教室，老师在别处同步直播。
Mode = Literal["in_person", "hybrid", "online", "live_cast", "other"]
BOSTON, ONLINE = "Boston", "Online"
NOT_STATED = "Not stated"  # The campus of a class with a set time but none named. 中文：有固定时间、却没写校区的班。
WEEKDAYS = "MTWRFSU"  # Monday to Sunday, the letters the registrar uses. 中文：周一到周日，学校自己用的字母。
_SEASON_ORDER = {"winter": 0, "spring": 1, "summer": 2, "fall": 3}

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Clock = Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
_STRICT = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)


def place_of(campus: str) -> Place:
    return "boston" if campus == BOSTON else "online" if campus == ONLINE else "elsewhere"


class TermRef(BaseModel):
    """A term by season and calendar year; the quarters and part-summers of one season count as one term.
    中文：学期，用季节加年份表示；同一季里的短学期、暑期各段都算一个学期。"""

    model_config = _STRICT
    season: Season
    year: int = Field(ge=2000, le=2100)

    def order(self) -> tuple[int, int]:
        return self.year, _SEASON_ORDER[self.season]

    @property
    def name(self) -> str:
        return f"{self.season.capitalize()} {self.year}"


class ClassTerm(TermRef):
    """The current term: the registrar's code (202730 is Spring 2027) and the dates most of its classes run.
    中文：当前学期：学校的学期代码（202730 是 2027 春季），日期取大多数班的起止。"""

    code: str = Field(pattern=r"^20\d{4}$")
    starts_on: date
    ends_on: date

    @model_validator(mode="after")
    def ordered(self) -> ClassTerm:
        if self.starts_on >= self.ends_on:
            raise ValueError("A term starts before it ends")
        return self


class ClassMeeting(BaseModel):
    """One weekly time. `dates` is set when the schedule lists single days instead of a weekly class (8 = eight days).
    中文：每周的一个上课时间。课表列的是单独几天而不是每周上课时，`dates` 写有几天。"""

    model_config = _STRICT
    days: str = Field(min_length=1, max_length=7)
    begin: Clock
    end: Clock
    dates: int | None = Field(default=None, ge=1, le=200)

    @field_validator("days")
    @classmethod
    def in_week_order(cls, value: str) -> str:
        if value != "".join(day for day in WEEKDAYS if day in value):
            raise ValueError("Days are distinct MTWRFSU letters in week order")
        return value

    @model_validator(mode="after")
    def ordered(self) -> ClassMeeting:
        if self.begin >= self.end:
            raise ValueError("A meeting starts before it ends")
        return self


class ClassSection(BaseModel):
    """Classes of one course that are alike in everything below; `count` says how many. `title`: the class's own title;
    an API answer leaves it out when it is just the course's name (special topics name each class). `starts_on`/`ends_on`
    only when not the term's dates (half-term courses). No meetings: the schedule gives no set time.
    中文：同一门课里下面各项都一样的班，`count` 是几个。`title` 是这个班自己的题目，跟课名一样时接口不给（专题课每个班有
    自己的题目）。起止日期只在跟学期不同时有（半学期的课）。没有 meetings 就是课表没写固定时间。"""

    model_config = _STRICT
    campus: Text
    mode: Mode
    title: Text | None = None
    meetings: list[ClassMeeting] = Field(default_factory=list, max_length=20)
    starts_on: date | None = None
    ends_on: date | None = None
    count: int = Field(default=1, ge=1, le=500)

    @property
    def place(self) -> Place:
        return place_of(self.campus)


class PastTerm(TermRef):
    """An earlier term in which the course had classes, and where. 中文：以前开过这门课的学期，和在哪儿开的。"""

    places: list[Place] = Field(min_length=1, max_length=len(PLACES))

    @field_validator("places")
    @classmethod
    def known_order(cls, value: list[Place]) -> list[Place]:
        if value != [place for place in PLACES if place in value]:
            raise ValueError("Places are distinct and in the fixed order")
        return value


class CourseClasses(BaseModel):
    """One course code: its classes this term, how many more are arranged one by one, and its earlier terms (newest
    first). `title`: what most of its latest classes are called, None when each has its own (special topics). `credits`:
    None when they vary or are not given.
    中文：一个课号：当前学期的班、另有几个单独安排的、以前哪些学期开过（从近到远）。`title` 是最近一次开的多数班的名字，各班
    题目不同时（专题课）为 None。`credits` 不固定或没写时为 None。"""

    model_config = _STRICT
    title: Text | None = None
    credits: float | None = Field(default=None, ge=0, le=30)
    sections: list[ClassSection] = Field(default_factory=list, max_length=300)
    arranged: int = Field(default=0, ge=0, le=2000)
    past: list[PastTerm] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def newest_first(self) -> CourseClasses:
        order = [term.order() for term in self.past]
        if order != sorted(set(order), reverse=True):
            raise ValueError("Past terms are distinct and newest first")
        if not (self.sections or self.arranged or self.past):
            raise ValueError("A listed course has at least one class in some term")
        return self


class ClassSchedule(BaseModel):
    """The file. `past_terms` are the earlier terms that were read completely, newest first: a course without one of
    them had no class then. A code missing from `courses` had no class in any term here. `term_codes`: the registrar's
    code of every schedule read for it, so that a new file covering less is noticed.
    中文：整个文件。`past_terms` 是完整读过的更早学期（从近到远）：课程没列其中某个学期，就是那学期课表上没有。`courses`
    里没有的课号，这些学期都没有班。`term_codes` 是读过的每份课表的学期代码，新文件少读了哪份就能发现。"""

    model_config = _STRICT
    format: Literal[1]
    source_url: HttpUrl
    checked_on: date
    term: ClassTerm
    past_terms: list[TermRef] = Field(max_length=40)
    term_codes: list[Annotated[str, StringConstraints(pattern=r"^20\d{4}$")]] = Field(min_length=1, max_length=200)
    courses: dict[str, CourseClasses] = Field(min_length=1, max_length=30_000)

    @model_validator(mode="after")
    def consistent(self) -> ClassSchedule:
        order = [term.order() for term in self.past_terms]
        if order != sorted(set(order), reverse=True) or any(item >= self.term.order() for item in order):
            raise ValueError("Past terms are distinct, newest first and before the current term")
        if self.term.code not in self.term_codes:
            raise ValueError("The current term is one of the schedules read")
        known = set(order)
        for code, course in self.courses.items():
            if code != canonical_course_code(code):
                raise ValueError("Courses are filed under canonical codes")
            if not {term.order() for term in course.past} <= known:
                raise ValueError("A course's past term must be one the file covers")
        return self


# === What the API answers with. 中文：接口给出的内容。 ===


class ScheduleInfo(BaseModel):
    """`ended`: these classes are over: the term's last day has passed, and for one course its own classes' too.
    `past_since`: the earliest term covered. 中文：`ended` 表示这些班都结束了：学期最后一天已过；只说一门课时，它自己的班也
    都过了最后一天。`past_since` 是覆盖到的最早学期。"""

    model_config = _STRICT
    term: ClassTerm
    ended: bool
    checked_on: date
    source_url: str
    past_since: TermRef | None


class CourseScheduleOut(ScheduleInfo):
    """One course page. No sections and `arranged` 0: no class on the schedule this term.
    中文：课程页用。没有 sections、`arranged` 又是 0，就是这学期课表上没有班。"""

    sections: list[ClassSection]
    arranged: int
    past: list[PastTerm]
    coop: bool


class CourseOffer(BaseModel):
    """How many classes one course has this term, by place; all 0 means none on the schedule. `last`: its latest earlier
    term. `coop`: a co-op registration (is_coop). 中文：一门课这学期在各处有几个班；全是 0 就是课表上没有。`last` 是最近
    一次开的学期。`coop` 是 Co-op 登记用的课号（见 is_coop）。"""

    model_config = _STRICT
    title: str | None
    boston: int
    online: int
    elsewhere: int
    arranged: int
    last: PastTerm | None
    coop: bool


class PlanScheduleOut(ScheduleInfo):
    """For a set of course codes: every code the plan names (or the draft holds), and for the plan's open lists ("any
    INFO course") the codes that do have a class this term. 中文：一批课号的情况：方案点名的（或草案里的）每个课号；方案里
    开放的候选（「任选 INFO 课」）只列这学期有班的。"""

    courses: dict[str, CourseOffer]


def number_of(code: str) -> int:
    """The digits of a canonical code. 中文：课号里的数字。"""
    return int(re.sub(r"\D", "", code.split()[1]))


_OTHER_COOP = ("COOP 3945", "COOP 3946", "COOP 3947", "COOP 3948", "LAW 7964")


def is_coop(code: str) -> bool:
    """A co-op registration: subject COP, the numbers every other graduate subject uses (full or half time, here or
    abroad), or the undergraduates' and the law school's own. The schedule often leaves these out (CS 6964 is on it for
    Spring 2026 and not for Fall 2026), so "none" says nothing about co-op.
    中文：Co-op 登记用的课号：COP 开头，研究生各科目通用的那四个号（全职、半职，国内、海外），或者本科生和法学院自己的几个。
    公开课表常常不列（CS 6964 在 2026 春季的课表上，2026 秋季的就没有），没有也说明不了什么。"""
    return code.startswith("COP ") or number_of(code) in (6954, 6955, 6964, 6965) or code in _OTHER_COOP
