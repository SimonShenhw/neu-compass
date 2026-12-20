"""Fixed scope cases and pre-N4 observations after an alias miss, with no live services."""

from __future__ import annotations

import ast
import json
import re
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from llm.query_filter_extractor import KNOWN_PROGRAM_PREFIXES, extract_filters_adaptive

ROOT = Path(__file__).resolve().parents[1]
CASE_FILE = ROOT / "eval/n4_program_scope_cases_v1.json"
PROGRAMS = {"CS", "DS", "INFO", "AAI"}
CANDIDATES = (
    {f"program:{p}" for p in PROGRAMS}
    | {f"department:{p}" for p in KNOWN_PROGRAM_PREFIXES}
    | {"other_program", "other_department", "plan:CS-standard", "plan:CS-Align"}
)
CASE_KEYS = {
    "case_id", "rule", "category", "lang", "selected_program", "query", "status", "expected", "why",
}
CLARIFICATION = {
    "channels": ["chat", "search"], "result": "needs_confirmation",
    "ui": "candidate_buttons", "retry_original_query": True,
}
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


def _isolated_function(source, name, constants, **bindings):
    """Load just the named definition and its regex constants from this checkout.

    Importing the route would initialize the API dependency graph. No module imports,
    decorators, routers or client setup from either source file are executed here.
    """
    path = ROOT / source
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id in constants:
                nodes.append(node)
        if isinstance(node, ast.FunctionDef) and node.name == name and not node.decorator_list:
            nodes.append(node)
    if len(nodes) != len(constants) + 1:
        raise RuntimeError(f"review offline dependencies for {name}")
    namespace = {"re": re, **bindings}
    # Inherit postponed annotations so the route's API types aren't needed.
    exec(compile(ast.Module(body=nodes, type_ignores=[]), source, "exec"), namespace)
    return namespace[name]


class _LookupRequiredError(Exception):
    """Stop before resolving a prefix or reading plan records."""


class _ConflictError(Exception):
    """Capture the reason raised by the real conflict branch."""


def _stop_lookup(value):
    raise _LookupRequiredError(value)


def _chat_probe():
    return _isolated_function(
        "api/routes/chat.py", "_retrieve",
        {"_SAME_SENTENCE", "_ZH_BASICS", "_ZH_CHOOSING", "_FOUNDATIONAL_INTENT_RE"},
        extract_filters_adaptive=extract_filters_adaptive,
        build_hard_filters=lambda req: {},
        normalize_query_to_course_ids=lambda query, alias_repo: [],
        ChatConflict=_ConflictError,
        ProgramPlanRepository=_stop_lookup,
        log=SimpleNamespace(info=lambda *args, **kwargs: None),
        query_fields=lambda *args: {},
    )


def _observe_chat(retrieve, query, selected):
    # The page supplies an already valid program. No history, plan revision or manual filters.
    req = SimpleNamespace(query=query, program_id=selected, context_course_ids=[], k=10)
    programs = SimpleNamespace(
        get_program=lambda key: SimpleNamespace(prefix=key, program_id=key),
        find_by_prefix=_stop_lookup,
    )
    hybrid = SimpleNamespace(search=lambda *args, **kwargs: [])
    try:
        _, _, filters, _ = retrieve(req, None, None, hybrid, None, programs, None)
    except _ConflictError as exc:
        return {"stage": "conflict", "notice": exc.args[0], "prefix": None, "candidates": []}
    except _LookupRequiredError as exc:
        # With no selection, even program_ambiguous depends on database contents.
        return {
            "stage": "plan_lookup" if selected else "program_lookup",
            "lookup_prefix": selected or exc.args[0],
            "notice": None if selected else "unknown",
            "prefix": None,
        }
    return {"stage": "hybrid", "notice": None, "prefix": filters.get("primary_code_prefix")}


def _verdict(case, chat, search_prefix):
    """Only grade observable routing, never infer an answer from a database lookup."""
    if case["status"] == "规则没定":
        return "undecided"
    if chat["stage"] in ("program_lookup", "plan_lookup"):
        # An already wrong target cannot be fixed by completing that lookup.
        if all(item["action"] == "plan" and item["program"] != chat["lookup_prefix"]
               for item in case["expected"]):
            return "fail"
        if chat["stage"] == "plan_lookup" and all(item["action"] == "clarify" for item in case["expected"]):
            return "fail"  # Selected identity passed the conflict check without asking.
        return "unverified"
    if chat["stage"] == "conflict":
        # Legacy conflict text has no candidate choices. It fails even when stopping was correct.
        return "fail"
    for item in case["expected"]:
        # Both paths reached retrieval. Neither can give a plan or ask for confirmation here.
        if item["action"] == "search" and chat["prefix"] is None and search_prefix is None:
            return "pass"
        if item["action"] == "filter" and [chat["prefix"]] == [search_prefix] == item["prefixes"]:
            return "pass"
    return "fail"


def run_eval():
    bundle = load_cases()
    candidates = _isolated_function(
        "rag/query_normalizer.py", "_extract_candidates",
        {"_FULL_CODE_RE", "_NUMERIC_CODE_RE", "MAX_WHOLE_QUERY_LEN"},
    )
    retrieve = _chat_probe()
    rows = []
    for case in bundle["cases"]:
        query = case["query"]
        # Same post-alias extraction and filter conversion as search.py, before retrieval.
        extracted = extract_filters_adaptive(query, llm_fn=None)
        filters = {} if extracted.is_empty() else extracted.to_hard_filter()
        search_prefix = filters.get("primary_code_prefix")
        chat = _observe_chat(retrieve, query, case["selected_program"])
        rows.append({
            **case,
            "alias_candidates": candidates(query),
            "extracted_prefix": extracted.program_prefix,
            "search": {"prefix": search_prefix, "notice": None},
            "chat": chat,
            "verdict": _verdict(case, chat, search_prefix),
        })
    counts = {}
    for rule in range(1, 6):
        group = Counter(row["verdict"] for row in rows if row["rule"] == rule)
        counts[str(rule)] = {key: group[key] for key in VERDICTS}
    return {
        "case_set_version": bundle["case_set_version"],
        "layer": "post_alias_miss_no_history_no_manual_filters_valid_selection",
        "clarification": bundle["clarification"],
        "preserve_page_selection": bundle["preserve_page_selection"],
        "by_rule": counts,
        "total": {key: sum(group[key] for group in counts.values()) for key in VERDICTS},
        "cases": rows,
    }
