"""A login never moves users.last_login_at backwards.

UserRepository.upsert_login stamps last_login_at with the login's time only
when that moves it forward: a stored time that is already later (a clock that
ran ahead, say) stays, an earlier one is advanced, and a NULL one is written
as before. The rest of the login is unchanged. The stored times are fixed
values, not a sleep: SQLite's CURRENT_TIMESTAMP has one-second resolution.

中文:登录时 users.last_login_at 只进不退。库里的时间若已经比本次登录晚
(比如时钟跑快了)就留着,更早的照常往前推,为空的照常写入;登录的其余部分
不变。测试用固定的存量时间,不用 sleep。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from db.user_repository import UserRepository
from schemas.user import User

USER_ID = "g-1"
EMAIL = "a@husky.neu.edu"
DOMAIN = "husky.neu.edu"
LATER = "2999-01-01 00:00:00"
EARLIER = "2000-01-01 00:00:00"


def _login(repo: UserRepository, display_name: str | None = None) -> User:
    return repo.upsert_login(
        user_id=USER_ID, email=EMAIL, domain=DOMAIN, display_name=display_name,
    )


def _store_last_login_at(conn: sqlite3.Connection, value: str | None) -> None:
    conn.execute(
        "UPDATE users SET last_login_at = ? WHERE user_id = ?", (value, USER_ID),
    )
    conn.commit()


def _stored_last_login_at(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT last_login_at FROM users WHERE user_id = ?", (USER_ID,),
    ).fetchone()
    return row["last_login_at"]


def test_a_later_stored_last_login_at_is_kept(empty_db: sqlite3.Connection) -> None:
    repo = UserRepository(empty_db)
    _login(repo)
    _store_last_login_at(empty_db, LATER)

    user = _login(repo)

    assert user.last_login_at == datetime(2999, 1, 1)
    assert _stored_last_login_at(empty_db) == LATER


def test_an_earlier_stored_last_login_at_moves_forward(empty_db: sqlite3.Connection) -> None:
    repo = UserRepository(empty_db)
    _login(repo)
    _store_last_login_at(empty_db, EARLIER)

    user = _login(repo)

    assert user.last_login_at is not None
    assert datetime(2000, 1, 1) < user.last_login_at < datetime(2999, 1, 1)
    assert repo.get(USER_ID) == user


def test_a_null_stored_last_login_at_is_written(empty_db: sqlite3.Connection) -> None:
    """SQLite's MAX(NULL, x) is NULL: without the COALESCE this login
    would leave last_login_at empty."""
    repo = UserRepository(empty_db)
    _login(repo)
    _store_last_login_at(empty_db, None)

    user = _login(repo)

    assert user.last_login_at is not None
    assert datetime(2000, 1, 1) < user.last_login_at < datetime(2999, 1, 1)
    assert _stored_last_login_at(empty_db) is not None


def test_repeated_logins_never_go_below_a_later_stored_time(
    empty_db: sqlite3.Connection,
) -> None:
    repo = UserRepository(empty_db)
    _login(repo)
    _store_last_login_at(empty_db, LATER)

    for _ in range(3):
        _login(repo)

    assert _stored_last_login_at(empty_db) == LATER


def test_a_later_stored_time_does_not_hold_back_the_rest_of_the_login(
    empty_db: sqlite3.Connection,
) -> None:
    """Only last_login_at is kept: email, domain and display_name still
    refresh, and contribution_count is still left alone."""
    repo = UserRepository(empty_db)
    _login(repo, display_name="Alice")
    _store_last_login_at(empty_db, LATER)
    empty_db.execute(
        "UPDATE users SET contribution_count = 3 WHERE user_id = ?", (USER_ID,),
    )
    empty_db.commit()

    user = repo.upsert_login(
        user_id=USER_ID,
        email="alice.b@northeastern.edu",
        domain="northeastern.edu",
        display_name="Alice B",
    )

    assert user.email == "alice.b@northeastern.edu"
    assert user.domain == "northeastern.edu"
    assert user.display_name == "Alice B"
    assert user.contribution_count == 3
    assert user.last_login_at == datetime(2999, 1, 1)


def test_an_omitted_display_name_is_still_kept_alongside_a_later_time(
    empty_db: sqlite3.Connection,
) -> None:
    repo = UserRepository(empty_db)
    _login(repo, display_name="Alice")
    _store_last_login_at(empty_db, LATER)

    user = _login(repo, display_name=None)

    assert user.display_name == "Alice"
    assert user.last_login_at == datetime(2999, 1, 1)
