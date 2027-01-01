"""Flip status='pending' -> 'indexed' only for courses the FAISS index can vouch for.

Companion to scripts/rebuild_faiss.py: rebuild_faiss reads from SQLite
and writes the FAISS index but never touches courses.status (per its
docstring — SQLite is the source of truth, the script is non-mutating).

After a fresh ingest where everything is 'pending', call this to complete
the canonical ADR-0013 transition: pending → embed → indexed.

This script does NOT flip blindly. A pending course becomes 'indexed' only
when the FAISS index holds a vector for it AND the text fingerprint recorded
with that vector (rag/index.py, written by rebuild_faiss.py) equals
text_fingerprint of the course's CURRENT raw_text — i.e. the vector really
was computed from the text that is stored now. A course whose vector is
missing, whose vector came from older text, or whose vector carries no
recorded fingerprint (a legacy build) stays 'pending', untouched. If the
index itself cannot be loaded (missing files, checksum mismatch, torn set),
nothing is flipped at all and the script exits 1.

Run:
    uv run python scripts/rebuild_faiss.py --all --incremental
    uv run python scripts/mark_pending_indexed.py
(also right after a fresh ingest where every course is pending)

Only add --trust-unlabeled-index to the rebuild command if the old manifest
lacks all three runtime fields and you have verified the same backend,
device and precision. It cannot override partial or conflicting records.

Idempotent: rows that cannot be verified stay 'pending'; rows already
'indexed' / 'failed' / any other status are never touched. The index
directory is only ever read, never written.

中文:只有当 FAISS 索引里确实有这门课的向量、并且该向量随附的文本指纹与
当前 raw_text 的指纹一致(向量确实来自现在存的这段文本)时,才把
pending 改成 indexed。缺向量、向量来自旧文本、旧构建没记录指纹的课程
保持 pending 不动;索引本身加载不了(文件缺失/校验和不符/撕裂)则一行
都不改,并返回 1。索引目录只读不写。
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from config import settings  # noqa: E402
from db.connection import connect  # noqa: E402
from rag.index import FaissIndex, text_fingerprint  # noqa: E402

# Reasons a pending course can be left alone, in the order they are checked.
# 中文:pending 课程被留在原地的原因,按检查顺序。
_REASONS: tuple[tuple[str, str], ...] = (
    ("no_raw_text", "no raw_text"),
    ("no_vector", "no vector in index"),
    ("no_fingerprint", "no fingerprint recorded with the vector"),
    ("text_changed", "text changed since embedding (stale vector)"),
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Mark verified pending courses as indexed (FAISS fingerprint check)."
    )
    parser.add_argument("--db-path", default=None, help="Override settings.sqlite_path")
    parser.add_argument("--index-path", default=None, help="Override settings.faiss_index_path")
    args = parser.parse_args(argv)

    # Read the settings at call time (not at import time) so callers/tests can
    # point them elsewhere. 中文:在调用时读取配置,方便测试替换成别的路径。
    db_path = args.db_path or settings.sqlite_path
    index_path = Path(args.index_path or settings.faiss_index_path)

    # The index is checked BEFORE the database is opened, and read-only.
    # 中文:先校验索引再开数据库;索引只读。
    try:
        index = FaissIndex.load(index_path, verify_checksums=True)
    except Exception as exc:  # noqa: BLE001 — missing/unreadable/torn/corrupt: flip nothing
        print(f"index not usable: {exc}; run scripts/rebuild_faiss.py first")
        return 1

    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT course_id, raw_text FROM courses WHERE status = 'pending' ORDER BY course_id"
        ).fetchall()

        verified: list[tuple[str, str]] = []
        counts = {key: 0 for key, _ in _REASONS}
        for row in rows:
            course_id = row["course_id"]
            raw_text = row["raw_text"]
            if raw_text is None or raw_text == "":
                counts["no_raw_text"] += 1
                continue
            if course_id not in index:
                counts["no_vector"] += 1
                continue
            recorded = index.fingerprint(course_id)
            if recorded is None:
                counts["no_fingerprint"] += 1
                continue
            if recorded != text_fingerprint(raw_text):
                counts["text_changed"] += 1
                continue
            verified.append((course_id, raw_text))

        # raw_text is matched again, so a row whose text was rewritten after the
        # check (a concurrent ingest) is not flipped on the old text's vector.
        # 中文:UPDATE 时再比一次原文,检查之后原文被改过的行不翻。
        cursor = conn.executemany(
            """
            UPDATE courses
               SET status = 'indexed', indexed_at = CURRENT_TIMESTAMP
             WHERE course_id = ?
               AND status = 'pending'
               AND raw_text = ?
            """,
            verified,
        )
        conn.commit()
        flipped = cursor.rowcount if cursor.rowcount is not None and cursor.rowcount >= 0 else len(verified)
        print(f"flipped pending -> indexed: {flipped} rows")

        for key, label in _REASONS:
            print(f"  left pending ({label}): {counts[key]}")

        status_counts = conn.execute(
            "SELECT status, COUNT(*) AS n FROM courses GROUP BY status"
        ).fetchall()
        for row in status_counts:
            print(f"  status={row['status']:>8}: {row['n']}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
