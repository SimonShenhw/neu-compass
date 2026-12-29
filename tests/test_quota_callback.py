"""Queue Google exchanges without blocking the event loop or borrowing workers while waiting."""

import asyncio
import threading
import time
from types import SimpleNamespace

import anyio
import httpx
import pytest

from api.dependencies import get_db_conn, get_oauth_exchange_fn, get_user_repo
from api.google_oauth import OAuthError
from api.main import create_app
from api.routes import auth


def fake_client(exchange):
    app = create_app(run_startup=False)
    app.dependency_overrides[get_db_conn] = lambda: SimpleNamespace(commit=lambda: None)
    app.dependency_overrides[get_user_repo] = lambda: SimpleNamespace(
        upsert_login=lambda **fields: SimpleNamespace(**fields, contribution_count=0))
    app.dependency_overrides[get_oauth_exchange_fn] = lambda: exchange
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.test")
    client.slots = app.state.exchange_slots
    return client


def login(client):
    return client.post("/auth/callback", json={"code": "synthetic"})


IDENTITY = {"user_id": "synthetic", "email": "example@husky.neu.edu"}


@pytest.mark.asyncio
async def test_class_can_log_in_while_health_responds():
    active = peak = 0
    lock, started = threading.Lock(), asyncio.Event()
    loop = asyncio.get_running_loop()

    def exchange(*args, **kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            if active == 4:
                loop.call_soon_threadsafe(started.set)
        time.sleep(.05)
        with lock:
            active -= 1
        return IDENTITY

    async with fake_client(exchange) as client:
        batch = asyncio.gather(*(login(client) for _ in range(20)))
        await asyncio.wait_for(started.wait(), 1)
        assert (await client.get("/health")).status_code == 200
        assert not batch.done()
        results = await asyncio.wait_for(batch, 1.5)
        assert all(r.status_code == 200 for r in results)
        assert peak == 4


@pytest.mark.asyncio
async def test_a_refused_code_gives_its_slot_back(monkeypatch):
    monkeypatch.setattr(auth, "EXCHANGE_WAIT_SECONDS", .1)

    def refuse(*args, **kwargs):
        raise OAuthError(reason="token_exchange_rejected")

    async with fake_client(refuse) as client:
        assert [(await login(client)).status_code for _ in range(5)] == [401] * 5


@pytest.mark.asyncio
async def test_fifth_times_out_without_calling_google(monkeypatch):
    monkeypatch.setattr(auth, "EXCHANGE_WAIT_SECONDS", .04, raising=False)
    calls, lock, resume = 0, threading.Lock(), threading.Event()
    full, loop = asyncio.Event(), asyncio.get_running_loop()

    def exchange(*args, **kwargs):
        nonlocal calls
        with lock:
            calls += 1
            if calls == 4:
                loop.call_soon_threadsafe(full.set)
        resume.wait(1)
        return IDENTITY

    async with fake_client(exchange) as client:
        batch = asyncio.gather(*(login(client) for _ in range(4)))
        try:
            await asyncio.wait_for(full.wait(), 1)
            pending = asyncio.create_task(login(client))
            async with asyncio.timeout(1):  # Until the fifth stands in the queue. 中文：等第五个真的排上队。
                while not client.slots._waiters:
                    await asyncio.sleep(.001)
            assert anyio.to_thread.current_default_thread_limiter().borrowed_tokens == 4
            denied = await asyncio.wait_for(pending, .5)
            assert calls == 4 and denied.status_code == 503
            assert denied.json()["error_type"] == "service_busy"
            assert int(denied.headers["retry-after"]) >= 1
        finally:
            resume.set()
            await batch
        assert (await login(client)).status_code == 200


@pytest.mark.asyncio
async def test_cancelled_client_does_not_free_a_running_exchange(monkeypatch):
    monkeypatch.setattr(auth, "EXCHANGE_WAIT_SECONDS", .04)
    started, loop = asyncio.Event(), asyncio.get_running_loop()
    calls, lock, resume = 0, threading.Lock(), threading.Event()

    def exchange(*args, **kwargs):
        nonlocal calls
        with lock:
            calls += 1
            if calls == 4:
                loop.call_soon_threadsafe(started.set)
        resume.wait(1)
        return IDENTITY

    async with fake_client(exchange) as client:
        batch = [asyncio.create_task(login(client)) for _ in range(4)]
        try:
            await asyncio.wait_for(started.wait(), .5)
            batch[0].cancel()
            await asyncio.sleep(0)
            denied = await asyncio.wait_for(login(client), .4)
            assert denied.status_code == 503 and calls == 4
        finally:
            resume.set()
            await asyncio.gather(*batch, return_exceptions=True)
