"""scripts/init_db.py on a new database: what it prints, and that the quick start is in an order that works.

中文：scripts/init_db.py 建新库时打印什么；快速开始的先后顺序走不走得通。
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

from scripts.init_db import init_database

ROOT = Path(__file__).resolve().parents[1]


def test_the_printed_schema_version_is_the_highest_one(tmp_path, capsys) -> None:
    path = tmp_path / "new.db"
    init_database(path)
    assert "Schema version: 1.7\n" in capsys.readouterr().out
    # A higher number wins, not a later time or a later letter. 中文：看号的大小，不看时间，也不按字母排。
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO schema_versions (version, applied_at) VALUES ('1.10', '2020-01-01 00:00:00')")
    init_database(path)
    assert "Schema version: 1.10\n" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["README.md", "README.en.md"])
def test_the_quick_start_is_in_an_order_that_works(name) -> None:
    """Without the tables the first ingest stops; next to a .env the offline evaluation tests refuse to run.

    中文：没有表，入库第一步就停；旁边有 .env，离线评测那几组测试就拒绝跑。
    """
    text = (ROOT / name).read_text(encoding="utf-8")
    assert text.index("uv run pytest") < text.index("cp .env.example .env")
    scripts = re.findall(r"^uv run python (\S+\.py)", text, re.M)
    assert scripts.index("scripts/init_db.py") < scripts.index("scripts/ingest_neu_catalog.py")
    assert [script for script in scripts if not (ROOT / script).is_file()] == []
