"""One SQLite metadata-filter contract for hybrid retrieval and exact shortcuts.

中文：混合检索与精确入口共用同一套 SQLite 元数据筛选规则。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from schemas.program_names import KNOWN_PROGRAM_PREFIXES
from schemas.program_scope import ScopeDecision

ELIGIBLE_STATUS = "indexed"


def _prefixes(values: Sequence[str]) -> list[str]:
    if isinstance(values, str) or any(
        not isinstance(value, str) or value.upper() not in KNOWN_PROGRAM_PREFIXES for value in values
    ):
        raise ValueError("unknown program prefix")
    return list(dict.fromkeys(value.upper() for value in values))


def scope_filters(decision: ScopeDecision) -> dict[str, object]:
    """Only providers narrow retrieval. 中文：学生身份和方案项目绝不转成开课方筛选。"""
    if decision.action not in ("filter", "plan"):
        return {}
    # Apply a named provider even on context/alias paths, always before top-k.
    # 中文：方案题的开课方约束同样用于上下文和课号入口，统一在截断前生效。
    include = _prefixes(decision.course_focus if decision.action == "plan" else decision.include)
    exclude = _prefixes(decision.exclude)
    result: dict[str, object] = {}
    if len(include) == 1:
        result["primary_code_prefix"] = include[0]
    elif include:
        result["primary_code_prefixes"] = include
    if exclude:
        result["excluded_code_prefixes"] = exclude
    return result


def filter_course_ids(
    conn: sqlite3.Connection,
    filters: Mapping[str, Any],
    *,
    candidate_course_ids: Sequence[str] | None = None,
    primary_codes: Sequence[str] | None = None,
) -> list[str]:
    """Return indexed IDs satisfying AND-combined filters, optionally within a shortlist.

    Exact term/credits/mode and case-insensitive professor LIKE semantics are
    unchanged from Retriever's original SQL. All values remain bound parameters.
    中文：保留原有精确匹配、教授 LIKE 和 indexed 状态规则；所有值参数绑定。
    """
    if primary_codes is not None:
        # Preserve rule order across bounded IN batches. One code can have multiple sections.
        # 中文：分批绑定主课号，按规则顺序去重，同课号的多条记录按 ID 稳定排序。
        codes = list(dict.fromkeys(primary_codes))
        if not codes:
            return []
        if len(codes) > 400:
            return [
                cid for start in range(0, len(codes), 400)
                for cid in filter_course_ids(conn, filters, candidate_course_ids=candidate_course_ids,
                                             primary_codes=codes[start:start + 400])
            ]
    if candidate_course_ids is not None and not candidate_course_ids:
        return []
    clauses = ["status = ?"]
    params: list[Any] = [ELIGIBLE_STATUS]
    for field in ("term", "credits", "delivery_mode"):
        if field in filters:
            clauses.append(f"json_extract(metadata, '$.{field}') = ?")
            params.append(filters[field])
    if "professor" in filters:
        clauses.append("json_extract(metadata, '$.professor') LIKE ?")
        params.append(f"%{filters['professor']}%")
    if "primary_code_prefix" in filters:
        # The space prevents CS from also matching CSYE.
        # 中文：前缀后加空格，避免 CS 同时匹配 CSYE。
        clauses.append("primary_code LIKE ?")
        params.append(f"{str(filters['primary_code_prefix']).upper()} %")
    include = _prefixes(filters.get("primary_code_prefixes", ()))
    if include:
        clauses.append("(" + " OR ".join("primary_code LIKE ?" for _ in include) + ")")
        params.extend(f"{prefix} %" for prefix in include)
    for prefix in _prefixes(filters.get("excluded_code_prefixes", ())):
        clauses.append("primary_code NOT LIKE ?")
        params.append(f"{prefix} %")
    if primary_codes is not None:
        clauses.append("primary_code IN (" + ",".join("?" for _ in codes) + ")")
        params.extend(codes)
    if candidate_course_ids is not None:
        placeholders = ",".join("?" for _ in candidate_course_ids)
        clauses.append(f"course_id IN ({placeholders})")
        params.extend(candidate_course_ids)
    columns = "course_id, primary_code" if primary_codes is not None else "course_id"
    rows = conn.execute(
        f"SELECT {columns} FROM courses WHERE {' AND '.join(clauses)}", params,
    ).fetchall()
    if primary_codes is not None:
        order = {code: index for index, code in enumerate(codes)}
        rows.sort(key=lambda row: (order[row["primary_code"]], row["course_id"]))
    return [row["course_id"] for row in rows]
