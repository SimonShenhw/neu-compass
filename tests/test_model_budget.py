"""Batch T, policy P5: at most MODEL_DAILY_CALL_LIMIT Gemini calls per UTC day (the user chose 200).

Chat answers and HyDE rescues take a place right before the model call; with none left, /chat streams a fixed
`daily_limit` error after the meta and never calls the model, and a rescue keeps the original rejection.
Synthetic data only; the model is always a fake.
"""

from __future__ import annotations

import json
import os
import threading

import pytest
from structlog.testing import capture_logs

from api import model_budget as mb
from api.dependencies import get_chat_stream_fn, get_model_budget


class Day:
    def __init__(self, value="2026-10-21"):
        self.value = value

    def __call__(self):
        return self.value


def budget(tmp_path, limit=3, day=None):
    return mb.ModelBudget(tmp_path / mb.FILENAME, limit, today=day or Day())


def test_places_run_out_at_the_limit_and_come_back_the_next_day(tmp_path):
    day = Day()
    b = budget(tmp_path, 3, day)
    assert [b.acquire() for _ in range(4)] == [True, True, True, False]
    assert b.used() == 3
    day.value = "2026-10-22"
    assert b.used() == 0 and b.acquire() is True and b.used() == 1
    assert json.loads((tmp_path / mb.FILENAME).read_text(encoding="utf-8")) == {"day": "2026-10-22", "calls": 1}


def test_the_count_survives_a_restart(tmp_path):
    first = budget(tmp_path, 3)
    assert first.acquire() and first.acquire()
    second = budget(tmp_path, 3)
    assert second.used() == 2
    assert [second.acquire(), second.acquire()] == [True, False]


@pytest.mark.parametrize("content", ['not json', '{"day": "2026-10-21"}', '{"day": "2026-10-21", "calls": -1}',
                                     '{"day": "2026-10-21", "calls": true}', '{"day": 5, "calls": 1}', '[1, 2]'])
def test_an_unreadable_file_starts_from_zero_and_is_rewritten(tmp_path, content):
    (tmp_path / mb.FILENAME).write_text(content, encoding="utf-8")
    b = budget(tmp_path, 2)
    assert b.used() == 0 and b.acquire()
    assert json.loads((tmp_path / mb.FILENAME).read_text(encoding="utf-8")) == {"day": "2026-10-21", "calls": 1}


def test_an_unwritable_place_still_enforces_the_cap_in_memory_and_warns_once(tmp_path):
    missing = tmp_path / "no-such-directory"
    b = mb.ModelBudget(missing / mb.FILENAME, 2, today=Day())
    with capture_logs() as logs:
        assert [b.acquire(), b.acquire(), b.acquire()] == [True, True, False]
    assert [entry["event"] for entry in logs] == ["model_budget.write_failed", "model_budget.exhausted"]
    assert logs[0]["exc_type"] == "FileNotFoundError" and not missing.exists()


def test_exhaustion_is_logged_once_a_day_without_any_question_text(tmp_path):
    day = Day()
    b = budget(tmp_path, 1, day)
    b.acquire()
    with capture_logs() as logs:
        b.acquire(), b.acquire()
        day.value = "2026-10-22"
        b.acquire(), b.acquire()
    assert logs == [{"event": "model_budget.exhausted", "day": "2026-10-21", "limit": 1, "log_level": "warning"},
                    {"event": "model_budget.exhausted", "day": "2026-10-22", "limit": 1, "log_level": "warning"}]


def test_concurrent_calls_never_take_more_places_than_the_limit(tmp_path):
    b = budget(tmp_path, 50)
    results, lock = [], threading.Lock()

    def worker():
        for _ in range(10):
            ok = b.acquire()
            with lock:
                results.append(ok)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 50 and b.used() == 50
    assert sorted(os.listdir(tmp_path)) == [mb.FILENAME]  # no temporary files left


class Held(Day):
    """A clock that keeps its first caller inside acquire() until released. 中文：让第一个调用停在 acquire() 里。"""

    def __init__(self):
        super().__init__()
        self.entered, self.release, self.calls = threading.Event(), threading.Event(), 0

    def __call__(self):
        self.calls += 1
        if self.calls == 1:
            self.entered.set()
            self.release.wait(5)
        return self.value


def test_a_second_call_waits_while_the_first_is_counting(tmp_path):
    """The lock keeps the count right, not the GIL: the test above passes without it (B24). 中文：靠的是锁。"""
    clock, results = Held(), {}
    b = budget(tmp_path, 1, clock)
    first = threading.Thread(target=lambda: results.setdefault("first", b.acquire()))
    first.start()
    assert clock.entered.wait(5)
    second = threading.Thread(target=lambda: results.setdefault("second", b.acquire()))
    second.start()
    second.join(1.0)
    clock.release.set()
    first.join(5)
    second.join(5)
    assert results == {"first": True, "second": False} and b.used() == 1


def test_a_failed_rename_leaves_no_temporary_file(monkeypatch, tmp_path):
    """B24: the temporary file goes even when the last step fails. 中文：最后一步失败时，临时文件也删掉。"""
    def refuse(src, dst):
        raise PermissionError("synthetic")

    monkeypatch.setattr(mb.os, "replace", refuse)
    b = budget(tmp_path, 2)
    with capture_logs() as logs:
        assert b.acquire() is True and b.used() == 1
    assert os.listdir(tmp_path) == [] and [entry["event"] for entry in logs] == ["model_budget.write_failed"]


@pytest.mark.parametrize("limit", [0, -1, True, 2.0])
def test_a_budget_needs_a_whole_limit_of_at_least_one(tmp_path, limit):
    with pytest.raises(ValueError):
        mb.ModelBudget(tmp_path / mb.FILENAME, limit)


def test_dependency_is_off_at_zero_and_shared_per_database(monkeypatch, tmp_path):
    from config import settings

    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "synthetic.sqlite3"))
    monkeypatch.setattr(settings, "model_daily_call_limit", 0)
    assert get_model_budget() is None
    monkeypatch.setattr(settings, "model_daily_call_limit", 200)
    first, second = get_model_budget(), get_model_budget()
    assert first is second and first.limit == 200 and first.path == (tmp_path / mb.FILENAME).resolve()


def test_two_first_requests_build_one_counter(monkeypatch, tmp_path):
    """The registry lock (B24): a second first request waits instead of building a counter of its own.
    中文：第二个首个请求等着，不另建一个计数器。"""
    import api.dependencies as deps

    entered, release, built, got = threading.Event(), threading.Event(), [], []

    class Slow(mb.ModelBudget):
        def __init__(self, *args, **kwargs):
            built.append(self)
            if len(built) == 1:
                entered.set()
                release.wait(5)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(mb, "ModelBudget", Slow)
    monkeypatch.setattr(deps, "_BUDGETS", {})
    path = str(tmp_path / mb.FILENAME)
    first = threading.Thread(target=lambda: got.append(deps._model_budget(path, 5)))
    first.start()
    assert entered.wait(5)
    second = threading.Thread(target=lambda: got.append(deps._model_budget(path, 5)))
    second.start()
    second.join(1.0)
    release.set()
    first.join(5)
    second.join(5)
    assert len(built) == 1 and len(got) == 2 and got[0] is got[1]


@pytest.mark.parametrize("value", ["true", "-1", "100001", "1.5"])
def test_limit_setting_rejects_booleans_and_bad_numbers(monkeypatch, value):
    from config.settings import Settings
    from pydantic import ValidationError

    monkeypatch.setenv("MODEL_DAILY_CALL_LIMIT", value)
    with pytest.raises(ValidationError):
        Settings()
    monkeypatch.setenv("MODEL_DAILY_CALL_LIMIT", "200")
    assert Settings().model_daily_call_limit == 200


# === HyDE rescue ===


def test_rescue_takes_a_place_only_when_it_calls_the_model(monkeypatch, tmp_path):
    import rag.hyde as hyde
    from api.dependencies import get_hyde_rescue_fn
    from config import settings

    calls = []
    monkeypatch.setattr(hyde, "rescue_expand", lambda query: calls.append(query) or "synthetic expansion")
    monkeypatch.setattr(settings, "hyde_rescue", True)
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "synthetic.sqlite3"))
    monkeypatch.setattr(settings, "model_daily_call_limit", 1)
    rescue = get_hyde_rescue_fn()
    assert rescue("synthetic borderline question") == "synthetic expansion"
    with pytest.raises(mb.ModelBudgetExhausted):
        rescue("synthetic second question")
    assert calls == ["synthetic borderline question"]
    monkeypatch.setattr(settings, "model_daily_call_limit", 0)
    assert get_hyde_rescue_fn() is hyde.rescue_expand


def test_a_rescue_without_a_place_logs_why_and_tells_its_caller(empty_db):
    from api.routes import common

    def no_place(query):
        raise mb.ModelBudgetExhausted

    with capture_logs() as logs, pytest.raises(common.RescueSkippedError, match="^model_daily_limit$"):
        common.attempt_hyde_rescue(query="synthetic vague question about learning", rescue_fn=no_place,
                                   hybrid=None, reranker=None, conn=empty_db, hard_filters={},
                                   pool_size=10, blend_alpha=0.4, top_k=10)
    assert [entry["event"] for entry in logs] == ["rescue.skipped"]
    assert logs[0]["reason"] == "model_daily_limit" and "synthetic vague" not in json.dumps(logs)


def test_a_rejection_that_got_no_rescue_gives_that_as_its_reason(api_client, monkeypatch):
    from api.dependencies import get_hyde_rescue_fn
    from config import settings

    def no_place(query):
        raise mb.ModelBudgetExhausted

    def broken(query):
        raise TimeoutError("synthetic")

    monkeypatch.setattr(settings, "rejection_mode", "threshold")
    overrides = api_client.app.dependency_overrides
    for rescue, reason in ((no_place, "model_daily_limit"), (broken, "rescue_failed"),
                           (lambda query: None, "max_reranker_sigmoid")):
        overrides[get_hyde_rescue_fn] = lambda rescue=rescue: rescue
        body = api_client.post("/search", json={"query": "nohits at all"}).json()
        assert body["matched_via"] == "rejected" and body["rejection_reason"].startswith(reason)
        meta = json.loads(api_client.post("/chat", json={"query": "nohits at all"}).text.splitlines()[0])
        assert meta["matched_via"] == "rejected" and meta["rejection_reason"].startswith(reason)


# === /chat ===


def events(response):
    return [json.loads(line) for line in response.text.splitlines() if line.strip()]


def test_chat_without_a_place_streams_meta_then_the_fixed_notice_and_never_calls_the_model(api_client, tmp_path):
    from api.routes import chat as chat_route

    used = mb.ModelBudget(tmp_path / mb.FILENAME, 1, today=Day())
    assert used.acquire()
    called = []
    api_client.app.dependency_overrides[get_chat_stream_fn] = lambda: (lambda prompt: called.append(prompt) or iter(["x"]))
    api_client.app.dependency_overrides[get_model_budget] = lambda: used
    try:
        stream = events(api_client.post("/chat", json={"query": "graph algorithms BFS"}))
    finally:
        api_client.app.dependency_overrides.pop(get_model_budget, None)
    assert [e["type"] for e in stream] == ["meta", "error", "done"]
    assert stream[1] == {"type": "error", "error_type": "daily_limit", "detail": chat_route.STREAM_ERROR_DETAIL["daily_limit"]}
    assert stream[2] == {"type": "done"} and called == []


def test_the_daily_limit_notice_says_when_the_places_come_back():
    """The UTC day ends in the Boston evening, so "tomorrow" was wrong (A24 NIT). 中文：恢复是在波士顿的晚上。"""
    from api.routes import chat as chat_route

    notice = chat_route.STREAM_ERROR_DETAIL["daily_limit"]
    assert "UTC 零点" in notice and "晚上 8 点" in notice and "冬令时晚上 7 点" in notice and "明天" not in notice


def test_chat_with_a_place_answers_as_before_and_takes_exactly_one(api_client, tmp_path):
    fresh = mb.ModelBudget(tmp_path / mb.FILENAME, 5, today=Day())
    api_client.app.dependency_overrides[get_chat_stream_fn] = lambda: (lambda prompt: iter(["Hello", "!"]))
    api_client.app.dependency_overrides[get_model_budget] = lambda: fresh
    try:
        stream = events(api_client.post("/chat", json={"query": "graph algorithms BFS"}))
    finally:
        api_client.app.dependency_overrides.pop(get_model_budget, None)
    assert [e["type"] for e in stream] == ["meta", "token", "token", "done"] and fresh.used() == 1


def test_chat_without_a_budget_is_unchanged(api_client):
    api_client.app.dependency_overrides[get_chat_stream_fn] = lambda: (lambda prompt: iter(["Hello"]))
    api_client.app.dependency_overrides[get_model_budget] = lambda: None
    try:
        stream = events(api_client.post("/chat", json={"query": "graph algorithms BFS"}))
    finally:
        api_client.app.dependency_overrides.pop(get_model_budget, None)
    assert [e["type"] for e in stream] == ["meta", "token", "done"]


def test_restart_then_failed_writes_still_enforce_the_limit(tmp_path, monkeypatch):
    assert budget(tmp_path, 2).acquire()
    restarted = budget(tmp_path, 2)

    def offline(src, dst):
        raise PermissionError("read only")

    monkeypatch.setattr(mb.os, "replace", offline)
    assert restarted.acquire()
    assert not restarted.acquire()


@pytest.mark.parametrize("query,headers", [
    ("CS 5800", {"X-Eval-Run": "synthetic-batch"}),
    ("zzz nonexistent topic", {}),
])
def test_evaluation_and_rejected_chats_spend_the_last_place(api_client, tmp_path, query, headers):
    counter = budget(tmp_path, 1)
    overrides = api_client.app.dependency_overrides
    overrides[get_model_budget] = lambda: counter
    overrides[get_chat_stream_fn] = lambda: (lambda prompt: iter(["answer"]))
    first = events(api_client.post("/chat", json={"query": query}, headers=headers))
    assert first[-2] == {"type": "token", "text": "answer"}
    assert counter.used() == 1
    second = events(api_client.post("/chat", json={"query": query}, headers=headers))
    assert second[1]["error_type"] == "daily_limit"


def test_a_declined_rescue_leaves_one_of_two_calls_for_chat(api_client, tmp_path, monkeypatch):
    from config import settings

    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "synthetic.sqlite3"))
    monkeypatch.setattr(settings, "model_daily_call_limit", 2)
    monkeypatch.setattr(settings, "hyde_rescue", True)
    monkeypatch.setattr(settings, "rejection_mode", "threshold")
    paid = []

    def decline(prompt, **kwargs):
        paid.append("rescue")
        return "REJECT"

    def answer(prompt):
        paid.append("chat")
        return iter(["answer"])

    monkeypatch.setattr("rag.hyde.generate_text", decline)
    api_client.app.dependency_overrides[get_chat_stream_fn] = lambda: answer
    result = api_client.post("/search", json={"query": "zzz nonexistent topic"})
    assert result.json()["matched_via"] == "rejected"
    assert get_model_budget().used() == 1
    payload = {"query": "CS 5800"}
    assert events(api_client.post("/chat", json=payload))[1]["text"] == "answer"
    assert events(api_client.post("/chat", json=payload))[1]["error_type"] == "daily_limit"
    assert paid == ["rescue", "chat"]


@pytest.mark.asyncio
async def test_disconnecting_at_meta_leaves_the_last_place_available(empty_db, tmp_path):
    from fastapi import FastAPI
    from starlette.requests import ClientDisconnect

    from api.dependencies import get_db_conn, get_hybrid_retriever, get_reranker
    from api.routes import chat
    from tests.conftest import seed_minimal_corpus

    # Send directly from the route so no middleware buffers the first frame.
    # 中文：让路由直接发送，避免中间件缓冲首帧。
    seed_minimal_corpus(empty_db)
    app = FastAPI()
    app.include_router(chat.router)
    app.state.ready = True
    counter = budget(tmp_path, 1)
    app.dependency_overrides.update({
        get_db_conn: lambda: empty_db,
        get_hybrid_retriever: lambda: None,
        get_reranker: lambda: None,
        get_model_budget: lambda: counter,
        get_chat_stream_fn: lambda: lambda prompt: pytest.fail("unexpected generation"),
    })

    async def receive():
        return {"type": "http.request", "body": b'{"query":"CS 5800"}'}

    async def send(message):
        if message["type"] == "http.response.body":
            assert json.loads(message["body"])["type"] == "meta"
            raise BrokenPipeError

    scope = {"type": "http", "method": "POST", "path": "/chat", "query_string": b"",
             "headers": [(b"content-type", b"application/json")], "asgi": {"spec_version": "2.4"}}
    with pytest.raises(ClientDisconnect):
        await app(scope, receive, send)
    assert counter.acquire()
