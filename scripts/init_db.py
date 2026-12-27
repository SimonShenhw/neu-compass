"""Run db/init.sql against the configured SQLite path. Idempotent.

Usage:
    python scripts/init_db.py                   # uses settings.sqlite_path
    python scripts/init_db.py --path tmp.db     # custom path
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INIT_SQL_PATH = PROJECT_ROOT / "db" / "init.sql"


def schema_version(conn: sqlite3.Connection) -> str:
    """The highest version on record. init.sql adds its rows in the same second, so their times can't tell.
    中文：登记过的最高版本。init.sql 的几行是同一秒写进去的，按时间分不出先后。"""
    versions = [row[0] for row in conn.execute("SELECT version FROM schema_versions")]
    return max(versions, key=lambda version: [int(part) for part in re.findall(r"\d+", version)], default="unknown")


def init_database(db_path: str | Path) -> None:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    sql = INIT_SQL_PATH.read_text(encoding="utf-8")

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(sql)
        conn.commit()

        version = schema_version(conn)
        table_count = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
        ).fetchone()[0]
    finally:
        conn.close()

    print(f"OK Initialized SQLite at {db_path}")
    print(f"   Schema version: {version}")
    print(f"   Tables: {table_count}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--path", default=None,
        help="Override sqlite_path from .env settings",
    )
    args = parser.parse_args()

    if args.path:
        db_path: str | Path = args.path
    else:
        sys.path.insert(0, str(PROJECT_ROOT))
        from config import settings  # noqa: PLC0415 (lazy import: only load .env when needed)
        db_path = settings.sqlite_path

    init_database(db_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
