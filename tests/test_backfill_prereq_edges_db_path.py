"""Tests for scripts/backfill_prereq_edges.py and its database path.

A path that is not an existing file is an error, and nothing is created there:
sqlite3.connect() would create an empty file and only then fail on the missing
table. cli() reads sys.argv, so the tests swap it; every SQLite file lives
under tmp_path. No model, no network.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

import scripts.backfill_prereq_edges as backfill_prereq_edges
from config import settings
from scripts.init_db import init_database

SCRIPT = Path(backfill_prereq_edges.__file__).resolve()


def _cli(monkeypatch: pytest.MonkeyPatch, *args: str) -> int:
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *args])
    return backfill_prereq_edges.cli()


def _seed(db_path: Path) -> None:
    """An initialized database with one edge to backfill: CS 2000 needs CS 1000."""
    init_database(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executemany(
            "INSERT INTO courses (course_id, primary_code, primary_name, metadata,"
            " generated_json, status) VALUES (?, ?, ?, '{}', ?, 'indexed')",
            [
                ("c-intro", "CS 1000", "Intro", json.dumps({"prereqs": []})),
                ("c-next", "CS 2000", "Next", json.dumps({"prereqs": ["CS 1000"]})),
            ],
        )
        conn.commit()
    finally:
        conn.close()


def _edges(db_path: Path) -> list[tuple[str, str, str, str]]:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT course_id, prereq_course_id, requirement, notes"
            " FROM course_prerequisites ORDER BY course_id, prereq_course_id"
        ).fetchall()
    finally:
        conn.close()


def test_missing_db_path_returns_one_and_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "coursse.db"
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "unused.db"))

    assert _cli(monkeypatch, "--db-path", str(missing), "--commit") == 1

    assert list(tmp_path.iterdir()) == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"database not found: {missing}" in captured.err


def test_missing_configured_path_returns_one_and_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "courses.db"
    monkeypatch.setattr(settings, "sqlite_path", str(missing))

    assert _cli(monkeypatch) == 1

    assert list(tmp_path.iterdir()) == []
    assert f"database not found: {missing}" in capsys.readouterr().err


def test_existing_db_dry_run_counts_but_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "courses.db"
    _seed(db_path)
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "unused.db"))

    assert _cli(monkeypatch, "--db-path", str(db_path)) == 0

    assert _edges(db_path) == []
    out = capsys.readouterr().out
    assert "edges_new: 1" in out
    assert "dry-run" in out
    assert not (tmp_path / "unused.db").exists()


def test_existing_db_commit_writes_the_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "courses.db"
    _seed(db_path)
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "unused.db"))

    assert _cli(monkeypatch, "--db-path", str(db_path), "--commit") == 0

    assert _edges(db_path) == [
        ("c-next", "c-intro", "required", backfill_prereq_edges.BACKFILL_NOTE)
    ]
    assert not (tmp_path / "unused.db").exists()
