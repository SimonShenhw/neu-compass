"""Daily quota persistence excludes identities and retains the legacy aggregate."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from structlog.testing import capture_logs

from api.model_budget import FILENAME, Exhausted, ModelBudget
from config.settings import Settings
from scripts.weekly_stats import weekly_stats
from tests.test_privacy_text import compose_environment
from tests.test_weekly_stats import TODAY, seeded_db


def test_migration_counters_restart_and_utc_day(tmp_path):
    db = seeded_db(tmp_path)
    path = tmp_path / FILENAME
    assert "guest_model_calls_today" not in weekly_stats(db, today=TODAY)
    day = TODAY.isoformat()

    def load():
        return ModelBudget(path, 21, guest_limit=1, user_limit=1, today=lambda: day)

    first = load()
    assert first.used() == 17
    account = "private-identity-canary"
    with capture_logs() as logs:
        assert first.acquire()
        assert first.acquire(None) is Exhausted.GUEST
        assert first.acquire(account)
        assert first.acquire(account) is Exhausted.USER
        assert first.used() == 19
        assert json.loads(path.read_text(encoding="utf-8")) == {"calls": 19, "guest_calls": 1, "day": day}
        assert weekly_stats(db, today=TODAY)["guest_model_calls_today"] == 1
        restarted = load()
        assert restarted.acquire() is Exhausted.GUEST
        assert restarted.acquire(account)
        assert restarted.acquire("another")
        assert restarted.acquire() is Exhausted.SITE
        assert restarted.acquire(account) is Exhausted.SITE
        assert restarted.used() == 21
        day = "2026-10-22"
        assert restarted.used() == 0
        assert restarted.acquire(account)
        assert restarted.acquire()
        assert not restarted.acquire()
        assert not restarted.acquire(account)
        assert restarted.used() == 2
    assert json.loads(path.read_text(encoding="utf-8")) == {"calls": 2, "guest_calls": 1, "day": day}
    assert account not in str(logs)
    assert account not in path.read_text(encoding="utf-8")
    assert ModelBudget(path, 2, today=lambda: day).used() == 2


def test_independent_sublimits_and_concurrency(tmp_path):
    counter = ModelBudget(tmp_path / FILENAME, 0, guest_limit=3, user_limit=2)
    with ThreadPoolExecutor(max_workers=12) as pool:
        accepted = list(pool.map(counter.acquire, [None, "one", "two"] * 15))
    assert sum(map(bool, accepted)) == counter.used() == 7
    assert accepted.count(Exhausted.USER) == 26
    assert accepted.count(Exhausted.GUEST) == 12


@pytest.mark.parametrize("kind", ["guest", "user"])
def test_zero_disables_only_that_limit(tmp_path, kind):
    budget = ModelBudget(tmp_path / FILENAME, 5, **{f"{kind}_limit": 1})
    for _ in range(3):
        assert budget.acquire(None if kind == "user" else "one")
    assert budget.used() == 3


def test_the_deployment_really_turns_the_two_tiers_on(monkeypatch):
    """A misspelt name in docker-compose.yml would be ignored without a word. 中文：compose 里写错一个名字，不会有任何提示。"""
    for name, value in compose_environment("api").items():
        if name.startswith(("REQUEST_GUARD_", "MODEL_DAILY_")):
            monkeypatch.setenv(name, value)
    cfg = Settings(_env_file=None)
    assert (cfg.model_daily_call_limit, cfg.model_daily_guest_limit, cfg.model_daily_user_limit) == (200, 60, 30)
    assert cfg.request_guard_enabled and cfg.request_guard_max_seconds == 120
    assert [tuple(getattr(cfg, f"request_guard_{tier}{key}") for key in ("capacity", "refill_per_second", "max_inflight"))
            for tier in ("", "guest_", "user_")] == [(20, .5, 4), (12, .334, 3), (6, .1, 2)]


def test_defaults():
    cfg = Settings(_env_file=None)
    assert cfg.request_guard_max_seconds == cfg.model_daily_guest_limit == cfg.model_daily_user_limit == 0
    for tier in ("guest", "user"):
        for key in ("capacity", "refill_per_second", "max_inflight"):
            assert getattr(cfg, f"request_guard_{tier}_{key}") is None


@pytest.mark.parametrize("kwargs", [
    {"model_daily_guest_limit": True}, {"model_daily_user_limit": -1},
    {"request_guard_max_seconds": float("nan")}, {"request_guard_max_seconds": -1},
    {"request_guard_max_seconds": True}, {"request_guard_guest_capacity": False},
])
def test_invalid_limits(kwargs):
    with pytest.raises(ValueError):
        Settings(_env_file=None, **kwargs)
