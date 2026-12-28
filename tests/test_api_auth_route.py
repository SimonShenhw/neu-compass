"""Tests for api.routes.auth — /auth/callback OAuth code exchange."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from api.dependencies import get_oauth_exchange_fn
from api.google_oauth import OAuthError
from db.user_repository import UserRepository


def _override_exchange(api_client: TestClient, fn) -> None:
    api_client.app.dependency_overrides[get_oauth_exchange_fn] = lambda: fn


# === Happy path ===


def test_callback_creates_user_on_first_login(
    api_client: TestClient, empty_db: sqlite3.Connection,
) -> None:
    def fake_exchange(code: str, *, redirect_uri: str | None = None) -> dict:
        assert code == "abc123"
        return {
            "user_id": "google-sub-1",
            "email": "alice@husky.neu.edu",
            "name": "Alice",
        }

    _override_exchange(api_client, fake_exchange)
    r = api_client.post(
        "/auth/callback",
        json={"code": "abc123"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["user_id"] == "google-sub-1"
    assert body["email"] == "alice@husky.neu.edu"
    assert body["display_name"] == "Alice"
    assert body["contribution_count"] == 0

    # Verify the row landed in SQLite
    user = UserRepository(empty_db).get("google-sub-1")
    assert user is not None
    assert user.domain == "husky.neu.edu"


def test_callback_refreshes_login_idempotent(
    api_client: TestClient, empty_db: sqlite3.Connection,
) -> None:
    """Second login with same user_id reuses the row + bumps last_login_at."""

    def fake_exchange(code: str, *, redirect_uri: str | None = None) -> dict:
        return {
            "user_id": "u-1",
            "email": "bob@northeastern.edu",
            "name": "Bob",
        }

    _override_exchange(api_client, fake_exchange)
    api_client.post("/auth/callback", json={"code": "first"})
    # Simulate prior contribution count change
    empty_db.execute(
        "UPDATE users SET contribution_count = 5 WHERE user_id = 'u-1'"
    )
    empty_db.commit()

    r = api_client.post("/auth/callback", json={"code": "second"})
    assert r.status_code == 200
    body = r.json()
    assert body["contribution_count"] == 5  # NOT reset to 0


def test_callback_passes_redirect_uri_through(
    api_client: TestClient, empty_db: sqlite3.Connection,
) -> None:
    captured: dict = {}

    def fake_exchange(code: str, *, redirect_uri: str | None = None) -> dict:
        captured["redirect_uri"] = redirect_uri
        return {"user_id": "u-1", "email": "x@husky.neu.edu", "name": "X"}

    _override_exchange(api_client, fake_exchange)
    api_client.post(
        "/auth/callback",
        json={"code": "x", "redirect_uri": "https://compass.example.com/oauth/cb"},
    )
    assert captured["redirect_uri"] == "https://compass.example.com/oauth/cb"


def test_the_login_log_line_names_no_account(
    api_client: TestClient, empty_db: sqlite3.Connection,
) -> None:
    """Deleting an account cannot reach the API log, so a login line names only the domain (batch T, A24 L1)."""
    from structlog.testing import capture_logs  # noqa: PLC0415

    def fake_exchange(code: str, *, redirect_uri: str | None = None) -> dict:
        return {"user_id": "synthetic-sub-7", "email": "carol@husky.neu.edu", "name": "Carol"}

    _override_exchange(api_client, fake_exchange)
    with capture_logs() as logs:
        assert api_client.post("/auth/callback", json={"code": "c"}).status_code == 200
    events = [entry for entry in logs if entry["event"] == "auth.callback.success"]
    assert len(events) == 1
    assert {k: v for k, v in events[0].items() if k not in ("event", "log_level")} == {
        "domain": "husky.neu.edu", "contribution_count": 0}
    assert "synthetic-sub-7" not in repr(logs) and "carol" not in repr(logs).lower()


# === GET /auth/me (cookie-restore path) ===


@pytest.fixture()
def _session_secret(monkeypatch):
    from config import settings  # noqa: PLC0415

    monkeypatch.setattr(settings, "session_secret", "test-secret-auth-me")


def _seed_user(conn: sqlite3.Connection, user_id: str) -> None:
    conn.execute(
        "INSERT INTO users (user_id, email, domain, display_name) "
        "VALUES (?, ?, 'husky.neu.edu', 'Alice')",
        (user_id, f"{user_id}@husky.neu.edu"),
    )
    conn.commit()


def test_auth_me_valid_token_returns_identity(
    api_client: TestClient, empty_db: sqlite3.Connection, _session_secret,
) -> None:
    from api.session_tokens import issue_session_token  # noqa: PLC0415

    _seed_user(empty_db, "u-me")
    token = issue_session_token("u-me", "u-me@husky.neu.edu")
    r = api_client.get(
        "/auth/me", headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["user_id"] == "u-me"
    assert body["email"] == "u-me@husky.neu.edu"
    assert body["display_name"] == "Alice"
    assert body["contribution_count"] == 0


def test_auth_me_no_header_401(api_client: TestClient, _session_secret) -> None:
    r = api_client.get("/auth/me")
    assert r.status_code == 401


def test_auth_me_garbage_token_401(
    api_client: TestClient, _session_secret,
) -> None:
    r = api_client.get(
        "/auth/me", headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert r.status_code == 401


def test_auth_me_valid_token_unknown_user_401(
    api_client: TestClient, _session_secret,
) -> None:
    """Token outlives the user row (account deleted) → same 401 contract."""
    from api.session_tokens import issue_session_token  # noqa: PLC0415

    token = issue_session_token("u-ghost", "ghost@husky.neu.edu")
    r = api_client.get(
        "/auth/me", headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 401


# === Failure modes ===


def test_callback_oauth_error_returns_401(api_client: TestClient) -> None:
    def boom(code: str, **kw) -> dict:
        raise OAuthError(reason="domain_not_allowed")

    _override_exchange(api_client, boom)
    r = api_client.post("/auth/callback", json={"code": "x"})
    assert r.status_code == 401
    assert "not allowed" in r.json()["detail"]


@pytest.mark.parametrize("reason", sorted(OAuthError.MESSAGES))
def test_a_refused_login_names_its_reason(api_client: TestClient, empty_db: sqlite3.Connection, reason) -> None:
    """R2b: the web front end tells a wrong domain and an unverified email apart from the rest, by `reason`, never by
    the detail text. The detail stays the fixed English one; nothing is written.
    中文：R2b：新前端靠 `reason` 分清邮箱域名不对、邮箱没验证和其余情况，不读 detail；detail 照旧是固定英文，什么也不写。"""
    # id_token_invalid keeps a type-only diagnostic as its message; the 401 still has only the fixed text.
    # 中文：id_token_invalid 的消息里可以留一个只含类型名的诊断；401 照样只有固定文字。
    message = ("ID token verification failed: ExpiredSignatureError" if reason == "id_token_invalid"
               else "synthetic upstream text")

    def refuse(code: str, **kw) -> dict:
        raise OAuthError(message, reason=reason, email_domain="example.test")

    _override_exchange(api_client, refuse)
    r = api_client.post("/auth/callback", json={"code": "synthetic-code"})
    assert r.status_code == 401
    assert r.json() == {"detail": OAuthError.MESSAGES[reason], "error_type": "unauthorized", "status_code": 401,
                        "reason": reason}
    assert message not in r.text and "Expired" not in r.text and "example.test" not in r.text
    assert empty_db.execute("SELECT count(*) FROM users").fetchone()[0] == 0


def test_callback_missing_code_returns_422(api_client: TestClient) -> None:
    _override_exchange(api_client, lambda c, **kw: {})
    r = api_client.post("/auth/callback", json={})
    assert r.status_code == 422


def test_callback_extra_field_rejected(api_client: TestClient) -> None:
    _override_exchange(api_client, lambda c, **kw: {"user_id": "u", "email": "a@husky.neu.edu", "name": "A"})
    r = api_client.post("/auth/callback", json={"code": "c", "rogue": "x"})
    assert r.status_code == 422


def test_a_successful_login_survives_the_end_of_the_request(api_client, empty_db, _session_secret):
    identity = {"user_id": "u-new", "email": "new@husky.neu.edu", "name": "New"}
    _override_exchange(api_client, lambda code, **kw: identity)
    response = api_client.post("/auth/callback", json={"code": "synthetic-code"})
    assert response.status_code == 200
    token = response.json()["session_token"]
    # Closing a real request drops uncommitted changes. 中文：请求结束会丢弃未提交的更改。
    empty_db.rollback()
    me = api_client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200 and me.json()["user_id"] == "u-new"


def test_a_login_without_a_name_keeps_the_profile_and_earned_credits(
    api_client, empty_db, _session_secret,
):
    _seed_user(empty_db, "u-me")
    empty_db.execute("UPDATE users SET contribution_count = 3 WHERE user_id = 'u-me'")
    empty_db.commit()
    identity = {"user_id": "u-me", "email": "new@northeastern.edu", "name": ""}
    _override_exchange(api_client, lambda code, **kw: identity)
    response = api_client.post("/auth/callback", json={"code": "synthetic-code"})
    assert response.status_code == 200 and response.json()["display_name"] == "Alice"
    token = response.json()["session_token"]
    me = api_client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json() == {
        "user_id": "u-me", "email": "new@northeastern.edu",
        "display_name": "Alice", "contribution_count": 3,
    }


def test_a_failed_request_does_not_commit_partial_writes(monkeypatch):
    from contextlib import closing, contextmanager

    from api import dependencies

    # Two connections to one in-memory database. 中文：两个连接共享同一个内存库。
    def connect(_path):
        return sqlite3.connect("file:request-test?mode=memory&cache=shared", uri=True)

    monkeypatch.setattr(dependencies, "connect", connect)
    with closing(connect(None)) as reader:
        reader.execute("CREATE TABLE users (user_id TEXT PRIMARY KEY)")
        with (pytest.raises(RuntimeError, match="aborted"),
              contextmanager(dependencies.get_db_conn)() as writer):
            writer.execute("INSERT INTO users VALUES ('partial')")
            raise RuntimeError("aborted")
        assert reader.execute("SELECT user_id FROM users").fetchall() == []
