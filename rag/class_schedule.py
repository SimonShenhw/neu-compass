"""Reads the class-schedule file and answers from it (schemas/class_schedule.py says what the file holds).

The file is optional and is replaced as a whole when the data is refreshed. Without a usable one every caller gets
None and says nothing about classes; no answer, plan or course page ever fails because of it.

中文：读课表文件，据此给出各处要用的内容（文件里有什么见 schemas/class_schedule.py）。文件可以没有，更新数据时整份换掉。
没有能用的文件时，调用方拿到 None，什么都不说；回答、方案页、课程页都不会因为它出错。
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable, Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import structlog

from schemas.class_schedule import (
    ClassSchedule, CourseOffer, CourseScheduleOut, PlanScheduleOut, ScheduleInfo, is_coop, number_of,
)
from schemas.program_plan import ProgramPlan, RequirementNode

log = structlog.get_logger("neu_compass.class_schedule")
MAX_BYTES = 30_000_000
# "Any INFO course" in a graduate plan never means an undergraduate one. 中文：研究生方案里的「任选 INFO 课」不含本科课。
GRADUATE_NUMBER = 5000


class ClassScheduleReader:
    """Keeps the parsed file in memory and reads it again when it changes on disk, so new data needs no restart. A new
    file that fails the checks is logged once and the last good one stays, as it does while a file cannot be opened,
    which the next request tries again; a file that is gone turns the feature off.
    中文：把解析好的文件留在内存里，磁盘上的文件变了就重读，更新数据不用重启。新文件核不过就记一条日志，继续用上一份好的；
    文件一时打不开也先用上一份，下次请求再试；文件没了就等于关掉这个功能。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._stamp: tuple[int, int, int, int] | None = None
        self._schedule: ClassSchedule | None = None

    def read(self) -> ClassSchedule | None:
        with self._lock:
            try:
                stat = self.path.stat()
            except FileNotFoundError:
                self._stamp = self._schedule = None
                return None
            except OSError as exc:
                log.warning("class_schedule.unreadable", error_type=type(exc).__name__)
                return self._schedule
            # ctime too: a copy may bring its old time along. 中文：拷过来的文件可能带着原来的修改时间，所以也看 ctime。
            stamp = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
            if stamp != self._stamp and self._load():
                self._stamp = stamp
            return self._schedule

    def _load(self) -> bool:
        """False when the file could not be opened, perhaps only for a moment. 中文：没打开就给 False，可能只是一时。"""
        try:
            with self.path.open("rb") as file:
                data = file.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("Class schedule outside size budget")
            schedule = ClassSchedule.model_validate_json(data)
        except OSError as exc:
            log.warning("class_schedule.unreadable", error_type=type(exc).__name__)
            return False
        except ValueError as exc:  # ValidationError is one. 中文：ValidationError 也是 ValueError。
            log.error("class_schedule.unusable", error_type=type(exc).__name__, kept_previous=self._schedule is not None)
            return True
        self._schedule = schedule
        log.info("class_schedule.loaded", term=schedule.term.name, checked_on=schedule.checked_on.isoformat(),
                 courses=len(schedule.courses))
        return True


def boston_today() -> date:
    # Boston's standard time all year, so no time-zone data is needed: in UTC a term would be over on its last evening.
    # 中文：全年按波士顿标准时间，不用时区数据；按 UTC 算，最后一天晚上就成了「已结束」。
    return datetime.now(timezone(timedelta(hours=-5))).date()


def schedule_info(schedule: ClassSchedule, *, today: date | None = None, last_day: date | None = None) -> ScheduleInfo:
    return ScheduleInfo(term=schedule.term, ended=(last_day or schedule.term.ends_on) < (today or boston_today()),
                        checked_on=schedule.checked_on, source_url=str(schedule.source_url),
                        past_since=schedule.past_terms[-1] if schedule.past_terms else None)


def _plain(title: str) -> str:
    return re.sub(r"[\W_]+", "", title.replace("&", "and")).lower()


def course_schedule(schedule: ClassSchedule, code: str, name: str | None, *, today: date | None = None) -> CourseScheduleOut:
    """A class's title stays only when it says more than the course's `name`. The term is over for a course that has a
    class of its own running past the others' last day (a quarter of the same season) only when that one is.
    中文：班的题目跟课名一样时不给。有的班比学期晚结束（同一季的 quarter），这门课要等它也上完才算结束。"""
    course = schedule.courses.get(code)
    sections = [item.model_copy(update={"title": None}) if item.title and _plain(item.title) == _plain(name or "") else item
                for item in (course.sections if course else [])]
    last_day = max([schedule.term.ends_on, *(item.ends_on for item in sections if item.ends_on)])
    return CourseScheduleOut(**dict(schedule_info(schedule, today=today, last_day=last_day)), sections=sections,
                             arranged=course.arranged if course else 0, past=course.past if course else [],
                             coop=is_coop(code))


def course_offer(schedule: ClassSchedule, code: str) -> CourseOffer:
    course = schedule.courses.get(code)
    places = {"boston": 0, "online": 0, "elsewhere": 0, "arranged": course.arranged if course else 0}
    for section in course.sections if course else ():
        places[section.place] += section.count
    return CourseOffer(title=course.title if course else None, last=course.past[0] if course and course.past else None,
                       coop=is_coop(code), **places)


def plan_nodes(node: RequirementNode) -> Iterator[RequirementNode]:
    yield node
    for child in node.children:
        yield from plan_nodes(child)


def named_codes(root: RequirementNode) -> set[str]:
    """Every course a plan names, the ones it rules out too, as schemas/course_program_context.py's explicitly_named.
    中文：方案点到的每门课，写明不算的也在内，和 explicitly_named 一样。"""
    return {code for node in plan_nodes(root)
            for code in (node.course_code, *node.course_codes, *node.excluded_course_codes) if code}


def open_pool_codes(schedule: ClassSchedule, node: RequirementNode, named: set[str]) -> list[str]:
    """The codes with a class this term that a select's subject or number range lets in. Not those the plan names
    (`named`, for the whole plan): only the program can say whether such a course also counts here. Not the recitations
    and labs without credit either, nor work arranged one by one (thesis, directed study).
    中文：一组候选里按科目或编号范围能选、而且这学期有班的课号。整份方案点过名的课不算（能不能也算进这里，只有项目能定）；
    没有学分的讨论课、实验课，和论文、独立研究这类单独安排的也不算。"""
    if not (node.subject_codes or node.course_ranges):
        return []
    return sorted(code for code, course in schedule.courses.items()
                  if course.sections and course.credits != 0 and code not in named and number_of(code) >= GRADUATE_NUMBER
                  and (code.split()[0] in node.subject_codes or any(span.contains(code) for span in node.course_ranges)))


def codes_schedule(schedule: ClassSchedule, codes: Iterable[str], *, today: date | None = None) -> PlanScheduleOut:
    return PlanScheduleOut(**dict(schedule_info(schedule, today=today)),
                           courses={code: course_offer(schedule, code) for code in sorted(set(codes))})


def plan_schedule(schedule: ClassSchedule, plans: Iterable[ProgramPlan], *, today: date | None = None) -> PlanScheduleOut:
    codes: set[str] = set()
    for plan in plans:
        named = named_codes(plan.requirements)
        for node in plan_nodes(plan.requirements):
            codes.update([node.course_code] if node.course_code else set(node.course_codes) - set(node.excluded_course_codes))
            codes.update(open_pool_codes(schedule, node, named))
    return codes_schedule(schedule, codes, today=today)
