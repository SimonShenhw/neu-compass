"""Tests for scripts/backup_daemon.py, the daily backup sidecar.

What is wanted:
  * a snapshot whose write fails halfway leaves no half-written file behind;
  * a failed daily (scheduled) snapshot is retried the same day, 5 minutes
    after the failure, at most 3 retries that day;
  * the startup snapshot (and --once) is not retried: when it fails the
    process still ends with an error, and the container restarts it.
Kept as they are: the paths, the file-name format, KEEP = 14, how it is
started (plain run / --once), standard library only.

How these tests drive it (nothing really waits, nothing touches /data):
  * DB_PATH and BACKUP_DIR are pointed at tmp_path;
  * the module's clock (its `dt` alias of datetime) is swapped for a fake
    clock, and time.sleep advances that clock instead of sleeping;
  * "fails halfway through the write" comes from the module's
    sqlite3.connect returning connections built with factory= a Connection
    subclass whose backup() writes part of a database into the target and
    then raises (backup on the C type itself cannot be patched).
"""
from __future__ import annotations

import ast
import contextlib
import datetime as real_dt
import re
import sqlite3
import sys
import tempfile
import types
from pathlib import Path

import pytest

import scripts.backup_daemon as bd

_REAL_CONNECT = sqlite3.connect
_ROWS = 500
_NAME = re.compile(r"courses-\d{8}-\d{6}\.db")


class _Stop(BaseException):
    """Ends the daemon's endless loop from inside the fake sleep. A
    BaseException, so the daemon's own `except Exception` cannot swallow it."""


def _at(day: int, hour: int, minute: int) -> real_dt.datetime:
    return real_dt.datetime(2026, 12, day, hour, minute)


class _Rig:
    """A source database, a fake clock, a fake sleep and a flaky backup()."""

    def __init__(self, tmp_path, monkeypatch, start, plan, horizon):
        self.now = start
        self.plan = list(plan)  # one entry per backup() call: "ok" / "fail"
        self.horizon = horizon  # a sleep that would pass this ends the run
        self.attempts: list[real_dt.datetime] = []  # clock at each backup()
        self.sleeps: list[float] = []
        data = tmp_path / "data"
        data.mkdir()
        self.db = data / "courses.db"
        self.backups = data / "backups"
        self.systmp = tmp_path / "systmp"
        self.systmp.mkdir()
        with contextlib.closing(_REAL_CONNECT(self.db)) as con:
            con.execute(
                "CREATE TABLE courses (id INTEGER PRIMARY KEY, code TEXT, title TEXT)")
            con.executemany(
                "INSERT INTO courses (code, title) VALUES (?, ?)",
                [(f"CS{i:04d}", "t" * 200) for i in range(_ROWS)])
            con.commit()
        rig = self

        class FakeDateTime(real_dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return rig.now if tz is None else rig.now.replace(tzinfo=tz)

            @classmethod
            def today(cls):
                return rig.now

        class FakeDate(real_dt.date):
            @classmethod
            def today(cls):
                return rig.now.date()

        fake_dt = types.ModuleType("datetime")
        fake_dt.__dict__.update(
            {k: v for k, v in vars(real_dt).items() if not k.startswith("__")})
        fake_dt.datetime = FakeDateTime
        fake_dt.date = FakeDate

        def fake_sleep(seconds):
            rig.sleeps.append(seconds)
            if len(rig.sleeps) > 400:
                raise _Stop("too many sleeps")
            after = rig.now + real_dt.timedelta(seconds=seconds)
            if after > rig.horizon:
                raise _Stop("end of the simulated period")
            rig.now = after

        class Flaky(sqlite3.Connection):
            def backup(self, target, *args, **kwargs):
                rig.attempts.append(rig.now)
                if len(rig.attempts) > 40:
                    raise _Stop("too many snapshot attempts")
                if rig.plan and rig.plan.pop(0) == "fail":
                    # Part of a database lands in the target, then the disk
                    # "fills up": a half-written snapshot.
                    target.execute("CREATE TABLE IF NOT EXISTS half_written (x)")
                    target.execute("INSERT INTO half_written VALUES (1)")
                    target.commit()
                    raise sqlite3.OperationalError(
                        "database or disk is full (injected halfway through the copy)")
                return super().backup(target, *args, **kwargs)

        def fake_connect(database, *args, **kwargs):
            kwargs["factory"] = Flaky
            return _REAL_CONNECT(database, *args, **kwargs)

        monkeypatch.setattr(bd, "DB_PATH", self.db)
        monkeypatch.setattr(bd, "BACKUP_DIR", self.backups)
        monkeypatch.setattr(bd, "dt", fake_dt)
        monkeypatch.setattr(bd.time, "sleep", fake_sleep)
        monkeypatch.setattr(bd.sqlite3, "connect", fake_connect)
        monkeypatch.setattr(tempfile, "tempdir", str(self.systmp))
        monkeypatch.setattr(sys, "argv", ["backup_daemon.py"])


def _files(folder: Path) -> list[str]:
    """Every file under folder (relative paths), empty when it is missing."""
    if not folder.exists():
        return []
    return sorted(p.relative_to(folder).as_posix()
                  for p in folder.rglob("*") if p.is_file())


def _assert_complete(path: Path) -> None:
    uri = path.as_uri() + "?mode=ro"
    with contextlib.closing(_REAL_CONNECT(uri, uri=True)) as con:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert tables == {"courses"}, f"{path.name} is not a clean copy: {tables}"
        assert con.execute("SELECT count(*) FROM courses").fetchone()[0] == _ROWS


def _exit_of_main():
    """main()'s way out when it must not keep running: an exception, a
    SystemExit code, or a return value."""
    try:
        code = bd.main()
    except _Stop:
        pytest.fail("the daemon kept going (retried or slept on) after the "
                    "first snapshot failed")
    except SystemExit as e:
        return e.code if e.code is not None else 0
    except Exception:
        return "raised"
    return code


def test_failed_daily_run_retried_every_5_minutes_at_most_3_times_a_day(
        tmp_path, monkeypatch):
    rig = _Rig(tmp_path, monkeypatch, start=_at(16, 9, 0),
               plan=["ok", "fail", "fail", "fail", "fail", "fail", "ok"],
               horizon=_at(19, 0, 0))
    with pytest.raises(_Stop):
        bd.main()
    assert rig.attempts == [
        _at(16, 9, 0),  # startup snapshot
        # 12-17: the 04:10 run and its 3 retries all fail; nothing more that day
        _at(17, 4, 10), _at(17, 4, 15), _at(17, 4, 20), _at(17, 4, 25),
        # 12-18: the daily run gets its retries again; the first retry works
        _at(18, 4, 10), _at(18, 4, 15),
    ]
    names = _files(rig.backups)
    assert len(names) == 2, names
    assert names[0] == "courses-20261216-090000.db"
    assert _NAME.fullmatch(names[1]) and names[1].startswith("courses-20261218-"), names
    for name in names:
        _assert_complete(rig.backups / name)
    assert _files(rig.systmp) == []


def test_write_failing_halfway_leaves_no_file_and_the_retry_succeeds(
        tmp_path, monkeypatch):
    rig = _Rig(tmp_path, monkeypatch, start=_at(16, 9, 0),
               plan=["ok", "fail", "ok"], horizon=_at(18, 0, 0))
    with pytest.raises(_Stop):
        bd.main()
    assert rig.attempts == [_at(16, 9, 0), _at(17, 4, 10), _at(17, 4, 15)]
    names = _files(rig.backups)
    assert len(names) == 2, names
    assert names[0] == "courses-20261216-090000.db"
    assert _NAME.fullmatch(names[1]) and names[1].startswith("courses-20261217-"), names
    for name in names:
        _assert_complete(rig.backups / name)
    assert _files(rig.systmp) == []


def test_take_snapshot_failing_halfway_leaves_nothing_and_does_not_block_the_day(
        tmp_path, monkeypatch):
    rig = _Rig(tmp_path, monkeypatch, start=_at(16, 9, 0),
               plan=["fail", "ok"], horizon=_at(16, 10, 0))
    with pytest.raises(sqlite3.OperationalError):
        bd.take_snapshot()
    assert _files(rig.backups) == []
    assert _files(rig.systmp) == []
    rig.now = _at(16, 9, 5)
    made = bd.take_snapshot()
    assert made is not None, "a failed write must not count as today's snapshot"
    made = Path(made)
    assert _files(rig.backups) == [made.name]
    assert _NAME.fullmatch(made.name) and made.name.startswith("courses-20261216-")
    _assert_complete(made)


def test_startup_snapshot_failure_still_exits_without_retry(tmp_path, monkeypatch):
    rig = _Rig(tmp_path, monkeypatch, start=_at(16, 9, 0),
               plan=["fail"], horizon=_at(16, 10, 0))
    assert _exit_of_main() not in (0, None)
    assert rig.attempts == [_at(16, 9, 0)]
    assert _files(rig.backups) == []
    assert _files(rig.systmp) == []


def test_once_failure_still_exits_without_retry(tmp_path, monkeypatch):
    rig = _Rig(tmp_path, monkeypatch, start=_at(16, 9, 0),
               plan=["fail"], horizon=_at(16, 10, 0))
    monkeypatch.setattr(sys, "argv", ["backup_daemon.py", "--once"])
    assert _exit_of_main() not in (0, None)
    assert rig.attempts == [_at(16, 9, 0)]
    assert _files(rig.backups) == []
    assert _files(rig.systmp) == []


def test_once_mode_name_format_and_keep_14_as_before(tmp_path, monkeypatch):
    rig = _Rig(tmp_path, monkeypatch, start=_at(16, 9, 0),
               plan=[], horizon=_at(16, 10, 0))
    rig.backups.mkdir()
    old = [f"courses-202612{d:02d}-041000.db" for d in range(1, 15)]
    for name in old:
        (rig.backups / name).write_bytes(b"an older snapshot")
    monkeypatch.setattr(sys, "argv", ["backup_daemon.py", "--once"])
    assert bd.main() == 0
    assert rig.sleeps == []
    assert _files(rig.backups) == sorted(old[1:] + ["courses-20261216-090000.db"])
    _assert_complete(rig.backups / "courses-20261216-090000.db")


def test_paths_and_schedule_are_unchanged():
    assert bd.DB_PATH == Path("/data/courses.db")
    assert bd.BACKUP_DIR == Path("/data/backups")
    assert bd.KEEP == 14
    assert (bd.DAILY_AT_HOUR, bd.DAILY_AT_MINUTE) == (4, 10)


def test_standard_library_only():
    tree = ast.parse(Path(bd.__file__).read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    outside = sorted(n for n in names
                     if n != "__future__" and n not in sys.stdlib_module_names)
    assert outside == []


# ---------------------------------------------------------------------------
# A killed earlier run left a temporary file behind.
# ---------------------------------------------------------------------------


def test_leftover_partial_files_from_a_killed_run_are_removed(
        tmp_path, monkeypatch):
    rig = _Rig(tmp_path, monkeypatch, start=_at(16, 9, 0),
               plan=[], horizon=_at(16, 10, 0))
    rig.backups.mkdir()
    leftover = rig.backups / ".courses-20261215-041000.db.partial"
    leftover.write_bytes(b"half a database from a killed run")
    leftover.with_name(leftover.name + "-journal").write_bytes(b"j")

    made = bd.take_snapshot()
    assert made is not None
    made = Path(made)
    assert _NAME.fullmatch(made.name) and made.name.startswith("courses-20261216-")
    assert _files(rig.backups) == [made.name]
    _assert_complete(made)
    assert _files(rig.systmp) == []
