"""Fetch the public class schedule and write the file the site reads. Never touches a database or a server.

Run:
    python scripts/class_schedule.py fetch 202730 202710 --raw-dir DIR   # save the terms' pages (about 20 requests each)
    python scripts/class_schedule.py build 202730 --raw-dir DIR --out class_schedule.json

`fetch` saves each term under DIR/<term>/<today>/, one request a second; run again the same day, it skips the terms it
finished. A new day is a new folder; the old ones stay. `build` takes the newest complete folder of every term up to the
one named, checks the result and replaces --out in one step. It refuses a term that was never read to the end, and new
data that covers less than --out does: a term is missing, or clearly more courses had classes in the same term;
--allow-fewer replaces it anyway. The report on stdout is JSON. Codes: 202730 is Spring 2027, 202710 Fall 2026, 202650 Summer 2026.

中文：抓学校公开的课表，写出网站要读的文件。不碰数据库，不碰服务器。`fetch` 把每个学期存到 DIR/<学期>/<当天日期>/，一秒
一次请求，同一天重跑会跳过抓完的学期；换一天就是新文件夹，旧的留着。`build` 取每个学期最新的一份完整数据（不晚于写明的那个
学期），核过再一步换掉 --out。有学期没抓完就不做；新数据比原来的文件少也不换：少了哪个学期，或者同一学期的课明显变少。
--allow-fewer 照样换。标准输出是 JSON 报告。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import date
from pathlib import Path

import httpx
import structlog

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from rag.class_schedule import ClassScheduleReader  # noqa: E402
from schemas.class_schedule import ClassSchedule  # noqa: E402
from scrapers.class_schedule import DONE, build_schedule, fetch_term, term_ref  # noqa: E402

# A refresh loses a few classes; losing a tenth of the courses means pages are missing.
# 中文：正常更新只会少几个班；课少了一成，多半是没抓全。
SMALLEST_SHARE = 0.9


def fetch(raw_dir: Path, terms: list[str], *, today: date | None = None, **options) -> dict[str, int]:
    day = today or date.today()
    return {term: fetch_term(term, raw_dir / term / day.isoformat(), today=day, **options) for term in terms}


def newest_folders(raw_dir: Path, current: str) -> list[Path]:
    """The newest complete folder of each term up to `current`; ValueError when a term has none: left out, its courses
    would be said to have run last in an earlier term. By the terms' names: the codes of one year hold spring and summer,
    and a spring's second code is higher than its first.
    中文：不晚于 `current` 的每个学期最新的一份完整数据；有学期一份完整的都没有就报错，悄悄跳过的话，那学期开过的课会被说成
    更早才开过。按学期名比，不按代码：同一年的代码里春夏都有，春季的第二个代码又比第一个大。"""
    newest = {done.parent.parent.name: done for done in sorted(raw_dir.glob(f"20[0-9][0-9][0-9][0-9]/*/{DONE}"))}
    order = {term: term_ref(json.loads(done.read_text(encoding="utf-8"))["name"]).order()
             for term, done in newest.items()}
    cut_short = sorted({folder.name for folder in raw_dir.glob("20[0-9][0-9][0-9][0-9]")} - set(newest))
    if cut_short:
        raise ValueError(f"Not read to the end: {', '.join(cut_short)}; fetch again")
    return [done.parent for term, done in newest.items() if current in order and order[term] <= order[current]]


def with_classes(schedule: ClassSchedule) -> int:
    return sum(bool(course.sections or course.arranged) for course in schedule.courses.values())


def readable(path: Path) -> ClassSchedule | None:
    """None for no file, or one an earlier format wrote. 中文：没有文件，或者是旧格式写的，都给 None。"""
    try:
        return ClassSchedule.model_validate_json(path.read_bytes())
    except (FileNotFoundError, ValueError):
        return None


def build(raw_dir: Path, current: str, out: Path, *, allow_fewer: bool = False) -> dict:
    schedule = build_schedule(newest_folders(raw_dir, current), current)
    previous = readable(out)
    if previous and not allow_fewer:
        missing = sorted(set(previous.term_codes) - set(schedule.term_codes))
        now, before = with_classes(schedule), with_classes(previous)
        if missing or (previous.term.order() == schedule.term.order() and now < SMALLEST_SHARE * before):
            why = f"Terms {', '.join(missing)} are missing" if missing else f"Only {now} courses have classes, {before} before"
            raise ValueError(f"{why}; nothing was replaced (--allow-fewer replaces it anyway)")
    data = schedule.model_dump_json(exclude_none=True).encode("utf-8")
    partial = out.with_name(out.name + ".tmp")
    try:
        partial.write_bytes(data)
        if ClassScheduleReader(partial).read() is None:  # As the site will read it. 中文：用网站自己的读法先读一遍。
            raise ValueError("The site would not read this file; nothing was replaced")
        os.replace(partial, out)
    finally:
        partial.unlink(missing_ok=True)
    return {"term": schedule.term.name, "starts_on": str(schedule.term.starts_on), "ends_on": str(schedule.term.ends_on),
            "checked_on": str(schedule.checked_on), "past_terms": [term.name for term in schedule.past_terms],
            "courses": len(schedule.courses), "courses_with_classes": with_classes(schedule),
            "classes": sum(item.count for course in schedule.courses.values() for item in course.sections)
            + sum(course.arranged for course in schedule.courses.values()),
            "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    fetching = commands.add_parser("fetch", help="save the public pages of one or more terms")
    fetching.add_argument("terms", nargs="+", metavar="TERM")
    building = commands.add_parser("build", help="turn the saved pages into the file the site reads")
    building.add_argument("current", metavar="TERM", help="the term whose classes are listed")
    building.add_argument("--out", type=Path, required=True)
    building.add_argument("--allow-fewer", action="store_true", help="replace a file that covers more")
    for command in (fetching, building):
        command.add_argument("--raw-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    # The scraper's log goes to stderr: stdout is the JSON report. 中文：日志走标准错误，标准输出只有 JSON 报告。
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
    try:
        report = (fetch(args.raw_dir, args.terms) if args.command == "fetch"
                  else build(args.raw_dir, args.current, args.out, allow_fewer=args.allow_fewer))
    except (OSError, ValueError, RuntimeError, KeyError, httpx.HTTPError) as exc:
        print(f"{type(exc).__name__}: {str(exc)[:300]}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
