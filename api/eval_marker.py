"""The eval-run marker that /search and /chat write into query_log.user_id (N22).

Our own measurement runs name themselves with the `X-Eval-Run` header, and the routes store it as `eval:<label>`, so
query_log mining can tell them from unmarked traffic. The header is client-controlled text, so only a label in the
eval tools' format (eval/probe_contract.validate_label: 1-64 ASCII characters, a letter or a digit first, then
letters, digits, underscore, plus or hyphen) is stored as it came; that lets through every marker in use, the opt06-
route-eval runs included. Any other value is stored as the one fixed placeholder `eval:invalid`: still eval traffic,
never the raw value and no hash of it. The placeholder is in the format itself, so the expiry clean-up
(db/query_log_retention.py), which gives old malformed markers the same placeholder, leaves it alone on every run. No
header, or an empty one, stays NULL (unmarked), as before. The routes call this themselves instead of declaring
`Header(pattern=...)`, which would change the OpenAPI schema and turn a bad label into a 422.

中文：/search 和 /chat 写进 query_log.user_id 的评测标记（N22）。我们自己的测量跑用 `X-Eval-Run` 请求头报名字，路由把它
记成 `eval:<label>`，挖 query_log 时就能和没带标记的流量分开。请求头是客户端随便写的，所以只有合评测工具格式的 label
（eval/probe_contract.validate_label：1–64 个 ASCII 字符，字母或数字开头，后面只有字母、数字、下划线、加号、连字符）才
原样记下；现有的标记都合这个格式，包括 opt06- 开头的路由评测。别的值一律记成同一个占位 `eval:invalid`：照样算评测流量，
不存原值，也不存它的哈希。占位本身合格式，所以到期清理（db/query_log_retention.py）给旧的坏标记换上同一个占位以后，
每次重跑都不会再动它。没带这个头或者头是空的，照旧是 NULL（没带标记）。由路由自己调用这里，不用 `Header(pattern=...)`：
那样会改 OpenAPI，坏 label 还会变成 422。
"""

from __future__ import annotations

import re

PREFIX = "eval:"
# The eval tools' label rule; keep db/query_log_retention.py's SQL check in step. 中文：和清理模块里的 SQL 判定保持一致。
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_+\-]{0,63}")
INVALID = PREFIX + "invalid"


def eval_user_id(header: str | None) -> str | None:
    """query_log.user_id for a request's X-Eval-Run value: None without one (or an empty one), `eval:<label>` for a
    label in the format, INVALID for anything else. 中文：没带（或为空）给 None，合格式给 `eval:<label>`，其余给占位。"""
    if not header:
        return None
    return PREFIX + header if LABEL.fullmatch(header) else INVALID


__all__ = ["INVALID", "LABEL", "PREFIX", "eval_user_id"]
