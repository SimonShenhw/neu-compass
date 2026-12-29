"""Bound the size of a request before validation or admission. 中文：在校验、分配名额以前限制请求体的大小。"""

from __future__ import annotations

import contextlib
import json
from unittest.mock import Mock

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from api.dependencies import (
    get_chat_stream_fn,
    get_hyde_rescue_fn,
    get_model_budget,
)
from api.main import create_app
from api.session_cookie import COOKIE_NAME
from api.session_tokens import issue_session_token
from config import settings
from tests.conftest import build_test_app

LIMIT = 1024 * 1024
JSON = {"Content-Type": "application/json"}
REFUSED = {"detail": "Request body is too large.", "error_type": "payload_too_large", "status_code": 413}


@pytest.fixture
def signed_in(monkeypatch):
    """An upload checks the session before the body. 中文：投稿先看登录，再看正文。"""
    monkeypatch.setattr(settings, "session_secret", "synthetic")
    return {**JSON, "Authorization": "Bearer " + issue_session_token("u", "u@husky.neu.edu")}


@pytest.mark.parametrize("path, limit", [
    ("/search", LIMIT), ("/chat", LIMIT), ("/chat/", LIMIT), ("/coop", 512 * 1024),
    ("/auth/callback", 128 * 1024), ("/feedback", 128 * 1024), ("/programs/cs-ms/plans/any/draft", 128 * 1024),
])
def test_one_byte_over_is_refused_but_exact_limit_reaches_validation(api_client, signed_in, path, limit):
    # An empty object lacks required fields on each route. Pad with legal JSON whitespace.
    # 中文：这些接口都要求必填字段，用合法的 JSON 空白把空对象补到上限。
    body = b"{}".ljust(limit)
    response = api_client.post(path, content=body + b" ", headers=signed_in)
    assert response.status_code == 413 and response.json() == REFUSED
    assert response.headers["cache-control"] == "no-store"
    at_limit = api_client.post(path, content=body, headers=signed_in)
    assert at_limit.status_code == 422 and at_limit.json()["error_type"] == "invalid_input"


@pytest.mark.parametrize("char", ["课", "😀"])
@pytest.mark.parametrize("escaped", [False, True], ids=["utf8", "unicode-escapes"])
def test_full_chat_history(api_client, char, escaped):
    overrides = api_client.app.dependency_overrides
    overrides[get_chat_stream_fn] = lambda: (lambda prompt: iter(["ok"]))
    overrides[get_hyde_rescue_fn] = lambda: None
    overrides[get_model_budget] = lambda: None
    history = [{"role": role, "content": char * 4000} for role in ["user", "assistant"] * 6]
    body = json.dumps({"query": "CS 5800", "history": history}, ensure_ascii=escaped).encode()
    response = api_client.post("/chat", content=body, headers=JSON)
    assert response.status_code == 200
    events = [json.loads(line)["type"] for line in response.text.splitlines()]
    assert events[-1] == "done" and "error" not in events


def test_full_coop_fields(api_client, empty_db, signed_in):
    empty_db.execute("INSERT INTO users (user_id, email, domain) VALUES ('u', 'u@husky.neu.edu', 'husky.neu.edu')")
    empty_db.commit()
    fields = {key: "😀" * 10_000 for key in ("interview_summary", "technical_questions", "salary_range_usd")}
    body = json.dumps({"company": "Example", "role": "Engineer", **fields}, ensure_ascii=True).encode()
    response = api_client.post("/coop", content=body, headers=signed_in)
    assert response.status_code == 201 and response.json()["accepted"]


def test_refusal_precedes_csrf_and_is_logged_and_readable(monkeypatch):
    origin = "https://compass.example.test"
    monkeypatch.setattr(settings, "web_origins", [origin])
    with TestClient(create_app(run_startup=False)) as client, capture_logs() as logs:
        headers = {"Origin": origin, "Cookie": f"{COOKIE_NAME}=synthetic"}
        response = client.post("/search", content=b"x" * (LIMIT + 1), headers=headers)
        assert response.status_code == 413 and response.json() == REFUSED
        assert response.headers["access-control-allow-origin"] == origin
        assert response.headers["x-request-id"]
        assert [item["status"] for item in logs if item["event"] == "request.handled"] == [413]


@pytest.fixture
def guarded_app(empty_db, monkeypatch):
    monkeypatch.setattr(settings, "request_guard_enabled", True)
    monkeypatch.setattr(settings, "request_guard_capacity", 1)
    monkeypatch.setattr(settings, "request_guard_max_inflight", 1)
    app = build_test_app(empty_db)
    app.dependency_overrides[get_hyde_rescue_fn] = lambda: None
    return app


def test_refusals_leave_the_only_place_and_token_free(guarded_app):
    guard = guarded_app.state.admission_guard
    with TestClient(guarded_app) as client:
        for path in ("/search", "/chat", "/search"):
            assert client.post(path, content=b"x" * (LIMIT + 1)).status_code == 413
            assert guard.snapshot() == {"active": 0, "tokens": 1}
        response = client.post("/search", content=b'{"query":"CS 5800"}'.ljust(LIMIT), headers=JSON)
        assert response.status_code == 200
        assert guard.snapshot() == {"active": 0, "tokens": 0}


async def send_chunks(app, method, length, chunks, path="/search"):
    headers = [(b"content-type", b"application/json")]
    if length is not None:
        headers.append((b"content-length", length))
    scope = {"type": "http", "http_version": "1.1", "method": method, "path": path,
             "query_string": b"", "headers": headers}
    reads, sent = 0, []

    async def receive():
        nonlocal reads
        reads += 1
        if reads > len(chunks):
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": chunks[reads - 1], "more_body": reads < len(chunks)}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    [start] = [message for message in sent if message["type"] == "http.response.start"]
    bodies = [message for message in sent if message["type"] == "http.response.body"]
    assert sum(not message.get("more_body", False) for message in bodies) == 1
    assert sent[-1] is bodies[-1] and not bodies[-1].get("more_body", False)
    return reads, start, b"".join(message.get("body", b"") for message in bodies)


@pytest.mark.asyncio
@pytest.mark.parametrize(("length", "expected_reads"), [
    (b"1048577", 0), (None, 2), (b"invalid", 2), (b"1", 2),
])
async def test_stop_before_admission_and_reply_once(guarded_app, monkeypatch, length, expected_reads):
    guard = guarded_app.state.admission_guard
    acquire = Mock(wraps=guard.acquire)
    monkeypatch.setattr(guard, "acquire", acquire)
    chunks = [b"{}".ljust(LIMIT), b"x", b"unread"]
    reads, start, body = await send_chunks(guarded_app, "POST", length, chunks)
    assert reads == expected_reads
    assert start["status"] == 413 and json.loads(body) == REFUSED
    assert dict(start["headers"])[b"cache-control"] == b"no-store"
    acquire.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("length", "expected_reads"), [(b"131073", 0), (None, 2)])
async def test_a_smaller_route_counts_both_the_declared_and_the_real_bytes(guarded_app, length, expected_reads):
    chunks = [b"{}".ljust(128 * 1024), b"x", b"unread"]
    reads, start, _ = await send_chunks(guarded_app, "POST", length, chunks, path="/feedback")
    assert reads == expected_reads and start["status"] == 413


@pytest.mark.asyncio
async def test_the_last_chunk_counts_too(guarded_app):
    reads, start, _ = await send_chunks(guarded_app, "POST", None, [b"{}".ljust(LIMIT), b" "])
    assert reads == 2 and start["status"] == 413


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
async def test_even_methods_without_body_parameters_are_counted(method):
    reads, start, _ = await send_chunks(create_app(run_startup=False), method, None, [b"x" * LIMIT, b"x", b"unread"])
    assert reads == 2 and start["status"] == 413


@pytest.mark.asyncio
async def test_exact_limit_across_chunks_reaches_search(guarded_app):
    prefix = b'{"query":'
    chunks = [prefix, b'"CS 5800"}'.rjust(LIMIT - len(prefix))]
    reads, start, _ = await send_chunks(guarded_app, "POST", None, chunks)
    assert reads == 2 and start["status"] == 200


@pytest.mark.asyncio
async def test_a_route_gets_the_whole_body_and_then_the_disconnect():
    app, seen = create_app(run_startup=False), []

    @app.post("/probe")
    async def probe(request: Request):
        seen.append(await request.body())
        seen.append((await request.receive())["type"])

    await send_chunks(app, "POST", None, [b"one ", b"two"], path="/probe")
    assert seen == [b"one two", "http.disconnect"]


@pytest.mark.asyncio
async def test_a_body_cut_short_never_reaches_a_route():
    app, seen = create_app(run_startup=False), []
    messages = [{"type": "http.request", "body": b"one ", "more_body": True}, {"type": "http.disconnect"}]

    @app.post("/probe")
    async def probe(request: Request):
        seen.append(await request.body())

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        pass

    scope = {"type": "http", "http_version": "1.1", "method": "POST", "path": "/probe", "query_string": b"",
             "headers": []}
    with contextlib.suppress(Exception):  # Nobody is left to answer. 中文：对面已经走了，回什么都没人收。
        await app(scope, receive, send)
    assert seen == []


def test_a_draft_check_at_every_field_limit_fits(api_client):
    """4,000 characters of text and 20 IDs of 200, all of it escaped, reach the route: 404, there is no such program.
    中文：4,000 字加 20 个 200 字的编号，全写成转义，走得到路由：404，没有这个项目。"""
    def escaped(text):
        return "".join(f"\\u{int.from_bytes(text.encode('utf-16-be')[i:i + 2], 'big'):04x}" for i in range(0, len(text.encode("utf-16-be")), 2))
    ids = ",".join(f'"{escaped(str(i).zfill(200))}"' for i in range(20))
    body = f'{{"plan_content_sha256": "{"0" * 64}", "course_ids": [{ids}], "input": "{escaped("😀" * 4_000)}"}}'
    assert len(body) > 70_000
    response = api_client.post("/programs/none/plans/any/draft", content=body.encode(), headers=JSON)
    assert response.status_code == 404
