"""Tests for api.logging — configure_logging idempotence + middleware contract."""

from __future__ import annotations

import logging

from api.logging import configure_logging


def test_configure_logging_returns_bound_logger() -> None:
    log = configure_logging()
    # structlog 24+ wraps the stdlib BoundLogger; both forms are acceptable.
    assert hasattr(log, "info")
    assert hasattr(log, "bind")


def test_configure_logging_is_idempotent() -> None:
    """Lifespan and the dev API can both call this; the second call must not
    duplicate handlers on the root logger."""
    configure_logging()
    handler_count_first = len(logging.getLogger().handlers)
    configure_logging()
    handler_count_second = len(logging.getLogger().handlers)
    assert handler_count_first == handler_count_second


def test_structlog_emits_through_configured_renderer(caplog) -> None:
    log = configure_logging()
    # First configuration clears root handlers, including pytest's. Adding the same handler twice is a no-op.
    # 中文：首次配置会清掉 pytest 的捕获器，同一个捕获器重复添加也只保留一份。
    logging.getLogger().addHandler(caplog.handler)
    with caplog.at_level("INFO"):
        log.info("test.event", foo="bar")
    assert any("test.event" in rec.message for rec in caplog.records)
