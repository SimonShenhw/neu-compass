"""Score server notices without retrieval or generation. 中文：离线核对固定说明，不查库、不调模型。"""

from __future__ import annotations

import argparse
import json
import runpy
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "eval"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def regression_questions():
    """Reuse the actual tables, including repeated questions. 中文：直接读原表，保留重复问句。"""
    from eval.n4_program_scope import load_cases

    for case in load_cases()["cases"]:
        yield case["case_id"], case["query"], case["selected_program"]
    review = runpy.run_path(str(ROOT / "tests/test_n4_program_scope_review.py"))
    for i, (query, selected, _) in enumerate(review["REVIEW_TABLE"]):
        yield f"review_{i}", query, selected
    for case in _read(DATA / "route_cases_v1.json")["cases"]:
        for i, turn in enumerate(case["turns"]):
            request = turn["request"]
            selected = {"synthetic-cs-standard": "CS", "synthetic-cs-align": "CS",
                        "synthetic-ds": "DS"}.get(request.get("program_id"))
            yield f"{case['case_id']}_{i}", request["query"], selected
    for filename in ("test_set.json", "test_set_v03.json", "test_set_v031.json", "test_set_v04.json"):
        for row in _read(DATA / filename)["queries"]:
            yield f"{filename}/{row['query_id']}", row["query"], None


def regression():
    from schemas.program_scope import resolve_scope

    rows = list(regression_questions())
    unexpected = [
        key for key, query, selected in rows
        if resolve_scope(query, selected_program=selected).notice_line
    ]
    return {"total": len(rows), "false_positives": unexpected, "passed": not unexpected}


def load_table(path, *, blind=False):
    from schemas.program_names import PLAN_PROGRAMS

    cases = _read(path)["cases"]
    if not isinstance(cases, list) or len(cases) != (40 if blind else 60):
        raise ValueError("expected 40 blind cases or 60 development cases")
    ids = set()
    for row in cases:
        key, expected = row["case_id"], row["expected"]
        names = expected.get("names", [])
        if (not isinstance(key, str) or not key.strip() or key in ids
                or row["selected_program"] not in (None, *PLAN_PROGRAMS)
                or row["lang"] not in ("zh", "en") or not row["query"].strip()
                or expected["line"] not in (None, "P", "S")
                or not isinstance(names, list) or not all(isinstance(n, str) and n.strip() for n in names)
                or bool(names) != bool(expected["line"])):
            raise ValueError(f"invalid or duplicate case: {key}")
        ids.add(key)
    return cases


def score(cases, *, blind=False, redundant=None):
    from schemas.program_scope import resolve_scope
    from schemas.unlisted_program import clean_name

    false_positives, missed, wrong = [], [], []
    positives = 0
    for case in cases:
        key, expected = case["case_id"], case["expected"]
        decision = resolve_scope(case["query"], selected_program=case["selected_program"])
        line = decision.notice_line
        if not expected["line"]:
            if line:
                false_positives.append(key)
            continue
        positives += 1
        if not line:
            missed.append(key)
        elif (line != expected["line"] or decision.lang != case["lang"]
              or [clean_name(n) for n in decision.unlisted_names[:2]] != expected["names"][:2]
              or (len(decision.unlisted_names) > 2) != (len(expected["names"]) > 2)):
            wrong.append(key)
    # Both sets report misses. Only the blind set can accept one manually reviewed extra notice.
    # 中文：两套题的漏报都只计数。仅盲测允许人工核实一条属实但多余的提示。
    if blind:
        passed = not wrong and (not false_positives or false_positives == [redundant])
    else:
        passed = not wrong and not false_positives
    return {
        "total": len(cases), "languages": Counter(c["lang"] for c in cases),
        "positives": positives, "negatives": len(cases) - positives,
        "false_positives": false_positives, "missed": missed, "miss_count": len(missed),
        "wrong_line_or_echo": wrong, "passed": passed,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--blind", type=Path, help="independent 40-case JSON table")
    parser.add_argument("--redundant", help="blind case ID manually verified as true but unnecessary")
    args = parser.parse_args(argv)
    if args.redundant and not args.blind:
        parser.error("--redundant requires --blind")
    try:
        report = {
            "regression": regression(),
            "development": score(load_table(DATA / "unlisted_program_cases_v1.json")),
        }
        if args.blind:
            report["blind"] = score(load_table(args.blind, blind=True), blind=True, redundant=args.redundant)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(not all(result["passed"] for result in report.values()))


if __name__ == "__main__":
    raise SystemExit(main())
