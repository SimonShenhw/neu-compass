"""The class schedule in the words the chat prompt uses (4.13).

Plain short strings, sorted by where a course has a class, so the model reads the answer instead of working it out from
sections: 4.12's plan block left "which electives can I take next term" to guesswork.

中文：聊天提示词里课表的写法（4.13）。写成短句，按哪儿有班分好，模型照着念，不用自己从一堆班里去算。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from rag.class_schedule import course_offer, course_schedule, open_pool_codes, plan_schedule, schedule_info
from schemas.class_schedule import (
    NOT_STATED, WEEKDAYS, ClassMeeting, ClassSchedule, ClassSection, CourseOffer, PastTerm,
)
from schemas.program_plan import ProgramPlan, RequirementNode

_DAYS = dict(zip(WEEKDAYS, ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), strict=True))
_PLACES = {"boston": "Boston", "online": "online", "elsewhere": "other campuses", "arranged": "arranged one by one"}
# In person and online go without saying under "boston" and "online". 中文：面授和线上不用另写。
_MODES = {"hybrid": "hybrid", "live_cast": "live cast"}
CLASSES_PER_PLACE = 8
PAST_TERMS = 6
TOPICS = "special topics, each class has its own title"
COOP = "a co-op registration, not a class: the schedule often leaves it out, ask the program"


def _past(term: PastTerm) -> str:
    return f"{term.name} ({', '.join(_PLACES[place] for place in term.places)})"


def _meeting(meeting: ClassMeeting) -> str:
    text = f"{', '.join(_DAYS[day] for day in meeting.days)} {meeting.begin}-{meeting.end}"
    return f"{text} on {meeting.dates} dates" if meeting.dates else text


def _class(section: ClassSection) -> str:
    parts = [" and ".join(map(_meeting, section.meetings)) or "time not listed"]
    if section.mode in _MODES:
        parts.append(_MODES[section.mode])
    if section.starts_on and section.ends_on:
        parts.append(f"only {section.starts_on} to {section.ends_on}")
    if section.count > 1:
        parts.append(f"{section.count} classes")
    text = ", ".join(parts)
    return f"{section.title} ({text})" if section.title else text


def schedule_facts(schedule: ClassSchedule, *, today: date, asked: Iterable[str] = ()) -> dict[str, str | dict]:
    """The prompt's own section: which term, and where the student looks for what this site lacks. `asked`: codes in the
    message that this site's catalog lacks; of those on the schedule, their classes are all that can be said.
    中文：提示词里单独一节：是哪个学期、什么时候查的、本站没有的去哪儿看。`asked` 是学生写了、本站目录里没有的课号；其中
    课表上有的，能说的也只有这些班。"""
    info = schedule_info(schedule, today=today)
    state = "over" if info.ended else "running now" if info.term.starts_on <= today else "not started yet"
    facts = {"term": info.term.name, "classes_run": f"{info.term.starts_on} to {info.term.ends_on}, {state}",
             "today": today.isoformat(), "checked_on": info.checked_on.isoformat(), "schedule_url": info.source_url}
    if info.past_since:
        facts["past_terms_since"] = info.past_since.name
    courses = {code: schedule.courses[code] for code in asked if code in schedule.courses}
    if courses:
        facts["asked_for"] = {code: {"name": course.title or TOPICS, "description_and_prerequisites": "not on this site",
                                     **course_classes(schedule, code, course.title, today=today)}
                              for code, course in courses.items()}
    return facts


# What a student in Boston can take. The last two have no Boston class; as one group, "online_not_boston", a course with
# classes on another campus too was called online only. 中文：人在波士顿能上的。后两组波士顿都没有班；原来合成一组
# （线上有、波士顿没有），别的校区也有班的课会被说成只有线上。
_HERE = ("boston_and_online", "boston_not_online", "online_only", "online_and_other_campuses")
_GROUPS = (*_HERE, "arranged_one_by_one", "other_campuses_only", "none")


def _group(offer: CourseOffer) -> str:
    # A course with both is told apart, or "what can I take online" misses it (the exam of 2026-12-25). Arranged before
    # elsewhere: a student here can set up a project whose only classes are on another campus.
    # 中文：两处都有的单独一组，不然问「哪些能上网课」会漏掉它（12-25 考试考出来的）。单独安排的排在别的校区前面：项目课
    # 就算只有外地开了班，这里的学生也能自己找老师做。
    if offer.boston:
        return "boston_and_online" if offer.online else "boston_not_online"
    if offer.online:
        return "online_and_other_campuses" if offer.elsewhere else "online_only"
    return "arranged_one_by_one" if offer.arranged else "other_campuses_only" if offer.elsewhere else "none"


def _grouped(schedule: ClassSchedule, codes: Iterable[str]) -> dict[str, str]:
    groups: dict[str, list[str]] = {}
    for code in codes:
        groups.setdefault(_group(course_offer(schedule, code)), []).append(code)
    return {group: ", ".join(groups[group]) for group in _GROUPS if group in groups}


def leaf_classes(schedule: ClassSchedule, code: str) -> str:
    """One required course of a plan. 中文：方案里单独一门课。"""
    offer = course_offer(schedule, code)
    if offer.coop and _group(offer) in ("arranged_one_by_one", "none"):
        return COOP
    return ", ".join(name for place, name in _PLACES.items() if getattr(offer, place)) or "none"


def select_classes(schedule: ClassSchedule, node: RequirementNode, named: set[str]) -> dict[str, str | dict[str, str]]:
    """A select's courses sorted by where they have a class; its open pool only where a student here can take one.
    中文：一组候选按哪儿有班分好；按科目、编号能选的，只列波士顿和线上有班的。"""
    classes = _grouped(schedule, (code for code in node.course_codes if code not in node.excluded_course_codes))
    pool = _grouped(schedule, open_pool_codes(schedule, node, named))
    here = {group: pool[group] for group in _HERE if group in pool}
    return {**classes, **({"also_by_prefix_or_range": here} if here else {})}


def _classes_here(sections: Iterable[ClassSection]) -> dict[str, str]:
    """The classes a student in Boston may take, a line for each place; one with a time and no campus may well be here.
    中文：人在波士顿可能上得了的班，每处一行；写了时间、没写校区的，说不定就在这里。"""
    places: dict[str, list[ClassSection]] = {"boston": [], "online": [], "campus_not_listed": []}
    for section in sections:
        place = "campus_not_listed" if section.campus == NOT_STATED else section.place
        if place in places:
            places[place].append(section)
    lines = {}
    for place, classes in places.items():
        if classes:
            left = sum(section.count for section in classes[CLASSES_PER_PLACE:])
            lines[place] = "; ".join(map(_class, classes[:CLASSES_PER_PLACE])) + (
                f"; and {left} more classes" if left else "")
    return lines


def plan_courses(schedule: ClassSchedule, plan: ProgramPlan) -> dict[str, dict]:
    """What the plan's rules lack: the name and the times of each course with a Boston or online class (without them "do
    the core courses clash" had no answer), and when each course without any class last ran.
    中文：方案规则里没有的：波士顿或线上有班的课叫什么、几点上（没有它就答不了「核心课撞不撞」）；没有班的课上次是哪个学期。"""
    times, last_ran = {}, {}
    for code, offer in plan_schedule(schedule, [plan]).courses.items():
        if offer.boston or offer.online:
            times[code] = {"name": offer.title or TOPICS, **_classes_here(course_schedule(schedule, code, offer.title).sections)}
        elif _group(offer) == "none" and not offer.coop:
            last_ran[code] = _past(offer.last) if offer.last else "not in the past terms"
    return {"class_times": times, "last_ran": last_ran}


def course_classes(schedule: ClassSchedule, code: str, name: str | None, *, today: date) -> dict[str, str]:
    """One course: its classes by place and the terms it ran before. 中文：一门课：各处的班，和以前开过的学期。"""
    found = course_schedule(schedule, code, name, today=today)
    if found.coop and not found.sections:
        return {"classes": COOP}
    result = _classes_here(found.sections)
    campuses: dict[str, int] = {}
    for section in found.sections:
        if section.place == "elsewhere" and section.campus != NOT_STATED:
            campuses[section.campus] = campuses.get(section.campus, 0) + section.count
    if campuses:
        # Said outright, or the answer treats these classes as if there were none ("to avoid 3 days a week, take it online").
        # 中文：写明没给时间，不然回答会当这些班不存在（「不想一周来三天，只能上网课」）。
        result["other_campuses"] = (", ".join(f"{campus} ({count})" for campus, count in campuses.items())
                                    + "; their days and times are not shown here")
    if found.arranged:
        result["arranged_one_by_one"] = "yes"
    if not result:
        result["classes"] = "none"
    earlier = [_past(term) for term in found.past[:PAST_TERMS]]
    result["past_terms"] = ", ".join(earlier) + (" and earlier" if len(found.past) > PAST_TERMS else "") if earlier else "none"
    return result
