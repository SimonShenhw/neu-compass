"""N22: the X-Eval-Run marker in query_log.user_id. /search and /chat store a label outside the eval tools' format as
the one placeholder `eval:invalid` (still eval traffic, no hash), and the expiry clean-up gives old malformed markers
the same placeholder; well-formed markers, the placeholder itself, NULL and other values stay.

Synthetic databases and a synthetic key only. 中文：只用合成库和合成密钥。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from api.eval_marker import INVALID, LABEL, PREFIX, eval_user_id
from api.query_hash import derive_key
from db import query_log_retention as retention
from tests.conftest import INIT_SQL_PATH

KEY_TEXT = "n22-" + "tests"
NOW = datetime(2026, 10, 21, 12, 0, tzinfo=timezone.utc)  # 90 days: the cutoff is 2026-07-23 12:00:00 UTC
OLD, RECENT = "2026-07-01 08:00:00", "2026-10-20 18:00:00"

# In the format: labels the repo's tools, tests and docs send (opt06- route-eval runs, eval_answers_live's dated
# default, the ADR's backfill names) and the edges of the rule. 中文：仓库里用到的标记，加上规则的边界。
WELL_FORMED = ["opt06-0123456789abcdef", "opt06-parity", "v04_pool10", "v04", "legacy", "smoke_postdeploy",
               "v041_postdeploy_sprint2", "ui-audit-20261005", "prompt42-check-20261005", "answer-eval-20261216",
               "offline-profile-companion", "synthetic-release-rehearsal", "sim02-parity", "local-mock", "nas-openvino",
               "api", "x", "9", "Mixed+Case_9", "A" * 64, "invalid"]
MALFORMED = [" ", chr(0xA0), "two words", "-leading-hyphen", "_leading-underscore",
             "+leading-plus", "has:colon", "../up",
             "dotted.label", "slash/label", "semi;colon", "quote'mark", "<tag>", "pct%41", "eval:nested", "a" * 65,
             "q" * 1000, "trailing-newline\n", "tab\tinside", " leading-space", "nul" + chr(0) + "after",
             "run-" + chr(0xFC), "caf" + chr(0xE9), "digit" + chr(0xFF10)]


def _key():
    return derive_key(KEY_TEXT)


def _add(conn, query, created_at, user_id):
    cursor = conn.execute(
        "INSERT INTO query_log (created_at, route, query, matched_via, k, latency_ms, result_course_ids, "
        "rejection_reason, user_id) VALUES (?, 'search', ?, 'hybrid', 5, 1.0, '[]', NULL, ?)",
        (created_at, query, user_id))
    conn.commit()
    return cursor.lastrowid


def _rows(conn):
    return {row["log_id"]: dict(row) for row in conn.execute("SELECT * FROM query_log ORDER BY log_id")}


def _last(conn):
    return conn.execute("SELECT * FROM query_log ORDER BY log_id DESC LIMIT 1").fetchone()


# === The rule ===


@pytest.mark.parametrize("label", WELL_FORMED)
def test_a_well_formed_label_is_kept_as_it_came(label):
    assert eval_user_id(label) == PREFIX + label


@pytest.mark.parametrize("label", MALFORMED)
def test_a_malformed_label_becomes_the_placeholder(label):
    assert eval_user_id(label) == INVALID


def test_no_header_or_an_empty_one_stays_unmarked():
    assert eval_user_id(None) is None and eval_user_id("") is None


def test_the_placeholder_is_in_the_format_itself():
    """So the clean-up never touches it again. 中文：所以清理不会再动它。"""
    assert INVALID == "eval:invalid"
    assert INVALID.startswith(PREFIX) and LABEL.fullmatch(INVALID[len(PREFIX):])
    assert eval_user_id("invalid") == INVALID


@pytest.mark.parametrize("label", WELL_FORMED + MALFORMED)
def test_the_format_is_the_eval_tools_label_rule(label):
    """The tools that send X-Eval-Run check their label with this rule, so every label they send is kept.
    中文：发 X-Eval-Run 的工具用同一条规则检查 label，所以它们发的都原样留下。"""
    from eval.probe_contract import validate_label

    try:
        validate_label(label)
        tools_accept = True
    except ValueError:
        tools_accept = False
    assert (LABEL.fullmatch(label) is not None) == tools_accept


# === The routes ===


def _with_stream(api_client):
    from api.dependencies import get_chat_stream_fn

    api_client.app.dependency_overrides[get_chat_stream_fn] = lambda: (lambda prompt: iter(["ok"]))
    return api_client


@pytest.mark.parametrize(("route", "query"), [("/search", "CS 5800"), ("/search", "graph algorithms BFS DFS"),
                                              ("/search", "zzz nonexistent topic"),
                                              ("/chat", "graph algorithms BFS DFS")])
def test_both_routes_keep_good_labels_and_store_the_placeholder_for_bad_ones(api_client, empty_db, route, query):
    client = _with_stream(api_client)
    for label, expected in [("opt06-0123456789abcdef", "eval:opt06-0123456789abcdef"), ("two words", INVALID),
                            ("a" * 65, INVALID), ("has:colon", INVALID)]:
        response = client.post(route, json={"query": query, "k": 3}, headers={"X-Eval-Run": label})
        assert response.status_code == 200, label  # never a 422 for the header
        assert _last(empty_db)["user_id"] == expected, label


@pytest.mark.parametrize("route", ["/search", "/chat"])
def test_no_header_or_an_empty_one_is_still_unmarked(api_client, empty_db, route):
    client = _with_stream(api_client)
    for headers in [{}, {"X-Eval-Run": ""}]:
        assert client.post(route, json={"query": "CS 5800", "k": 3}, headers=headers).status_code == 200
        assert _last(empty_db)["user_id"] is None


@pytest.mark.parametrize("route", ["/search", "/chat"])
def test_the_raw_value_is_stored_nowhere(api_client, empty_db, route):
    client = _with_stream(api_client)
    canary = "synthetic canary from a client n22"
    assert client.post(route, json={"query": "CS 5800", "k": 3}, headers={"X-Eval-Run": canary}).status_code == 200
    dump = json.dumps(list(_rows(empty_db).values()))
    assert "synthetic canary" not in dump and INVALID in dump


def test_a_non_ascii_header_is_malformed(api_client, empty_db):
    raw = ("run-" + chr(0xFC)).encode("utf-8")
    assert api_client.post("/search", json={"query": "CS 5800", "k": 3}, headers={"X-Eval-Run": raw}).status_code == 200
    assert _last(empty_db)["user_id"] == INVALID


def test_the_header_is_still_a_plain_optional_string_in_openapi(api_client):
    """The check is in the routes, not Header(pattern=...): the schema and the front end's types stay as they were.
    中文：校验写在路由里，不是 Header(pattern=...)：OpenAPI 和前端的类型都不变。"""
    spec = api_client.app.openapi()
    for path in ("/search", "/chat"):
        [param] = [p for p in spec["paths"][path]["post"]["parameters"] if p["name"] == "x-eval-run"]
        assert param["in"] == "header" and not param.get("required", False)
        assert param["schema"] == {"anyOf": [{"type": "string"}, {"type": "null"}], "title": "X-Eval-Run"}


# === The expiry clean-up ===


class CountedBatches:
    """Counts the write batches and fails a run that keeps rewriting rows it already wrote, which would never end.
    中文：数写入批次；一直重写已经写过的行（永远停不下来）就让测试失败，而不是卡住。"""

    def __init__(self, conn):
        self.conn, self.batches = conn, 0

    def execute(self, *args):
        return self.conn.execute(*args)

    def executemany(self, *args):
        self.batches += 1
        assert self.batches <= 2, "the run keeps rewriting rows it already wrote"
        return self.conn.executemany(*args)

    def __enter__(self):
        return self.conn.__enter__()

    def __exit__(self, *exc):
        return self.conn.__exit__(*exc)


def test_a_run_over_marker_only_rows_ends_after_one_batch(empty_db):
    """First in this section, so a run that never ends fails here instead of hanging the tests below.
    中文：放在这一节最前面：停不下来的运行在这里失败，不会让下面的测试卡住。"""
    key = _key()
    for i in range(3):
        _add(empty_db, retention.marker(f"synthetic earlier question {i}", key), OLD, f"eval:bad label {i}")
    conn = CountedBatches(empty_db)
    assert retention.redact_expired(conn, key=key, now=NOW, days=90) == 3
    assert conn.batches == 1


# Not eval markers (the exports call them unknown): left as they are, malformed label or not.
# 中文：不是评测标记（导出里算 unknown）：不管 label 合不合格式都不动。
OTHER_VALUES = [None, "", "EVAL:upper-case", "EVAL:two words", "eval:", "not-an-eval-marker", "two words"]


def _seed(conn, key):
    """Each value on an expired row whose text is still there, and on an expired row whose text an earlier run already
    replaced; recent rows too. 中文：每个值各放一行到期、原文还在的，一行到期、原文早先已经换过的；另有没到期的行。"""
    ids = {}
    values = [PREFIX + label for label in MALFORMED] + [PREFIX + label for label in WELL_FORMED] + OTHER_VALUES
    for n, user_id in enumerate(values):
        ids[("text", user_id)] = _add(conn, f"synthetic question {n}", OLD, user_id)
        ids[("redacted", user_id)] = _add(conn, retention.marker(f"synthetic earlier question {n}", key), OLD, user_id)
    for n, user_id in enumerate(["eval:two words", "eval:v04"]):
        ids[("recent", user_id)] = _add(conn, f"synthetic recent question {n}", RECENT, user_id)
    return ids, values


def test_expired_malformed_markers_become_the_placeholder_and_nothing_else_moves(empty_db):
    key = _key()
    ids, values = _seed(empty_db, key)
    before = _rows(empty_db)
    changed = len(values) + len(MALFORMED)  # every text row, and the replaced-text rows with a malformed marker
    assert retention.count_expired(empty_db, now=NOW, days=90) == changed
    assert retention.redact_expired(empty_db, key=key, now=NOW, days=90) == changed
    after = _rows(empty_db)
    malformed = {PREFIX + label for label in MALFORMED}
    for (kind, user_id), log_id in ids.items():
        old, new = before[log_id], after[log_id]
        if kind == "recent":
            assert new == old
            continue
        assert new["user_id"] == (INVALID if user_id in malformed else user_id), (kind, user_id)
        assert new["query"] == (old["query"] if kind == "redacted" else retention.marker(old["query"], key))
        rest = ("query", "user_id")
        assert {k: v for k, v in new.items() if k not in rest} == {k: v for k, v in old.items() if k not in rest}
    assert retention.count_expired(empty_db, now=NOW, days=90) == 0
    assert retention.redact_expired(empty_db, key=key, now=NOW, days=90) == 0
    assert _rows(empty_db) == after


@pytest.mark.parametrize("label", WELL_FORMED + MALFORMED)
def test_the_clean_up_keeps_exactly_what_the_routes_keep(empty_db, label):
    """The clean-up's SQL check and the routes' regular expression agree, NULs and non-ASCII characters included.
    中文：清理的 SQL 判定和路由的正则一致，含 NUL、非 ASCII 字符的也一样。"""
    key = _key()
    log_id = _add(empty_db, retention.marker("synthetic earlier question", key), OLD, PREFIX + label)
    malformed = eval_user_id(label) != PREFIX + label  # "invalid" itself is well-formed. 中文：占位本身合格式。
    assert retention.count_expired(empty_db, now=NOW, days=90) == int(malformed)
    assert retention.redact_expired(empty_db, key=key, now=NOW, days=90) == int(malformed)
    assert _rows(empty_db)[log_id]["user_id"] == eval_user_id(label)


class MarkerChanges:
    """A connection on which another writer changes markers between the read and the first write batch.
    中文：读完以后、第一批写入之前，另一个写入方改了标记。"""

    def __init__(self, conn, changes):
        self.conn, self.changes, self.done = conn, changes, False

    def execute(self, *args):
        return self.conn.execute(*args)

    def executemany(self, *args):
        if not self.done:
            self.done = True
            for log_id, user_id in self.changes.items():
                self.conn.execute("UPDATE query_log SET user_id = ? WHERE log_id = ?", (user_id, log_id))
        return self.conn.executemany(*args)

    def __enter__(self):
        return self.conn.__enter__()

    def __exit__(self, *exc):
        return self.conn.__exit__(*exc)


def test_a_marker_changed_between_the_read_and_the_write_is_judged_on_its_new_value(empty_db):
    key = _key()
    went_bad = _add(empty_db, "synthetic question with a good marker", OLD, "eval:v04")
    got_fixed = _add(empty_db, retention.marker("synthetic earlier question", key), OLD, "eval:two words")
    conn = MarkerChanges(empty_db, {went_bad: "eval:now two words", got_fixed: "eval:fixed"})
    retention.redact_expired(conn, key=key, now=NOW, days=90)
    rows = _rows(empty_db)
    assert rows[went_bad]["user_id"] == INVALID and rows[got_fixed]["user_id"] == "eval:fixed"
    assert retention.count_expired(empty_db, now=NOW, days=90) == 0


def test_small_batches_cover_every_marker_only_row(empty_db, monkeypatch):
    monkeypatch.setattr(retention, "BATCH", 2)
    key = _key()
    for i in range(5):
        _add(empty_db, retention.marker(f"synthetic earlier question {i}", key), OLD, f"eval:bad label {i}")
    assert retention.redact_expired(empty_db, key=key, now=NOW, days=90) == 5
    assert {row["user_id"] for row in _rows(empty_db).values()} == {INVALID}


def _file_db(tmp_path):
    path = tmp_path / "synthetic.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript(INIT_SQL_PATH.read_text(encoding="utf-8"))
    ids = {"good": _add(conn, retention.marker("synthetic earlier question one", _key()), OLD, "eval:opt06-parity"),
           "bad": _add(conn, retention.marker("synthetic earlier question two", _key()), OLD, "eval:two words"),
           "recent_bad": _add(conn, "synthetic recent question", RECENT, "eval:two words")}
    conn.close()
    return path, ids


def _users(path):
    conn = sqlite3.connect(path)
    try:
        return dict(conn.execute("SELECT log_id, user_id FROM query_log"))
    finally:
        conn.close()


def test_the_daily_task_counts_a_marker_only_row_as_replaced(tmp_path):
    from api import query_log_retention_task as task
    from db.connection import connect

    path, ids = _file_db(tmp_path)
    assert task.run_once(connect=connect, db_path=str(path), key=_key(), days=90, now=NOW) == (1, 0, 0)
    users = _users(path)
    assert users[ids["bad"]] == INVALID and users[ids["good"]] == "eval:opt06-parity"
    assert users[ids["recent_bad"]] == "eval:two words"


def test_the_command_counts_and_replaces_with_the_same_report_fields(tmp_path, monkeypatch, capsys):
    from config import settings
    from scripts.redact_query_log import cli

    monkeypatch.setattr(settings, "session_secret", KEY_TEXT)
    path, ids = _file_db(tmp_path)
    assert cli(["--db-path", str(path), "--days", "90", "--dry-run"], now=NOW) == 0
    assert json.loads(capsys.readouterr().out) == {"dry_run": True, "days": 90, "would_replace": 1,
                                                   "would_delete_answers": 0, "would_delete_votes": 0}
    assert _users(path)[ids["bad"]] == "eval:two words"  # a dry run changes nothing
    assert cli(["--db-path", str(path), "--days", "90"], now=NOW) == 0
    assert json.loads(capsys.readouterr().out) == {"dry_run": False, "days": 90, "replaced": 1, "answers_deleted": 0,
                                                   "votes_deleted": 0}
    users = _users(path)
    assert users[ids["bad"]] == INVALID and users[ids["good"]] == "eval:opt06-parity"
    assert users[ids["recent_bad"]] == "eval:two words"
