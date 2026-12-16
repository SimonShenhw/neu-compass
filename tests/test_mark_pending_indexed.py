"""Tests for scripts/mark_pending_indexed — the index is consulted before any
row is flipped. No model, no network: SQLite + index files under tmp_path only.
"""

from __future__ import annotations

import json
import runpy
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pytest

import scripts.mark_pending_indexed as mark_pending_indexed
from config import settings
from db.repository import CourseRepository
from rag.index import FaissIndex, text_fingerprint
from schemas.course import Course
from scripts.init_db import init_database

SCRIPT = Path(mark_pending_indexed.__file__).resolve()

OK_TEXT = "syllabus: graph algorithms\n"
OK_ZH_TEXT = "课程大纲：机器学习基础"
STALE_OLD_TEXT = "syllabus: compilers, 2026 edition"
STALE_NEW_TEXT = "syllabus: compilers, 2027 edition"
DONE_TEXT = "syllabus: operating systems"
FAILED_TEXT = "syllabus: network security"


def _seed(tmp_path: Path, *, tag: str) -> tuple[Path, Path]:
    """A tmp DB with one course per verification outcome, plus an index whose
    fingerprints match only some of them."""
    db_path = tmp_path / f"courses_{tag}.db"
    init_database(db_path)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    repo = CourseRepository(conn)
    rows = [
        ("c-ok", "CS 5800", OK_TEXT),            # verified -> flipped
        ("c-ok-zh", "DS 5220", OK_ZH_TEXT),      # verified (non-ASCII) -> flipped
        ("c-missing", "CS 5200", "syllabus: database management"),  # no vector
        ("c-stale", "CS 4410", STALE_NEW_TEXT),  # vector from older text
        ("c-nofp", "CS 5700", "syllabus: computer networks"),       # legacy vector
        ("c-notext", "CS 5010", None),           # no raw_text
        ("c-empty", "CS 5004", ""),              # empty raw_text
        ("c-done", "CS 5600", DONE_TEXT),        # already indexed
        ("c-failed", "CY 5130", FAILED_TEXT),    # failed
    ]
    for course_id, code, raw_text in rows:
        repo.insert(
            Course(course_id=course_id, primary_code=code, primary_name=course_id),
            raw_text=raw_text,
        )
    repo.mark_indexed("c-done")
    repo.mark_failed("c-failed")
    conn.commit()
    conn.close()

    index = FaissIndex()
    rng = np.random.default_rng(7)
    vectors = rng.standard_normal((7, index.dim)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    index.add(
        vectors[:6],
        ["c-ok", "c-ok-zh", "c-stale", "c-empty", "c-done", "c-failed"],
        fingerprints=[
            text_fingerprint(OK_TEXT),
            text_fingerprint(OK_ZH_TEXT),
            text_fingerprint(STALE_OLD_TEXT),  # stale: the DB holds newer text
            text_fingerprint(""),
            text_fingerprint(DONE_TEXT),
            text_fingerprint(FAILED_TEXT),
        ],
    )
    index.add(vectors[6:], ["c-nofp"])  # legacy build: no fingerprint recorded

    index_dir = tmp_path / f"faiss_index_{tag}"
    index.save(index_dir, model_name=settings.embedding_model)
    return db_path, index_dir


def _point_at(
    monkeypatch: pytest.MonkeyPatch, db_path: Path, index_dir: Path
) -> None:
    monkeypatch.setattr(settings, "sqlite_path", str(db_path))
    monkeypatch.setattr(settings, "faiss_index_path", str(index_dir))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])


def _rows(db_path: Path) -> dict[str, tuple[str, str | None]]:
    conn = sqlite3.connect(str(db_path))
    try:
        return {
            cid: (status, indexed_at)
            for cid, status, indexed_at in conn.execute(
                "SELECT course_id, status, indexed_at FROM courses"
            )
        }
    finally:
        conn.close()


def test_verified_courses_are_flipped_others_stay_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, index_dir = _seed(tmp_path, tag="flip")
    before = _rows(db_path)
    _point_at(monkeypatch, db_path, index_dir)

    assert mark_pending_indexed.main() == 0

    after = _rows(db_path)
    for course_id in ("c-ok", "c-ok-zh"):
        assert after[course_id][0] == "indexed", course_id
        assert after[course_id][1] is not None, course_id
    for course_id in ("c-missing", "c-stale", "c-nofp", "c-notext", "c-empty"):
        assert after[course_id] == ("pending", None), course_id
    # Non-pending rows keep their status AND their indexed_at.
    assert after["c-done"] == before["c-done"]
    assert after["c-failed"] == before["c-failed"]


def test_run_reports_each_reason_with_a_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path, index_dir = _seed(tmp_path, tag="output")
    capsys.readouterr()  # drop init_database's own lines
    _point_at(monkeypatch, db_path, index_dir)

    assert mark_pending_indexed.main() == 0

    out = capsys.readouterr().out
    assert "flipped pending -> indexed: 2 rows" in out
    assert "no raw_text" in out and "2" in out
    assert "no vector" in out
    assert "no fingerprint" in out
    assert "text changed" in out


def test_idempotent_second_run_flips_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, index_dir = _seed(tmp_path, tag="idem")
    _point_at(monkeypatch, db_path, index_dir)

    assert mark_pending_indexed.main() == 0
    after_first = _rows(db_path)
    assert mark_pending_indexed.main() == 0
    assert _rows(db_path) == after_first


def test_no_argument_usage_reads_the_configured_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, index_dir = _seed(tmp_path, tag="cli")
    _point_at(monkeypatch, db_path, index_dir)

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert stopped.value.code in (0, None)

    after = _rows(db_path)
    assert after["c-ok"][0] == "indexed"
    assert after["c-ok-zh"][0] == "indexed"
    for course_id in ("c-missing", "c-stale", "c-nofp", "c-notext", "c-empty"):
        assert after[course_id][0] == "pending", course_id


def test_cli_flags_override_the_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, index_dir = _seed(tmp_path, tag="flags")
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "unused.db"))
    monkeypatch.setattr(settings, "faiss_index_path", str(tmp_path / "unused_index"))

    assert mark_pending_indexed.main(
        ["--db-path", str(db_path), "--index-path", str(index_dir)]
    ) == 0

    after = _rows(db_path)
    assert after["c-ok"][0] == "indexed"
    assert after["c-stale"][0] == "pending"
    assert not (tmp_path / "unused.db").exists()


def test_missing_index_returns_one_and_flips_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path, _ = _seed(tmp_path, tag="missing")
    capsys.readouterr()  # drop init_database's own lines
    before = _rows(db_path)
    _point_at(monkeypatch, db_path, tmp_path / "no_index_here")

    assert mark_pending_indexed.main() == 1

    assert _rows(db_path) == before
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1
    assert out[0].startswith("index not usable:")
    assert "rebuild_faiss" in out[0]


def test_tampered_id_map_checksum_flips_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, index_dir = _seed(tmp_path, tag="tampered")
    before = _rows(db_path)

    id_map_path = index_dir / FaissIndex.ID_MAP_FILE
    payload = json.loads(id_map_path.read_text(encoding="utf-8"))
    payload["tampered"] = True  # valid JSON, but no longer matches the manifest checksum
    id_map_path.write_text(json.dumps(payload), encoding="utf-8")

    _point_at(monkeypatch, db_path, index_dir)

    assert mark_pending_indexed.main() == 1
    assert _rows(db_path) == before


def test_torn_index_set_flips_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Manifest pins index.faiss; replacing the binary without re-saving the
    manifest is a torn publish — load(verify_checksums=True) refuses it."""
    db_path, index_dir = _seed(tmp_path, tag="torn")
    before = _rows(db_path)

    other = FaissIndex()
    rng = np.random.default_rng(99)
    vector = rng.standard_normal((1, other.dim)).astype(np.float32)
    vector /= np.linalg.norm(vector)
    other.add(vector, ["c-missing"], fingerprints=[text_fingerprint("other text")])
    other.save(index_dir, model_name=settings.embedding_model, atomic=False)
    (index_dir / FaissIndex.MANIFEST_FILE).write_text(
        json.dumps({"version": "1.0", "dimension": other.dim, "count": 999}),
        encoding="utf-8",
    )

    _point_at(monkeypatch, db_path, index_dir)

    assert mark_pending_indexed.main() == 1
    assert _rows(db_path) == before


def test_index_directory_is_only_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, index_dir = _seed(tmp_path, tag="readonly")
    snapshot = {
        p.name: p.read_bytes() for p in sorted(index_dir.iterdir()) if p.is_file()
    }
    _point_at(monkeypatch, db_path, index_dir)

    assert mark_pending_indexed.main() == 0

    assert {
        p.name: p.read_bytes() for p in sorted(index_dir.iterdir()) if p.is_file()
    } == snapshot


def test_text_rewritten_after_the_check_is_not_flipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ingest that rewrites raw_text between the fingerprint check and the
    UPDATE must not get the course flipped on the old text's vector."""
    db_path, index_dir = _seed(tmp_path, tag="race")
    _point_at(monkeypatch, db_path, index_dir)
    real_fingerprint = mark_pending_indexed.text_fingerprint

    def fingerprint_then_rewrite(text: str) -> str:
        if text == OK_TEXT:
            other = sqlite3.connect(str(db_path))
            try:
                other.execute(
                    "UPDATE courses SET raw_text = ? WHERE course_id = 'c-ok'",
                    ("syllabus: graph algorithms, rewritten",),
                )
                other.commit()
            finally:
                other.close()
        return real_fingerprint(text)

    monkeypatch.setattr(mark_pending_indexed, "text_fingerprint", fingerprint_then_rewrite)

    assert mark_pending_indexed.main() == 0

    after = _rows(db_path)
    assert after["c-ok"] == ("pending", None)
    assert after["c-ok-zh"][0] == "indexed"
