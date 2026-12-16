"""Tests for scripts/ingest_coop_seed.py.

A wrong path is an error and creates nothing; bad input writes nothing.
cli() reads sys.argv, so the tests swap it. Every database and file lives
under tmp_path. No model, no network.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

import scripts.ingest_coop_seed as coop_seed
from config import settings
from scripts.init_db import init_database


def _run(monkeypatch, main, *argv: str) -> int:
    """Call a script's cli() with argv. A SystemExit counts as its exit status;
    any other exception fails the test."""
    monkeypatch.setattr(sys, "argv", ["script", *argv])
    try:
        rc = main()
    except SystemExit as exc:
        code = exc.code
        rc = 0 if code is None else code if isinstance(code, int) else 1
    return rc


def _names(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def _coop(coop_id: str, company: str = "Acme Robotics") -> dict:
    return {
        "coop_id": coop_id,
        "company": company,
        "role": "Software Co-op",
        "industry": "big_tech",
        "coop_term": "Summer 2025",
        "interview_summary": "Two technical rounds.",
    }


def _seed_file(path: Path, payload) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _coop_db(tmp_path: Path) -> Path:
    db = tmp_path / "db" / "courses.db"
    init_database(db)
    return db


def _coop_ids(db: Path) -> list[str]:
    conn = sqlite3.connect(str(db))
    try:
        return [r[0] for r in conn.execute(
            "SELECT coop_id FROM coop_experiences ORDER BY coop_id")]
    finally:
        conn.close()


def test_coop_commit_with_missing_db_path_fails_and_creates_nothing(
        tmp_path, monkeypatch, capsys):
    seed = _seed_file(tmp_path / "seed.json", [_coop("seed-a-01")])
    missing = tmp_path / "coursse.db"
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "unused.db"))

    rc = _run(monkeypatch, coop_seed.cli,
              "--file", str(seed), "--commit", "--db-path", str(missing))

    assert rc == 1
    assert _names(tmp_path) == ["seed.json"]
    err = capsys.readouterr().err
    assert "database not found" in err
    assert str(missing) in err


def test_coop_commit_with_missing_configured_db_fails_and_creates_nothing(
        tmp_path, monkeypatch, capsys):
    seed = _seed_file(tmp_path / "seed.json", [_coop("seed-a-01")])
    missing = tmp_path / "courses.db"
    monkeypatch.setattr(settings, "sqlite_path", str(missing))

    rc = _run(monkeypatch, coop_seed.cli, "--file", str(seed), "--commit")

    assert rc == 1
    assert _names(tmp_path) == ["seed.json"]
    err = capsys.readouterr().err
    assert "database not found" in err
    assert str(missing) in err


def test_coop_dry_run_still_needs_no_database(tmp_path, monkeypatch):
    seed = _seed_file(tmp_path / "seed.json", [_coop("seed-a-01")])
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "courses.db"))

    rc = _run(monkeypatch, coop_seed.cli, "--file", str(seed))

    assert rc == 0
    assert _names(tmp_path) == ["seed.json"]


def test_coop_missing_seed_file_fails_and_creates_nothing(
        tmp_path, monkeypatch, capsys):
    db = _coop_db(tmp_path)
    missing = tmp_path / "curated.jsn"

    rc = _run(monkeypatch, coop_seed.cli,
              "--file", str(missing), "--commit", "--db-path", str(db))

    assert rc == 1
    assert _names(tmp_path) == ["db"]
    assert str(missing) in capsys.readouterr().err
    assert _coop_ids(db) == []


def test_coop_malformed_json_fails_and_writes_nothing(tmp_path, monkeypatch):
    db = _coop_db(tmp_path)
    seed = tmp_path / "seed.json"
    seed.write_text('[{"coop_id": "seed-a-01", "company": "Acme"', encoding="utf-8")

    rc = _run(monkeypatch, coop_seed.cli,
              "--file", str(seed), "--commit", "--db-path", str(db))

    assert rc == 1
    assert _coop_ids(db) == []


def test_coop_top_level_that_is_a_string_fails_and_writes_nothing(
        tmp_path, monkeypatch):
    db = _coop_db(tmp_path)
    seed = _seed_file(tmp_path / "seed.json", "just a string")

    rc = _run(monkeypatch, coop_seed.cli,
              "--file", str(seed), "--commit", "--db-path", str(db))

    assert rc == 1
    assert _coop_ids(db) == []


def test_coop_top_level_object_without_records_list_fails(tmp_path, monkeypatch):
    db = _coop_db(tmp_path)
    seed = _seed_file(tmp_path / "seed.json", {"records": "not a list"})

    rc = _run(monkeypatch, coop_seed.cli,
              "--file", str(seed), "--commit", "--db-path", str(db))

    assert rc == 1
    assert _coop_ids(db) == []


def test_coop_duplicate_coop_id_fails_and_writes_nothing(tmp_path, monkeypatch):
    db = _coop_db(tmp_path)
    seed = _seed_file(tmp_path / "seed.json", [
        _coop("seed-a-01"), _coop("seed-a-02"), _coop("seed-a-01", company="Other Co"),
    ])

    rc = _run(monkeypatch, coop_seed.cli,
              "--file", str(seed), "--commit", "--db-path", str(db))

    assert rc == 1
    assert _coop_ids(db) == []


def test_coop_duplicate_coop_id_fails_in_dry_run_too(tmp_path, monkeypatch):
    seed = _seed_file(tmp_path / "seed.json", [_coop("seed-a-01"), _coop("seed-a-01")])
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "courses.db"))

    rc = _run(monkeypatch, coop_seed.cli, "--file", str(seed))

    assert rc == 1
    assert _names(tmp_path) == ["seed.json"]


def test_coop_record_that_is_not_an_object_fails_and_writes_nothing(
        tmp_path, monkeypatch):
    db = _coop_db(tmp_path)
    seed = _seed_file(tmp_path / "seed.json", [_coop("seed-a-01"), "not a record"])

    rc = _run(monkeypatch, coop_seed.cli,
              "--file", str(seed), "--commit", "--db-path", str(db))

    assert rc == 1
    assert _coop_ids(db) == []


def test_coop_invalid_record_still_fails_and_writes_nothing(tmp_path, monkeypatch):
    db = _coop_db(tmp_path)
    seed = _seed_file(tmp_path / "seed.json", [_coop("seed-a-01"), _coop("seed-a-02", company="")])

    rc = _run(monkeypatch, coop_seed.cli,
              "--file", str(seed), "--commit", "--db-path", str(db))

    assert rc == 1
    assert _coop_ids(db) == []


def test_coop_valid_commit_still_writes_every_record(tmp_path, monkeypatch):
    db = _coop_db(tmp_path)
    seed = _seed_file(tmp_path / "seed.json", [_coop("seed-a-01"), _coop("seed-a-02")])

    rc = _run(monkeypatch, coop_seed.cli,
              "--file", str(seed), "--commit", "--db-path", str(db))

    assert rc == 0
    assert _coop_ids(db) == ["seed-a-01", "seed-a-02"]


def test_coop_commit_clashing_with_an_existing_row_rolls_back(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The last record's coop_id already exists: nothing from this run is kept."""
    db = _coop_db(tmp_path)
    conn = sqlite3.connect(str(db))
    try:
        conn.execute(
            "INSERT INTO coop_experiences (coop_id, company, role, is_seed_data)"
            " VALUES ('seed-a-02', 'Old Co', 'Old Role', 1)"
        )
        conn.commit()
    finally:
        conn.close()

    seed = _seed_file(tmp_path / "seed.json", [_coop("seed-a-01"), _coop("seed-a-02")])

    rc = _run(monkeypatch, coop_seed.cli,
              "--file", str(seed), "--commit", "--db-path", str(db))

    assert rc == 1
    assert _coop_ids(db) == ["seed-a-02"]


def test_coop_non_string_coop_id_fails_cleanly_and_writes_nothing(tmp_path, monkeypatch):
    db = _coop_db(tmp_path)
    bad = dict(_coop("seed-a-02"), coop_id=["seed-a-02"])
    seed = _seed_file(tmp_path / "seed.json", [_coop("seed-a-01"), bad])

    rc = _run(monkeypatch, coop_seed.cli,
              "--file", str(seed), "--commit", "--db-path", str(db))

    assert rc == 1
    assert _coop_ids(db) == []
