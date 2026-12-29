"""The class schedule from the public pages to the file the API reads: scrapers/class_schedule.py,
scripts/class_schedule.py and rag/class_schedule.py's reader. Every page here is made up; nothing reaches the network.

中文：课表从公开页到接口读的文件：抓取、整理、命令行和读文件。这里的页都是编的，不连网。"""

from __future__ import annotations

import functools
import gzip
import json
import os
import threading
import time
from collections.abc import Callable
from datetime import date
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
import structlog
from structlog.testing import capture_logs

from rag import class_schedule as reading
from rag.class_schedule import ClassScheduleReader
from schemas.class_schedule import ClassSchedule, ClassSection
from schemas.course import canonical_course_code
from scrapers import _base
from scrapers import class_schedule as scraper
from scrapers.class_schedule import DONE, PAGE_SIZE, build_schedule, fetch_term, term_ref
from scripts import class_schedule as script

NAMES = {"202730": "Spring 2027 Semester", "202735": "Spring 2027 CPS Quarter", "202750": "Summer 2027 Semester",
         "202740": "Summer 1 2027 Semester", "202725": "Winter 2027 CPS Quarter", "202710": "Fall 2026 Semester",
         "202650": "Summer 2026 Semester", "202630": "Spring 2026 Semester", "202635": "Spring 2026 CPS Quarter"}
TERM = ("01/13/2027", "05/02/2027")
DAYS = dict(zip("MTWRFSU", ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"), strict=True))
READ_ON = date(2026, 12, 20)


def meets(days: str = "", begin: str | None = None, end: str | None = None, first: str = TERM[0],
          last: str = TERM[1]) -> dict:
    return {"meetingTime": {"startDate": first, "endDate": last, "beginTime": begin, "endTime": end,
                            **{field: day in days for day, field in DAYS.items()}}}


def one_day(day: str, on: str, begin: str = "0900", end: str = "1700") -> dict:
    return meets(day, begin, end, on, on)


def row(code: str = "CS5800", *meetings: dict, term: str = "202730", crn: str = "", **fields) -> dict:
    """One class as the pages give it. 中文：原始页里的一个班。"""
    return {"term": term, "termDesc": NAMES[term], "courseReferenceNumber": crn, "subjectCourse": code,
            "courseTitle": "Algorithms", "campusDescription": "Boston", "scheduleTypeDescription": "Lecture",
            "instructionalMethod": "TR", "creditHourLow": 4, "creditHourHigh": None,
            "meetingsFaculty": list(meetings) or [meets("MR", "1145", "1325")], **fields}


def numbered(rows: list[dict]) -> list[dict]:
    return [{**item, "courseReferenceNumber": item["courseReferenceNumber"] or str(10_000 + number)}
            for number, item in enumerate(rows)]


def save(folder: Path, rows: list[dict], *, total: int | None = None, size: int = PAGE_SIZE, done: bool | dict = True,
         read_on: date = READ_ON) -> Path:
    """A saved term, as fetch_term leaves it. 中文：和 fetch_term 存下来的一样。"""
    folder.mkdir(parents=True, exist_ok=True)
    rows = numbered(rows)
    for offset in range(0, len(rows), size):
        body = {"success": True, "totalCount": len(rows) if total is None else total,
                "data": rows[offset:offset + size]}
        (folder / f"{offset:05d}.json.gz").write_bytes(gzip.compress(json.dumps(body).encode()))
    if done:
        record = {"term": rows[0]["term"], "name": rows[0]["termDesc"], "classes": len(rows),
                  "read_on": read_on.isoformat()}
        (folder / DONE).write_text(json.dumps({**record, **(done if isinstance(done, dict) else {})}), encoding="utf-8")
    return folder


def built(tmp_path: Path, rows: list[dict], current: str = "202730") -> ClassSchedule:
    """`rows` filed by their own term codes, then built. 中文：按各自的学期代码存好，再整理。"""
    folders = [save(tmp_path / term, [item for item in rows if item["term"] == term])
               for term in dict.fromkeys(item["term"] for item in rows)]
    return build_schedule(folders, current)


# === Fetching. 中文：抓取。 ===


class Site:
    """The registration system: a term is chosen first, then pages are read. 中文：选课系统的替身：先选学期，再读页。"""

    def __init__(self, count: int, change: Callable[[int, dict], object] = lambda offset, body: body) -> None:
        self.rows = numbered([row() for _ in range(count)])
        self.change = change
        self.requests: list[httpx.Request] = []
        self.term = ""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("/term/search"):
            assert request.method == "POST"
            [self.term] = parse_qs(request.content.decode())["term"]
            return httpx.Response(200, json={"fwdURL": "/x"})
        params = request.url.params
        assert params["txt_term"] == self.term and params["pageMaxSize"] == str(PAGE_SIZE)
        offset = int(params["pageOffset"])
        body = {"success": True, "totalCount": len(self.rows), "data": [
            {**item, "term": self.term, "termDesc": NAMES[self.term]} for item in self.rows[offset:offset + PAGE_SIZE]]}
        return httpx.Response(200, json=self.change(offset, body))

    def offsets(self) -> list[int]:
        return [int(request.url.params["pageOffset"]) for request in self.requests if request.method == "GET"]

    def fetch(self, folder: Path, **options) -> int:
        options.setdefault("sleep", lambda seconds: None)
        with httpx.Client(transport=httpx.MockTransport(self)) as client:
            return fetch_term("202730", folder, client=client, today=READ_ON, **options)


def test_every_page_is_saved_with_a_pause_between_requests_and_never_asked_for_again(tmp_path):
    site, slept = Site(1100), []
    assert site.fetch(tmp_path, sleep=slept.append) == 4
    assert site.offsets() == [0, 500, 1000] and slept == [scraper.PAUSE_SECONDS] * 3 and scraper.PAUSE_SECONDS >= 1
    assert json.loads((tmp_path / DONE).read_text(encoding="utf-8")) == {
        "term": "202730", "name": "Spring 2027 Semester", "classes": 1100, "read_on": "2026-12-20"}
    assert len(scraper.read_term(tmp_path)) == 1100
    assert site.fetch(tmp_path) == 0 and len(site.requests) == 4


def test_shorter_pages_than_asked_for_leave_no_gap(tmp_path):
    site = Site(1100, lambda offset, body: {**body, "data": body["data"][:300]})
    assert site.fetch(tmp_path) == 5 and site.offsets() == [0, 300, 600, 900]
    assert scraper.read_term(tmp_path) == site.rows


def test_a_run_that_stopped_starts_over(tmp_path):
    """Between the two runs one class went and another came: the total is the same and no number is there twice, so the
    old page next to the new ones would pass every check. 中文：两次之间删了一个班、加了一个班：总数一样、班号也不重复，
    旧页和新页拼在一起什么都查不出来。"""
    site = Site(1100)
    with pytest.raises(RuntimeError, match="Stopped after 2 requests"):
        site.fetch(tmp_path, max_requests=2)
    assert site.offsets() == [0] and not (tmp_path / DONE).exists()
    site.requests.clear()
    site.rows = [*site.rows[1:], row(crn="99999")]
    assert site.fetch(tmp_path) == 4 and site.offsets() == [0, 500, 1000]
    assert scraper.read_term(tmp_path) == site.rows and (tmp_path / DONE).exists()


@pytest.mark.parametrize("answer", [
    {"success": False, "totalCount": 0, "data": None}, {"success": True, "totalCount": 0, "data": None},
    {"success": False, "totalCount": 600, "data": [row(crn="1")]}, {"totalCount": 0},
])
def test_an_answer_that_is_not_a_class_list_is_not_saved(answer, tmp_path):
    site = Site(600, lambda offset, body: answer if offset else body)
    with pytest.raises(ValueError, match="No class list for term 202730 from row 500"):
        site.fetch(tmp_path)
    assert [path.name for path in tmp_path.iterdir()] == ["00000.json.gz"]  # The good page stays. 中文：好的那页留着。


@pytest.mark.parametrize("change", [
    pytest.param(lambda offset, body: {**body, "totalCount": 600 + bool(offset)}, id="a class was added meanwhile"),
    pytest.param(lambda offset, body: {**body, "totalCount": 600 + (not offset)}, id="a class was dropped meanwhile"),
    pytest.param(lambda offset, body: {**body, "data": body["data"][:-1]} if offset else body, id="one short"),
    pytest.param(lambda offset, body: {**body, "data": [*body["data"][:-1], row(crn="10000")]} if offset else body,
                 id="one number twice"),
    pytest.param(lambda offset, body: {**body, "data": []}, id="nothing at all"),
])
def test_pages_that_do_not_add_up_are_not_done_and_the_next_run_starts_over(change, tmp_path):
    site = Site(600, change)
    with pytest.raises(ValueError, match="fetch it again"):
        site.fetch(tmp_path)
    assert not (tmp_path / DONE).exists()
    # The same day, the schedule at rest: kept pages would fail for ever. 中文：同一天重跑；旧页留着就永远对不上。
    site.change = lambda offset, body: body
    site.requests.clear()
    assert site.fetch(tmp_path) == 3 and site.offsets() == [0, 500]
    assert (tmp_path / DONE).exists()


def test_the_headers_name_neither_the_project_nor_anyone(tmp_path, monkeypatch):
    site = Site(3)
    monkeypatch.setattr(_base.httpx, "Client", functools.partial(httpx.Client, transport=httpx.MockTransport(site)))
    assert fetch_term("202730", tmp_path, sleep=lambda seconds: None) == 2
    for request in site.requests:
        sent = " ".join(f"{name}: {value}" for name, value in request.headers.items()).lower()
        assert "user-agent: class-schedule-reader/1.0" in sent
        assert not [word for word in ("compass", "github", "@", "http://", "https://", "academic") if word in sent]


@pytest.mark.parametrize("term", ["20273", "2027300", "192730", "../2027", ""])
def test_a_term_that_is_not_a_code_sends_nothing(term, tmp_path):
    with pytest.raises(ValueError, match="six digits"):
        fetch_term(term, tmp_path / "x", client=None)
    assert not (tmp_path / "x").exists()


# === Building. 中文：整理。 ===


@pytest.mark.parametrize(("name", "season", "year"), [
    ("Summer 2 2025 Semester", "summer", 2025), ("Summer 2025 CPS Quarter", "summer", 2025),
    ("Winter 2026 CPS Quarter", "winter", 2026), ("Fall 2026 Law Semester", "fall", 2026),
])
def test_a_term_name_is_its_season_and_year(name, season, year):
    assert term_ref(name).model_dump() == {"season": season, "year": year}


@pytest.mark.parametrize("name", ["", "2027", "Spring", "Autumn 2026"])
def test_a_name_that_is_no_term_is_refused(name):
    with pytest.raises(ValueError, match="Not a term name"):
        term_ref(name)


def test_the_codes_of_one_season_are_one_term_and_earlier_terms_say_only_where(tmp_path):
    schedule = built(tmp_path, [
        row(), row(term="202735", campusDescription="Online", instructionalMethod="OL"),
        row(term="202650", campusDescription="Online"), row(term="202710", campusDescription="Seattle, WA"),
        row(term="202630"), row(term="202635", campusDescription="Online"),
        row(term="202710"), row("CS5800", meets(), term="202725", scheduleTypeDescription="Individual Instruction"),
        row("CS5010", term="202710", courseTitle="Design", creditHourLow=3),
    ])
    assert schedule.term.name == "Spring 2027" and schedule.term.code == "202730"
    assert schedule.term_codes == ["202630", "202635", "202650", "202710", "202725", "202730", "202735"]
    assert [term.name for term in schedule.past_terms] == ["Winter 2027", "Fall 2026", "Summer 2026", "Spring 2026"]
    course = schedule.courses["CS 5800"]
    assert [section.campus for section in course.sections] == ["Boston", "Online"]
    # Nearest first; places in the fixed order whatever the rows' order. 中文：从近到远；地点按固定顺序，和班的先后无关。
    assert [(term.name, term.places) for term in course.past] == [
        ("Winter 2027", ["arranged"]), ("Fall 2026", ["boston", "elsewhere"]), ("Summer 2026", ["online"]),
        ("Spring 2026", ["boston", "online"])]
    gone = schedule.courses["CS 5010"]
    assert (gone.title, gone.credits, gone.sections, gone.arranged) == ("Design", 3, [], 0)


def test_a_course_goes_by_what_it_was_called_last(tmp_path):
    found = built(tmp_path, [
        row(courseTitle="Now"), row(term="202710", courseTitle="Then", creditHourLow=3),
        row("CS5010", term="202710", courseTitle="Then"), row("CS5010", term="202650", courseTitle="Before", creditHourLow=3),
    ]).courses
    assert [(found[code].title, found[code].credits) for code in ("CS 5800", "CS 5010")] == [("Now", 4), ("Then", 4)]


def test_the_day_it_was_read_is_the_oldest_of_the_terms_codes(tmp_path):
    folders = [save(tmp_path / "a", [row()], read_on=date(2026, 12, 20)),
               save(tmp_path / "b", [row(term="202735")], read_on=date(2026, 12, 18)),
               save(tmp_path / "c", [row(term="202710")], read_on=date(2026, 9, 1))]
    assert build_schedule(folders, "202730").checked_on == date(2026, 12, 18)


@pytest.mark.parametrize(("rows", "current", "message"), [
    ([row(), row(term="202750")], "202730", "after the current one"),
    ([row(term="202710")], "202730", "not among the folders"),
    ([row("CS58")], "202730", "Invalid course code"),
    ([row("CS5800", {"meetingTime": None})], "202730", "no class with dates"),
])
def test_terms_that_make_no_schedule_are_refused(rows, current, message, tmp_path):
    with pytest.raises(ValueError, match=message):
        built(tmp_path, rows, current)


@pytest.mark.parametrize(("options", "message"), [
    ({"done": {"classes": 3}}, "own record"), ({"done": {"term": "202710"}}, "own record"),
    ({"total": 3}, "incomplete or changed"),
])
def test_a_folder_that_does_not_match_its_record_is_refused(options, message, tmp_path):
    with pytest.raises(ValueError, match=message):
        build_schedule([save(tmp_path / "a", [row(), row()], **options)], "202730")


def test_the_same_term_twice_or_two_terms_in_one_folder_is_refused(tmp_path):
    one, two = save(tmp_path / "a", [row()]), save(tmp_path / "b", [row()])
    with pytest.raises(ValueError, match="own record"):
        build_schedule([one, two], "202730")
    with pytest.raises(ValueError, match="incomplete or changed"):
        build_schedule([save(tmp_path / "c", [row(), row(term="202710")])], "202730")


SATURDAYS = ("01/16/2027", "01/30/2027", "02/13/2027", "02/27/2027", "03/13/2027", "03/27/2027", "04/10/2027",
             "04/24/2027")
WEEKLY = {"days": "MR", "begin": "11:45", "end": "13:25", "dates": None}


@pytest.mark.parametrize(("meetings", "expected", "dates"), [
    pytest.param([meets("MR", "1145", "1325")], [WEEKLY], None, id="weekly, all term"),
    pytest.param([meets("W", "1305", "1355")],
                 [{"days": "W", "begin": "13:05", "end": "13:55", "dates": None}], None,
                 id="a recitation starts and ends in the same hour"),
    pytest.param([one_day("S", day) for day in SATURDAYS],
                 [{"days": "S", "begin": "09:00", "end": "17:00", "dates": 8}], ("2027-01-16", "2027-04-24"),
                 id="eight single days are one meeting"),
    pytest.param([one_day("S", "03/06/2027"), one_day("U", "03/07/2027")],
                 [{"days": "S", "begin": "09:00", "end": "17:00", "dates": 1},
                  {"days": "U", "begin": "09:00", "end": "17:00", "dates": 1}], ("2027-03-06", "2027-03-07"),
                 id="one weekend is not the whole term"),
    pytest.param([meets("R", "1800", "2100"), meets("T", "0950", "1130")],
                 [{"days": "T", "begin": "09:50", "end": "11:30", "dates": None},
                  {"days": "R", "begin": "18:00", "end": "21:00", "dates": None}], None, id="two times a week"),
    pytest.param([meets("MR", "1145", "1325"), one_day("F", "04/30/2027", "0800", "1000")],
                 [WEEKLY, {"days": "F", "begin": "08:00", "end": "10:00", "dates": 1}], None,
                 id="weekly and one exam day"),
    pytest.param([meets("MR", "1145", "1325", "01/13/2027", "02/26/2027"),
                  meets("MR", "1145", "1325", "03/08/2027", "05/02/2027")], [WEEKLY], None, id="split by the break"),
    pytest.param([meets("MR", "1145", "1325", "01/13/2027", "03/02/2027")], [WEEKLY], ("2027-01-13", "2027-03-02"),
                 id="first half"),
    pytest.param([meets(days, "0900", "1700", first, last) for days in ("F", "SU") for first, last in (
                     ("01/22/2027", "01/24/2027"), ("02/05/2027", "02/07/2027"))],
                 [{"days": "F", "begin": "09:00", "end": "17:00", "dates": 2},
                  {"days": "SU", "begin": "09:00", "end": "17:00", "dates": 4}], ("2027-01-22", "2027-02-07"),
                 id="two weekends a fortnight apart are not three"),
    pytest.param([meets("SU", "0900", "1700", "01/16/2027", "01/17/2027"),
                  meets("T", "0900", "1100", "01/19/2027", "04/27/2027")],
                 [{"days": "T", "begin": "09:00", "end": "11:00", "dates": None},
                  {"days": "SU", "begin": "09:00", "end": "17:00", "dates": 2}], ("2027-01-16", "2027-04-27"),
                 id="a weekend before the weekly classes"),
    pytest.param([meets("MR", "1145", "1325", "01/13/2027", "03/02/2027"),
                  one_day("F", "04/30/2027", "0800", "1000")],
                 [WEEKLY, {"days": "F", "begin": "08:00", "end": "10:00", "dates": 1}], ("2027-01-13", "2027-03-02"),
                 id="first half and a later exam"),
    pytest.param([meets("MTWRF", "0900", "1700", "01/18/2027", "01/24/2027")],
                 [{"days": "MTWRF", "begin": "09:00", "end": "17:00", "dates": 5}], ("2027-01-18", "2027-01-24"),
                 id="one whole week"),
    pytest.param([meets("F", "1600", "1800", "01/22/2027", "01/24/2027"),
                  meets("F", "1630", "1830", "02/05/2027", "02/07/2027")],
                 [{"days": "F", "begin": "16:00", "end": "18:00", "dates": 1},
                  {"days": "F", "begin": "16:30", "end": "18:30", "dates": 1}], ("2027-01-22", "2027-02-07"),
                 id="two weekends at different hours"),
    pytest.param([meets("F", "1600", "1800", "01/22/2027", "01/24/2027")] * 2
                 + [one_day("F", day, "1600", "1800") for day in ("02/05/2027", "02/05/2027")],
                 [{"days": "F", "begin": "16:00", "end": "18:00", "dates": 2}], ("2027-01-22", "2027-02-05"),
                 id="the same days listed twice"),
    pytest.param([meets("MR", "1145", "1325"), meets("W", "1145", "1325", "01/13/2027", "01/13/2027"),
                  meets("F", "1145", "1325", "01/13/2027", "01/15/2027")],
                 [WEEKLY, {"days": "W", "begin": "11:45", "end": "13:25", "dates": 1},
                  {"days": "F", "begin": "11:45", "end": "13:25", "dates": 1}], None, id="another day in the first week"),
    pytest.param([meets("M", "0900", "1000", "01/20/2027", "01/22/2027")],
                 [{"days": "M", "begin": "09:00", "end": "10:00", "dates": None}], ("2027-01-20", "2027-01-22"),
                 id="days that never come"),
    pytest.param([meets("MR", "1145", "1325"), one_day("M", "03/01/2027", "1145", "1325"),
                  one_day("M", "03/08/2027", "1145", "1325")],
                 [{"days": "M", "begin": "11:45", "end": "13:25", "dates": 2}, WEEKLY], None, id="makeup days apart"),
    pytest.param([meets("MR", "1145", "1325"), meets("MR", "1145", "1325", "03/01/2027", "03/01/2027")], [WEEKLY], None,
                 id="weekly, one day listed again"),
    pytest.param([meets("", None, None)], [], None, id="online, no set time"),
    pytest.param([meets("M", None, None)], [], None, id="a day without a time"),
    pytest.param([meets("M", "1300", None)], [], None, id="no end"),
    pytest.param([meets("", "1300", "1500")], [], None, id="a time without a day"),
    pytest.param([meets("M", "0000", "0000")], [], None, id="ends when it starts"),
    pytest.param([{"meetingTime": None}], [], None, id="no meeting at all"),
])
def test_what_a_class_says_about_its_times(meetings, expected, dates, tmp_path):
    # Two plain classes set the term's dates. 中文：两个普通的班定出学期的起止。
    schedule = built(tmp_path, [row("CS5010"), row("CS5010"), row("CS5800", *meetings)])
    assert [str(schedule.term.starts_on), str(schedule.term.ends_on)] == ["2027-01-13", "2027-05-02"]
    [section] = schedule.courses["CS 5800"].sections
    assert [meeting.model_dump() for meeting in section.meetings] == expected
    assert (section.starts_on, section.ends_on) == ((None, None) if dates is None
                                                    else tuple(map(date.fromisoformat, dates)))


def test_single_days_never_become_the_terms_dates(tmp_path):
    exam = one_day("F", "04/30/2027", "0800", "1000")
    schedule = built(tmp_path, [row("CS5010"), *[row("CS5800", exam) for _ in range(3)]])
    assert (schedule.term.starts_on, schedule.term.ends_on) == (date(2027, 1, 13), date(2027, 5, 2))


def test_a_terms_dates_are_those_of_most_classes_whichever_is_listed_first(tmp_path):
    half = meets("MR", "1145", "1325", "01/13/2027", "03/02/2027")
    schedule = built(tmp_path, [row("CS5010", half), row(), row()])
    assert (schedule.term.starts_on, schedule.term.ends_on) == (date(2027, 1, 13), date(2027, 5, 2))


def test_a_terms_dates_are_those_of_the_code_named_not_of_a_busier_half(tmp_path):
    """Named by the full summer, the term ends in August however many classes end in June: until then the site must not
    call it over. 中文：以整个暑期的代码为准，就算六月结束的班更多，学期也到八月才结束，之前页面不能说已经结束。"""
    full, half = (meets("MW", "0950", "1130", "05/05/2027", last) for last in ("08/20/2027", "06/25/2027"))
    schedule = built(tmp_path, [row("CS5010", full, term="202750"),
                                *[row("CS5800", half, term="202740") for _ in range(3)]], "202750")
    assert (schedule.term.starts_on, schedule.term.ends_on) == (date(2027, 5, 5), date(2027, 8, 20))
    [section] = schedule.courses["CS 5800"].sections
    assert (section.starts_on, section.ends_on, section.count) == (date(2027, 5, 5), date(2027, 6, 25), 3)


EARLY = row("CS5010", meets(last="04/25/2027"))
LATE = row("CS5800", meets())


@pytest.mark.parametrize(("groups", "last"), [
    pytest.param([(3, EARLY, None), (2, LATE, None)], "2027-05-02", id="more early"),
    pytest.param([(2, EARLY, None), (3, LATE, None)], "2027-05-02", id="more late"),
    pytest.param([(2, EARLY, None), (2, LATE, None)], "2027-05-02", id="tie"),
    pytest.param([(2, LATE, None), (2, EARLY, None)], "2027-05-02", id="tie reversed"),
    pytest.param([(2, EARLY, None), (2, LATE, None), (1, row("CS5100", meets(last="05/16/2027")), None)],
                 "2027-05-16", id="tie and a third end"),
    pytest.param([(20, EARLY, None), (2, LATE, None), (3, row("CS5100", meets(last="05/09/2027")), None)],
                 "2027-05-09", id="three ends"),
    pytest.param([(20, EARLY, None), (2, LATE, None)], "2027-05-02", id="one tenth"),
    pytest.param([(20, EARLY, None), (1, LATE, ("2027-01-13", "2027-05-02"))], "2027-04-25", id="one short"),
    pytest.param([(11, LATE, None), (1, EARLY, ("2027-01-13", "2027-04-25"))], "2027-05-02", id="no rounding"),
    pytest.param([(3, LATE, None), (2, row("CS5010", meets(last="04/18/2027")), None)], "2027-05-02", id="14 early"),
    pytest.param([(3, LATE, None), (2, row("CS5010", meets(last="04/17/2027")), ("2027-01-13", "2027-04-17"))],
                 "2027-05-02", id="15 early"),
    pytest.param([(3, LATE, None), (2, row("CS5010", meets(last="05/16/2027")), None)], "2027-05-16", id="14 late"),
    pytest.param([(3, LATE, None), (2, row("CS5010", meets(last="05/17/2027")), ("2027-01-13", "2027-05-17"))],
                 "2027-05-02", id="15 late"),
    pytest.param([(2, LATE, None), (2, row("CS5010", meets(first="03/15/2027")), ("2027-03-15", "2027-05-02"))],
                 "2027-05-02", id="different start"),
    pytest.param([(2, row("CS5010", meets(first="03/15/2027")), ("2027-03-15", "2027-05-02")), (2, LATE, None)],
                 "2027-05-02", id="different start reversed"),
    pytest.param([(5, LATE, None), (3, row("CS5010", meets(last="03/07/2027")), ("2027-01-13", "2027-03-07"))],
                 "2027-05-02", id="56 early"),
    pytest.param([(9, EARLY, None), (1, row("CS5800", meets("M", "0900", "1000", last="04/25/2027"),
                                           meets("W", "0900", "1000")), None)], "2027-05-02", id="two weekly times"),
    pytest.param([(20, EARLY, None), (2, LATE, None),
                  (1, row("CS5100", meets(last="04/30/2027"), one_day("F", "05/07/2027")),
                   ("2027-01-13", "2027-04-30"))],
                 "2027-05-02", id="rare end between two normal ends"),
    pytest.param([(3, EARLY, None), (2, row("CS5800", meets(), term="202735"), ("2027-01-13", "2027-05-02"))],
                 "2027-04-25", id="another term code"),
])
def test_which_classes_run_all_term(groups, last, tmp_path):
    schedule = built(tmp_path, [item for count, item, _ in groups for _ in range(count)])
    assert (schedule.term.starts_on, schedule.term.ends_on) == (date(2027, 1, 13), date.fromisoformat(last))
    for count, item, own in groups:
        [section] = schedule.courses[canonical_course_code(item["subjectCourse"])].sections
        assert section.count == count
        expected = (None, None) if own is None else tuple(map(date.fromisoformat, own))
        assert (section.starts_on, section.ends_on) == expected


def test_the_term_is_over_only_after_the_later_end(tmp_path):
    schedule = built(tmp_path, [EARLY, EARLY, LATE])
    days = (date(2027, 4, 26), date(2027, 5, 2), date(2027, 5, 3))
    assert [reading.schedule_info(schedule, today=day).ended for day in days] == [False, False, True]


def test_a_term_with_one_end_keeps_the_same_json(tmp_path):
    schedule = built(tmp_path, [row(), row(), row("CS5010", meets(first="03/15/2027"))])
    assert sha256(schedule.model_dump_json().encode()).hexdigest() == (
        "a4a8cd43c348efb6f57079b167437a4b9733ea43a96194e6a2b283abb1004cd3")


@pytest.mark.parametrize(("fields", "campus", "without_time"), [
    ({}, "Boston", "boston"), ({"campusDescription": "Boston - Broad Street"}, "Boston", "boston"),
    ({"campusDescription": "Online"}, "Online", "online"),
    ({"campusDescription": "Seattle, WA"}, "Seattle, WA", "elsewhere"),
    ({"campusDescription": "No campus, no room needed"}, "Not stated", "arranged"),
    ({"campusDescription": None}, "Not stated", "arranged"), ({"campusDescription": ""}, "Not stated", "arranged"),
    ({"scheduleTypeDescription": "Individual Instruction"}, "Boston", "arranged"),
    ({"scheduleTypeDescription": "COOP Placement"}, "Boston", "arranged"),
    ({"scheduleTypeDescription": "Individual Instruction", "campusDescription": "Online"}, "Online", "arranged"),
])
def test_where_a_class_is(fields, campus, without_time, tmp_path):
    """With a set time it is a class like any other, a practicum too; without one a thesis, a co-op or a class without a
    campus is arranged one by one. Past terms go by the same rule.
    中文：有固定时间就是普通班，实习课也一样；没有时间的论文、co-op、没写校区的，才是单独安排。以前的学期也照这条。"""
    # One line without a time beside the one that has it changes nothing. 中文：另有一行没写时间，也还是有固定时间。
    timed, untimed = (built(tmp_path / name, [row("CS5010"), row("CS5800", *meetings, **fields),
                                              row("CS5800", *meetings, term="202710", **fields)]).courses["CS 5800"]
                      for name, meetings in (("timed", (meets(), meets("T", "1800", "2120"))), ("untimed", (meets(),))))
    assert [section.campus for section in timed.sections] == [campus] and timed.arranged == 0
    assert timed.past[0].places == [timed.sections[0].place] and untimed.past[0].places == [without_time]
    assert ([section.place for section in untimed.sections], untimed.arranged) == (
        ([], 1) if without_time == "arranged" else ([without_time], 0))


@pytest.mark.parametrize(("method", "mode"), [
    ("TR", "in_person"), ("HY", "hybrid"), ("OL", "online"), ("VS", "online"), ("LC", "live_cast"), ("ZZ", "other"),
    (None, "other"),
])
def test_how_a_class_is_taught(method, mode, tmp_path):
    assert built(tmp_path, [row(instructionalMethod=method)]).courses["CS 5800"].sections[0].mode == mode


@pytest.mark.parametrize(("titles", "course", "sections"), [
    (["Master&rsquo;s  Project &amp; Lab "], "Master’s Project & Lab", ["Master’s Project & Lab"]),
    (["Topics: Vision", "Topics: Robots"], None, ["Topics: Robots", "Topics: Vision"]),
    (["Algorithms", "Algorithms", "Honors Algorithms"], "Algorithms", ["Algorithms", "Honors Algorithms"]),
    ([None], None, [None]), (["  "], None, [None]), (["Algorithms", None], None, [None, "Algorithms"]),
])
def test_what_a_course_and_its_classes_are_called(titles, course, sections, tmp_path):
    result = built(tmp_path, [row(courseTitle=title) for title in titles]).courses["CS 5800"]
    assert result.title == course and [section.title for section in result.sections] == sections


@pytest.mark.parametrize(("hours", "credits"), [
    ([(4, None)], 4), ([(0, None)], 0), ([(1.5, None)], 1.5), ([(1, 4)], None), ([(None, None)], None),
    ([(4, None), (3, None)], None),
    ([(4, None), (4, None), (1, 4)], 4),
])
def test_a_courses_credits_only_when_they_are_fixed(hours, credits, tmp_path):
    rows = [row(creditHourLow=low, creditHourHigh=high) for low, high in hours]
    assert built(tmp_path, rows).courses["CS 5800"].credits == credits


def test_classes_alike_are_counted_and_the_rest_are_in_a_fixed_order(tmp_path):
    alone = row("CS5800", meets(), scheduleTypeDescription="Individual Instruction")
    rows = [row(campusDescription="Seattle, WA"), row(campusDescription="Online", instructionalMethod="OL"), alone,
            row("CS5800", meets()), row("CS5800", meets("T", "0800", "0940")), row(), row(), row(), alone]
    course = built(tmp_path, rows).courses["CS 5800"]
    sections = course.sections
    assert course.arranged == 2
    assert [(item.campus, item.meetings[0].days if item.meetings else "", item.count) for item in sections] == [
        ("Boston", "MR", 3), ("Boston", "T", 1), ("Boston", "", 1), ("Online", "MR", 1), ("Seattle, WA", "MR", 1)]
    assert built(tmp_path / "again", rows[::-1]).courses["CS 5800"].sections == sections


# === The command. 中文：命令行。 ===


@pytest.fixture()
def logs_back(monkeypatch):
    # cli() sends the process's structlog to stderr. A logger that an earlier test has used keeps the settings of that
    # moment, so both modules get an unused one. 中文：cli() 会把这个进程的 structlog 改到标准错误，测完还原。前面的测试
    # 用过的 logger 会一直记着当时的设置，所以给两个模块各换一个没用过的。
    before = structlog.get_config()
    structlog.reset_defaults()
    monkeypatch.setattr(scraper, "logger", structlog.get_logger("scrapers"))
    monkeypatch.setattr(reading, "log", structlog.get_logger("neu_compass.class_schedule"))
    yield
    structlog.configure(**before)


@pytest.fixture()
def command(tmp_path, capsys, logs_back):
    """run(*arguments) -> (exit code, the report or None, stderr); `raw` and `out` as the command gets them.
    中文：跑一次命令行，给出退出码、报告（没有就是 None）、标准错误。"""
    def run(current="202730", *arguments):
        code = script.cli(["build", current, "--raw-dir", str(run.raw), "--out", str(run.out), *arguments])
        printed = capsys.readouterr()
        # Nothing or one whole report. 中文：要么什么都没有，要么一份完整的报告。
        assert (printed.out == "") is (code != 0)
        return code, json.loads(printed.out) if printed.out else None, printed.err

    run.raw, run.out = tmp_path / "raw", tmp_path / "site" / "class_schedule.json"
    run.out.parent.mkdir()
    return run


def courses(count: int, term: str = "202730") -> list[dict]:
    return [row(f"CS{5000 + number}", term=term) for number in range(count)]


def store(command, rows: list[dict], day: str = "2026-12-20", **options) -> Path:
    return save(command.raw / rows[0]["term"] / day, rows, **options)


def test_build_writes_the_file_the_site_reads_and_reports_it(command):
    store(command, [row(), row(), row("CS7990", meets(), scheduleTypeDescription="Individual Instruction")])
    store(command, [row("CS5010", term="202710")], "2026-09-01")
    code, report, _ = command()
    schedule = ClassScheduleReader(command.out).read()
    assert code == 0 and schedule and list(schedule.courses) == ["CS 5010", "CS 5800", "CS 7990"]
    expected = {"term": "Spring 2027", "past_terms": ["Fall 2026"], "courses": 3, "courses_with_classes": 2,
                "classes": 3, "bytes": command.out.stat().st_size}
    assert {key: report[key] for key in expected} == expected
    assert [path.name for path in command.out.parent.iterdir()] == ["class_schedule.json"]


def test_build_takes_the_newest_complete_reading_of_each_term(command):
    store(command, courses(3), "2026-12-18")
    store(command, courses(5), "2026-12-20")
    store(command, courses(9), "2026-12-21", done=False)
    assert command()[1]["courses"] == 5


def test_build_leaves_out_later_terms_already_fetched(command):
    """The summer is published while the spring is still being refreshed; the spring's other code, a higher number, does
    belong. 中文：春季还在更新时夏季课表就公布了，抓过也不能挡住春季；春季的另一个代码数字更大，但要算进来。"""
    store(command, courses(3))
    store(command, [row("CS6000", term="202735")])
    store(command, [row("CS7000", term="202750")])
    code, report, error = command()
    assert (code, report and report["courses"]) == (0, 4), error


def test_the_file_is_replaced_in_one_step(command, monkeypatch):
    store(command, courses(3))
    command()
    before, seen = command.out.read_bytes(), []
    store(command, courses(4), "2026-12-21")
    replace = os.replace

    def watched(source, target):
        # The old file is whole until the new one is. 中文：新的写完整以前，旧的一直是好的。
        seen.append((command.out.read_bytes() == before, len(ClassSchedule.model_validate_json(
            Path(source).read_bytes()).courses), Path(target)))
        replace(source, target)

    monkeypatch.setattr(script.os, "replace", watched)
    assert command()[0] == 0 and seen == [(True, 4, command.out)]

    def refused(source, target):
        raise PermissionError("synthetic")

    monkeypatch.setattr(script.os, "replace", refused)
    after = command.out.read_bytes()
    code, _, error = command()
    assert code == 1 and "PermissionError" in error and command.out.read_bytes() == after
    assert [path.name for path in command.out.parent.iterdir()] == ["class_schedule.json"]


@pytest.mark.parametrize(("old", "count", "arguments", "code"), [
    (10, 9, [], 0), (10, 8, [], 1), (10, 8, ["--allow-fewer"], 0), (10, 30, [], 0), (15, 14, [], 0), (15, 13, [], 1),
])
def test_the_same_term_with_a_tenth_fewer_courses_is_refused(command, old, count, arguments, code):
    store(command, courses(old))
    command()
    before = command.out.read_bytes()
    store(command, courses(count), "2026-12-21")
    result, report, error = command("202730", *arguments)
    assert result == code
    if code:
        assert "--allow-fewer" in error and command.out.read_bytes() == before
    else:
        assert report["courses"] == count


def test_a_file_the_site_would_refuse_is_not_written(command, monkeypatch):
    store(command, courses(3))
    assert command()[0] == 0
    before = command.out.read_bytes()
    store(command, courses(4), "2026-12-21")
    monkeypatch.setattr(reading, "MAX_BYTES", len(before))
    code, _, error = command()
    assert code == 1 and "ValueError" in error and command.out.read_bytes() == before
    assert [path.name for path in command.out.parent.iterdir()] == ["class_schedule.json"]


def test_a_term_never_read_to_its_end_is_refused(command):
    """Skipped without a word, its courses would be said to have run last in an earlier term, or never.
    中文：悄悄跳过的话，那学期开过的课会被说成更早才开过，或者从来没开过。"""
    store(command, courses(3))
    store(command, courses(3, "202710"), "2026-12-20", done=False)
    code, _, error = command()
    assert code == 1 and "Not read to the end: 202710" in error and not command.out.exists()
    store(command, courses(3, "202710"), "2026-12-21")
    assert command()[1]["past_terms"] == ["Fall 2026"]


@pytest.mark.parametrize("current", ["202730", "202750"])
def test_a_file_that_covers_a_term_the_new_one_lacks_is_kept(current, command):
    """As on a machine where only the current term was fetched; also when a new term starts.
    中文：比如换了台机器、只抓了当前学期；换到新学期时也一样。"""
    store(command, courses(3))
    store(command, courses(3, "202710"), "2026-09-01")
    command()
    before = command.out.read_bytes()
    command.raw = command.raw.with_name("another")
    store(command, courses(3))
    store(command, courses(3, "202750"))
    code, _, error = command(current)
    assert code == 1 and "Terms 202710 are missing" in error and command.out.read_bytes() == before
    assert command(current, "--allow-fewer")[0] == 0 and command.out.read_bytes() != before


def test_courses_with_past_classes_only_do_not_hide_a_short_reading(command):
    store(command, courses(10, "202710"), "2026-09-01")
    store(command, courses(10))
    command()
    store(command, courses(2), "2026-12-21")  # Still 10 courses in the file. 中文：文件里仍有 10 门课。
    assert command()[0] == 1


@pytest.mark.parametrize("current", ["202730", "202735"])
def test_more_registrations_for_one_thesis_cannot_mask_lost_spring_courses(command, current):
    store(command, courses(10))
    assert command()[0] == 0
    before = command.out.read_bytes()
    store(command, courses(7), "2026-12-21")
    # Both codes cover spring. Ten registrations now cover eight courses.
    # 中文：两个代码都属于春季，更新后的十个班只有八门课。
    thesis = row("CS7990", meets(), term="202735", scheduleTypeDescription="Individual Instruction")
    store(command, [thesis] * 3)
    assert command(current)[0] == 1
    assert command.out.read_bytes() == before


def test_a_new_term_may_have_fewer_courses(command):
    store(command, courses(10, "202710"), "2026-09-01")
    assert command("202710")[0] == 0
    store(command, courses(2))
    assert command()[1]["courses_with_classes"] == 2


@pytest.mark.parametrize("old", [b"", b"{", b'{"format": 0}', b"\xff\xfe"])
def test_a_broken_old_file_is_replaced(old, command):
    command.out.write_bytes(old)
    store(command, courses(1))
    assert command()[0] == 0 and ClassScheduleReader(command.out).read()


@pytest.mark.parametrize("spoil", [
    lambda command: None,  # The term was never fetched. 中文：这个学期没抓过。
    lambda command: store(command, courses(2), total=3),
    lambda command: store(command, courses(2), done={"classes": 1}),
    lambda command: store(command, [row("CS58")]),
    lambda command: (store(command, courses(2)) / DONE).write_text("{", encoding="utf-8"),
    lambda command: (store(command, courses(2)) / DONE).write_text("{}", encoding="utf-8"),
])
def test_a_build_that_fails_changes_nothing(spoil, command):
    command.out.write_bytes(b"the old file")
    spoil(command)
    code, _, error = command()
    assert code == 1 and error.strip()
    assert [(path.name, path.read_bytes()) for path in command.out.parent.iterdir()] == [
        ("class_schedule.json", b"the old file")]


def test_fetch_reads_every_term_named_and_reads_it_anew_on_another_day(tmp_path):
    """Last week's pages must not pass for a refresh. 中文：更新时不能拿上周抓的充数。"""
    site, terms = Site(3), ["202730", "202710"]
    with httpx.Client(transport=httpx.MockTransport(site)) as client:
        sent = [script.fetch(tmp_path, terms, today=date(2026, 12, day), client=client, sleep=lambda seconds: None)
                for day in (19, 20, 20)]
    assert sent == [{term: 2 for term in terms}] * 2 + [{term: 0 for term in terms}]
    assert sorted(path.parent.relative_to(tmp_path).as_posix() for path in tmp_path.glob("*/*/done.json")) == [
        f"{term}/2026-12-{day}" for term in sorted(terms) for day in (19, 20)]


def test_fetch_prints_its_report_and_nothing_else(tmp_path, capsys, monkeypatch, logs_back):
    site = Site(3)
    monkeypatch.setattr(_base.httpx, "Client", functools.partial(httpx.Client, transport=httpx.MockTransport(site)))
    monkeypatch.setattr(scraper.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(script, "fetch_term", functools.partial(fetch_term, sleep=lambda seconds: None))
    assert script.cli(["fetch", "202730", "--raw-dir", str(tmp_path)]) == 0
    printed = capsys.readouterr()
    assert json.loads(printed.out) == {"202730": 2} and "class_schedule.fetched" in printed.err
    [done] = tmp_path.glob("202730/*/done.json")
    assert done.parent.name == json.loads(done.read_text(encoding="utf-8"))["read_on"]
    site.change = lambda offset, body: {"success": False}
    done.unlink()
    (done.parent / "00000.json.gz").unlink()
    assert script.cli(["fetch", "202730", "--raw-dir", str(tmp_path)]) == 1 and capsys.readouterr().out == ""


# === Reading. 中文：读文件。 ===


def schedule_text(year: int = 2027) -> str:
    return json.dumps({
        "format": 1, "source_url": "https://example.edu/", "checked_on": "2026-12-20", "past_terms": [],
        "term_codes": [f"{year}30"],
        "term": {"season": "spring", "year": year, "code": f"{year}30", "starts_on": f"{year}-01-13",
                 "ends_on": f"{year}-05-02"},
        "courses": {"CS 5800": {"sections": [{"campus": "Boston", "mode": "in_person"}]}}})


def events(entries: list[dict]) -> list[str]:
    return [entry["event"].removeprefix("class_schedule.") for entry in entries]


def test_a_file_that_comes_changes_breaks_and_goes(tmp_path, monkeypatch):
    path = tmp_path / "class_schedule.json"
    reader = ClassScheduleReader(path)
    log = structlog.get_logger("test")  # The module's own may be bound already. 中文：模块自己的可能已经绑定了。
    monkeypatch.setattr(reading, "log", log)
    steps = [  # (what happens, the term read after it, what is logged by three reads). 中文：（发生什么，读到的学期，日志）。
        (lambda: None, None, []),
        (lambda: path.write_text(schedule_text(2027)), 2027, ["loaded"]),
        (lambda: None, 2027, []),  # Not read again. 中文：没变就不重读。
        (lambda: path.write_text("{ half a fi"), 2027, ["unusable"]),
        (lambda: path.write_text(schedule_text(2028)), 2028, ["loaded"]),
        (path.unlink, None, []),
        (lambda: path.write_text('{"format": 2}'), None, ["unusable"]),
        (lambda: path.write_text(schedule_text(2029)), 2029, ["loaded"]),
        (path.unlink, None, []),
        (lambda: path.write_text(schedule_text(2029)), 2029, ["loaded"]),
    ]
    for number, (change, year, logged) in enumerate(steps):
        change()
        with capture_logs() as entries:
            read = [reader.read() for _ in range(3)]
        assert [item and item.term.year for item in read] == [year] * 3, number
        assert events(entries) == logged, number


def test_a_file_repaired_without_a_new_time_or_size_is_read_again(tmp_path):
    """As when only its permissions are put right: the file's own time and size stay. 中文：比如只改对了权限：文件的修改
    时间和大小都不变。"""
    path, good = tmp_path / "class_schedule.json", schedule_text()
    path.write_text("x" * len(good))
    stat, reader = path.stat(), ClassScheduleReader(path)
    assert reader.read() is None
    time.sleep(0.05)
    path.write_text(good)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    after = path.stat()
    assert (after.st_mtime_ns, after.st_size, after.st_ino) == (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    assert reader.read() is not None


def test_a_same_size_replacement_on_a_coarse_clock_shows_the_new_term(tmp_path, monkeypatch):
    from types import SimpleNamespace

    path, fresh = tmp_path / "schedule", tmp_path / "next"
    path.write_text(schedule_text(2027))
    fresh.write_text(schedule_text(2028))
    stat = Path.stat

    def coarse_time(self, *args, **kwargs):
        info = stat(self, *args, **kwargs)
        if self != path:
            return info
        # The clock misses the change, but these are distinct files.
        # 中文：两份文件在时钟同一刻写完，文件编号不同。
        return SimpleNamespace(st_mtime_ns=1, st_ctime_ns=1, st_size=info.st_size,
                               st_ino=info.st_ino)

    monkeypatch.setattr(Path, "stat", coarse_time)
    reader = ClassScheduleReader(path)
    assert reader.read().term.year == 2027
    fresh.replace(path)
    assert reader.read().term.year == 2028


def test_a_path_that_cannot_be_read_or_is_too_big_is_no_schedule(tmp_path, monkeypatch):
    assert ClassScheduleReader(tmp_path).read() is None  # A folder. 中文：是个文件夹。
    path = tmp_path / "file"
    path.write_text(schedule_text())
    assert ClassScheduleReader(path / "below").read() is None
    monkeypatch.setattr(reading, "MAX_BYTES", path.stat().st_size - 1)
    assert ClassScheduleReader(path).read() is None
    monkeypatch.setattr(reading, "MAX_BYTES", path.stat().st_size)
    assert ClassScheduleReader(path).read() is not None


def test_a_file_that_could_not_be_opened_for_a_moment_is_read_the_next_time(tmp_path, monkeypatch):
    path, reader = tmp_path / "class_schedule.json", ClassScheduleReader(tmp_path / "class_schedule.json")
    path.write_text(schedule_text(2027))
    opened, opens = Path.open, []

    def flaky(self, *args, **kwargs):
        opens.append(self)
        if len(opens) in (1, 4):
            raise OSError("synthetic")
        return opened(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", flaky)
    # The unread new file: the old one stays until the next read. 中文：新文件这次没打开，先用旧的，下次再读。
    assert reader.read() is None and reader.read().term.year == 2027
    path.unlink()
    with opened(path, "w") as file:
        file.write(schedule_text(2028))
    opens.append(path)
    assert [reader.read().term.year for _ in range(3)] == [2027, 2028, 2028] and len(opens) == 5


def test_a_file_that_cannot_be_looked_at_for_a_moment_keeps_the_last_one(tmp_path, monkeypatch):
    path = tmp_path / "class_schedule.json"
    path.write_text(schedule_text())
    reader = ClassScheduleReader(path)
    good, stat = reader.read(), Path.stat

    def refused(self, *args, **kwargs):
        if self == path:
            raise PermissionError("synthetic")
        return stat(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", refused)
        assert reader.read() is good is not None
        assert ClassScheduleReader(path).read() is None
    assert reader.read() is good


def test_threads_reading_at_once_parse_the_file_once(tmp_path, monkeypatch):
    path = tmp_path / "class_schedule.json"
    path.write_text(schedule_text())
    reader, start, read, loads = ClassScheduleReader(path), threading.Barrier(8), [], []
    load = reader._load

    def slow_load():
        loads.append(1)
        time.sleep(0.05)
        return load()

    monkeypatch.setattr(reader, "_load", slow_load)

    def work():
        start.wait()
        read.append(reader.read())

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert loads == [1] and len(read) == 8 and read[0] is not None and all(item is read[0] for item in read)


# === What the API says from it. 中文：接口据此给出的内容。 ===


@pytest.mark.parametrize(("today", "ended"), [
    (date(2027, 1, 1), False), (date(2027, 5, 1), False), (date(2027, 5, 2), False), (date(2027, 5, 3), True),
])
def test_a_term_is_over_the_day_after_its_last(today, ended):
    schedule = ClassSchedule.model_validate_json(schedule_text())
    assert reading.schedule_info(schedule, today=today).ended is ended


def test_all_sections_count_and_the_latest_one_sets_the_course_end(tmp_path):
    schedule = built(tmp_path, [
        row("CS5010"),
        row("CS5800", meets("M", "0900", "1030", last="05/31/2027"), term="202735"),
        row("CS5800", meets("W", "1830", "2000", last="06/23/2027"), term="202735"),
        row("CS5800", meets("F", "1830", "2000", last="06/18/2027"), term="202735"),
        row("CS5800", meets(), campusDescription="Online", instructionalMethod="OL"),
    ])
    offer = reading.course_offer(schedule, "CS 5800")
    assert (offer.boston, offer.online) == (3, 1)
    assert [reading.course_schedule(schedule, "CS 5800", None, today=date(2027, 6, day)).ended
            for day in (1, 23, 24)] == [False, False, True]


def test_a_course_is_over_when_its_own_classes_are():
    """The quarter of the School of Professional Studies runs into June, under the same season's name.
    中文：CPS 的春季 quarter 上到六月，名字同样是春季。"""
    schedule = ClassSchedule.model_validate_json(schedule_text())
    plain = schedule.courses["CS 5800"].sections[0]
    quarter = plain.model_copy(update={"starts_on": date(2027, 4, 5), "ends_on": date(2027, 6, 27)})
    ended = lambda day, *sections: reading.course_schedule(schedule.model_copy(update={"courses": {  # noqa: E731
        "CS 5800": schedule.courses["CS 5800"].model_copy(update={"sections": list(sections)})}}),
        "CS 5800", None, today=day).ended
    for both in ((quarter, plain), (plain, quarter)):
        assert [ended(day, *both) for day in (date(2027, 5, 3), date(2027, 6, 27), date(2027, 6, 28))] == [
            False, False, True]
    half = plain.model_copy(update={"starts_on": date(2027, 1, 13), "ends_on": date(2027, 3, 2)})
    assert [ended(day, half) for day in (date(2027, 3, 3), date(2027, 5, 3))] == [False, True]
    assert ended(date(2027, 5, 3)) and ended(date(2027, 5, 3), plain) and not ended(date(2027, 5, 2), plain)


@pytest.mark.parametrize(("now", "ended"), [
    ("2027-05-02T23:59:00+00:00", False),
    ("2027-05-03T01:00:00+00:00", False),  # Still 9 p.m. of the last day in Boston. 中文：波士顿还是最后一天晚上 9 点。
    ("2027-05-03T06:00:00+00:00", True),
])
def test_the_last_day_is_bostons_not_utcs(now, ended, monkeypatch):
    class Clock(reading.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(now).astimezone(tz)

    monkeypatch.setattr(reading, "datetime", Clock)
    assert reading.schedule_info(ClassSchedule.model_validate_json(schedule_text())).ended is ended


@pytest.mark.parametrize(("title", "name", "shown"), [
    ("Algorithms", "Algorithms", None), ("Data Mgmt & Systems", "Data Mgmt and Systems", None),
    ("Master’s Project", "Masters  project", None), ("Topics: Vision", "Special Topics", "Topics: Vision"),
    (None, "Algorithms", None), ("Topics: Vision", None, "Topics: Vision"),
    ("Algorithms", "Advanced Algorithms", "Algorithms"),
])
def test_a_class_title_is_given_only_when_it_says_more_than_the_course(title, name, shown):
    schedule = ClassSchedule.model_validate_json(schedule_text())
    schedule.courses["CS 5800"].sections = [ClassSection(campus="Boston", mode="in_person", title=title)]
    assert [item.title for item in reading.course_schedule(schedule, "CS 5800", name).sections] == [shown]
    assert schedule.courses["CS 5800"].sections[0].title == title  # The shared copy is untouched. 中文：共用的那份不动。


@pytest.mark.parametrize(("code", "coop"), [
    ("COP 6945", True), ("CS 6964", True), ("ENCP 6954", True), ("EEAM 6955", True), ("DS 6965", True),
    ("COOP 3945", True), ("COOP 3948", True), ("LAW 7964", True),
    ("ENCP 6100", False), ("INT 6943", False), ("CS 6960", False), ("COOP 0601", False), ("COOP 3949", False),
    ("CS 3945", False),
])
def test_a_co_op_registration_is_known_by_its_code(code, coop):
    """The school lists these only as students are placed, so "none" says nothing about them.
    中文：学校等学生定了去处才把这些列上来，「没有」说明不了什么。"""
    assert reading.course_offer(ClassSchedule.model_validate_json(schedule_text()), code).coop is coop


SPRING, FALL, SUMMER = ({"season": season, "year": year} for season, year in (("spring", 2027), ("fall", 2026), ("summer", 2026)))


@pytest.mark.parametrize(("changes", "message"), [
    ({"term_codes": ["202710"]}, "current term is one of the schedules read"),
    # Another format may mean something else by the same fields. 中文：换了格式，同样的字段说不定是别的意思。
    ({"format": 2}, "Input should be 1"),
    ({"past_terms": [SPRING, FALL]}, "before the current term"),
    ({"past_terms": [SUMMER, FALL]}, "newest first"),
    # The first is the one the site calls the last. 中文：网站把第一个当成「上次」。
    ({"past_terms": [FALL, SUMMER], "courses": {"CS 5800": {"past": [
        {**SUMMER, "places": ["boston"]}, {**FALL, "places": ["boston"]}]}}}, "distinct and newest first"),
    ({"courses": {"CS 5800": {"sections": [{"campus": "Boston", "mode": "in_person", "meetings": [
        {"days": "M", "begin": "13:00", "end": "11:00"}]}]}}}, "starts before it ends"),
])
def test_a_file_that_would_mislead_is_refused(changes, message):
    ClassSchedule.model_validate_json(schedule_text())
    with pytest.raises(ValueError, match=message):
        ClassSchedule.model_validate(json.loads(schedule_text()) | changes)
