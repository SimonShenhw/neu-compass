"""Bounded single-process admission for search/chat, with full-stream leases.

单进程两级门禁，只接受调用方核验的身份，不存查询，不排队。
ASGI 生命周期名额不是 GPU 任务强制取消、全局多 worker 配额或身份鉴权。
Importing this module does not load settings, databases or models.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import math
import threading
import time


@dataclass(frozen=True)
class AdmissionPolicy:
    capacity: int = 8
    refill_per_second: float = 1.
    max_inflight: int = 2

    def __post_init__(self):
        if (type(self.capacity) is not int or not 1 <= self.capacity <= 10_000
                or type(self.max_inflight) is not int or not 1 <= self.max_inflight <= 100
                or isinstance(self.refill_per_second, bool)
                or not isinstance(self.refill_per_second, (int, float))
                or not math.isfinite(self.refill_per_second)
                or not .01 <= self.refill_per_second <= 1000):
            raise ValueError('invalid_admission_policy')


@dataclass(frozen=True)
class Denial:
    status_code: int
    error_type: str
    detail: str
    retry_after_seconds: int | None


class _Bucket:
    def __init__(self, policy):
        self.policy = policy
        self.tokens = float(policy.capacity)
        self.last = 0.
        self.active = 0

    def available(self, now):
        return min(self.policy.capacity, self.tokens + (now - self.last) * self.policy.refill_per_second)

    def delay(self, now, needed=1):
        return max(0, math.ceil((needed - self.available(now)) / self.policy.refill_per_second))


class Lease:
    def __init__(self, guard, buckets):
        self._guard, self._buckets = guard, buckets

    def release(self):
        # Release does not need a working clock, including during exceptions.
        # 中文：释放不依赖时钟，多次调用或并发释放只扣一次名额。
        with self._guard._lock:
            for bucket in self._buckets:
                bucket.active -= 1
            self._buckets = ()


def _busy(guest):
    return Denial(503, 'guest_busy' if guest else 'service_busy', 'Service busy. Retry manually later.', 1)


def _limited(guest, retry):
    return Denial(429, 'guest_rate_limited' if guest else 'rate_limited',
                  'Request rate exceeded. Retry manually later.', retry)


class AdmissionGuard:
    def __init__(self, policy=None, *, guest_policy=None, user_policy=None, clock=None):
        self.policy = policy if policy is not None else AdmissionPolicy()
        for item in (self.policy, guest_policy, user_policy):
            if item is not None and not isinstance(item, AdmissionPolicy):
                raise ValueError('invalid_admission_policy')
        self._clock = time.monotonic if clock is None else clock
        self._lock = threading.Lock()
        self._site = _Bucket(self.policy)
        self._guest = _Bucket(guest_policy) if guest_policy else None
        self._reserve = max(0, self.policy.capacity - guest_policy.capacity) if guest_policy else 0
        self._user_policy = user_policy
        self._users: dict[str, _Bucket] = {}
        self._next_sweep = 0.
        self._last = None

    @property
    def split(self):
        return self._guest is not None or self._user_policy is not None

    def acquire(self, user_id=None):
        with self._lock:
            now = self._clock()
            if (isinstance(now, bool) or not isinstance(now, (int, float))
                    or not math.isfinite(now) or now < 0
                    or self._last is not None and now < self._last):
                raise ValueError('invalid_admission_clock')
            self._last = now
            if self._user_policy and now >= self._next_sweep:
                # A fresh bucket is equivalent only after full refill and the last release.
                # 中文：只有补满并且已归还所有位子，重建桶才不改变额度。
                self._users = {key: b for key, b in self._users.items()
                               if b.active or b.available(now) < b.policy.capacity}
                self._next_sweep = now + 60

            guest = user_id is None
            local = self._guest if guest else self._users.get(user_id)
            site = self._site
            site_delay = site.delay(now, 1 + self._reserve if guest else 1)
            if local:
                if local.active >= local.policy.max_inflight:
                    return _busy(guest)
                delay = local.delay(now)
                if delay:
                    return _limited(guest, max(delay, site_delay) if guest else delay)
            if site.active >= site.policy.max_inflight:
                return _busy(False)
            if site_delay:
                return _limited(guest and self._guest is not None, site_delay)

            # Commit both charges only after every check, including the guest reserve.
            # 中文：所有检查（包括预留给登录者的额度）都通过后才建桶、一起扣。
            if not guest and self._user_policy and local is None:
                local = self._users[user_id] = _Bucket(self._user_policy)
            buckets = (site, local) if local else (site,)
            for bucket in buckets:
                bucket.tokens = bucket.available(now) - 1
                bucket.last = now
                bucket.active += 1
            return Lease(self, buckets)

    def snapshot(self):
        """Local tests/diagnostics only; no HTTP endpoint, identifiers or persistence."""
        with self._lock:
            return dict(active=self._site.active, tokens=self._site.available(self._last or 0.))


async def _refuse(send, denial):
    body = json.dumps(dict(detail=denial.detail, error_type=denial.error_type,
                           status_code=denial.status_code)).encode('utf-8')
    headers = [(b'content-type', b'application/json'), (b'content-length', str(len(body)).encode('ascii')),
               (b'cache-control', b'no-store')]
    if denial.retry_after_seconds is not None:
        headers.append((b'retry-after', str(denial.retry_after_seconds).encode('ascii')))
    await send({'type': 'http.response.start', 'status': denial.status_code, 'headers': headers})
    await send({'type': 'http.response.body', 'body': body})


class AdmissionMiddleware:
    def __init__(self, app, *, guard, identify=None, max_seconds=0, logger=None, timeout_at=asyncio.timeout_at):
        if not isinstance(guard, AdmissionGuard):
            raise ValueError('invalid_admission_guard')
        self.app, self.guard = app, guard
        self.identify, self.max_seconds = identify, max_seconds
        self.logger = logger or logging.getLogger(__name__)
        self.timeout_at = timeout_at

    async def __call__(self, scope, receive, send):
        if (scope['type'] != 'http' or scope.get('method') != 'POST'
                or scope.get('path', '').rstrip('/') not in {'/search', '/chat'}):
            return await self.app(scope, receive, send)
        try:
            result = self.guard.acquire(self.identify(scope)) if self.identify else self.guard.acquire()
        except Exception:
            result = Denial(503, 'service_unavailable', 'Admission unavailable. Retry manually later.', 1)
        if isinstance(result, Denial):
            return await _refuse(send, result)
        try:
            if not self.max_seconds:
                return await self.app(scope, receive, send)
            await self._bounded(scope, receive, send, result)
        finally:
            result.release()

    async def _bounded(self, scope, receive, send, lease):
        started = expired = False
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.max_seconds

        def expire():
            # Cancellation cleanup and even sending the 504 can block. Neither needs a slot.
            # 中文：取消后的清理和发送 504 都可能阻塞，不能继续占位。
            nonlocal expired
            expired = True
            lease.release()
            self.logger.warning('admission.request_timeout')

        async def tracked(message):
            nonlocal started
            if expired:
                return
            if message['type'] == 'http.response.start':
                started = True
            await send(message)

        timer = loop.call_at(deadline, expire)
        try:
            async with self.timeout_at(deadline):
                await self.app(scope, receive, tracked)
        except TimeoutError:
            if not expired:
                raise
        finally:
            timer.cancel()
        if expired and not started:
            await _refuse(send, Denial(504, 'request_timeout', 'Request timed out. Retry manually later.', None))
