"""Tests for scripts/apply_doc_expansion.py.

A wrong path is an error and creates nothing; bad input writes nothing.
cli() reads sys.argv, so the tests swap it. Every database and file lives
under tmp_path. filter's reranker is a stub: no model, no network.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import sys
from pathlib import Path

import pytest

import scripts.apply_doc_expansion as doc_expansion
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


# --- doc expansion: apply ------------------------------------------------------

ROW1 = json.dumps({
    "course_id": "neu-cs-1000",
    "student_queries": ["intro to programming"],
    "keywords": ["python"],
    "zh_keywords": ["编程入门"],
}, ensure_ascii=False)
ROW2 = json.dumps({"course_id": "neu-cs-2000", "keywords": ["data structures"]})
ROW1_TEXT = "intro to programming\npython\n编程入门"
UNTOUCHED = {"neu-cs-1000": None, "neu-cs-2000": None}


def _jsonl(path: Path, *lines: str) -> Path:
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return path


def _course_db(tmp_path: Path, *, old_schema: bool = False) -> Path:
    """Two courses. old_schema: a bare courses table without search_expansion."""
    db = tmp_path / "db" / "courses.db"
    if old_schema:
        db.parent.mkdir()
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE courses (course_id TEXT PRIMARY KEY, raw_text TEXT)")
        conn.executemany("INSERT INTO courses (course_id, raw_text) VALUES (?, ?)",
                         [("neu-cs-1000", "Intro text"), ("neu-cs-2000", "Next text")])
    else:
        init_database(db)
        conn = sqlite3.connect(str(db))
        conn.executemany(
            "INSERT INTO courses (course_id, primary_code, primary_name, metadata,"
            " generated_json, status, raw_text) VALUES (?, ?, ?, '{}', '{}', 'indexed', ?)",
            [("neu-cs-1000", "CS 1000", "Intro", "Intro text"),
             ("neu-cs-2000", "CS 2000", "Next", "Next text")],
        )
    conn.commit()
    conn.close()
    return db


def _expansions(db: Path):
    """course_id -> search_expansion, or None when the column is not there."""
    conn = sqlite3.connect(str(db))
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(courses)")}
        if "search_expansion" not in cols:
            return None
        return dict(conn.execute("SELECT course_id, search_expansion FROM courses"))
    finally:
        conn.close()


def test_apply_dry_run_with_missing_db_fails_and_creates_nothing(
        tmp_path, monkeypatch, capsys):
    src = _jsonl(tmp_path / "expansions.jsonl", ROW1, ROW2)
    missing = tmp_path / "coursse.db"

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(missing))

    assert rc == 1
    assert _names(tmp_path) == ["expansions.jsonl"]
    err = capsys.readouterr().err
    assert "database not found" in err
    assert str(missing) in err


def test_apply_commit_with_missing_db_fails_and_creates_nothing(
        tmp_path, monkeypatch, capsys):
    src = _jsonl(tmp_path / "expansions.jsonl", ROW1, ROW2)
    missing = tmp_path / "coursse.db"

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(missing), "--commit")

    assert rc == 1
    assert _names(tmp_path) == ["expansions.jsonl"]
    err = capsys.readouterr().err
    assert "database not found" in err
    assert str(missing) in err


def test_apply_missing_jsonl_fails_and_writes_nothing(tmp_path, monkeypatch, capsys):
    db = _course_db(tmp_path)
    missing = tmp_path / "expansions.jsnol"

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(missing), "--db-path", str(db), "--commit")

    assert rc == 1
    assert _names(tmp_path) == ["db"]
    assert str(missing) in capsys.readouterr().err
    assert _expansions(db) == UNTOUCHED


def test_apply_unparseable_line_fails_and_writes_nothing(tmp_path, monkeypatch):
    db = _course_db(tmp_path)
    src = _jsonl(tmp_path / "expansions.jsonl",
                 ROW1, '{"course_id": "neu-cs-1500", "keywords": [', ROW2)

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(db), "--commit")

    assert rc == 1
    assert _expansions(db) == UNTOUCHED


def test_apply_non_object_line_fails_and_writes_nothing(tmp_path, monkeypatch):
    db = _course_db(tmp_path)
    src = _jsonl(tmp_path / "expansions.jsonl", ROW1, json.dumps(["neu-cs-2000"]))

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(db), "--commit")

    assert rc == 1
    assert _expansions(db) == UNTOUCHED


def test_apply_row_without_course_id_fails_and_writes_nothing(tmp_path, monkeypatch):
    db = _course_db(tmp_path)
    src = _jsonl(tmp_path / "expansions.jsonl",
                 ROW1, json.dumps({"keywords": ["orphan keyword"]}), ROW2)

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(db), "--commit")

    assert rc == 1
    assert _expansions(db) == UNTOUCHED


def test_apply_row_with_empty_course_id_fails_and_writes_nothing(tmp_path, monkeypatch):
    db = _course_db(tmp_path)
    src = _jsonl(tmp_path / "expansions.jsonl",
                 ROW1, json.dumps({"course_id": "   ", "keywords": ["orphan keyword"]}))

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(db), "--commit")

    assert rc == 1
    assert _expansions(db) == UNTOUCHED


def test_apply_keywords_that_are_not_a_list_fail_and_write_nothing(
        tmp_path, monkeypatch):
    db = _course_db(tmp_path)
    src = _jsonl(tmp_path / "expansions.jsonl",
                 ROW1, json.dumps({"course_id": "neu-cs-2000", "keywords": "data structures"}))

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(db), "--commit")

    assert rc == 1
    assert _expansions(db) == UNTOUCHED


def test_apply_keyword_list_holding_a_number_fails_and_writes_nothing(tmp_path, monkeypatch):
    db = _course_db(tmp_path)
    src = _jsonl(tmp_path / "expansions.jsonl",
                 ROW1, json.dumps({"course_id": "neu-cs-2000", "keywords": ["ok", 7]}))

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(db), "--commit")

    assert rc == 1
    assert _expansions(db) == UNTOUCHED


def test_apply_bad_row_on_old_schema_does_not_add_the_column(tmp_path, monkeypatch):
    db = _course_db(tmp_path, old_schema=True)
    src = _jsonl(tmp_path / "expansions.jsonl",
                 ROW1, json.dumps({"keywords": ["orphan keyword"]}))

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(db), "--commit")

    assert rc == 1
    assert _expansions(db) is None


def test_apply_write_error_on_old_schema_rolls_back_the_added_column(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A trigger aborts every UPDATE: the ALTER that ran before it is rolled back."""
    db = _course_db(tmp_path, old_schema=True)
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TRIGGER block_course_update BEFORE UPDATE ON courses"
        " BEGIN SELECT RAISE(ABORT, 'writes blocked'); END"
    )
    conn.commit()
    conn.close()
    src = _jsonl(tmp_path / "expansions.jsonl", ROW1, ROW2)

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(db), "--commit")

    assert rc == 1
    assert _expansions(db) is None


def test_apply_valid_commit_still_updates_and_skips_blank_lines(tmp_path, monkeypatch):
    db = _course_db(tmp_path)
    src = _jsonl(tmp_path / "expansions.jsonl", ROW1, "", ROW2)

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(db), "--commit")

    assert rc == 0
    assert _expansions(db) == {"neu-cs-1000": ROW1_TEXT, "neu-cs-2000": "data structures"}


def test_apply_valid_dry_run_still_writes_nothing(tmp_path, monkeypatch):
    db = _course_db(tmp_path)
    src = _jsonl(tmp_path / "expansions.jsonl", ROW1, ROW2)

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(db))

    assert rc == 0
    assert _expansions(db) == UNTOUCHED


def test_apply_valid_commit_on_old_schema_still_adds_the_column(tmp_path, monkeypatch):
    db = _course_db(tmp_path, old_schema=True)
    src = _jsonl(tmp_path / "expansions.jsonl", ROW1, ROW2)

    rc = _run(monkeypatch, doc_expansion.cli,
              "apply", "--jsonl", str(src), "--db-path", str(db), "--commit")

    assert rc == 0
    assert _expansions(db) == {"neu-cs-1000": ROW1_TEXT, "neu-cs-2000": "data structures"}


# --- doc expansion: filter (stub reranker) ------------------------------------


class _FakeReranker:
    def score(self, query, docs):
        return [0.9 for _ in docs]


class _ExplodingReranker:
    def __init__(self) -> None:
        self.calls = 0

    def score(self, query, docs):
        self.calls += 1
        if self.calls > 1:
            raise RuntimeError("reranker exploded")
        return [0.9 for _ in docs]


def _stub_reranker(monkeypatch, reranker=None) -> None:
    import api.main

    monkeypatch.setattr(api.main, "_build_inference_stack",
                        lambda *a, **k: (None, reranker or _FakeReranker()))


def test_filter_with_missing_db_fails_and_creates_nothing(
        tmp_path, monkeypatch, capsys):
    _stub_reranker(monkeypatch)
    src = _jsonl(tmp_path / "expansions.jsonl", ROW1)
    missing = tmp_path / "coursse.db"

    rc = _run(monkeypatch, doc_expansion.cli,
              "filter", "--jsonl", str(src), "--db-path", str(missing))

    assert rc == 1
    assert _names(tmp_path) == ["expansions.jsonl"]
    err = capsys.readouterr().err
    assert "database not found" in err
    assert str(missing) in err


def test_filter_with_missing_jsonl_fails_and_creates_nothing(
        tmp_path, monkeypatch, capsys):
    _stub_reranker(monkeypatch)
    db = _course_db(tmp_path)
    missing = tmp_path / "expansions.jsnol"

    rc = _run(monkeypatch, doc_expansion.cli,
              "filter", "--jsonl", str(missing), "--db-path", str(db))

    assert rc == 1
    assert _names(tmp_path) == ["db"]
    assert str(missing) in capsys.readouterr().err


def test_filter_bad_row_leaves_the_previous_output_untouched(tmp_path, monkeypatch):
    _stub_reranker(monkeypatch)
    db = _course_db(tmp_path)
    src = _jsonl(tmp_path / "expansions.jsonl",
                 ROW1, json.dumps({"student_queries": ["orphan query"]}))
    out = tmp_path / "expansions.filtered.jsonl"
    out.write_text("previous output\n", encoding="utf-8")

    rc = _run(monkeypatch, doc_expansion.cli,
              "filter", "--jsonl", str(src), "--db-path", str(db))

    assert rc == 1
    assert out.read_text(encoding="utf-8") == "previous output\n"
    assert _names(tmp_path) == ["db", "expansions.filtered.jsonl", "expansions.jsonl"]


def test_filter_reranker_failure_leaves_the_previous_output_untouched(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _stub_reranker(monkeypatch, _ExplodingReranker())
    db = _course_db(tmp_path)
    row2_with_queries = json.dumps(
        {"course_id": "neu-cs-2000", "student_queries": ["data structures"]})
    src = _jsonl(tmp_path / "expansions.jsonl", ROW1, row2_with_queries)
    out = tmp_path / "expansions.filtered.jsonl"
    out.write_text("previous output\n", encoding="utf-8")

    rc = _run(monkeypatch, doc_expansion.cli,
              "filter", "--jsonl", str(src), "--db-path", str(db))

    assert rc == 1
    assert out.read_text(encoding="utf-8") == "previous output\n"
    assert _names(tmp_path) == ["db", "expansions.filtered.jsonl", "expansions.jsonl"]


def test_filter_valid_input_still_writes_every_row(tmp_path, monkeypatch):
    _stub_reranker(monkeypatch)
    db = _course_db(tmp_path)
    src = _jsonl(tmp_path / "expansions.jsonl", ROW1, ROW2)

    rc = _run(monkeypatch, doc_expansion.cli,
              "filter", "--jsonl", str(src), "--db-path", str(db))

    assert rc == 0
    out = tmp_path / "expansions.filtered.jsonl"
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert rows == [json.loads(ROW1), json.loads(ROW2)]


def test_filter_output_gets_the_usual_file_mode(tmp_path, monkeypatch):
    """mkstemp makes 0600 files; the published output must not stay that way."""
    _stub_reranker(monkeypatch)
    db = _course_db(tmp_path)
    src = _jsonl(tmp_path / "expansions.jsonl", ROW1, ROW2)
    umask = os.umask(0)
    os.umask(umask)

    rc = _run(monkeypatch, doc_expansion.cli,
              "filter", "--jsonl", str(src), "--db-path", str(db))

    assert rc == 0
    out = tmp_path / "expansions.filtered.jsonl"
    assert stat.S_IMODE(out.stat().st_mode) == 0o666 & ~umask


# --- doc expansion: glossary ----------------------------------------------------


def test_glossary_missing_jsonl_fails_and_creates_nothing(tmp_path, monkeypatch, capsys):
    missing = tmp_path / "expansions.jsnol"
    out = tmp_path / "glossary" / "acronyms.json"

    rc = _run(monkeypatch, doc_expansion.cli,
              "glossary", "--jsonl", str(missing), "--out", str(out), "--commit")

    assert rc == 1
    assert _names(tmp_path) == []
    assert str(missing) in capsys.readouterr().err


def test_glossary_torn_line_fails_and_writes_nothing(tmp_path, monkeypatch):
    src = _jsonl(tmp_path / "expansions.jsonl", json.dumps({
        "course_id": "neu-cs-3000",
        "acronyms": [{"acronym": "DBMS", "expansion": "database management system"}],
    }), '{"course_id": "neu-cs-4000", "acro')
    out = tmp_path / "acronyms.json"

    rc = _run(monkeypatch, doc_expansion.cli,
              "glossary", "--jsonl", str(src), "--out", str(out), "--commit")

    assert rc == 1
    assert not out.exists()


def test_glossary_valid_input_still_writes_the_glossary(tmp_path, monkeypatch):
    src = _jsonl(tmp_path / "expansions.jsonl", json.dumps({
        "course_id": "neu-cs-3000",
        "acronyms": [{"acronym": "DBMS", "expansion": "database management system"}],
    }), "")
    out = tmp_path / "glossary" / "acronyms.json"

    rc = _run(monkeypatch, doc_expansion.cli,
              "glossary", "--jsonl", str(src), "--out", str(out), "--commit")

    assert rc == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {
        "DBMS": ["database management system"]
    }
