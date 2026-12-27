"""tests/conftest.py limits the memory of a test process, so a runaway test stops before it takes the machine's.
中文：tests/conftest.py 给测试进程的内存设了上限，跑飞的测试在吃光整台机器以前就停下。"""

from __future__ import annotations

import os
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="only Linux, WSL2 included, enforces this limit")

GIB = 1024**3
CAP = 5 * GIB + 100 * 1024**2 * (os.cpu_count() or 1)


def test_this_process_has_a_limit() -> None:
    import resource  # Not on Windows. 中文：Windows 上没有。

    assert 0 < resource.getrlimit(resource.RLIMIT_DATA)[0] <= CAP  # No limit reads as -1. 中文：没有上限时读到 -1。


@pytest.mark.parametrize(("soft", "hard", "expected"),
                         [(-1, -1, CAP), (2 * CAP, -1, CAP), (GIB, -1, GIB), (-1, 2 * GIB, 2 * GIB)])
def test_a_lower_limit_is_kept(monkeypatch, soft: int, hard: int, expected: int) -> None:
    import resource

    from tests import conftest

    done = []
    monkeypatch.setattr(resource, "getrlimit", lambda which: (soft, hard))
    monkeypatch.setattr(resource, "setrlimit", lambda which, limits: done.append((which, limits)))
    conftest.pytest_configure()
    assert done == [(resource.RLIMIT_DATA, (expected, hard))]
