"""Local and site admission, using a monotonic fake clock and in-process ASGI."""

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
import structlog
from structlog.testing import capture_logs

from api.admission import AdmissionGuard, AdmissionMiddleware, AdmissionPolicy, Denial, Lease
from api.dependencies import quota_user
from api.logging import RequestLogMiddleware
from api.main import _worker_timeout
from api.session_cookie import COOKIE_NAME
from api.session_tokens import issue_session_token
from config import settings
from config.settings import Settings
from tests.test_request_admission import Clock, forbidden_receive, scope


def guard(clock=None, site=(20, .5, 4), guest=(12, .334, 3), user=(6, .1, 2)):
    return AdmissionGuard(AdmissionPolicy(*site), clock=clock or Clock(),
                          guest_policy=AdmissionPolicy(*guest) if guest else None,
                          user_policy=AdmissionPolicy(*user) if user else None)


def take(g, who=None):
    lease = g.acquire(who)
    assert isinstance(lease, Lease), lease
    lease.release()


def counts(g):
    return [(b.tokens, b.active, b.last) for b in (g._site, g._guest, *g._users.values()) if b]


def denied(g, who, status, kind, retry):
    before = counts(g)
    result = g.acquire(who)
    assert isinstance(result, Denial)
    assert (result.status_code, result.error_type, result.retry_after_seconds) == (status, kind, retry)
    assert counts(g) == before


def test_separate_bursts():
    g = guard()
    for _ in range(12):
        take(g)
    denied(g, None, 429, "guest_rate_limited", 3)
    for _ in range(6):
        take(g, "one")
    denied(g, "one", 429, "rate_limited", 10)
    take(g, "two")
    take(g, "two")
    denied(g, "three", 429, "rate_limited", 2)
    assert g.snapshot() == {"tokens": 0, "active": 0}

    g = guard()
    for _ in range(6):
        take(g, "one")
    denied(g, "one", 429, "rate_limited", 10)
    take(g)
    take(g, "two")


@pytest.mark.parametrize("who", [None, "member"])
def test_local_busy_before_rate_then_site_busy_before_site_rate(who):
    g = guard(site=(1, .5, 1), guest=(1, .1, 1), user=(1, .1, 1))
    lease = g.acquire(who)
    denied(g, who, 503, "guest_busy" if who is None else "service_busy", 1)
    denied(g, "other", 503, "service_busy", 1)
    lease.release()
    denied(g, who, 429, "guest_rate_limited" if who is None else "rate_limited", 10)
    denied(g, "other", 429, "rate_limited", 2)


def test_site_denial_does_not_charge_existing_local_bucket():
    g = guard(site=(4, .5, 1), guest=(4, .1, 2), user=(4, .1, 2))
    take(g, "a")
    take(g)
    for _ in range(2):
        lease = g.acquire("b")
        denied(g, None, 503, "service_busy", 1)
        denied(g, "a", 503, "service_busy", 1)
        lease.release()
    denied(g, "a", 429, "rate_limited", 2)
    denied(g, None, 429, "guest_rate_limited", 2)


def test_local_denial_wins_over_site_busy():
    g = guard(site=(5, .5, 1), guest=(2, .1, 1), user=(1, .1, 1))
    take(g)
    take(g)
    take(g, "one")
    held = g.acquire("other")
    denied(g, "one", 429, "rate_limited", 10)
    denied(g, None, 429, "guest_rate_limited", 10)
    held.release()


def test_reserve_boundary_and_longer_of_both_refills():
    clock = Clock()
    g = guard(clock, site=(5, .25, 4), guest=(2, .5, 3))
    take(g, "one")
    take(g)
    assert g.snapshot()["tokens"] == 3
    denied(g, None, 429, "guest_rate_limited", 4)
    take(g, "one")
    clock.now = 3.9
    denied(g, None, 429, "guest_rate_limited", 5)
    clock.now = 8
    take(g)
    take(g, "two")
    take(g, "two")
    take(g, "two")
    denied(g, None, 429, "guest_rate_limited", 16)
    g = guard(site=(3, .25, 2), guest=(1, 1, 1))
    take(g)
    take(g, "one")
    denied(g, None, 429, "guest_rate_limited", 8)


def test_no_guest_policy_has_no_reserve_and_negative_difference_is_clamped():
    for guest in [None, (5, .1, 2)]:
        g = guard(site=(2, .5, 3), guest=guest)
        take(g)
        take(g)
        denied(g, None, 429, "guest_rate_limited" if guest else "rate_limited", 2)
        assert g.snapshot()["tokens"] == 0


def test_hour_of_five_guest_attempts_per_second_and_staggered_students():
    clock = Clock()
    mixed, guests = guard(clock), guard(clock)
    # Without a reserve, the guest policy alone binds when nobody signs in.
    # 中文：没有登录者时，游客本身的容量和补充速度都比全站小，可直接拿单桶作对照。
    baseline = AdmissionGuard(AdmissionPolicy(12, .334, 3), clock=clock)
    accepted = [0, 0, 0]
    students = 0
    for tick in range(3600 * 5):
        clock.now = tick / 5
        for i, bucket in enumerate((mixed, guests, baseline)):
            lease = bucket.acquire()
            if isinstance(lease, Lease):
                lease.release()
                accepted[i] += 1
        if tick % 15 == 0:
            take(mixed, str(students % 20))
            students += 1
    assert students == 1200
    assert accepted[1] == accepted[2] == 1214
    assert 600 <= accepted[0] <= 612


def test_sweep_keeps_active_and_partially_refilled_buckets():
    clock = Clock()
    g = guard(clock)
    held = g.acquire("active")
    take(g, "full")
    clock.now = 59
    take(g, "partial")
    assert set(g._users) == {"active", "full", "partial"}
    clock.now = 60
    take(g)
    assert set(g._users) == {"active", "partial"}
    assert g._users["active"].active == 1
    held.release()
    clock.now = 119
    take(g)
    assert len(g._users) == 2
    clock.now = 120
    take(g)
    assert not g._users


def test_threaded_acquisition_and_duplicate_release():
    g = guard()
    names = [None, "one", "two"] * 5
    start = threading.Barrier(len(names))

    def race(name):
        start.wait(timeout=1)
        return g.acquire(name)

    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        leases = [r for r in pool.map(race, names) if isinstance(r, Lease)]
        assert len(leases) == g._site.active == 4
        assert g._guest.active <= 3 and all(b.active <= 2 for b in g._users.values())
        assert sum(active for _, active, _ in counts(g)[1:]) == 4
        list(pool.map(lambda lease: lease.release(), leases * 10))
    assert all(active == 0 for _, active, _ in counts(g))
    assert g.snapshot()["tokens"] == 16


@pytest.mark.parametrize("prefix", ["GUEST", "USER"])
@pytest.mark.parametrize("missing", ["CAPACITY", "REFILL_PER_SECOND", "MAX_INFLIGHT"])
def test_incomplete_group_names_missing_setting(monkeypatch, prefix, missing):
    for name in ("CAPACITY", "REFILL_PER_SECOND", "MAX_INFLIGHT"):
        key = f"REQUEST_GUARD_{prefix}_{name}"
        if name != missing:
            monkeypatch.setenv(key, "1")
    with pytest.raises(ValueError, match=f"REQUEST_GUARD_{prefix}_{missing}"):
        Settings(_env_file=None)


def test_signed_credentials_and_fallback(monkeypatch):
    monkeypatch.setattr(settings, "session_secret", "synthetic-only")
    token = issue_session_token("one", "synthetic@example.test")
    second = issue_session_token("two", "synthetic@example.test")
    cookie = (b"cookie", f"{COOKIE_NAME}={token}".encode())

    def identify(*headers):
        s = scope(headers=headers)
        answer = quota_user(s)
        assert s["state"]["identity_read"] is True
        return answer

    g = guard(user=(1, 1, 1))
    assert identify(cookie) == "one"
    take(g, identify(cookie))
    denied(g, identify((b"authorization", f"Bearer {token}".encode())), 429, "rate_limited", 1)
    assert identify(cookie, (b"authorization", second.encode())) == "two"
    assert identify(cookie, (b"authorization", b"bad")) is None
    assert identify((b"cookie", f"{COOKIE_NAME}=invalid".encode())) is None
    assert identify((b"x-user-id", b"first"), (b"x-eval-run", b"second"), (b"x-forwarded-for", b"third")) is None
    monkeypatch.setattr(settings, "session_max_age_seconds", -1)
    assert identify(cookie) is None

    def broken(token):
        raise RuntimeError("synthetic")

    monkeypatch.setattr("api.session_tokens.verify_session_token", broken)
    assert identify(cookie) is None
    assert identify((b"authorization", b"Bearer invalid")) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("who", [None, "synthetic-subject"])
@pytest.mark.parametrize("exit_mode", ["normal", "exception", "cancel", "disconnect", "send", "timeout"])
async def test_both_slots_for_whole_stream(who, exit_mode):
    g = guard()
    entered, messages = asyncio.Event(), []

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.body":
            entered.set()
            if exit_mode == "send":
                raise BrokenPipeError
            if exit_mode in ("timeout", "cancel"):
                await asyncio.Event().wait()

    async def stream(s, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        local = g._guest if who is None else g._users[who]
        assert local.active == g._site.active == 1
        await send({"type": "http.response.body", "body": b"meta", "more_body": True})
        if exit_mode == "exception":
            raise ValueError
        if exit_mode == "disconnect":
            assert (await receive())["type"] == "http.disconnect"
            return
        await send({"type": "http.response.body", "body": b"done"})

    async def receive():
        return {"type": "http.disconnect"}

    middleware = AdmissionMiddleware(stream, guard=g, identify=lambda _: who,
                                     max_seconds=.03 if exit_mode == "timeout" else 0)
    task = asyncio.create_task(middleware(scope(), receive, send))
    if exit_mode == "cancel":
        await asyncio.wait_for(entered.wait(), .5)
        task.cancel()
    error = {"exception": ValueError, "cancel": asyncio.CancelledError, "send": BrokenPipeError}.get(exit_mode)
    if error:
        with pytest.raises(error):
            await task
    else:
        await asyncio.wait_for(task, .5)
    assert [m["body"] for m in messages[1:]] == ([b"meta", b"done"] if exit_mode == "normal" else [b"meta"])
    assert all(active == 0 for _, active, _ in counts(g))
    assert g._site.tokens == 19


@pytest.mark.asyncio
async def test_stalled_504_does_not_hold_slots():
    g, seen = guard(), []

    async def blocked(*args):
        await asyncio.Event().wait()

    async def send(message):
        seen.append(message)
        if message["type"] == "http.response.body":
            assert g._guest.active == g._site.active == 0
            await blocked()

    app = AdmissionMiddleware(blocked, guard=g, max_seconds=.03)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(app(scope("/search"), forbidden_receive, send), .12)
    assert seen[0]["status"] == 504
    assert json.loads(seen[1]["body"])["error_type"] == "request_timeout"


@pytest.mark.asyncio
@pytest.mark.parametrize("stalled", [False, True])
@pytest.mark.parametrize("timeout_at", [asyncio.timeout_at, _worker_timeout])
async def test_log_wrapper_at_timeout(stalled, timeout_at):
    g, seen = guard(), []
    stuck = asyncio.Event()

    async def stream(s, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        for part in (b"meta", b"token", b"more"):
            await send({"type": "http.response.body", "body": part, "more_body": True})
        await stuck.wait()

    async def send(message):
        seen.append(message)
        if stalled and message["type"] == "http.response.body":
            await stuck.wait()

    app = RequestLogMiddleware(AdmissionMiddleware(
        stream, guard=g, identify=lambda _: "subject-canary", max_seconds=.04,
        timeout_at=timeout_at, logger=structlog.get_logger()))
    request = dict(scope(), query_string=b"query-canary", http_version="1.1")
    with capture_logs() as logs:
        task = asyncio.create_task(app(request, forbidden_receive, send))
        try:
            if stalled:
                await asyncio.sleep(.1)
                assert not task.done()
                assert g._site.active == g._users["subject-canary"].active == 0
                stuck.set()
            await asyncio.wait_for(task, .5)
        finally:
            stuck.set()
    assert seen[0]["status"] == 200
    assert not seen[-1].get("more_body", False)
    assert b"".join(m.get("body", b"") for m in seen) == (b"meta" if stalled else b"metatokenmore")
    assert [line["event"] for line in logs].count("admission.request_timeout") == 1
    assert "canary" not in str(logs)
    assert g._site.active == g._users["subject-canary"].active == 0


@pytest.mark.asyncio
async def test_app_timeout_is_not_a_guard_timeout_and_disabled_deadline_has_no_timer():
    g = guard()

    def no_timer(*args):
        pytest.fail("disabled deadline armed a timer")

    async def upstream(*args):
        raise TimeoutError("upstream")

    for kwargs in [{"timeout_at": no_timer}, {"max_seconds": 1}]:
        with pytest.raises(TimeoutError, match="upstream"):
            await AdmissionMiddleware(upstream, guard=g, **kwargs)(scope(), forbidden_receive, forbidden_receive)
        assert g._site.active == g._guest.active == 0


@pytest.mark.asyncio
async def test_held_guest_denial_includes_retry_header():
    g = guard(guest=(2, 1, 1))
    lease = g.acquire()
    messages = []

    async def send(message):
        messages.append(message)

    await AdmissionMiddleware(forbidden_receive, guard=g)(scope(), forbidden_receive, send)
    assert messages[0]["status"] == 503 and dict(messages[0]["headers"])[b"retry-after"] == b"1"
    assert json.loads(messages[1]["body"])["error_type"] == "guest_busy"
    assert g._site.active == g._guest.active == 1
    lease.release()
