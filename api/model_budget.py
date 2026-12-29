"""Daily Gemini places for API answers and eligible HyDE rescues, including failed calls and evaluation.
Only aggregate counts survive restarts. A process lock covers the UTC rollover, decision and atomic file replacement.
An unreadable file starts at zero. Write failures leave enforcement in memory and warn once.

中文：API 的回答和符合条件的 HyDE 救援共用每日额度，失败调用和评测也计数。只保存汇总数。
进程锁覆盖 UTC 换日、判断和原子换文件。读失败从零开始，写失败继续在内存计数，只警告一次。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

import structlog

log = structlog.get_logger("neu_compass.model_budget")
FILENAME = "model_budget.json"


class Exhausted(Enum):
    SITE = "site"
    GUEST = "guest"
    USER = "user"

    def __bool__(self) -> bool:
        return False


class ModelBudgetExhausted(Exception):
    """Raised by a budgeted model call when today's places are used up. 中文：今天的名额用完时由包了名额的调用抛出。"""


def _utc_day() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class ModelBudget:
    def __init__(self, path: Path, limit: int, *, guest_limit: int = 0, user_limit: int = 0,
                 today: Callable[[], str] = _utc_day) -> None:
        limits = (limit, guest_limit, user_limit)
        if not any(limits) or any(type(n) is not int or n < 0 for n in limits):
            raise ValueError("A model budget needs a limit of at least 1")
        self.path, self.limit, self._today = Path(path), limit, today
        self._lock = threading.Lock()
        self._day: str | None = None
        self.guest_limit, self.user_limit = guest_limit, user_limit
        self.split = bool(guest_limit or user_limit)
        self._calls = self._guest_calls = 0
        self._users: dict[str, int] = {}
        self._loaded = False
        self._warned_write = False
        self._logged_exhausted: str | None = None

    def _load(self) -> None:
        self._loaded = True
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            day, calls = data["day"], data["calls"]
            if isinstance(day, str) and type(calls) is int and calls >= 0:
                self._day, self._calls = day, calls
                guests = data.get("guest_calls", 0)
                if type(guests) is int and 0 <= guests <= calls:
                    self._guest_calls = guests
        except (OSError, ValueError, KeyError, TypeError):
            pass  # Missing or unreadable: start from 0. 中文：没有或读不了：从 0 开始。

    def _save(self) -> None:
        try:
            fd, tmp = tempfile.mkstemp(prefix=".model_budget.", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    data = {"day": self._day, "calls": self._calls}
                    if self.split:
                        data["guest_calls"] = self._guest_calls
                    json.dump(data, f)
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError as exc:
            if not self._warned_write:
                self._warned_write = True
                log.warning("model_budget.write_failed", exc_type=type(exc).__name__)

    def acquire(self, user_id: str | None = None) -> bool | Exhausted:
        """Take one place. A split budget returns a falsy reason on denial, a legacy budget returns False."""
        with self._lock:
            if not self._loaded:
                self._load()
            today = self._today()
            if self._day != today:
                self._day, self._calls = today, 0
                self._guest_calls = 0
                self._users.clear()
            if self.limit and self._calls >= self.limit:
                if self._logged_exhausted != today:
                    self._logged_exhausted = today
                    log.warning("model_budget.exhausted", day=today, limit=self.limit)
                return Exhausted.SITE if self.split else False
            if user_id is None:
                if self.guest_limit and self._guest_calls >= self.guest_limit:
                    return Exhausted.GUEST
                self._guest_calls += 1
            elif self.user_limit:
                used = self._users.get(user_id, 0)
                if used >= self.user_limit:
                    return Exhausted.USER
                self._users[user_id] = used + 1
            self._calls += 1
            self._save()
            return True

    def used(self) -> int:
        with self._lock:
            if not self._loaded:
                self._load()
            return self._calls if self._day == self._today() else 0


__all__ = ["Exhausted", "FILENAME", "ModelBudget", "ModelBudgetExhausted"]
