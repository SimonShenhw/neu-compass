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
import os
import re
import shutil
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
        # Never let a developer's environment point a test at a real mirror.
        # 中文:测试不能沿用外部环境里的真实副本目录。
        monkeypatch.delenv("BACKUP_MIRROR_DIR", raising=False)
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


def test_primary_prunes_only_real_snapshot_names(tmp_path, monkeypatch):
    rig = _Rig(tmp_path, monkeypatch, start=_at(16, 9, 0),
               plan=[], horizon=_at(16, 10, 0))
    rig.backups.mkdir()
    old = [f"courses-202612{d:02d}-041000.db" for d in range(1, 15)]
    other = ["courses-debug.db", "courses-20260230-041000.db", "courses-20261215-250000.db"]
    for name in old + other:
        (rig.backups / name).touch()
    made = bd.take_snapshot()
    assert _files(rig.backups) == sorted(old[1:] + other + [made.name])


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


# ---------------------------------------------------------------------------
# Mirror tests use only the existing entry points and a second temp directory.
# 中文:只从原有入口测副本,用另一个临时目录模拟第二块盘。
# ---------------------------------------------------------------------------


_MARKER = ".neu-compass-mirror"


def _mirror_files(mirror):
    names = _files(mirror)
    names.remove(_MARKER)
    return names


def _mirror_rig(tmp_path, monkeypatch, *, same_device=False):
    rig = _Rig(tmp_path, monkeypatch, start=_at(16, 9, 0),
               plan=[], horizon=_at(18, 0, 0))
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    (mirror / _MARKER).touch()
    monkeypatch.setenv("BACKUP_MIRROR_DIR", str(mirror))
    if not same_device:
        real_stat = os.stat

        def other_device(path, *args, **kwargs):
            result = real_stat(path, *args, **kwargs)
            if not isinstance(path, int) and Path(path) == mirror:
                fields = list(result)
                fields[2] += 1  # st_dev
                return os.stat_result(fields)
            return result

        monkeypatch.setattr(os, "stat", other_device)
    return rig, mirror


@pytest.mark.parametrize("empty", [False, True])
def test_without_mirror_once_output_and_exit_are_unchanged(tmp_path, monkeypatch, capsys, empty):
    rig = _Rig(tmp_path, monkeypatch, start=_at(16, 9, 0),
               plan=[], horizon=_at(16, 10, 0))
    if empty:
        monkeypatch.setenv("BACKUP_MIRROR_DIR", "")
    monkeypatch.setattr(sys, "argv", ["backup_daemon.py", "--once"])
    assert bd.main() == 0
    assert bd.main() == 0
    name = "courses-20261216-090000.db"
    assert _files(rig.backups) == [name]
    size = (rig.backups / name).stat().st_size / 1_048_576
    assert capsys.readouterr().out.splitlines() == [
        f"[backup] 2026-12-16T09:00:00 snapshot ok: {name} ({size:.1f} MB)",
        f"[backup] 2026-12-16T09:00:00 snapshot for 20261216 already exists ({name}); skipping",
    ]


def test_mirror_fsync_then_atomic_rename(tmp_path, monkeypatch, capsys):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    real_fsync, real_replace = os.fsync, os.replace
    events = []

    def fsync(fd):
        real_fsync(fd)
        (temp,) = mirror.glob("*.partial")
        events.append(("fsync", temp, os.path.samestat(os.fstat(fd), temp.stat())))

    def replace(src, dst):
        if Path(dst).parent == mirror:
            events.append(("rename", Path(src), not list(mirror.glob("courses-*.db"))))
        real_replace(src, dst)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(sys, "argv", ["backup_daemon.py", "--once"])
    assert bd.main() == 0
    (name,) = _files(rig.backups)
    assert _mirror_files(mirror) == [name]
    assert (mirror / name).read_bytes() == (rig.backups / name).read_bytes()
    temp = events[0][1]
    assert events == [("fsync", temp, True), ("rename", temp, True)]
    assert "copied=1 deleted=0" in capsys.readouterr().out


def test_mirror_backfills_then_tracks_daily_rotation(tmp_path, monkeypatch, capsys):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    rig.backups.mkdir()
    old = [f"courses-202612{d:02d}-041000.db" for d in range(1, 15)]
    for name in old:
        (rig.backups / name).write_bytes(b"history")
    for name in (old[0], old[-1]):
        (mirror / name).write_bytes(b"history")
    (rig.backups / "prerelease-before.db").write_bytes(b"private")
    with pytest.raises(_Stop):
        bd.main()
    assert rig.attempts == [_at(16, 9, 0), _at(17, 4, 10)]
    kept = old[2:] + ["courses-20261216-090000.db", "courses-20261217-041000.db"]
    assert _mirror_files(mirror) == kept
    assert _files(rig.backups) == [*kept, "prerelease-before.db"]
    for name in kept:
        assert (mirror / name).read_bytes() == (rig.backups / name).read_bytes()
    out = capsys.readouterr().out
    assert "copied=13 deleted=1" in out
    assert "copied=1 deleted=1" in out


def _mirror_history(mirror):
    old = [f"courses-202612{d:02d}-041000.db" for d in range(1, 15)]
    for name in old:
        (mirror / name).write_bytes(b"history")
    return old


def _symlink(link, target):
    try:
        link.symlink_to(target)
    except OSError as e:
        if getattr(e, "winerror", None) == 1314:
            pytest.skip("Windows requires permission to create symbolic links")
        raise


def test_mirror_keeps_history_after_primary_replacement(tmp_path, monkeypatch):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    old = _mirror_history(mirror)
    made = bd.take_snapshot()
    assert _files(rig.backups) == [made.name]
    assert _mirror_files(mirror) == [*old[1:], made.name]
    _assert_complete(mirror / made.name)


def test_mirror_does_not_backfill_outside_latest_14(tmp_path, monkeypatch):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    old = _mirror_history(mirror)
    rig.backups.mkdir()
    stale = rig.backups / "courses-20261130-041000.db"
    stale.write_bytes(b"restored")
    made = bd.take_snapshot()
    assert not (mirror / stale.name).exists()
    assert _mirror_files(mirror) == [*old[1:], made.name]


@pytest.mark.parametrize("kind", ["missing", "directory", "symlink"])
def test_mirror_requires_regular_marker(tmp_path, monkeypatch, capsys, kind):
    _, mirror = _mirror_rig(tmp_path, monkeypatch)
    marker = mirror / _MARKER
    marker.unlink()
    if kind == "directory":
        marker.mkdir()
    elif kind == "symlink":
        target = tmp_path / "marker-target"
        target.touch()
        _symlink(marker, target)
    old = _mirror_history(mirror)
    partial = mirror / ".courses-20261215-041000.db.abc_1234.partial"
    partial.touch()
    before = set(mirror.iterdir())
    made = bd.take_snapshot()
    _assert_complete(made)
    assert set(mirror.iterdir()) == before
    assert all((mirror / name).read_bytes() == b"history" for name in old)
    lines = [line for line in capsys.readouterr().out.splitlines() if "mirror" in line]
    assert len(lines) == 1 and "skipped" in lines[0] and "marker" in lines[0]


def test_mirror_cleans_only_its_regular_partials_before_copy(tmp_path, monkeypatch, capsys):
    _, mirror = _mirror_rig(tmp_path, monkeypatch)
    prefix = ".courses-20261215-041000.db."
    stale = [mirror / f"{prefix}{token}.partial" for token in ("abc_1234", "12345678")]
    for path in stale:
        path.touch()
    unrelated = [
        prefix + "partial", prefix + "short.partial", prefix + "abcdefgh9.partial",
        prefix + "abc-1234.partial", prefix + "abc_1234.partial.bak",
        ".courses-20260230-041000.db.abc_1234.partial",
        ".courses-20261215-240000.db.abc_1234.partial",
        "courses-20261215-041000.db.abc_1234.partial",
    ]
    for name in unrelated:
        (mirror / name).write_bytes(b"keep")
    folder = mirror / (prefix + "abcdefgh.partial")
    folder.mkdir()
    real_copy = shutil.copyfileobj
    leftovers = []

    def observe(src, dst):
        leftovers.extend(path for path in stale if path.exists())
        real_copy(src, dst)

    monkeypatch.setattr(shutil, "copyfileobj", observe)
    made = bd.take_snapshot()
    _assert_complete(mirror / made.name)
    assert not leftovers and not any(path.exists() for path in stale)
    assert folder.is_dir()
    assert all((mirror / name).read_bytes() == b"keep" for name in unrelated)
    assert "mirror: copied=1 deleted=0 partials=2" in capsys.readouterr().out


def test_mirror_delete_failure_still_copies_then_retries(tmp_path, monkeypatch, capsys):
    _, mirror = _mirror_rig(tmp_path, monkeypatch)
    old = _mirror_history(mirror)
    expired = mirror / old[0]
    real_unlink = Path.unlink

    def deny_expired(path, *args, **kwargs):
        if path == expired:
            raise PermissionError("delete denied")
        return real_unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", deny_expired)
        made = bd.take_snapshot()
    _assert_complete(mirror / made.name)
    assert expired.exists()
    assert "mirror delete failed" in capsys.readouterr().out
    assert bd.take_snapshot() is None
    assert not expired.exists()
    assert _mirror_files(mirror) == [*old[1:], made.name]
    assert "copied=0 deleted=1" in capsys.readouterr().out


def test_mirror_leaves_snapshot_symlinks_alone(tmp_path, monkeypatch, capsys):
    _, mirror = _mirror_rig(tmp_path, monkeypatch)
    old = _mirror_history(mirror)
    target = tmp_path / "unrelated"
    target.write_bytes(b"untouched")
    expired = mirror / "courses-20261130-041000.db"
    today = mirror / "courses-20261216-090000.db"
    partial = mirror / ".courses-20261215-041000.db.abcd1234.partial"
    for link in (expired, today, partial):
        _symlink(link, target)
    made = bd.take_snapshot()
    assert made.name == today.name
    assert expired.is_symlink() and today.is_symlink() and partial.is_symlink()
    assert target.read_bytes() == b"untouched"
    assert "FileExistsError" in capsys.readouterr().out
    assert sorted(p.name for p in mirror.glob("*.db") if not p.is_symlink()) == old[1:]


def test_mirror_only_manages_regular_timestamped_files(tmp_path, monkeypatch):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    rig.backups.mkdir()
    (rig.backups / "courses-debug.db").write_bytes(b"ignore")
    unrelated = ["notes", "prerelease-before.db", "courses-old.db", "courses-20261201-04100.db",
                 "courses-20260230-041000.db", "courses-20261201-250000.db", "courses-20261201-041000.db.bak",
                 ".courses-20261216-090000.db.partial",
                 "courses-２０２６１２０１-041000.db"]  # noqa: RUF001 — full-width digits on purpose: not a snapshot
    for name in unrelated:
        (mirror / name).write_bytes(b"untouched")
    folder = mirror / "courses-20261202-041000.db"
    folder.mkdir()
    (rig.backups / folder.name).write_bytes(b"blocked by directory")
    made = bd.take_snapshot()
    assert _mirror_files(mirror) == sorted([*unrelated, made.name])
    assert folder.is_dir()
    for name in unrelated:
        assert (mirror / name).read_bytes() == b"untouched"


@pytest.mark.parametrize("reason", ["same device", "missing", "not writable"])
def test_mirror_guard_skips_without_copy_or_prune(tmp_path, monkeypatch, capsys, reason):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch, same_device=reason == "same device")
    old = mirror / "courses-20261201-041000.db"
    if reason == "missing":
        (mirror / _MARKER).unlink()
        mirror.rmdir()
    else:
        old.write_bytes(b"kept")
    if reason == "not writable":
        real_access = os.access

        def no_write(path, mode):
            if Path(path) == mirror and mode & os.W_OK:
                return False
            return real_access(path, mode)

        monkeypatch.setattr(os, "access", no_write)
    made = bd.take_snapshot()
    _assert_complete(made)
    assert _files(rig.backups) == [made.name]
    if reason == "missing":
        assert not mirror.exists()
    else:
        assert _mirror_files(mirror) == [old.name]
        assert old.read_bytes() == b"kept"
    lines = [line for line in capsys.readouterr().out.splitlines() if "mirror" in line]
    assert len(lines) == 1 and "skip" in lines[0] and reason in lines[0]


@pytest.mark.parametrize("fault", ["short", "same size"])
def test_mirror_rejects_corruption_after_fsync(tmp_path, monkeypatch, capsys, fault):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    real_fsync = os.fsync
    tampered = []

    def corrupt(fd):
        real_fsync(fd)
        (temp,) = mirror.glob("*.partial")
        data = temp.read_bytes()
        temp.write_bytes(data[:-1] if fault == "short" else b"!" + data[1:])
        tampered.append(temp.name)

    monkeypatch.setattr(os, "fsync", corrupt)
    made = bd.take_snapshot()
    _assert_complete(made)
    assert len(tampered) == 1
    assert _mirror_files(mirror) == []
    assert ("size" if fault == "short" else "sha256") in capsys.readouterr().out.lower()


def test_mirror_partial_failure_preserves_primary_and_recovers(tmp_path, monkeypatch, capsys):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    rig.backups.mkdir()
    old = [f"courses-202612{d:02d}-041000.db" for d in range(1, 15)]
    for name in old:
        for directory in (rig.backups, mirror):
            (directory / name).write_bytes(b"history")

    def fail_mid_copy(src, dst, *args, **kwargs):
        dst.write(src.read(100))
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copyfileobj", fail_mid_copy)
        bd._daily_snapshot()
    today = "courses-20261216-090000.db"
    assert rig.attempts == [_at(16, 9, 0)] and rig.sleeps == []
    assert _files(rig.backups) == [*old[1:], today]
    _assert_complete(rig.backups / today)
    assert _mirror_files(mirror) == old[1:]
    out = capsys.readouterr().out
    assert "mirror" in out and "OSError" in out and "copied=0 deleted=1" in out
    # Even a same-day restart can recover without a second SQLite snapshot.
    # 中文:当天重启也能补齐,不重复拍主快照。
    assert bd.take_snapshot() is None
    assert _mirror_files(mirror) == _files(rig.backups)
    _assert_complete(mirror / today)
    assert len(rig.attempts) == 1


def test_invalid_name_today_does_not_block_backup_or_empty_mirror(tmp_path, monkeypatch, capsys):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    rig.backups.mkdir()
    other = ["courses-20261216-debug.db", "courses-20261216-246000.db"]
    for name in other:
        (rig.backups / name).touch()
    old = mirror / "courses-20261215-041000.db"
    old.write_bytes(b"last good copy")
    bd._sync_mirror()
    assert _mirror_files(mirror) == [old.name]
    assert "mirror skipped" in capsys.readouterr().out
    today = "courses-20261216-090000.db"
    assert bd.take_snapshot() == rig.backups / today
    assert bd.take_snapshot() is None
    assert rig.attempts == [_at(16, 9, 0)]
    assert _files(rig.backups) == sorted([*other, today])
    assert _mirror_files(mirror) == [old.name, today]


def test_mirror_scan_error_cannot_empty_the_mirror_or_fail_startup(tmp_path, monkeypatch, capsys):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    old = mirror / "courses-20261201-041000.db"
    old.write_bytes(b"keep until we can read the primary list")
    real_iterdir = Path.iterdir

    def broken_scan(path):
        if path == rig.backups:
            raise PermissionError("cannot list snapshots")
        return real_iterdir(path)

    monkeypatch.setattr(sys, "argv", ["backup_daemon.py", "--once"])
    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", broken_scan)
        assert bd.main() == 0
    assert _mirror_files(mirror) == [old.name]
    _assert_complete(rig.backups / "courses-20261216-090000.db")
    assert "PermissionError" in capsys.readouterr().out


def test_mirror_rename_failure_cleans_temp_and_backfills_next_day(tmp_path, monkeypatch, capsys):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    real_replace = os.replace

    def fail_replace(src, dst):
        if Path(dst).parent == mirror:
            raise PermissionError("rename denied")
        real_replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_replace)
        made = bd.take_snapshot()
    _assert_complete(made)
    assert _mirror_files(mirror) == []
    assert "PermissionError" in capsys.readouterr().out
    rig.now = _at(17, 4, 10)
    bd._daily_snapshot()
    assert _mirror_files(mirror) == [made.name, "courses-20261217-041000.db"]
    assert _mirror_files(mirror) == _files(rig.backups)
    _assert_complete(mirror / made.name)


def test_startup_with_no_database_preserves_history_and_fails(tmp_path, monkeypatch, capsys):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    rig.backups.mkdir()
    old = "courses-20261215-041000.db"
    for directory in (rig.backups, mirror):
        (directory / old).write_bytes(b"history")
    rig.db.unlink()
    assert bd.main() == 1
    assert "not found" in capsys.readouterr().out
    assert not rig.db.exists()
    assert _files(rig.backups) == _mirror_files(mirror) == [old]
    for directory in (rig.backups, mirror):
        assert (directory / old).read_bytes() == b"history"


@pytest.mark.parametrize("reason", ["PermissionError", "not a directory"])
def test_unusable_mirror_keeps_history_and_the_primary(tmp_path, monkeypatch, capsys, reason):
    _, mirror = _mirror_rig(tmp_path, monkeypatch)
    old = _mirror_history(mirror)
    real_stat = Path.stat

    def denied(path, *args, **kwargs):
        if path == mirror:
            if reason == "not a directory":
                return real_stat(mirror / _MARKER)
            raise PermissionError("access denied")
        return real_stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", denied)
        made = bd.take_snapshot()
    _assert_complete(made)
    assert _mirror_files(mirror) == old
    assert all((mirror / name).read_bytes() == b"history" for name in old)
    out = capsys.readouterr().out
    assert "mirror skipped" in out and reason in out


def test_a_stuck_partial_does_not_prevent_a_verified_copy(tmp_path, monkeypatch, capsys):
    _, mirror = _mirror_rig(tmp_path, monkeypatch)
    stale = mirror / ".courses-20261215-041000.db.abc_1234.partial"
    stale.touch()
    old = mirror / "courses-20261215-041000.db"
    old.write_bytes(b"history")
    unlink = Path.unlink

    def deny_cleanup(path, *args, **kwargs):
        if path == stale:
            raise PermissionError("busy")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", deny_cleanup)
        made = bd.take_snapshot()
    out = capsys.readouterr().out
    assert stale.name in out and "PermissionError" in out
    assert old.read_bytes() == b"history" and stale.exists()
    _assert_complete(made)
    _assert_complete(mirror / made.name)
    assert bd.take_snapshot() is None
    assert not stale.exists() and old.read_bytes() == b"history"


def test_snapshot_keeps_committed_wal_changes_and_excludes_pending_ones(tmp_path, monkeypatch):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    with contextlib.closing(_REAL_CONNECT(rig.db)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE courses SET title='committed' WHERE id=1")
        writer.commit()
        writer.execute("UPDATE courses SET title='pending' WHERE id=1")
        made = bd.take_snapshot()
    for path in (made, mirror / made.name):
        _assert_complete(path)
        with contextlib.closing(_REAL_CONNECT(path.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("SELECT title FROM courses WHERE id=1").fetchone() == ("committed",)


def test_primary_rename_failure_retries_without_pruning_a_good_copy(tmp_path, monkeypatch):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    rig.backups.mkdir()
    old = _mirror_history(rig.backups)
    _mirror_history(mirror)
    replace = os.replace

    def fail_first(src, dest):
        if dest == rig.backups / "courses-20261216-090000.db":
            raise OSError("disk busy")
        return replace(src, dest)

    monkeypatch.setattr(os, "replace", fail_first)
    bd._daily_snapshot()
    today = "courses-20261216-090500.db"
    assert _files(rig.backups) == _mirror_files(mirror) == [*old[1:], today]
    _assert_complete(rig.backups / today)
    _assert_complete(mirror / today)


def test_a_lone_sidecar_does_not_count_as_todays_backup(tmp_path, monkeypatch):
    rig, _ = _mirror_rig(tmp_path, monkeypatch)
    rig.backups.mkdir()
    (rig.backups / "courses-20261216-041000.db-wal").touch()
    made = bd.take_snapshot()
    assert made is not None
    _assert_complete(made)


@pytest.mark.parametrize("state", ["missing", "empty", "no tables"])
def test_a_database_gone_since_startup_is_an_error_not_a_backup(
        tmp_path, monkeypatch, capsys, state):
    rig, mirror = _mirror_rig(tmp_path, monkeypatch)
    rig.backups.mkdir()
    old = _mirror_history(rig.backups)
    assert _mirror_history(mirror) == old
    rig.db.unlink()
    if state != "missing":
        with contextlib.closing(_REAL_CONNECT(rig.db)) as db:
            db.execute("CREATE VIEW leftover AS SELECT 1" if state == "no tables" else "VACUUM")
    bd._daily_snapshot()
    out = capsys.readouterr().out
    assert "ERROR: snapshot failed" in out and "giving up" in out and "snapshot ok" not in out
    for directory in (rig.backups, mirror):
        assert [n for n in _files(directory) if n != _MARKER] == old
        assert all((directory / name).read_bytes() == b"history" for name in old)
    # Nothing may appear where the site looks for its database.
    # 中文:网站读库的地方不能冒出一个空文件。
    assert rig.db.exists() is (state != "missing")
