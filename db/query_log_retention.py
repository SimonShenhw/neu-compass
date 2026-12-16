"""Replace query_log question text older than the retention period with its keyed hash (batch T, policy P3).

The user chose 90 days on 10-21. A row is kept, so the counts, the routes and the hit mix stay measurable; `query`
changes, to `redacted:<16 hex>:<length>`. The hash and the length are the ones the operational log already
carries (`api.query_fields`), so a log line and its row still match after the text is gone. A row whose text already
has exactly that shape is left alone, which also makes a second run a no-op. The redaction leaves saved answers alone;
`delete_expired_answers` handles them.

The same run gives an expired row's malformed eval marker the placeholder (N22): a `user_id` of `eval:` and a label
outside the routes' format (api/eval_marker.py) becomes `eval:invalid`, still eval traffic, and no hash. Rows whose
text an earlier run already replaced get it too. Well-formed markers, the placeholder itself (it is in the format),
NULL and values that are not eval markers stay, so a second run is still a no-op. No other column changes.

Needs a real key (`api.query_hash.derive_key(SESSION_SECRET)`): the callers refuse to run without one, because a
random key would destroy the text and leave hashes that match nothing. Saved answers (opt-in) older than the same
period are deleted with their votes (`delete_expired_answers`; the user chose this on 10-21 too).

中文：把超过留存期的 query_log 问题原文换成带密钥的哈希（T 批，政策 P3；用户 10-21 定为 90 天）。行保留，提问量、
路由和命中方式照样能统计；`query` 换成 `redacted:<16 位十六进制>:<长度>`。哈希和长度就是运行日志里已有的
那两个（`api.query_fields`），所以原文没了以后，日志行和这一行仍然对得上。原文本来就是这个形状的行不动，所以第二遍
不会再改。换哈希不碰保存的回答，它们由 `delete_expired_answers` 处理。同一次运行也给到期行里格式不对的评测标记换上占位
（N22）：`user_id` 是 `eval:` 加一个不合路由格式（api/eval_marker.py）的 label 的，换成 `eval:invalid`，照样算评测流量，
不用哈希；原文早先已经换过的行也换。合格式的标记、占位本身（它合格式）、NULL 和不是评测标记的值都不动，所以第二遍照样
不改。别的列都不动。必须有真密钥：没有密钥时调用方拒绝运行，因为随机密钥会毁掉原文，留下的哈希又什么也对不上。
超过同一期限的保存回答（勾选以后才有）连同评价一起删除（`delete_expired_answers`；也是用户 10-21 定的）。
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone

from api.eval_marker import INVALID
from api.query_hash import HASH_CHARS, keyed_hash

PREFIX = "redacted:"
MARKER = re.compile(rf"redacted:[0-9a-f]{{{HASH_CHARS}}}:[0-9]+")
BATCH = 500
CHECKPOINT_WAIT_MS = 100  # see checkpoint(). 中文：见 checkpoint()。
# Already redacted: the prefix, 16 lowercase hex characters, a colon, then only digits (at least one). SQLite's
# length(), substr() and GLOB stop at a NUL, so the byte length must equal the character length too: a marker is pure
# ASCII, and a crafted "marker + NUL + text" would otherwise pass and keep its text forever (A24 L2).
# 中文：已经换过的行：前缀、16 位小写十六进制、冒号，后面全是数字（至少一位）。SQLite 的 length()、substr()、GLOB
# 遇到 NUL 就停，所以还要求字节数等于字符数：标记全是 ASCII，否则「标记＋NUL＋原文」会被当成已经换过，原文永远留着。
_ALREADY = ("length(query) > 26 AND length(CAST(query AS BLOB)) = length(query) "
            "AND substr(query, 1, 9) = 'redacted:' AND substr(query, 26, 1) = ':' "
            "AND substr(query, 10, 16) NOT GLOB '*[^0-9a-f]*' AND substr(query, 27) NOT GLOB '*[^0-9]*'")
# A malformed eval marker (N22): `eval:` and at least one more character, and that rest is not a label in
# api.eval_marker.LABEL's format (1-64 characters, a letter or a digit first, then letters, digits, `_`, `+` or `-`).
# As in _ALREADY, the byte length must equal the character length, so a label with a NUL or a non-ASCII character is
# malformed although length(), substr() and GLOB stop at the NUL; `user_id <> 'eval:'` compares the whole value, as the
# query-log export's eval clause does. NULL, a bare `eval:` and other values are not eval markers and stay.
# 中文：格式不对的评测标记：`eval:` 后面至少还有一个字符，而且后面那段不合 api.eval_marker.LABEL 的格式（1–64 个字符，字母或
# 数字开头，后面只有字母、数字、`_`、`+`、`-`）。和 _ALREADY 一样要求字节数等于字符数，所以含 NUL 或非 ASCII 字符的也算
# 格式不对。NULL、光是 `eval:` 和别的值都不是评测标记，不动。
_BAD_EVAL = ("(user_id IS NOT NULL AND substr(user_id, 1, 5) = 'eval:' AND user_id <> 'eval:' AND NOT ("
             "length(CAST(user_id AS BLOB)) = length(user_id) AND length(user_id) BETWEEN 6 AND 69 "
             "AND substr(user_id, 6, 1) GLOB '[A-Za-z0-9]' AND substr(user_id, 7) NOT GLOB '*[^A-Za-z0-9_+-]*'))")
# The rows a run changes: expired, and the text is still there or the marker is malformed.
# 中文：一次运行会改的行：到期，而且原文还在或者标记格式不对。
_TO_CHANGE = f"julianday(created_at) < julianday(?) AND (NOT ({_ALREADY}) OR {_BAD_EVAL})"
# The marker is judged inside the UPDATE, on the row's own value, so the parameters stay (new text, log_id, text read);
# INVALID is fixed text without a quote. 中文：标记在 UPDATE 里按这一行自己的值判断，参数仍是（新原文、log_id、读到的
# 原文）；INVALID 是不带引号的固定文字。
_UPDATE = (f"UPDATE query_log SET query = ?, user_id = CASE WHEN {_BAD_EVAL} THEN '{INVALID}' ELSE user_id END "
           "WHERE log_id = ? AND query = ?")


def marker(text: str, key: bytes) -> str:
    return f"{PREFIX}{keyed_hash(text, key)}:{len(text)}"


def _cutoff(now: datetime, days: int) -> str:
    if type(days) is not int or days < 1:
        raise ValueError("Retention needs a whole number of days, at least 1")
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    # query_log.created_at is SQLite's CURRENT_TIMESTAMP: UTC, "YYYY-MM-DD HH:MM:SS". 中文：UTC 时间。
    return (now.astimezone(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


def count_expired(conn: sqlite3.Connection, *, now: datetime, days: int) -> int:
    """How many rows a run would change, without changing anything. 中文：只数会改几行，不改。"""
    return conn.execute(f"SELECT count(*) FROM query_log WHERE {_TO_CHANGE}", (_cutoff(now, days),)).fetchone()[0]


def _has_answers(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_answers'").fetchone() is not None


_ANSWERS_EXPIRED = "SELECT answer_id FROM chat_answers WHERE julianday(created_at) < julianday(?)"


def count_expired_answers(conn: sqlite3.Connection, *, now: datetime, days: int) -> tuple[int, int]:
    """(saved answers, votes) a run would delete, without deleting. 中文：只数会删几条回答、几个评价。"""
    cutoff = _cutoff(now, days)
    if not _has_answers(conn):
        return 0, 0
    answers = conn.execute(f"SELECT count(*) FROM ({_ANSWERS_EXPIRED})", (cutoff,)).fetchone()[0]
    votes = conn.execute(f"SELECT count(*) FROM answer_feedback WHERE answer_id IN ({_ANSWERS_EXPIRED})",
                         (cutoff,)).fetchone()[0]
    return answers, votes


def delete_expired_answers(conn: sqlite3.Connection, *, now: datetime, days: int) -> tuple[int, int]:
    """Delete saved answers (opt-in, `chat_answers`) older than the same period, with their votes (the user chose
    on 10-21: an answer can restate the question). Votes go first, so this holds even without the foreign key's
    cascade. Returns (answers, votes). 中文：删除超过同一期限的保存回答（勾选以后才有）和它们的评价（用户 10-21 定：
    回答可能复述问题）。先删评价，所以没有外键级联也成立。返回（回答数，评价数）。"""
    cutoff = _cutoff(now, days)
    if not _has_answers(conn):
        return 0, 0
    with conn:
        votes = conn.execute(f"DELETE FROM answer_feedback WHERE answer_id IN ({_ANSWERS_EXPIRED})", (cutoff,)).rowcount
        answers = conn.execute("DELETE FROM chat_answers WHERE julianday(created_at) < julianday(?)", (cutoff,)).rowcount
    return answers, votes


def checkpoint(conn: sqlite3.Connection) -> None:
    """Move the WAL into the database file and truncate it, best effort, after a run (A24 L3). With secure_delete on
    (db.connection.connect), the replaced text and the deleted answers are then gone from the files on disk.

    While a TRUNCATE checkpoint waits for a reader on an older snapshot (the backup sidecar's copy, the weekly stats, an
    export), SQLite holds back every new writer. So it waits at most CHECKPOINT_WAIT_MS, not the connection's 5 seconds,
    and the API's writes go through (A24 recheck LOW-R1). If it gives up, the WAL keeps the old frames until the next
    run truncates it, or until the last connection closes: SQLite's own automatic checkpoints never truncate the file.
    If giving the timeout back fails, the connection keeps the short one; both callers close it right after.
    中文：跑完以后尽量把 WAL 写回库文件并截断。secure_delete 打开时（db.connection.connect），换掉的原文和删掉的回答就
    从磁盘上的文件里消失了。TRUNCATE 在等旧快照上的读者（备份边车的复制、每周统计、导出）时，SQLite 会挡住所有新的写入，
    所以最多只等 CHECKPOINT_WAIT_MS，不等连接默认的 5 秒，API 的写入就不会被挡住。等不到就放弃，WAL 里的旧帧留到下一次
    运行截断，或者最后一个连接关闭；SQLite 自己的自动 checkpoint 从来不截断文件。还原等待时间失败的话，这个连接就留着短的那个；
    两个调用方用完马上关掉连接。"""
    try:
        previous = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        conn.execute(f"PRAGMA busy_timeout = {CHECKPOINT_WAIT_MS}")
    except sqlite3.Error:
        return
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    except sqlite3.Error:
        pass
    finally:
        try:
            conn.execute(f"PRAGMA busy_timeout = {int(previous)}")
        except sqlite3.Error:
            pass


def redact_expired(conn: sqlite3.Connection, *, key: bytes, now: datetime, days: int) -> int:
    """Replace the text of every expired row, and an expired row's malformed eval marker with INVALID (N22), in short
    write transactions of at most BATCH rows; returns how many rows changed.

    One UPDATE per row writes both columns: text an earlier run already replaced stays, and the marker is judged on
    the row's own value at the write, so a well-formed one stays too. Each UPDATE also checks the text it read, so a
    row whose text changed in between is left for the next batch.
    中文：分批（每批最多 BATCH 行、各自一个短的写事务）替换所有到期行的原文，到期行里格式不对的评测标记换成 INVALID（N22），
    返回改了几行。每行一条 UPDATE 同时写两列：早先已经换过的原文保持原样；标记在写的时候按这一行自己的值判断，合格式的也
    保持原样。每条 UPDATE 都核对读到的原文，中间原文被改过的行留给下一批。
    """
    if not isinstance(key, bytes) or len(key) < 16:
        raise ValueError("Retention needs the derived key")
    cutoff = _cutoff(now, days)
    total = 0
    while True:
        rows = conn.execute(f"SELECT log_id, query, ({_ALREADY}) FROM query_log WHERE {_TO_CHANGE} "
                            f"ORDER BY log_id LIMIT ?", (cutoff, BATCH)).fetchall()
        if not rows:
            return total
        with conn:
            changed = conn.executemany(_UPDATE, [(text if done else marker(text, key), log_id, text)
                                                 for log_id, text, done in rows]).rowcount
        total += changed
        if changed == 0:  # Every row changed under us; let the next run see them. 中文：都被别人改了，下次再看。
            return total


__all__ = ["BATCH", "CHECKPOINT_WAIT_MS", "MARKER", "PREFIX", "checkpoint", "count_expired", "count_expired_answers",
           "delete_expired_answers", "marker", "redact_expired"]
