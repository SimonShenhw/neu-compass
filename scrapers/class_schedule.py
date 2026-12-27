"""The university's public class schedule: fetch one term's pages, and turn saved terms into the class-schedule file.

Source: the "Browse Classes" page of the registration system, readable without an account. It answers in JSON, at most
500 classes a page, about 9,000 classes a term. Two steps, so the parsing never needs the network:
  fetch_term      saves the pages as they came, one request at a time; a term cut short is read again from the start.
  build_schedule  reads saved terms only when complete, and returns the ClassSchedule (schemas/class_schedule.py).

中文：学校公开的课表：抓一个学期的原始页，再把存好的各学期整理成课表文件。来源是选课系统的「Browse Classes」页，不用登录，
回的是 JSON，一页最多 500 个班，一学期约 9,000 个班。分两步，整理时不用联网：fetch_term 原样存页，一次一个请求，没抓完
的学期重跑时从头来；build_schedule 只读抓完整的学期，给出 ClassSchedule（schemas/class_schedule.py）。
"""

from __future__ import annotations

import gzip
import html
import json
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from schemas.class_schedule import (
    BOSTON, NOT_STATED, PLACES, WEEKDAYS, ClassMeeting, ClassSchedule, ClassSection, ClassTerm, CourseClasses, Mode,
    PastTerm, Place, TermRef, place_of,
)
from schemas.course import canonical_course_code
from scrapers._base import create_client, fetch_with_retry, logger

BASE_URL = "https://nubanner.neu.edu/StudentRegistrationSsb/ssb"
# Where a person looks the schedule up: this page asks for the term first. 中文：给人看的入口，进去先选学期。
SOURCE_URL = f"{BASE_URL}/term/termSelection?mode=search"
PAGE_SIZE = 500
PAUSE_SECONDS = 1.0
DONE = "done.json"
_DAY_FIELDS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_ONE_BY_ONE = {"Individual Instruction", "COOP Placement"}
# VS ("Video Streaming") has no public definition; those classes are all filed under the online campus.
# 中文：VS（Video Streaming）学校没有公开定义，这些班都挂在线上校区，就算线上。
_MODES: dict[str, Mode] = {"TR": "in_person", "HY": "hybrid", "OL": "online", "VS": "online", "LC": "live_cast"}


def _pages(folder: Path) -> list[Path]:
    return sorted(folder.glob("[0-9]*.json.gz"))


def _page(path: Path) -> dict[str, Any]:
    return json.loads(gzip.decompress(path.read_bytes()))


def fetch_term(term: str, folder: Path, *, client: httpx.Client | None = None, max_requests: int = 60,
               sleep: Callable[[float], None] = time.sleep, today: date | None = None) -> int:
    """Save every page of one term under `folder` and mark it done; returns the number of requests, 0 for a term done
    before. 中文：把一个学期的每一页存到 `folder`，存全了写 done.json；返回发了几次请求，已经抓完的学期是 0。"""
    if not re.fullmatch(r"20\d{4}", term):
        raise ValueError("A term code has six digits, e.g. 202730")
    if (folder / DONE).exists():
        return 0
    folder.mkdir(parents=True, exist_ok=True)
    # Pages of a run that was cut short may be older than a change of the schedule that leaves its total the same.
    # 中文：上次没抓完留下的页不用：课表可能一删一增，总数看不出来。
    for page in _pages(folder):
        page.unlink()
    # No contact or project details in the headers. 中文：请求头里不带联系方式和项目信息。
    own, client = client is None, client or create_client(extra_headers={"User-Agent": "class-schedule-reader/1.0"})
    sent = 0

    def ask(method: str, path: str, **kwargs: Any) -> httpx.Response:
        nonlocal sent
        if sent >= max_requests:
            raise RuntimeError(f"Stopped after {sent} requests; a term should need about 20")
        if sent:
            sleep(PAUSE_SECONDS)
        sent += 1
        return fetch_with_retry(client, BASE_URL + path, method=method, **kwargs)

    try:
        # The term goes with the session, so it is chosen first. 中文：学期跟着会话走，先选学期。
        ask("POST", "/term/search", params={"mode": "search"}, data={"term": term})
        offset, total = 0, None
        while total is None or offset < total:
            answer = ask("GET", "/searchResults/searchResults", params={
                "txt_term": term, "startDatepicker": "", "endDatepicker": "", "pageOffset": offset,
                "pageMaxSize": PAGE_SIZE, "sortColumn": "subjectDescription", "sortDirection": "asc"})
            body = answer.json()
            if not body.get("success") or not isinstance(body.get("data"), list):
                raise ValueError(f"No class list for term {term} from row {offset}")
            (folder / f"{offset:05d}.json.gz").write_bytes(gzip.compress(answer.content, mtime=0))
            total = body["totalCount"]
            if not body["data"]:
                break
            offset += len(body["data"])
    finally:
        if own:
            client.close()
    rows = read_term(folder)  # Fails when the schedule moved between two pages. 中文：抓的途中课表变了就报错。
    (folder / DONE).write_text(json.dumps({"term": term, "name": rows[0]["termDesc"], "classes": len(rows),
                                           "read_on": (today or date.today()).isoformat()}), encoding="utf-8")
    logger.info("class_schedule.fetched", term=term, classes=len(rows), requests=sent)
    return sent


def read_term(folder: Path) -> list[dict[str, Any]]:
    """The classes of one saved term; ValueError unless every class the schedule counted is there exactly once.
    中文：一个存好的学期里的班；课表自己报的总数里每个班都要恰好有一个，否则 ValueError。"""
    bodies = [_page(path) for path in _pages(folder)]
    rows = [row for body in bodies for row in body["data"]]
    totals = {body["totalCount"] for body in bodies}
    numbers = {row["courseReferenceNumber"] for row in rows}
    if not rows or totals != {len(rows)} or len(numbers) != len(rows) or len({row["term"] for row in rows}) != 1:
        raise ValueError(f"Term folder {folder.name} is incomplete or changed while it was read; fetch it again")
    return rows


def term_ref(name: str) -> TermRef:
    """"Summer 2 2025 Semester" and "Summer 2025 CPS Quarter" are both summer 2025. 中文：两种写法都算 2025 年夏季。"""
    season, year = re.search(r"\b(Winter|Spring|Summer|Fall)\b", name), re.search(r"\b20\d\d\b", name)
    if not season or not year:
        raise ValueError(f"Not a term name: {name[:60]}")
    return TermRef(season=season[0].lower(), year=int(year[0]))


def _clean(text: str | None) -> str | None:
    return " ".join(html.unescape(text or "").split()) or None


def _campus(row: dict[str, Any]) -> str:
    """Boston has gone by a second name, "Boston - Broad Street". 中文：波士顿以前还有一个名字，Boston - Broad Street。"""
    campus = row["campusDescription"] or ""
    if campus.startswith(BOSTON):
        return BOSTON
    return NOT_STATED if not campus or campus.startswith("No campus") else campus


def _day(text: str) -> date:
    return datetime.strptime(text, "%m/%d/%Y").date()


def _times(row: dict[str, Any]) -> list[dict[str, Any]]:
    return [item["meetingTime"] for item in row["meetingsFaculty"] if item.get("meetingTime")]


def _dates(item: dict[str, Any]) -> tuple[date, date]:
    return _day(item["startDate"]), _day(item["endDate"])


def _slot(item: dict[str, Any]) -> tuple[str, str, str] | None:
    """Days, begin and end; None when the row gives no time. 中文：星期、开始、结束；没写时间就是 None。"""
    days = "".join(letter for letter, field in zip(WEEKDAYS, _DAY_FIELDS, strict=True) if item[field])
    begin, end = (f"{value[:2]}:{value[2:]}" if value else "" for value in (item["beginTime"], item["endTime"]))
    return (days, begin, end) if days and begin and begin < end else None


def _place(row: dict[str, Any]) -> Place:
    """A project or practicum that meets at a set time is a class like any other. 中文：项目、实习课只要有固定时间，就是普通班。"""
    campus = _campus(row)
    one_by_one = campus == NOT_STATED or row["scheduleTypeDescription"] in _ONE_BY_ONE
    return "arranged" if one_by_one and not any(map(_slot, _times(row))) else place_of(campus)


_WEEK = timedelta(days=7)


def _few_dates(days: str, blocks: list[tuple[date, date]]) -> int | None:
    """How many dates a time is for, when each of its blocks is shorter than a week (an exam, two weekends): a fortnight
    apart, they are not every weekend in between. None when it goes on week after week, or its days never come.
    中文：每段都不到一星期的（一场考试、两个周末），数一共上几天：隔一周的两个周末，不是中间每个周末都上。每周都上的给 None，
    那几天里根本没有写的星期几，也给 None。"""
    if any(last - first >= _WEEK for first, last in blocks):
        return None
    dates = {first + timedelta(days=n) for first, last in blocks for n in range((last - first).days + 1)}
    return sum(WEEKDAYS[day.weekday()] in days for day in dates) or None


def _section(row: dict[str, Any], term_dates: set[tuple[date, date]]) -> ClassSection:
    blocks: dict[tuple[str, str, str], list[tuple[date, date]]] = defaultdict(list)
    runs = [_dates(item) for item in _times(row)]
    for item, run in zip(_times(row), runs, strict=True):
        if slot := _slot(item):
            blocks[slot].append(run)
    meetings = [ClassMeeting(days=days, begin=begin, end=end, dates=_few_dates(days, own))
                for (days, begin, end), own in blocks.items()]
    meetings.sort(key=lambda item: (WEEKDAYS.index(item.days[0]), item.begin, item.days, item.end))
    # Beside weekly classes a single day (an exam) does not say when they run. 中文：有每周的课时，单独一天（考试）不算起止。
    if any(last - first >= _WEEK for first, last in runs):
        runs = [(first, last) for first, last in runs if first < last]
    span = (min(first for first, _ in runs), max(last for _, last in runs)) if runs else None
    own_dates = {} if span is None or span in term_dates else {"starts_on": span[0], "ends_on": span[1]}
    return ClassSection(campus=_campus(row), mode=_MODES.get(row["instructionalMethod"], "other"),
                        title=_clean(row["courseTitle"]), meetings=meetings, **own_dates)


def _common(values: Iterable[Any]) -> Any:
    """The value more than half of them share, else None. 中文：超过一半相同的那个值，没有就是 None。"""
    counted = Counter(values)
    value, count = counted.most_common(1)[0]
    return value if count * 2 > counted.total() else None


def _credits(row: dict[str, Any]) -> float | None:
    return row["creditHourLow"] if row["creditHourHigh"] is None else None


def _sections(rows: Iterable[dict[str, Any]], term_dates: set[tuple[date, date]]) -> list[ClassSection]:
    alike = Counter(_section(row, term_dates).model_dump_json() for row in rows)
    sections = [ClassSection.model_validate_json(text).model_copy(update={"count": count}) for text, count in alike.items()]

    def order(section: ClassSection) -> tuple:
        first = section.meetings[0] if section.meetings else None
        return (PLACES.index(section.place), section.campus, first is None,
                (WEEKDAYS.index(first.days[0]), first.begin) if first else (0, ""), section.title or "", section.mode)

    return sorted(sections, key=order)


def build_schedule(folders: Iterable[Path], current: str) -> ClassSchedule:
    """`folders`: one complete folder per term code. `current`: the code of the term whose classes are listed; every
    other folder of the same season and year adds to it, earlier ones give the past terms, later ones are refused.
    中文：`folders` 每个学期代码一个、都抓完整的。`current` 是要列出班的那个学期；同一季同一年的别的代码并进来，更早的只记
    在哪儿开过，更晚的不收。"""
    terms: dict[str, tuple[TermRef, list[dict[str, Any]], date]] = {}
    for folder in folders:
        done = json.loads((folder / DONE).read_text(encoding="utf-8"))
        rows = read_term(folder)
        if len(rows) != done["classes"] or rows[0]["term"] != done["term"] or done["term"] in terms:
            raise ValueError(f"Term folder {folder.name} does not match its own record")
        terms[done["term"]] = term_ref(rows[0]["termDesc"]), rows, date.fromisoformat(done["read_on"])
    if current not in terms:
        raise ValueError(f"Term {current} is not among the folders")
    now = terms[current][0]
    if any(ref.order() > now.order() for ref, _, _ in terms.values()):
        raise ValueError("A folder holds a term after the current one")
    now_rows = [row for ref, rows, _ in terms.values() if ref == now for row in rows]
    # Of the code named only: a summer's first half can have more classes than the full summer and would end it in June.
    # 中文：只看写明的那个代码：暑期前半段的班可能比整个暑期的还多，混在一起学期就成了六月结束。
    spans = Counter(span for row in terms[current][1] for span in map(_dates, _times(row)) if span[0] < span[1])
    if not spans:
        raise ValueError(f"Term {current} has no class with dates")
    # A tie goes to the pair that starts first, then to the one that ends last, in whatever order the pages list them.
    # 中文：一样多就取开始得早的，再取结束得晚的，跟页面里谁先出现无关。
    (start, end), peak = max(spans.items(), key=lambda item: (item[1], -item[0][0].toordinal(), item[0][1]))
    # Undergraduate classes often end a week or so before graduate ones, both by the thousand: neither is a short class,
    # and the term is over only after the later end. In 21 saved terms such a second end had at least 19% as many class
    # times as the first; any other end within two weeks had 6% at most.
    # 中文：本科的班常比研究生的早结束一周左右，两边都有几千个：都算上满一学期，学期到晚的那天才结束。存着的 21 个学期
    # 代码里，第二个正常结束日的上课时间条数至少是第一个的 19%，两周以内别的结束日最多 6%。
    term_dates = {(first, last) for (first, last), count in spans.items()
                  if first == start and abs(last - end) <= 2 * _WEEK and count * 10 >= peak}

    this_term: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in now_rows:
        this_term[canonical_course_code(row["subjectCourse"])].append(row)
    past_refs = {ref.order(): ref for ref, _, _ in terms.values() if ref != now}
    past: dict[str, dict[tuple[int, int], list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for ref, rows, _ in terms.values():
        for row in rows if ref != now else ():
            past[canonical_course_code(row["subjectCourse"])][ref.order()].append(row)
    courses = {}
    for code in sorted({*this_term, *past}):
        rows, earlier = this_term.get(code, []), past.get(code, {})
        listed = [row for row in rows if _place(row) != "arranged"]
        latest = rows or earlier[max(earlier)]
        courses[code] = CourseClasses(
            title=_common(_clean(row["courseTitle"]) for row in latest), credits=_common(_credits(row) for row in latest),
            sections=_sections(listed, term_dates), arranged=len(rows) - len(listed),
            past=[PastTerm(**past_refs[order].model_dump(), places=[place for place in PLACES if place in places])
                  for order in sorted(earlier, reverse=True) for places in [{_place(row) for row in earlier[order]}]])
    return ClassSchedule(
        format=1, source_url=SOURCE_URL, checked_on=min(day for ref, _, day in terms.values() if ref == now),
        term=ClassTerm(**now.model_dump(), code=current, starts_on=start, ends_on=max(last for _, last in term_dates)),
        past_terms=[past_refs[order] for order in sorted(past_refs, reverse=True)], term_codes=sorted(terms),
        courses=courses)
