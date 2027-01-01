"""Ask the real model the way /chat does and check the answers (eval/answer_checks.py).

Evidence comes from the optional --class-schedule file and the live API's GET /course/{id}, plus
GET /programs/{program_id} when a run asks
the selected-plan questions and must confirm the plan each one names (read-only, and tagged with X-Eval-Run so
it is never mistaken for a student). Prompts come from the local llm/prompts/chat_v4.py, built like
api/routes/chat.py builds them. Answers come from llm.gemini_client.generate_text_stream with the
defaults /chat uses. Writes results.json, one Markdown file per answer, and summary.md to --out.
Never prints the API key.

Run from the repo root in the project venv (config.settings reads GEMINI_API_KEY from .env):
    python scripts/eval_answers_live.py --api-base http://<api-host>:8000 --out /tmp/answer-eval
    python scripts/eval_answers_live.py --api-base http://<api-host>:8000 --out /tmp/x --dry-run
    python scripts/eval_answers_live.py --rescore /tmp/answer-eval/results.json --out /tmp/answer-recheck
    python scripts/eval_answers_live.py --api-base http://<api-host>:8000 --out /tmp/plan-eval --plan-questions

The selected-plan questions (PLAN_QUESTIONS) are a group of their own: a default run never asks them and reads
no plan, --plan-questions asks them and reads each named program once (GET /programs/{program_id}) to confirm
the exact reviewed plan the question names, the way /chat does before it answers. Like /chat since prompt 4.9,
a plan prompt names the program of the answer (its prefix from that GET) and how the plan was chosen: a plan
question may set plan_origin to student (the default), unique, equivalent or named (prompt 4.11: the question
names another pathway than the page's plan).
中文：带所选方案的问法（PLAN_QUESTIONS）自成一组：默认运行从不问它们、也不读任何方案；给了 --plan-questions 才会问，
并按 /chat 作答前的同样做法，把每个问题指名的项目各读一次（GET /programs/{program_id}），核对问题指名的那份已核对方案。
和 4.9 起的 /chat 一样，带方案的提示词单列本问项目（前缀取自那次 GET），并写明方案怎么定的：带方案的问题可以写
plan_origin 为 student（默认）、unique、equivalent 或 named（4.11：句子点名了页面方案以外的另一条路）。

Exit code: 0 every planned answer was checked and none failed a hard check (or a dry run), 1 some
answer failed a hard check, 2 setup, argument or input error (an unreachable API or a non-200 GET,
a missing or malformed --questions or --rescore file, a payload that does not fit, an --out folder
that cannot be created or written), 3 incomplete (a model call failed, the call cap stopped the run
early, or no answer was checked). Every prompt and context is built and saved before the first
model call. --rescore keeps the original run's errors and requires a new --out directory; originals stay unchanged.

中文：按 /chat 的方式问真实模型，并检查回答（eval/answer_checks.py）。证据来自可选的课表文件和线上 API 的
GET /course/{id}（只读，并带 X-Eval-Run 标记，不会被当成学生查询）；提示词用本地的
llm/prompts/chat_v4.py，构造方式与 api/routes/chat.py 相同；回答来自
llm.gemini_client.generate_text_stream，参数与 /chat 一样。结果写到 --out：results.json、每个
回答一个 Markdown 文件、summary.md。不会打印 API key。带所选方案的问法（PLAN_QUESTIONS）自成一组，只有
--plan-questions 才会问，那时才按 /chat 作答前的同样做法读 GET /programs/{program_id}，核对问题指名的那份已核对方案。
退出码：0 计划的每个回答都检查过且没有硬失败
（或空跑），1 有回答没过硬检查，2 准备阶段、参数或输入出错（API 连不上或 GET 不是 200、--questions
或 --rescore 文件缺失或格式不对、数据对不上、--out 目录建不了或写不进），3 不完整（有模型调用失败、
调用上限提前停止，或没有任何回答可检查）。第一次调用模型之前会先构造并保存好全部提示词和上下文。
--rescore 保留原来那次运行的错误，必须给 --out 新目录，原文件永不覆盖。
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from datetime import date, datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# The questions of the 2026-10-05 live checks: zh/en, alias/hybrid, one with the program notice.
# 中文：2026-10-05 真实模型复核用的问题：中英文、alias/hybrid、一个带培养方案提示。
DEFAULT_QUESTIONS = [
    {"qid": "Q1", "lang": "zh", "query": "CS 5800 难不难？每周大概要花多少时间？",
     "course_ids": ["neu-cs-5800"], "route": "alias", "notices": []},
    {"qid": "Q2", "lang": "en", "query": "How heavy is the workload in CS 5200? Roughly how many hours a week should I plan for?",
     "course_ids": ["neu-cs-5200"], "route": "alias", "notices": []},
    {"qid": "Q3", "lang": "zh", "query": "CS 5800 和 CS 5200 哪门课更难、作业更多？",
     "course_ids": ["neu-cs-5800", "neu-cs-5200"], "route": "alias", "notices": []},
    {"qid": "Q4", "lang": "en", "query": "What are the prerequisites for CS 6140? Do I need to have taken all of them before I can enroll?",
     "course_ids": ["neu-cs-6140"], "route": "alias", "notices": []},
    {"qid": "Q5", "lang": "zh", "query": "我刚进 MS CS 项目，第一学期应该选哪些课？",
     "course_ids": ["neu-cs-5010", "neu-cs-5800", "neu-cs-5200"], "route": "hybrid",
     "notices": ["program_schedule_unverified"]},
]


# The questions that ask about a selected program plan: a group of their own, asked only with --plan-questions.
# Pin the reviewed versions after the core, extended and pathway imports (P1 extended, P2 extended, P3 Align).
# Each selection has the same plan_id and scope as its seed document, and
# plan_content_sha256 = db.program_plan_repository.content_hash(ProgramPlan.model_validate(<that plan>)).
# 中文：带所选培养方案的问题：它们自成一组，只有 --plan-questions 才会问。每个问题都指名 data/program_plan_seed
# 按核心、扩展、路径依次导入后的已核对方案（P1 扩展、P2 扩展、P3 Align）。plan_id 和范围相同，摘要取该版本的 content_hash。
PLAN_QUESTIONS = [
    {"qid": "P1", "lang": "zh", "query": "按我选的培养方案，CS 5800 算在哪一组要求里？",
     "course_ids": ["neu-cs-5800"], "route": "alias", "notices": [],
     "plan": {"program_id": "cs-ms", "plan_id": "cs-ms-boston-2026-2027-standard", "campus": "boston",
              "catalog_year": "2026-2027", "pathway": "standard", "concentration": None,
              "plan_content_sha256": "b72cc118be9859f8e13641ebfd95a69d7dd865589f99627b849db6fe1fc7f30c"}},
    {"qid": "P2", "lang": "en", "query": "In the plan I selected, which requirement group do CS 5800 and CS 6140 "
                                         "belong to? Are they alternatives to each other?",
     "course_ids": ["neu-cs-5800", "neu-cs-6140"], "route": "alias", "notices": [],
     "plan": {"program_id": "ds-ms", "plan_id": "ds-ms-boston-2026-2027-standard", "campus": "boston",
              "catalog_year": "2026-2027", "pathway": "standard", "concentration": None,
              "plan_content_sha256": "8503b657ba83ad5ddaa4f2d68dc7479cae1bf45f2643988c47216999dcb8b200"}},
    {"qid": "P3", "lang": "zh", "query": "按我选的 Align 方案，CS 5002 和 CS 5800 各自算在哪一部分要求里？",
     "course_ids": ["neu-cs-5002", "neu-cs-5800"], "route": "alias", "notices": [],
     "plan": {"program_id": "cs-ms", "plan_id": "cs-ms-boston-2026-2027-align", "campus": "boston",
              "catalog_year": "2026-2027", "pathway": "align", "concentration": None,
              "plan_content_sha256": "357b4e58ed370f5100cf7e0ba0554d1da145c260b64ae9ff6189c00ba119b184"}},
]


def fetch_courses(client, course_ids: Iterable[str]) -> dict[str, dict]:
    """GET /course/{id} for each id; the client carries base_url and the X-Eval-Run header."""
    payloads = {}
    for course_id in dict.fromkeys(course_ids):
        response = client.get(f"/course/{course_id}")
        if response.status_code != 200:
            raise RuntimeError(f"GET /course/{course_id} returned {response.status_code}")
        payloads[course_id] = response.json()
    return payloads


PLAN_SCOPE_KEYS = ("program_id", "campus", "catalog_year", "pathway", "concentration")


def resolve_plan(program: dict, selection: dict, qid: str) -> tuple:
    """Confirm a question's plan selection the way db.program_plan_repository.resolve_selection() does, from
    what GET /programs/{program_id} returned: exactly one plan with that plan_id, its scope, its content version
    (also the page's own `plan_revisions` entry when it has one) and a source_checked review. Anything else is a
    setup error: /chat answers 409 for such a selection and does not answer, so the eval never answers without
    the plan or with another version of it.
    中文：按 db.program_plan_repository.resolve_selection() 的标准，用 GET /programs/{program_id} 返回的内容核对
    问题指名的方案：只有一个同 plan_id 的方案、范围一致、内容版本一致（页面自己给出的 plan_revisions 有条目时也要一致）、
    已完成来源对照。任何一条不满足都是准备阶段的错误：/chat 对这种选择回 409 并且不作答，所以评测也绝不没有方案就回答，
    或者换一份别的版本来回答。"""
    from db.program_plan_repository import content_hash  # noqa: PLC0415
    from schemas.plan_selection import PlanSelection  # noqa: PLC0415
    from schemas.program_plan import ProgramPlan  # noqa: PLC0415

    chosen = PlanSelection.model_validate(selection)
    plans = program.get("plans")
    if not isinstance(plans, list):
        raise ValueError(f"{qid}: GET /programs/{chosen.program_id} returned no plans")
    matches = [item for item in plans if isinstance(item, dict) and item.get("plan_id") == chosen.plan_id]
    if len(matches) != 1:
        raise ValueError(f"{qid}: {chosen.program_id} has {len(matches)} plans with plan_id "
                         f"{chosen.plan_id}; the exact plan is not there")
    try:
        plan = ProgramPlan.model_validate(matches[0])
    except ValueError as exc:
        raise ValueError(f"{qid}: plan {chosen.plan_id} is not a readable program plan: {exc}") from exc
    if plan.scope_key() != chosen.scope_key():
        raise ValueError(f"{qid}: plan {chosen.plan_id} has another scope than the question asked "
                         f"({', '.join(PLAN_SCOPE_KEYS)})")
    revisions = program.get("plan_revisions") or {}
    digest = content_hash(plan)
    if digest != chosen.plan_content_sha256 or revisions.get(chosen.plan_id) not in (None, digest):
        raise ValueError(f"{qid}: plan {chosen.plan_id} is not the content version the question named")
    if plan.review_status != "source_checked":
        raise ValueError(f"{qid}: plan {chosen.plan_id} is {plan.review_status}, not source_checked")
    full_name = program.get("full_name")
    if not isinstance(full_name, str) or not full_name.strip():
        raise ValueError(f"{qid}: GET /programs/{chosen.program_id} returned no full_name")
    # Prompt 4.9 names the program of every plan answer by its prefix, as /chat does. 中文：4.9 按项目前缀单列本问项目。
    prefix = program.get("prefix")
    if not isinstance(prefix, str) or not prefix.strip():
        raise ValueError(f"{qid}: GET /programs/{chosen.program_id} returned no prefix")
    return plan, full_name, prefix


def fetch_plans(client, questions: list[dict]) -> dict[str, tuple]:
    """GET /programs/{program_id} once per program the plan questions name (read-only, same X-Eval-Run tag), and
    resolve every question's selection against it. A program or a plan that cannot be confirmed is a setup error,
    found before any model call. 中文：为带方案的问题按项目各发一次 GET /programs/{program_id}（只读，带同一个
    X-Eval-Run 标记），再用它核对每个问题指名的方案。项目或方案核对不过，就是准备阶段的错误，在任何模型调用之前发现。"""
    programs: dict[str, dict] = {}
    resolved: dict[str, tuple] = {}
    for question in questions:
        selection = question.get("plan")
        if selection is None:
            raise ValueError(f"question {question['qid']}: a plan question needs a plan")
        program_id = selection["program_id"]
        if program_id not in programs:
            response = client.get(f"/programs/{program_id}")
            if response.status_code != 200:
                raise RuntimeError(f"GET /programs/{program_id} returned {response.status_code}")
            programs[program_id] = response.json()
        # Each question's own selection is confirmed, also when an earlier question named the same plan_id: one
        # that names another version or scope of it is refused, never answered with the earlier question's plan.
        # 中文：每个问题自己的选择都要核对，前面的问题点过同一个 plan_id 也一样：点了别的版本或范围的就拒绝，不拿前面那份来答。
        resolved[selection["plan_id"]] = resolve_plan(programs[program_id], selection, question["qid"])
    return resolved


def course_parts(payload: dict):
    from pydantic import ValidationError  # noqa: PLC0415

    from schemas.answer_evidence import CatalogSnapshot, RequisiteEvidence  # noqa: PLC0415
    from schemas.course import Course  # noqa: PLC0415

    course = Course.model_validate({key: payload[key] for key in Course.model_fields if key in payload})
    evidence = payload.get("answer_evidence") or {}
    try:
        catalog = CatalogSnapshot.model_validate(evidence["catalog"]) if evidence.get("catalog") else None
    except ValidationError:
        catalog = None  # The prompt then gets no snapshot, as /chat would.
    # The detail API builds the same year rules as /chat (4.4); an older API sends none.
    # 中文：详情接口给出的年度规则和 /chat 相同（4.4）；旧接口没有这一项。
    try:
        requisites = RequisiteEvidence.model_validate(evidence["requisites"]) if evidence.get("requisites") else None
    except ValidationError:
        requisites = None
    return course, catalog, requisites


def course_records(courses_block: str) -> list[dict]:
    """The prompt's JSON course block, or its explicit no-match sentinel.
    中文：只接受课程 JSON 列表或明确的无结果标记。"""
    if courses_block.strip() == "(no matches found in catalog)":
        return []
    records = json.loads(courses_block)
    if not isinstance(records, list):
        raise ValueError("course block must be a list")
    return records


def unstated_values(courses_block: str) -> tuple[tuple[str, str, float], ...]:
    """Unstated numeric estimates, retaining their course and field identity.
    中文：未被同一课程、同一字段引文直接陈述的值，保留三元组身份。"""
    from eval.answer_checks import NUMERIC_FIELDS, number_pattern  # noqa: PLC0415

    values = set()
    for record in course_records(courses_block):
        quotes = record["answer_evidence"]["field_evidence"]
        candidates = [(item["field"], item["supported_value"]) for item in quotes]
        metadata = record["recorded_metadata"]
        candidates += [(name, metadata.get(name)) for name in NUMERIC_FIELDS]
        for name, value in candidates:
            if name in NUMERIC_FIELDS and isinstance(value, (int, float)) and not isinstance(value, bool):
                if not any(number_pattern(value).search(item["quote"]) for item in quotes if item["field"] == name):
                    values.add((record["primary_code"], name, float(value)))
    return tuple(sorted(values))


def _keys(node, found: set[str]) -> set[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            found.add(key)
            _keys(value, found)
    elif isinstance(node, list):
        for value in node:
            _keys(value, found)
    return found


# Weekly workload forms in a quote: "每周（约）N 小时" and "N hours a/per/each/every week", "weekly", "/week".
# 中文：引文里的每周工作量写法。
WEEKLY_HOURS = (
    re.compile(r"每周\s*(?:约|大约|大概|平均|需要|要|花)?\s*(\d+(?:\.\d+)?)\s*(?:个\s*)?(?:小时|hours?\b|hrs?\b)", re.I),
    re.compile(r"(\d+(?:\.\d+)?)\s*(?:hours?\b|hrs?\b|小时)\s*"
               r"(?:(?:a|per|each|every)\s+week\b|weekly\b|/\s*(?:week\b|wk\b|周))", re.I),
)
# A difficulty value in the same clause as the word, not a count, hours (also a range of hours) or the scale ("难度适中，
# 每周 3 小时" has no difficulty value; in "Difficulty (1-5): 2" the 1 is the scale, while "Difficulty: 4-5" reads 4).
# 中文：难度值要和「难度」在同一分句，且不是门数、小时数（含小时区间）或量表（「难度（1-5）」里的 1 是量表；「难度 4～5
# 分」读 4）。
DIFFICULTY_VALUE = re.compile(r"(?:difficulty|难度)(?:(?![，,；;。!?！？]|\.\s)\D){0,12}(\d+(?:\.\d+)?)"
                              r"(?!\d|\.\d|(?<=(?<![\d.])[01])\s*[-–~～]\s*5\b|"
                              r"(?:\s*[-–~～]\s*\d+(?:\.\d+)?)?\s*(?:个|门|次|周|小时|hours?\b|hrs?\b|weeks?\b|days?\b))", re.I)
CLASS_TIME = re.compile(r"lectures?\b|\blabs?\b|recitations?\b|discussion\s+sections?|office\s+hours?|in\s+class\b|"
                        r"class\s+(?:time|meets?)|上课|课时|答疑|讲座|实验课|习题课|讨论课|小时的课", re.I)
# Class words that name work, not a session: compounds ("lab reports", "实验课的报告", "lecture notes"), and lab words
# that share the subject with work ("homework and labs"); other class words in a shared subject stay class time, so
# "上课和作业每周 10 小时" is a total with class time and is not compared. Hours that are themselves work ("10 hours a
# week of homework", "每周 10 小时作业") are never class time. 中文：指作业而不是上课的说法：复合词（「实验课的报告」）和
# 与作业并列的实验课（「作业和实验」）；其他上课类词和作业并列仍算含上课的总数，不比较。本身就是作业时间的小时数不算上课。
WORK_NOUN = (r"(?:homework|assignments?|problem\s+sets?|psets?|reports?|projects?|write-?ups?|readings?|essays?|"
             r"作业|报告|项目|论文|阅读|习题(?!课))")
CLASS_COMPOUND_WORK = re.compile(rf"\s*(?:的|'s)?\s*(?:{WORK_NOUN}|notes|slides|materials?|prep(?:aration)?|复习|预习)", re.I)
LAB_WORD = re.compile(r"labs?|实验课", re.I)
LAB_AND_WORK = re.compile(rf"\s*(?:and|&|/|、|和|与|及|以及|plus|or)\s*(?:the\s+)?{WORK_NOUN}", re.I)
WORK_BEFORE_CLASS = re.compile(rf"{WORK_NOUN}\s*(?:and|&|/|、|和|与|及|以及|plus|or)\s*(?:the\s+)?$", re.I)
WORK_AFTER_HOURS = re.compile(rf"[ \t]*(?:of|on)[ \t]+(?:(?:the|a|an|my|your|their)[ \t]+)?{WORK_NOUN}|的[ \t]*{WORK_NOUN}|"
                              rf"{WORK_NOUN}", re.I)
# Words that put class time outside the number ("outside of lectures", "不含上课"): the number is then the workload.
# 中文：把上课时间排除在外的词（「之外」「不含」）：这时数字就是工作量本身。
CLASS_TIME_EXCLUDED = re.compile(r"\b(?:outside|besides|beyond|excluding|apart\s+from|aside\s+from|other\s+than|"
                                 r"not\s+(?:counting|including)|in\s+addition\s+to|on\s+top\s+of)\b|除|之外|以外|不含|不包括|"
                                 r"不算|另有", re.I)
QUOTE_CLAUSE_END = re.compile(r"[，,；;。!?！？]|\.(?!\d)")
# What may stand before a weekly number that opens its line and so may continue the line above, and the "label: value"
# shape of a line that is already a complete item. 中文：数字开头的那一行里，数字前面可以有的词（这样的行可以接着上一行）；
# 以及已经是完整一项的「标签：值」行。
QUOTE_LINE_LEAD = re.compile(r"\s*(?:about|around|roughly|approximately|approx|~|约|大约|大概|平均)?\s*", re.I)
QUOTE_LABEL_VALUE = re.compile(r"[:：]\s*\S")


def _quote_clause(quote: str, match: re.Match) -> tuple[int, int]:
    """Start and stop of a weekly number's clause in a quote. Punctuation and line breaks end a clause, except that a
    line which opens with the number continues the line above when that line is a bare label or a wrapped phrase: no
    weekly number and no "label: value" of its own ("Lectures:\\n3 hours a week" stays together; "Lecture: MWF\\n10
    hours/week outside class" and "Lectures: 3 hours a week\\n10 hours a week outside class" do not).
    中文：引文里每周数字所在分句的起止。标点和换行结束分句；但以这个数字开头的行，在上一行只是标签或折行（没有每周数字，
    也不是「标签：值」）时接着上一行：「上课时间：\\n每周 3 小时」在同一分句，「上课：周二\\n每周 10 小时课外」不是。"""
    ends = [end.end() for end in QUOTE_CLAUSE_END.finditer(quote, 0, match.start())]
    line_start = quote.rfind("\n", 0, match.start()) + 1
    if line_start and QUOTE_LINE_LEAD.fullmatch(quote, line_start, match.start()):
        above = quote.rfind("\n", 0, line_start - 1) + 1
        line = quote[above:line_start - 1]
        if not any(pattern.search(line) for pattern in WEEKLY_HOURS) and not QUOTE_LABEL_VALUE.search(line):
            line_start = above
    stops = [end.start() for end in QUOTE_CLAUSE_END.finditer(quote, match.end())][:1]
    newline = quote.find("\n", match.end())
    return max(ends + [line_start]), min(stops + ([newline] if newline >= 0 else []) + [len(quote)])


def _class_time(quote: str, match: re.Match) -> bool:
    """Whether class time, not the workload, owns a weekly number: a class-time word in the number's clause (see
    _quote_clause), near it, with no exclusion word between them or right before the word, that does not name work
    (see WORK_NOUN). Hours that are themselves work are never class time. 中文：每周小时数是不是上课时间：同一分句里、
    紧挨着有上课类词，两者之间、或上课类词前面没有「之外、不含」这类词，且这个词指的不是作业；本身就是作业时间的小时数
    不算上课时间。"""
    start, stop = _quote_clause(quote, match)
    if WORK_AFTER_HOURS.match(quote, match.end()):
        return False
    for word in CLASS_TIME.finditer(quote, max(start, match.start() - 25), min(stop, match.end() + 12)):
        if CLASS_COMPOUND_WORK.match(quote, word.end()) or (LAB_WORD.fullmatch(word[0]) and (
                LAB_AND_WORK.match(quote, word.end())
                or WORK_BEFORE_CLASS.search(quote, max(start, word.start() - 25), word.start()))):
            continue
        if word.end() <= match.start():
            excluded = (CLASS_TIME_EXCLUDED.search(quote, word.end(), match.start())
                        or CLASS_TIME_EXCLUDED.search(quote, max(start, word.start() - 15), word.start()))
        else:
            excluded = CLASS_TIME_EXCLUDED.search(quote, match.end(), max(match.end(), word.start()))
        if not excluded:
            return True
    return False


def conflict_values(records: list[dict]) -> tuple:
    """Numeric disagreements visible in the prompt, not a claim that either source is correct.
    中文：只记提示词里可见的数值分歧，不裁定哪一来源正确。"""
    conflicts = []
    for record in records:
        evidence, metadata = record["answer_evidence"], record["recorded_metadata"]
        catalog = evidence.get("catalog") or {}
        pairs = {"credits": [metadata.get("credits"), catalog.get("credits")]}
        for item in evidence["field_evidence"]:
            patterns = (WEEKLY_HOURS if item["field"] == "workload_hours_per_week" else
                        (DIFFICULTY_VALUE,) if item["field"] == "difficulty_score" else ())
            if patterns:
                pairs.setdefault(item["field"], [metadata.get(item["field"])]).append(item["supported_value"])
                for pattern in patterns:
                    for match in pattern.finditer(item["quote"]):
                        value = float(match[1])
                        # Class time and office hours are weekly hours too, but not the workload; difficulty is 1–5.
                        # 中文：上课和答疑时间也是每周小时数，但不是工作量；难度只取 1–5。
                        if item["field"] == "workload_hours_per_week" and _class_time(item["quote"], match):
                            continue
                        if item["field"] == "difficulty_score" and not 1 <= value <= 5:
                            continue
                        pairs[item["field"]].append(value)
        for name, candidates in pairs.items():
            values = tuple(sorted({float(value) for value in candidates if type(value) in (int, float)}))
            if len(values) > 1:
                conflicts.append((record["primary_code"], name, values))
    return tuple(conflicts)


PLAN_BLOCK_HEADER = "# Program plan (JSON DATA)\n"
SCHEDULE_BLOCK_HEADER = "# Class schedule (JSON DATA)\n"


def _prompt_section(prompt: str, header: str) -> dict | None:
    block = prompt.partition(header)[2].split("\n\n# ", 1)[0].strip()
    return json.loads(block) if block else None


def _rule_codes(node, found: set[str], class_codes: set[str] | None = None) -> set[str]:
    """Course codes a projected rule tree names: a course node's `course`, a select node's `course_codes`,
    `excluded_course_codes` and its areas' `course_codes` (llm/prompts/chat_v4.format_plan_block). Subjects
    are not codes. The two ends of a code range go to `class_codes`: "CS 5100 to CS 7980" is in the data too.
    中文：投影后的规则树点名的课号：course 节点的 course、select 节点的 course_codes、excluded_course_codes
    和各 areas 的 course_codes（见 llm/prompts/chat_v4.format_plan_block）。专业前缀不是课号。编号范围的头尾放进
    class_codes：「CS 5100 至 CS 7980」也是资料里写着的。"""
    if isinstance(node, dict):
        code = node.get("course")
        if isinstance(code, str) and code.strip():
            found.add(code)
        select = node.get("select")
        if isinstance(select, dict):
            if class_codes is not None:
                for span in select.get("course_ranges") or []:
                    class_codes.update((span["start"], span["end"]))
                groups = select.get("classes", {})
                for group in (groups, groups.get("also_by_prefix_or_range", {})):
                    for listed in group.values():
                        if isinstance(listed, str):
                            class_codes.update(listed.split(", "))
            for name in ("course_codes", "excluded_course_codes"):
                found.update(item for item in (select.get(name) or []) if isinstance(item, str) and item.strip())
            for area in select.get("areas") or []:
                if isinstance(area, dict):
                    found.update(item for item in (area.get("course_codes") or [])
                                 if isinstance(item, str) and item.strip())
        for name, value in node.items():
            if name != "select":
                _rule_codes(value, found, class_codes)
    elif isinstance(node, list):
        for item in node:
            _rule_codes(item, found, class_codes)
    return found


def _plan_codes(plan: dict | None, class_codes: set[str] | None = None) -> tuple[str, ...] | None:
    return None if plan is None else tuple(sorted(_rule_codes(plan.get("rules"), set(), class_codes)))


def plan_codes_from_prompt(prompt: str) -> tuple[str, ...] | None:
    """The course codes the prompt's own plan block names in its rules: None when it carries no plan ("null"),
    () when the plan shows no rules (rules_not_shown). Read from the block the prompt actually carries, so the
    context says what the prompt supplied. 中文：提示词自己的方案块在规则里点名的课号：没有方案（null）时是
    None，方案没有显示规则（rules_not_shown）时是 ()。从提示词真正带的那个块读，上下文说的就是提示词给过的。"""
    return _plan_codes(_prompt_section(prompt, PLAN_BLOCK_HEADER))


def context_from_records(block: str, evidence: list[dict], *, lang: str, notices=(), plan_codes: tuple | None = None,
                         prompt: str = "", asks_description: bool = False):
    """Shared fixed-evidence/actual-route context projection; no API/model work.
    中文：固定证据与实际路由共用上下文投影，不请求 API 或模型。"""
    from eval.answer_checks import AnswerContext  # noqa: PLC0415
    from llm.prompts.chat_v4 import FLAT_PREREQS_KEY  # noqa: PLC0415

    records = course_records(block)
    # The codes each course got as a flat list, under the name that says their AND/OR is not recorded (4.6).
    # 中文：每门课以平铺列表拿到的先修代码，就是提示词里写明 AND/OR 没有记录的那个名字下的（4.6）。
    flat = [(record["primary_code"], tuple(dict.fromkeys(
        [*record["recorded_metadata"].get(FLAT_PREREQS_KEY, []),
         *(record["answer_evidence"]["catalog"] or {}).get(FLAT_PREREQS_KEY, [])]))) for record in records]
    # Only structured fields attest a code. Names, descriptions, quotes and the question are free text.
    # 中文：只认结构化字段里的课号，课名、介绍、引文和问句里的不算。
    plan = _prompt_section(prompt, PLAN_BLOCK_HEADER)
    schedule = _prompt_section(prompt, SCHEDULE_BLOCK_HEADER) or {}
    extra = {code for _, codes in flat for code in codes}
    extra.update(schedule.get("asked_for", {}))
    if plan is not None:
        plan_codes = _plan_codes(plan, extra)
        extra.update(plan.get("class_times", {}))
        extra.update(plan.get("last_ran", {}))
    for record in records:
        for edition in (record.get("catalog_requisites") or {}).get("editions", []):
            for kind in ("prerequisite", "corequisite"):
                _rule_codes(edition.get(kind, {}).get("rule"), extra)
    catalogs = [item.get("catalog") for item in evidence]
    urls = {catalog["catalog_url"] for catalog in catalogs if catalog is not None}
    urls.update(edition["catalog_url"] for item in evidence for edition in (item.get("requisites") or {}).get("editions", []))
    unstated = unstated_values(block)
    return AnswerContext(
        lang=lang, allowed_urls=frozenset(urls), schedule_url=schedule.get("schedule_url"),
        has_rmp_data=any(source.startswith("rmp_review_") for item in evidence for source in item["source_review_ids"])
        or any(quote["source_id"].startswith("rmp_review_") for item in evidence for quote in item["field_evidence"]),
        fetch_date_relevant=any(catalog is not None and catalog["retrieved_at"] is None for catalog in catalogs),
        no_catalog_relevant=asks_description and any(catalog is None for catalog in catalogs),
        prereq_relevant=any("prerequisite_logic_unavailable" in item["warnings"] for item in evidence),
        program_notice="program_schedule_unverified" in notices,
        unstated_values=tuple(sorted({value for _, _, value in unstated})),
        course_codes=tuple(record["primary_code"] for record in records), unstated=unstated,
        conflicts=conflict_values(records), prompt_keys=frozenset(_keys([records, plan, schedule], set())),
        extra_codes=tuple(sorted(extra)),
        flat_prereqs=tuple((code, codes) for code, codes in flat if codes), plan_codes=plan_codes,
    )


def checker_identity() -> dict:
    from eval.answer_checks import CHECKER_VERSION  # noqa: PLC0415

    return {"checker_version": CHECKER_VERSION,
            "answer_checks_sha256": hashlib.sha256((PROJECT_ROOT / "eval/answer_checks.py").read_bytes()).hexdigest()}


def code_identity() -> dict:
    files = ("api/routes/chat.py", "api/routes/common.py", "api/routes/search.py", "llm/prompts/chat_v4.py",
             "rag/class_schedule.py", "schemas/class_schedule.py", "llm/prompts/schedule_block.py",
             "llm/prompts/chat_v3.py", "rag/answer_evidence.py", "eval/answer_checks.py",
             "scripts/eval_answers_live.py", "db/init.sql",
             "rag/hybrid.py", "rag/reranker.py", "rag/retriever.py", "api/dependencies.py",
             "config/settings.py", "rag/acronyms.py", "rag/hyde.py", "rag/index.py", "api/main.py",
             "db/connection.py", "rag/embedder.py", "rag/onnx_backend.py", "rag/openvino_backend.py",
             "llm/gemini_client.py", "schemas/answer_evidence.py", "schemas/course.py",
             "schemas/plan_selection.py", "schemas/program_plan.py", "schemas/course_program_context.py",
             "db/program_plan_repository.py", "api/models.py")
    commit = dirty = None
    try:
        commit = subprocess.run(["git", "-C", str(PROJECT_ROOT), "rev-parse", "HEAD"],
                                capture_output=True, text=True, timeout=5, check=True).stdout.strip()
        # Tracked changes only: this run's own untracked output (an --out inside the checkout) is not a code change.
        # 中文：只看已跟踪文件的改动；本次运行写进仓库的未跟踪输出不算代码改动。
        dirty = bool(subprocess.run(["git", "--no-optional-locks", "-C", str(PROJECT_ROOT), "status", "--porcelain",
                                    "--untracked-files=no"], capture_output=True, text=True, timeout=5, check=True).stdout.strip())
    except (OSError, RuntimeError, subprocess.SubprocessError):
        pass
    return {"git_commit": commit, "git_dirty": dirty, "code_files_sha256": {
        name: hashlib.sha256((PROJECT_ROOT / name).read_bytes()).hexdigest() for name in files}}


def course_requisites(payload: dict, course, selected_year: str | None):
    """The year rules of one course, from the detail payload's `course_requisites` listing, the way
    rag.answer_evidence.build_answer_evidence() builds them (including a listing whose schema is not available).
    中文：一门课的年度规则，取自详情数据里的 course_requisites 列表，构造方式和 rag.answer_evidence
    .build_answer_evidence() 相同（包括列表本身没有可用结构的那种情况）。"""
    from rag.answer_evidence import requisite_evidence  # noqa: PLC0415
    from schemas.answer_evidence import RequisiteEvidence  # noqa: PLC0415
    from schemas.course_requisite_document import CourseRequisiteListing  # noqa: PLC0415

    listing = payload.get("course_requisites")
    if listing is None:  # An API that does not send the listing at all. 中文：接口根本没有这一项。
        return RequisiteEvidence(storage="schema_missing", selected_year=selected_year)
    listing = CourseRequisiteListing.model_validate(listing)
    # As read_batch() tells them apart: no table is schema_missing, a table that cannot be read (the listing's
    # warning) is schema_unusable. 中文：和 read_batch() 一样区分：没有表是 schema_missing，表读不了（列表的警告）是 schema_unusable。
    if not listing.schema_available:
        return RequisiteEvidence(storage="schema_missing", selected_year=selected_year)
    if "structured_requisite_schema_unusable" in listing.warnings:
        return RequisiteEvidence(storage="schema_unusable", selected_year=selected_year)
    return requisite_evidence(course, listing.documents, listing.unusable_records, selected_year=selected_year)


def build_case(question: dict, payloads: dict[str, dict], *, plans: dict[str, tuple] | None = None,
               schedule=None, today: date | None = None):
    """(prompt, AnswerContext) for one question, mirroring api/routes/chat.py. Without a plan the plan block is
    null, as it always was; with one the prompt carries the plan the way /chat does: the plan block with the
    program's name and the courses' placements, and the requisites of the plan's catalog year; since 4.9 also
    the program block (the program's prefix and name) and how the plan was chosen (the question's `plan_origin`,
    default "student"). `plans` maps a plan_id to the (validated ProgramPlan, full_name, prefix) the live API
    confirmed.
    中文：按 api/routes/chat.py 的方式组装一个问题的（提示词，上下文）。不带方案时方案块仍是 null；带方案时提示词
    和 /chat 一样带上方案：方案块里有项目全名和这些课的位置，年度规则按所选方案的目录年度取；4.9 起还有本问项目块
    （项目前缀和全名）和方案是怎么定的（问题的 plan_origin，默认 student）。plans 把 plan_id 映射到线上 API
    已核对过的（ProgramPlan 对象，项目全名，项目前缀）。"""
    from llm.prompts.chat_v4 import build_prompt, format_courses_block  # noqa: PLC0415
    from rag.answer_evidence import build_plan_context, course_answer_evidence  # noqa: PLC0415
    from rag.class_schedule import boston_today  # noqa: PLC0415
    from rag.retriever import SearchHit  # noqa: PLC0415
    from schemas.program_scope import resolve_scope  # noqa: PLC0415
    from schemas.unlisted_program import NOTICE  # noqa: PLC0415

    selection = question.get("plan")
    if selection is not None and not plans:
        raise ValueError(f"question {question['qid']}: a plan question needs its plan resolved first")
    plan, program_name, prefix = plans[selection["plan_id"]] if selection is not None else (None, None, None)
    # A plain course search gets no program block. 中文：只是搜课的问句，没有本问项目块。
    if prefix is not None and resolve_scope(question["query"], selected_program=prefix).action in ("search", "filter"):
        prefix = None
    parts = {course_id: course_parts(payloads[course_id]) for course_id in question["course_ids"]}
    hits = [SearchHit(course=course, score=1.0) for course, _, _ in parts.values()]
    # /chat marks the unverified seed only on the legacy path, never when it answers from a checked plan.
    # 中文：/chat 只在没有已核对方案、退回旧种子表时标「未核验的种子建议」。
    evidence = {course.course_id: course_answer_evidence(
        course, catalog, program_seed=question["route"] == "program" and plan is None,
        schedule_known=schedule is not None,
        requisites=(requisites if plan is None
                    else course_requisites(payloads[course.course_id], course, plan.catalog_year)))
        for course, catalog, requisites in parts.values()}
    today = today or boston_today()
    placements = build_plan_context(plan, [hit.course for hit in hits]) if plan is not None else None
    prompt = build_prompt(question["query"], hits, history=None, evidence=evidence,
                          retrieval_mode=question["route"], plan=plan,
                          notices=[code for code in question["notices"] if code != NOTICE],  # The page says that one.
                          plan_context=placements, program_name=program_name, program_prefix=prefix,
                          plan_origin=question.get("plan_origin", "student"), schedule=schedule, today=today,
                          asked_codes=question.get("asked_codes", ()))
    block = format_courses_block(hits, evidence, schedule=schedule, today=today)
    context = context_from_records(block, [item.model_dump(mode="json") for item in evidence.values()],
                                   lang=question["lang"], notices=question["notices"],
                                   prompt=prompt, asks_description=question.get("asks_description", False))
    return prompt, context


def context_to_json(context) -> dict:
    from dataclasses import asdict  # noqa: PLC0415

    return {key: sorted(value) if isinstance(value, frozenset) else list(value) if isinstance(value, tuple) else value
            for key, value in asdict(context).items()}


def context_from_json(data: dict):
    from eval.answer_checks import AnswerContext  # noqa: PLC0415

    values = {**data, "allowed_urls": frozenset(data["allowed_urls"]), "prompt_keys": frozenset(data["prompt_keys"]),
              "unstated_values": tuple(data["unstated_values"])}
    for name in ("course_codes", "unstated", "conflicts"):
        if name in values:
            values[name] = (None if name == "course_codes" and values[name] is None else
                            tuple(values[name]) if name == "course_codes" else
                            tuple(tuple(item) if name == "unstated" else (item[0], item[1], tuple(item[2]))
                                  for item in values[name]))
    if values.get("flat_prereqs") is not None:
        values["flat_prereqs"] = tuple((code, tuple(codes)) for code, codes in values["flat_prereqs"])
    if values.get("plan_codes") is not None:
        values["plan_codes"] = tuple(values["plan_codes"])  # Absent or null: no plan, as a context before it.
    if "extra_codes" in values:
        values["extra_codes"] = tuple(values["extra_codes"])
    return AnswerContext(**values)


def run_status(report: dict) -> str:
    """'dry run', 'complete' (every planned call returned an answer that was checked) or
    'incomplete' (a call failed, the call cap stopped the run early, or nothing was checked).
    A report written before planned_calls existed counts its model calls as the plan.
    中文：'dry run'、'complete'（计划的每次调用都有回答且检查过）或 'incomplete'（有调用失败、
    调用上限提前停止，或没有回答可检查）。没有 planned_calls 的旧报告把实际调用次数当作计划。"""
    if report.get("dry_run", report["model_calls"] == 0 and not report["records"]):
        return "dry run"
    answered = sum(1 for record in report["records"] if "checks" in record)
    return "complete" if 0 < answered == report.get("planned_calls", report["model_calls"]) else "incomplete"


def exit_code(report: dict) -> int:
    """0 complete (or a dry run) with no hard failure, 1 some answer failed a hard check,
    3 incomplete. 中文：0 完整（或空跑）且没有硬失败，1 有回答没过硬检查，3 不完整。"""
    from eval.answer_checks import HARD_FAILURES  # noqa: PLC0415

    if any(report["summary"][name] for name in HARD_FAILURES):
        return 1
    return 3 if report["status"] == "incomplete" else 0


def write_report(out: Path, report: dict) -> None:
    """results.json and summary.md from a report dict (shared by run and rescore)."""
    from eval.answer_checks import HARD_FAILURES, summarize  # noqa: PLC0415

    report["summary"] = summarize([record["checks"] for record in report["records"] if "checks" in record])
    report["status"] = run_status(report)
    (out / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    planned = report.get("planned_calls", report["model_calls"])
    requested = report.get("requested_model")
    thinking = report.get("requested_thinking")
    lines = [f"# Answer check · prompt {report['prompt_version']} · {report['status']}", "",
             f"chat_v4.py {report['chat_v4_sha256'][:12]} · {planned} planned · {report['model_calls']} model calls · "
             f"{report['errors']} errors · {report['summary']['answers']} answers checked · "
             f"requested model {requested or 'null'} · thinking {thinking or 'null'}", "",
             "| answer | hard failures | caveats missing | as reviewer-reported | unattributed | saved-copy sentences | "
             "model version | thinking tokens | prerequisite relation stated |",
             "|---|---|---|---|---|---|---|---|---|"]
    for record in report["records"]:
        if "checks" not in record:
            lines.append(f"| {record['qid']} run {record['run']} | error | | | | | | | |")
            continue
        version = record.get("model_version")
        mismatch = " **mismatch**" if version and requested and version != requested else ""
        tokens = record.get("thinking_tokens")
        checks = record["checks"]
        failed = ", ".join(name for name in HARD_FAILURES if checks[name]) or "none"
        # None: the saved context does not record the flat lists (an answer checked before 2.7). 中文：保存的上下文没记录平铺列表。
        relations = checks.get("prereq_relation_asserted")
        lines.append(f"| {record['qid']} run {record['run']} | {failed} | {', '.join(checks['caveats_missing']) or '—'} | "
                     f"{len(checks['estimates_as_reported'])} | "
                     f"{sum(item['kind'] == 'unattributed' for item in checks['estimates'])} | {checks['saved_copy_mentions']} | "
                     f"{version or '—'}{mismatch} | {tokens if tokens is not None else '—'} | "
                     f"{'not checked' if relations is None else len(relations)} |")
    if schedule := report.get("class_schedule"):
        lines += ["", f"Class schedule · {schedule['term']} · checked on {schedule['checked_on']} · "
                      f"SHA-256 {schedule['sha256']}"]
    lines += ["", "```json", json.dumps(report["summary"], ensure_ascii=False, indent=2), "```", ""]
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")


REPORT_TYPES = {"prompt_version": str, "chat_v4_sha256": str, "model_calls": int, "errors": int, "records": list}
OPTIONAL_REPORT_TYPES = {"planned_calls": int, "dry_run": bool}
CONTEXT_KEYS = ("lang", "allowed_urls", "prompt_keys", "unstated_values")
CONTEXT_FLAGS = ("has_rmp_data", "fetch_date_relevant", "no_catalog_relevant", "prereq_relevant", "program_notice")


def _is(value: object, kind: type) -> bool:
    return isinstance(value, kind) and not (kind is int and isinstance(value, bool))


def _context_ok(context: object) -> bool:
    """A saved AnswerContext as context_to_json writes it. 中文：context_to_json 写出的上下文形状。"""
    from dataclasses import fields  # noqa: PLC0415

    from eval.answer_checks import AnswerContext  # noqa: PLC0415

    if not isinstance(context, dict) or not set(CONTEXT_KEYS) <= set(context) <= {item.name for item in fields(AnswerContext)}:
        return False
    numeric = lambda value: type(value) in (int, float) and math.isfinite(value)
    return (context["lang"] in ("zh", "en")
            and all(_is(context[name], list) and all(_is(item, str) for item in context[name])
                    for name in ("allowed_urls", "prompt_keys"))
            and _is(context["unstated_values"], list)
            and all(numeric(value) for value in context["unstated_values"])
            and (context.get("schedule_url") is None or isinstance(context["schedule_url"], str)
                 and bool(context["schedule_url"].strip()))
            and all(isinstance(context[name], list) and all(isinstance(code, str) and code.strip()
                    for code in context[name]) for name in ("course_codes", "plan_codes", "extra_codes")
                    if name in context and (name == "extra_codes" or context[name] is not None))
            and all(name not in context or isinstance(context[name], list) and all(
                isinstance(item, list) and len(item) == 3 and isinstance(item[0], str)
                and item[1] in (("workload_hours_per_week", "difficulty_score") if name == "unstated"
                                else ("credits", "workload_hours_per_week", "difficulty_score"))
                and (numeric(item[2]) if name == "unstated" else isinstance(item[2], list) and all(map(numeric, item[2])))
                for item in context[name]) for name in ("unstated", "conflicts"))
            and (context.get("flat_prereqs") is None or isinstance(context["flat_prereqs"], list) and all(
                isinstance(item, list) and len(item) == 2 and isinstance(item[0], str) and isinstance(item[1], list)
                and all(isinstance(code, str) for code in item[1]) for item in context["flat_prereqs"]))
            and all(_is(context[flag], bool) for flag in CONTEXT_FLAGS if flag in context))


def load_report(results: Path) -> dict:
    """A saved results.json, checked for the shape and types rescoring needs, so a bad file is a
    setup error (exit 2) while a bug in the checks themselves keeps its traceback. 中文：读取保存的
    results.json 并检查重评需要的形状和类型：文件不对是准备阶段的错误（退出码 2），检查本身的错误仍
    保留 traceback。"""
    report = json.loads(results.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or not all(_is(report.get(key), kind) for key, kind in REPORT_TYPES.items()) or not all(
            _is(report[key], kind) for key, kind in OPTIONAL_REPORT_TYPES.items() if key in report):
        raise ValueError(f"not a results.json: it needs {', '.join(REPORT_TYPES)} with their types")
    for index, record in enumerate(report["records"]):
        if not isinstance(record, dict) or not _is(record.get("qid"), str) or not _is(record.get("run"), int):
            raise ValueError(f"record {index} needs a text qid and a numeric run")
        if "answer" in record:
            if not _is(record["answer"], str) or not _context_ok(record.get("context")):
                raise ValueError(f"record {index}: an answer needs to be text, with its saved context")
        elif "checks" in record:
            raise ValueError(f"record {index} has checks but no answer to recheck")
    return report


def rescore(results: Path, report: dict | None = None, *, out: Path) -> dict:
    """Re-run the current checks on saved answers (no API or model calls), e.g. after tuning a
    detector. 中文：用当前的检查重新评一遍已保存的回答（不调 API、不调模型），比如调整检测规则之后。"""
    from eval.answer_checks import check_answer  # noqa: PLC0415

    report = copy.deepcopy(load_report(results) if report is None else report)
    report["rescore_of"] = {"path": str(results), "sha256": hashlib.sha256(results.read_bytes()).hexdigest(),
                            "checker_version_before": report.get("checker_version")}
    report.update(checker_identity())
    report["checker_version_after"] = report["checker_version"]
    report.setdefault("evidence_layer", "legacy_unknown")
    for record in report["records"]:
        if "answer" not in record:
            continue
        if not record["answer"].strip():
            # Normalize legacy blanks to failed calls, also on a second rescore.
            del record["answer"]
            record.pop("checks", None)
            if "error" not in record:
                record["error"] = "blank answer"
                report["errors"] += 1
            continue
        record["checks"] = check_answer(record["answer"], context_from_json(record["context"]))
    report["rescored_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    out.mkdir(parents=True, exist_ok=False)
    write_report(out, report)
    return report


QUESTION_KEYS = ("qid", "lang", "query", "course_ids", "route", "notices")
# How /chat chose the plan (api/program_scope.RequestScope.plan_origin); a plan question may name one.
# 中文：/chat 的方案是怎么定的（学生点选、唯一一份、版本等价、句子点名），带方案的问题可以写明，默认学生点选。
PLAN_ORIGINS = ("student", "unique", "equivalent", "named")
# A qid names the output files (prompts/<qid>.txt, answers/<qid>_run<n>.md).
# 中文：qid 用作输出文件名（prompts/<qid>.txt、answers/<qid>_run<n>.md）。
QID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def validate_questions(questions: object, *, plan_questions: bool = False) -> list[dict]:
    """A --questions file must be a non-empty list of questions shaped like DEFAULT_QUESTIONS; a bad
    one is a setup error, found before any request. A question may carry a plan, and the
    two groups never mix: `plan_questions` (--plan-questions) means every question carries a PlanSelection,
    without it no question may carry one. 中文：--questions 文件必须是非空列表，每个问题的形状和
    DEFAULT_QUESTIONS 一样；不合格是准备阶段的错误，在发任何请求之前就发现。问题可以带方案，
    两组绝不混在一起：给了 --plan-questions 就每个问题都要带一个 PlanSelection，没给就任何问题都不许带。"""
    from schemas.course import canonical_course_code  # noqa: PLC0415
    from schemas.plan_selection import PlanSelection  # noqa: PLC0415

    if not isinstance(questions, list) or not questions:
        raise ValueError("the questions file must hold a non-empty JSON list")
    seen: set[str] = set()
    for index, question in enumerate(questions):
        if not isinstance(question, dict) or any(key not in question for key in QUESTION_KEYS):
            raise ValueError(f"question {index} needs the keys {', '.join(QUESTION_KEYS)}")
        qid = question["qid"]
        # Unique ignoring case too: on a case-insensitive file system (Windows, /mnt in WSL, macOS)
        # "Q1" and "q1" would write the same files. 中文：不分大小写也要唯一：在不分大小写的文件系统上
        # （Windows、WSL 的 /mnt、macOS），"Q1" 和 "q1" 会写到同一些文件。
        if not isinstance(qid, str) or not QID.fullmatch(qid) or qid.casefold() in seen:
            raise ValueError(f"question {index}: qid must be unique, 1-64 letters, digits, _ or - (it names files)")
        seen.add(qid.casefold())
        if question["lang"] not in ("zh", "en") or question["route"] not in ("alias", "hybrid", "program"):
            raise ValueError(f"question {index}: lang must be zh or en, route alias, hybrid or program")
        ids = question["course_ids"]
        if not isinstance(ids, list) or not ids or not all(isinstance(cid, str) and cid for cid in ids):
            raise ValueError(f"question {index}: course_ids must be a non-empty list of course IDs")
        if not isinstance(question["notices"], list):
            raise ValueError(f"question {index}: notices must be a list")
        if not isinstance(question.get("asks_description", False), bool):
            raise ValueError(f"question {index}: asks_description must be boolean")
        asked = question.get("asked_codes", [])
        if not isinstance(asked, list) or not all(isinstance(code, str) and code == canonical_course_code(code)
                                                  for code in asked):
            raise ValueError(f"question {index}: asked_codes must be a list of canonical course codes")
        selection = question.get("plan")
        if selection is None:
            if plan_questions:
                raise ValueError(f"question {index}: --plan-questions asks plan questions, so each question "
                                 "needs a plan (the built-in group is PLAN_QUESTIONS)")
            if "plan_origin" in question:
                raise ValueError(f"question {index}: plan_origin belongs to a plan question")
            continue
        if question.get("plan_origin", "student") not in PLAN_ORIGINS:
            raise ValueError(f"question {index}: plan_origin must be one of {', '.join(PLAN_ORIGINS)}")
        if not plan_questions:
            raise ValueError(f"question {index}: a question with a plan is a plan question; ask it with "
                             "--plan-questions")
        try:
            PlanSelection.model_validate(selection)
        except ValueError as exc:
            raise ValueError(f"question {index}: plan must be a PlanSelection (program_id, plan_id, campus, "
                             f"catalog_year, pathway, concentration, plan_content_sha256): {exc}") from exc
    return questions


def prepare(questions: list[dict], payloads: dict[str, dict], *, plans: dict[str, tuple] | None = None,
            schedule=None, today: date | None = None) -> list[tuple[dict, str, object]]:
    """(question, prompt, context) for every question, built before the first model call, so a bad
    question or payload stops the run before it costs anything. `plans` is the confirmed plan_id ->
    (ProgramPlan, full_name, prefix) map a plan run resolved from the live API.
    中文：在第一次调用模型之前先为每个问题构造（问题，提示词，上下文），坏的问题或数据在花钱之前就让运行停下。
    plans 是带方案的运行从线上 API 核对好的 plan_id ->（ProgramPlan，项目全名，项目前缀）映射。"""
    from rag.class_schedule import boston_today  # noqa: PLC0415

    today = today or boston_today()
    return [(question, *build_case(question, payloads, plans=plans, schedule=schedule, today=today))
            for question in questions]


def _check_output_dir(out: Path) -> None:
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise FileExistsError(f"--out {out} is in use; choose a new or empty directory")


def save_prompts(out: Path, cases: list[tuple[dict, str, object]]) -> None:
    """Create the output folders and write every prompt and context, before the first model call.
    中文：建好输出目录并写出全部提示词和上下文，在第一次调用模型之前。"""
    _check_output_dir(out)
    for name in ("answers", "prompts"):
        (out / name).mkdir(parents=True, exist_ok=False)
    for question, prompt, context in cases:
        (out / "prompts" / f"{question['qid']}.txt").write_text(prompt, encoding="utf-8")
        (out / "prompts" / f"{question['qid']}.context.json").write_text(
            json.dumps(context_to_json(context), ensure_ascii=False, indent=2), encoding="utf-8")


def redact(message: str, secret: str | None) -> str:
    if secret:
        message = message.replace(secret, "[REDACTED]")
    return re.sub(r"AIza[0-9A-Za-z_\-]{20,}", "[REDACTED]", message)


def run(questions: list[dict], payloads: dict[str, dict], *, out: Path, runs: int, max_calls: int,
        stream_fn: Callable[[str], Iterable[str]] | None, secret: str | None = None,
        plans: dict[str, tuple] | None = None) -> dict:
    """Ask each question `runs` times (stream_fn None = dry run: prompts only) and check every answer."""
    cases = prepare(questions, payloads, plans=plans)
    save_prompts(out, cases)
    return _run_cases(cases, out=out, runs=runs, max_calls=max_calls, stream_fn=stream_fn, secret=secret)


def _run_cases(cases, *, out: Path, runs: int, max_calls: int, stream_fn, secret, schedule_info=None) -> dict:
    from eval.answer_checks import check_answer  # noqa: PLC0415
    from llm.prompts.chat_v4 import PROMPT_VERSION  # noqa: PLC0415

    model = thinking = None
    if stream_fn is not None:
        from config import settings  # noqa: PLC0415

        model, thinking = settings.gemini_answer_model, settings.gemini_answer_thinking
    records, calls = [], 0
    for question, prompt, context in cases:
        for attempt in range(1, runs + 1 if stream_fn else 1):
            if calls >= max_calls:
                break
            calls += 1
            record = {"qid": question["qid"], "run": attempt, "lang": question["lang"], "query": question["query"],
                      "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                      "context": context_to_json(context)}
            if question.get("plan"):  # The plan the question asked with, exactly as it was named.
                record["plan"] = dict(question["plan"])  # 中文：问题带着哪个方案问的，照原样记下。
            try:
                stream = stream_fn(prompt)
                answer = "".join(stream)
                if not answer.strip():
                    raise ValueError("blank answer")
            except Exception as exc:  # noqa: BLE001 - recorded, never raised with the key in it
                record["error"] = redact(f"{type(exc).__name__}: {exc}", secret)[:500]
                records.append(record)
                continue
            fields = getattr(stream, "log_fields", {})
            record.update(answer=answer, model_version=fields.get("model_version"),
                          thinking_tokens=fields.get("thinking_tokens"))
            record["checks"] = check_answer(answer, context)
            name = f"{question['qid']}_run{attempt}.md"
            (out / "answers" / name).write_text(f"<!-- {question['query']} -->\n\n{answer}\n", encoding="utf-8")
            records.append(record)
    chat_v4 = PROJECT_ROOT / "llm/prompts/chat_v4.py"
    report = {
        **checker_identity(), **code_identity(),
        "evidence_layer": "live_model" if stream_fn else "live_api",
        "prompt_version": PROMPT_VERSION,
        "chat_v4_sha256": hashlib.sha256(chat_v4.read_bytes()).hexdigest(),
        "started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dry_run": stream_fn is None,
        "requested_model": model, "requested_thinking": thinking,
        "class_schedule": schedule_info,
        "planned_calls": len(cases) * runs if stream_fn else 0,
        "model_calls": calls if stream_fn else 0,
        "errors": sum(1 for record in records if "error" in record),
        "records": records,
    }
    write_report(out, report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--api-base", help="live API base URL (GET /course/{id}, and GET /programs/{program_id} "
                                           "with --plan-questions)")
    parser.add_argument("--out", type=Path, help="new or empty output directory (new only for --rescore)")
    parser.add_argument("--rescore", type=Path, metavar="RESULTS_JSON",
                        help="re-check the answers saved in a previous results.json; no API or model calls")
    parser.add_argument("--eval-run", default=f"answer-eval-{datetime.now(timezone.utc):%Y%m%d}",
                        help="X-Eval-Run tag for the GET requests")
    parser.add_argument("--questions", type=Path,
                        help="JSON list of questions (default: DEFAULT_QUESTIONS, or PLAN_QUESTIONS with --plan-questions)")
    parser.add_argument("--class-schedule", type=Path, metavar="FILE", help="include the site's class schedule JSON")
    parser.add_argument("--plan-questions", action="store_true",
                        help="ask the selected-plan question group instead of the default one; each question "
                             "carries a plan the live API must confirm (GET /programs/{program_id})")
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--max-calls", type=int, default=25)
    parser.add_argument("--dry-run", action="store_true",
                        help="build and save the prompts and contexts, no model calls")
    args = parser.parse_args(argv)
    if args.runs < 1 or args.max_calls < 1:
        parser.error("--runs and --max-calls must be at least 1")
    # A missing or malformed input file, or a payload that does not fit, is a setup error (2), not
    # a hard failure (1). 中文：输入文件缺失或格式不对、数据对不上，都是准备阶段的错误（2），不是硬失败（1）。
    setup_errors = (OSError, ValueError, KeyError, TypeError)
    if args.rescore:
        try:
            saved = load_report(args.rescore)
            if args.out is None:
                raise ValueError("--rescore requires --out with a new directory")
            if args.out.exists():
                raise FileExistsError("--out must be a new directory")
        except setup_errors as exc:
            print(f"setup error: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
        try:
            report = rescore(args.rescore, saved, out=args.out)
        except OSError as exc:
            print(f"setup error: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
        print(json.dumps({"rescored": str(args.rescore), "status": report["status"], "summary": report["summary"]},
                         ensure_ascii=False))
        return exit_code(report)
    if not args.api_base or not args.out:
        parser.error("--api-base and --out are required unless --rescore is given")

    import httpx  # noqa: PLC0415

    headers = {"X-Eval-Run": args.eval_run, "User-Agent": "neu-compass-answer-eval/1"}
    try:
        _check_output_dir(args.out)
        # The two groups never mix, and a question that does not fit the flag is a setup error found here,
        # before any request. 中文：两组绝不混在一起；和这个标记对不上的问题在这里就是准备阶段的错误，在任何请求之前。
        questions = (validate_questions(json.loads(args.questions.read_text(encoding="utf-8")),
                                        plan_questions=args.plan_questions) if args.questions
                     else (PLAN_QUESTIONS if args.plan_questions else DEFAULT_QUESTIONS))
        schedule = schedule_info = None
        if args.class_schedule:
            from schemas.class_schedule import ClassSchedule  # noqa: PLC0415

            data = args.class_schedule.read_bytes()
            schedule = ClassSchedule.model_validate_json(data)
            schedule_info = {"sha256": hashlib.sha256(data).hexdigest(), "term": schedule.term.name,
                             "checked_on": schedule.checked_on.isoformat()}
        with httpx.Client(base_url=args.api_base.rstrip("/"), headers=headers, timeout=30.0) as client:
            payloads = fetch_courses(client, (cid for question in questions for cid in question["course_ids"]))
            # Only a plan run reads the programs; a default run asks for courses and nothing else.
            plans = fetch_plans(client, questions) if args.plan_questions else None
        # Every prompt and context is built and saved (folders created) before the first model call.
        cases = prepare(questions, payloads, plans=plans, schedule=schedule)
        save_prompts(args.out, cases)
    except (*setup_errors, RuntimeError, httpx.HTTPError) as exc:
        print(f"setup error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    stream_fn, secret = None, None
    if not args.dry_run:
        from config import settings  # noqa: PLC0415
        from llm.gemini_client import generate_text_stream  # noqa: PLC0415

        stream_fn, secret = generate_text_stream, settings.gemini_api_key
    report = _run_cases(cases, out=args.out, runs=args.runs, max_calls=args.max_calls,
                        stream_fn=stream_fn, secret=secret, schedule_info=schedule_info)
    print(json.dumps({"prompt_version": report["prompt_version"], "status": report["status"],
                      "planned_calls": report["planned_calls"], "model_calls": report["model_calls"],
                      "errors": report["errors"], "summary": report["summary"]}, ensure_ascii=False))
    print(f"report: {args.out / 'summary.md'}")
    return exit_code(report)


if __name__ == "__main__":
    sys.exit(main())
