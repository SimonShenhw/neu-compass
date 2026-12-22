"""Evaluate the shared scope decision against the fixed corpus and optional baseline.

中文：直接评测共用纯函数，可按问句编号与改前报告逐条对齐。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from schemas.program_names import KNOWN_PROGRAM_PREFIXES
from schemas.program_scope import ScopeDecision, resolve_scope

ROOT = Path(__file__).resolve().parents[1]
CASE_FILE = ROOT / "eval/n4_program_scope_cases_v1.json"
PROGRAMS = {"CS", "DS", "INFO", "AAI"}
CANDIDATES = (
    {f"program:{p}" for p in PROGRAMS}
    | {f"department:{p}" for p in KNOWN_PROGRAM_PREFIXES}
    | {"other_program", "other_department"}
    | {"plan:CS-standard", "plan:CS-Align", "plan:AAI-standard", "plan:AAI-Connect"}
)
CASE_KEYS = {
    "case_id", "rule", "category", "lang", "selected_program", "query", "status", "expected", "why",
}
CLARIFICATION = {
    "channels": ["chat", "search"], "result": "needs_confirmation",
    "ui": "candidate_buttons", "retry_original_query": True,
}
BEFORE_LAYER = "post_alias_miss_no_history_no_manual_filters_valid_selection"
VERDICTS = ("pass", "fail", "unverified", "undecided")


def _valid_options(items, allowed, low, high):
    return (
        isinstance(items, list) and low <= len(items) <= high
        and all(isinstance(x, str) and x in allowed for x in items)
        and len(set(items)) == len(items)
    )


def _validate_action(item, case_id):
    if not isinstance(item, dict):
        raise ValueError(f"{case_id}: expected an action object")
    action = item.get("action")
    keys = set(item)
    if action == "search" and keys == {"action"}:
        return
    if (action in ("filter", "exclude") and keys == {"action", "prefixes"}
            and _valid_options(item["prefixes"], KNOWN_PROGRAM_PREFIXES, 1, 12)):
        return
    if (action == "plan" and keys == {"action", "program"}
            and isinstance(item["program"], str) and item["program"] in PROGRAMS):
        return
    if (action == "plan_intersection" and keys == {"action", "programs"}
            and _valid_options(item["programs"], PROGRAMS, 2, 4)):
        return
    if (action == "clarify" and keys == {"action", "candidates"}
            and _valid_options(item["candidates"], CANDIDATES, 2, 3)):
        return
    raise ValueError(f"{case_id}: invalid scope action")


def _validate_cases(cases):
    if not isinstance(cases, list) or not 50 <= len(cases) <= 80:
        raise ValueError("expected 50 to 80 cases")
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or set(case) != CASE_KEYS or not all(
            isinstance(case[k], str) and case[k].strip() for k in ("case_id", "category", "query", "why")
        ):
            raise ValueError("invalid case fields")
        cid = case["case_id"]
        if not re.fullmatch(r"n4_[0-9]{3}", cid) or cid in seen:
            raise ValueError(f"{cid}: invalid or duplicate case_id")
        seen.add(cid)
        if type(case["rule"]) is not int or case["rule"] not in range(1, 6):
            raise ValueError(f"{cid}: invalid rule")
        selected = case["selected_program"]
        if selected is not None and (not isinstance(selected, str) or selected not in PROGRAMS):
            raise ValueError(f"{cid}: invalid selection")
        if case["lang"] not in ("zh", "en") or case["status"] not in ("fixed", "规则没定"):
            raise ValueError(f"{cid}: invalid language or status")
        options = case["expected"]
        if not isinstance(options, list) or not options or (case["status"] == "规则没定" and len(options) != 2):
            raise ValueError(f"{cid}: missing alternatives")
        for item in options:
            _validate_action(item, cid)
        unique = {
            (item["action"], tuple(sorted(item.get("prefixes", item.get("programs", [])))),
             item.get("program"), tuple(sorted(item.get("candidates", []))))
            for item in options
        }
        if len(unique) != len(options):
            raise ValueError(f"{cid}: duplicate alternatives")


def load_cases():
    bundle = json.loads(CASE_FILE.read_text(encoding="utf-8"))
    if (
        not isinstance(bundle, dict)
        or set(bundle) != {"case_set_version", "clarification", "preserve_page_selection", "cases"}
        or bundle["case_set_version"] != "n4-program-scope-v1"
        or bundle["clarification"] != CLARIFICATION
        or bundle["preserve_page_selection"] is not True
    ):
        raise ValueError("invalid N4 case contract")
    _validate_cases(bundle["cases"])
    return bundle


def _action(decision: ScopeDecision) -> dict:
    """Keep unexpected constraints visible. 中文：多余限制也必须参与比对。"""
    # The corpus labels a negative-only filter as "exclude".
    # 中文：生产决策只用一对正负集合，规格表单独命名纯排除。
    negative_only = decision.action == "filter" and not decision.include and bool(decision.exclude)
    item = {"action": "exclude" if negative_only else decision.action}
    if decision.include:
        item["prefixes"] = list(decision.include)
    if decision.exclude:
        item["prefixes" if negative_only else "exclude"] = list(decision.exclude)
    if decision.program is not None:
        item["program"] = decision.program
    if decision.candidates:
        item["candidates"] = list(decision.candidates)
    return item


def _verdict(case: dict, actual: dict) -> str:
    if case["status"] == "规则没定":
        return "undecided"
    # Sort lists, never convert to sets. Repeated IDs must still fail.
    # 中文：只忽略顺序。重复编号、遗漏项和多余项都会导致整项不匹配。
    def ordered(item):
        return {k: sorted(v) if isinstance(v, list) else v for k, v in item.items()}

    for option in case["expected"]:
        if ordered(actual) == ordered(option):
            return "pass"
    return "fail"


def _counts(rows, **filters):
    counts = Counter(
        row["verdict"] for row in rows if all(row[k] == v for k, v in filters.items())
    )
    return {key: counts[key] for key in VERDICTS}


def _by_rule(rows):
    return {str(rule): _counts(rows, rule=rule) for rule in range(1, 6)}


def _baseline_index(before: dict, bundle: dict) -> dict[str, str]:
    """Reject drift before comparing results. 中文：核对两边的分母、输入和预期。"""
    if (
        not isinstance(before, dict) or before.get("layer") != BEFORE_LAYER
        or before.get("case_set_version") != bundle["case_set_version"]
        or before.get("clarification") != bundle["clarification"]
        or before.get("preserve_page_selection") is not True
        or not isinstance(before.get("cases"), list)
    ):
        raise ValueError("invalid baseline contract")

    cases = {case["case_id"]: case for case in bundle["cases"]}
    index = {}
    for row in before["cases"]:
        cid = row.get("case_id") if isinstance(row, dict) else None
        if not isinstance(cid, str) or cid not in cases or cid in index:
            raise ValueError("unknown or duplicate baseline case_id")
        if not CASE_KEYS.issubset(row) or any(row[k] != cases[cid][k] for k in CASE_KEYS):
            raise ValueError(f"{cid}: baseline case differs from the corpus")
        if row.get("verdict") not in VERDICTS:
            raise ValueError(f"{cid}: invalid baseline verdict")
        index[cid] = row["verdict"]
    if index.keys() != cases.keys():
        raise ValueError("missing baseline cases")
    if before.get("total") != _counts(before["cases"]) or before.get("by_rule") != _by_rule(before["cases"]):
        raise ValueError("inconsistent baseline counts")
    return index


def run_eval(before: dict | None = None) -> dict:
    """Grade decisions only. 中文：这里只判范围，不推断取证、页面或回答是否正确。"""
    bundle = load_cases()
    baseline = _baseline_index(before, bundle) if before is not None else {}
    rows = []
    for case in bundle["cases"]:
        decision = resolve_scope(
            case["query"], selected_program=case["selected_program"], lang=case["lang"],
        )
        actual = _action(decision)
        verdict = _verdict(case, actual)
        row = {
            **case,
            "actual": actual,
            "intent": decision.intent,
            "course_focus": list(decision.course_focus),
            "background": list(decision.background),
            "reason": decision.reason,
            "notices": list(decision.notices),
            "missing_plan_for": decision.missing_plan_for,
            "verdict": verdict,
        }
        if before is not None:
            previous = baseline[case["case_id"]]
            row.update(before_verdict=previous, transition=f"{previous}->{verdict}")
        rows.append(row)

    report = {
        "case_set_version": bundle["case_set_version"],
        "layer": "scope_decision",
        "clarification": bundle["clarification"],
        "preserve_page_selection": bundle["preserve_page_selection"],
        "by_rule": _by_rule(rows),
        "by_language": {lang: _counts(rows, lang=lang) for lang in ("zh", "en")},
        "total": _counts(rows),
        "cases": rows,
    }
    if before is not None:
        report.update(
            before_layer=before["layer"], before_total=before["total"],
            transitions=dict(Counter(row["transition"] for row in rows)),
        )
    return report
