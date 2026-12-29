"""Route regressions using environment settings and in-process fakes only."""

import asyncio
import json
import threading

import httpx
import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from api import dependencies, main
from api.dependencies import get_chat_stream_fn, get_oauth_exchange_fn
from api.routes import chat
from api.session_cookie import COOKIE_NAME
from api.session_tokens import issue_session_token
from config import settings
from config.settings import Settings
from tests.conftest import build_test_app


@pytest.fixture
def configured(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "session_secret", "synthetic-quota-key")
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "synthetic.sqlite3"))

    def configure(**options):
        for name, value in options.items():
            monkeypatch.setenv(name.upper(), str(value))
        parsed = Settings(_env_file=None)
        for name in options:
            monkeypatch.setattr(settings, name, getattr(parsed, name))

    return configure


def bearer(subject):
    return {"Authorization": "Bearer " + issue_session_token(subject, "synthetic@example.test")}


def test_empty_questions_cannot_consume_everyones_burst(configured, empty_db, monkeypatch):
    configured(request_guard_enabled=True, request_guard_capacity=10, request_guard_guest_capacity=1,
               request_guard_guest_refill_per_second=.01, request_guard_guest_max_inflight=1,
               request_guard_user_capacity=1, request_guard_user_refill_per_second=.01,
               request_guard_user_max_inflight=1)
    monkeypatch.setattr(settings, "web_origins", ["https://example.test"])
    app = main.create_app(run_startup=False)
    app.dependency_overrides[dependencies.get_db_conn] = lambda: empty_db
    with TestClient(app) as client:
        def ask(headers, path="/chat"):
            return client.post(path, content="{", headers={"Content-Type": "application/json", **headers})

        assert ask({}).status_code == 422
        fake = {"X-Forwarded-For": "synthetic", "X-User-Id": "synthetic", "X-Eval-Run": "other"}
        token = issue_session_token("first", "synthetic@example.test")
        cookie = {"Cookie": f"{COOKIE_NAME}={token}"}
        origin = {"Origin": "https://example.test", "X-NEU-Compass": "1"}
        bad_cookie = {"Cookie": f"{COOKIE_NAME}=bad", **origin}
        for headers in [fake, bad_cookie, {"Authorization": "bad", **cookie}, {"Authorization": "Bearer bad"}]:
            denied = ask(headers, "/search")
            assert denied.status_code == 429 and denied.json()["error_type"] == "guest_rate_limited"
            assert denied.headers["retry-after"] == "100"
            assert denied.headers["cache-control"] == "private, no-store"
        with monkeypatch.context() as patch:
            patch.setattr(settings, "session_max_age_seconds", -1)
            assert ask({**cookie, **origin}).json()["error_type"] == "guest_rate_limited"
        assert ask({**cookie, **origin}).status_code == 422
        assert ask(bearer("first"), "/search").json()["error_type"] == "rate_limited"
        assert ask(bearer("second")).status_code == 422


def test_rescue_and_answer_share_user_without_guard(configured, empty_db, tmp_path, monkeypatch):
    configured(request_guard_enabled=False, model_daily_call_limit=4, model_daily_guest_limit=1,
               model_daily_user_limit=1, hyde_rescue=True, rejection_mode="threshold")
    paid = []
    monkeypatch.setattr("rag.hyde.generate_text", lambda *a, **k: paid.append("rescue") or "REJECT")
    app = build_test_app(empty_db)
    app.dependency_overrides[get_chat_stream_fn] = lambda: lambda prompt: paid.append("chat") or iter(["answer"])
    subject = "private-quota-canary"
    with TestClient(app) as client, capture_logs() as logs:
        def answer(headers):
            result = client.post("/chat", json={"query": "CS 5800"}, headers=headers)
            return [json.loads(line) for line in result.text.splitlines()][1]

        response = client.post("/search", json={"query": "zzz nonexistent topic"}, headers=bearer(subject))
        assert response.json()["matched_via"] == "rejected"
        assert paid == ["rescue"]
        assert answer(bearer(subject)) == {
            "type": "error", "error_type": "daily_limit",
            "detail": "你今天的名额用完了（每人每天 1 次，有的问题要用两次），检索到的课程照常列出。波士顿时间晚上 7 点恢复（夏令时晚上 8 点）。",
        }
        assert response.headers["cache-control"] == "private, no-store"
        assert answer({})["text"] == "answer"
        assert answer({"Authorization": "bad"}) == {
            "type": "error", "error_type": "daily_limit",
            "detail": "今天免登录的回答次数用完了，检索到的课程照常列出。登录的人每人另有名额；"
                      "要是页面上还显示着你的名字，先刷新网页再登录。",
        }
        for who in ["second", "third"]:
            assert answer(bearer(who))["text"] == "answer"
        for headers in [{}, bearer(subject)]:
            assert answer(headers)["detail"] == chat.STREAM_ERROR_DETAIL["daily_limit"]
        assert paid == ["rescue", "chat", "chat", "chat"]
    assert subject not in str(logs)
    assert subject not in (tmp_path / "model_budget.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("body", ["{", "{}", "null"])
def test_upload_session_precedes_json(api_client, configured, body):
    def upload(extra):
        return api_client.post("/coop", content=body, headers={"Content-Type": "application/json", **extra})

    missing = upload({})
    assert missing.status_code == 401
    assert missing.json() == {
        "detail": "Authentication required: log in and send Authorization: Bearer <session_token> (ADR-0021)",
        "error_type": "unauthorized", "status_code": 401,
    }
    invalid = upload({"Authorization": "Bearer bad"})
    assert invalid.status_code == 401 and invalid.json()["detail"] == "Invalid or expired session token. Log in again."
    assert upload(bearer("member")).status_code == 422


def test_callback_code_length(api_client):
    calls = []
    api_client.app.dependency_overrides[get_oauth_exchange_fn] = lambda: lambda code, **kwargs: (
        calls.append(len(code)) or {"user_id": "synthetic", "email": "example@husky.neu.edu"})
    assert api_client.post("/auth/callback", json={"code": "a" * 2048}).status_code == 200
    assert api_client.post("/auth/callback", json={"code": "a" * 2049}).status_code == 422
    assert calls == [2048]


@pytest.mark.asyncio
async def test_guard_deadline_before_headers(configured):
    configured(request_guard_enabled=True, request_guard_max_seconds=.04)
    app = main.create_app(run_startup=False)

    async def never():
        await asyncio.Event().wait()

    app.dependency_overrides[dependencies.get_db_conn] = never
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.test") as client:
        result = await asyncio.wait_for(client.post("/search", json={"query": "CS 5800"}), .5)
    assert result.status_code == 504 and result.json()["error_type"] == "request_timeout"
    assert app.state.admission_guard.snapshot()["active"] == 0


@pytest.mark.asyncio
async def test_real_chat_thread_outlives_lease(configured, empty_db):
    configured(request_guard_enabled=True, request_guard_guest_capacity=2, request_guard_guest_max_inflight=1,
               request_guard_guest_refill_per_second=1, request_guard_max_seconds=.15)
    app = build_test_app(empty_db)
    g = app.state.admission_guard
    loop, entered, expired = asyncio.get_running_loop(), asyncio.Event(), asyncio.Event()
    resume, finished = threading.Event(), threading.Event()

    def stream(prompt):
        loop.call_soon_threadsafe(entered.set)
        resume.wait(1)
        finished.set()
        yield "too late"

    app.dependency_overrides[get_chat_stream_fn] = lambda: stream
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.test") as client:
        task = asyncio.create_task(client.post("/chat", json={"query": "CS 5800"}))
        try:
            await asyncio.wait_for(entered.wait(), .6)
            assert g._site.active == g._guest.active == 1
            loop.call_later(.2, expired.set)
            await asyncio.wait_for(expired.wait(), .5)
            assert not finished.is_set()
            assert not task.done()
            assert g._site.active == g._guest.active == 0
        finally:
            resume.set()
        response = await asyncio.wait_for(task, .5)
        assert response.status_code == 200
        assert [json.loads(line)["type"] for line in response.text.splitlines()] == ["meta"]
        assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.asyncio
async def test_inflight_dependency_can_finish_before_cleanup(configured, empty_db):
    configured(request_guard_enabled=True, request_guard_max_seconds=.08)
    app = build_test_app(empty_db)
    started, resume = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def slow():
        loop.call_soon_threadsafe(started.set)
        resume.wait(1)
        return None

    app.dependency_overrides[dependencies.get_reranker] = slow
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.test") as client:
        task = asyncio.create_task(client.post("/search", json={"query": "CS 5800"}))
        try:
            await asyncio.wait_for(started.wait(), .5)
            await asyncio.sleep(.13)
            assert app.state.admission_guard.snapshot()["active"] == 0
            assert not task.done()
        finally:
            resume.set()
        result = await asyncio.wait_for(task, .5)
        assert result.status_code == 504


def test_authenticated_upload_still_checks_size_and_all_fields(api_client, configured):
    headers = {"Content-Type": "application/json", **bearer("member")}
    body = b"{}".ljust(512 * 1024)
    assert api_client.post("/coop", content=body + b" ", headers=headers).status_code == 413
    at_limit = api_client.post("/coop", content=body, headers=headers)
    assert at_limit.status_code == 422 and at_limit.json()["error_type"] == "invalid_input"
    fields = ["company", "role", "coop_term", "industry", "duration_months", "related_courses",
              "interview_summary", "technical_questions", "salary_range_usd"]
    invalid = api_client.post("/coop", json={key: {"not": "text"} for key in fields}, headers=headers)
    assert invalid.status_code == 422
    assert [part.split(":")[0] for part in invalid.json()["detail"].split("; ")] == fields


def test_same_chat_verifies_once_and_accounts_for_both_calls(configured, empty_db, monkeypatch):
    from api import session_tokens

    configured(request_guard_enabled=True, request_guard_user_capacity=3, request_guard_user_max_inflight=2,
               request_guard_user_refill_per_second=.1, model_daily_call_limit=6, model_daily_guest_limit=1,
               model_daily_user_limit=2, hyde_rescue=True, rejection_mode="threshold")
    verify = session_tokens.verify_session_token
    verified, paid = [], []

    def record(token):
        verified.append(True)
        return verify(token)

    monkeypatch.setattr(session_tokens, "verify_session_token", record)
    monkeypatch.setattr("rag.hyde.generate_text", lambda *a, **k: paid.append("rescue") or "REJECT")
    app = build_test_app(empty_db)
    app.dependency_overrides[get_chat_stream_fn] = lambda: lambda prompt: paid.append("chat") or iter(["answer"])
    with TestClient(app) as client:
        headers = bearer("first")
        result = client.post("/chat", json={"query": "zzz nonexistent topic"}, headers=headers)
        assert paid == ["rescue", "chat"] and verified == [True]
        assert result.headers["cache-control"] == "private, no-store"
        assert dependencies.get_model_budget().used() == 2
        refused = client.post("/chat", json={"query": "CS 5800"}, headers=headers)
        assert "每人每天 2 次，有的问题要用两次" in json.loads(refused.text.splitlines()[1])["detail"]
        guest = client.post("/chat", json={"query": "CS 5800"})
        assert json.loads(guest.text.splitlines()[1])["text"] == "answer"
        assert paid == ["rescue", "chat", "chat"]
