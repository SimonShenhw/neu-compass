"""Trial acceptance, NEU-Compass N6: one /chat answer logs how long each stage took, in one new log event only.

The route's clock is a fake (`api.routes.chat.time` is replaced), so every number below is exact and nothing depends
on real time. Retrieval takes 250 ms (the wrapped `_retrieve` moves the clock); the fake model moves the clock before
its first token, between tokens and before it ends.
"""

from __future__ import annotations

import json
import time as real_time

from structlog.testing import capture_logs

from api.dependencies import get_chat_stream_fn, get_model_budget
from api.exceptions import ChatConflict
from api.routes import chat as chat_route
from llm.gemini_client import GeminiError

EVENT = "chat.timing"
KEYS = {"event", "log_level", "retrieval_ms", "first_token_ms", "total_ms", "failed_stage", "error_type", "model_version",
        "thinking_tokens"}
CANARY = "zqx7timing"
QUERY = f"graph algorithms BFS {CANARY}"
# Every key the meta line can carry at the base; the change adds none.
META_KEYS = {"type", "matched_via", "retrieval_ms", "prompt_version", "results", "rejection_reason", "notices",
             "plan_context"}


class FakeClock:
    """Stands in for the `time` module inside api/routes/chat.py: perf_counter() moves only when a test moves it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def perf_counter(self) -> float:
        return self.now

    def __getattr__(self, name: str):
        return getattr(real_time, name)


def _clock(monkeypatch, fail_retrieval: Exception | None = None) -> FakeClock:
    clock = FakeClock()
    monkeypatch.setattr(chat_route, "time", clock)
    original = chat_route._retrieve

    def retrieve(*args, **kwargs):
        clock.now += 0.25  # retrieval takes 250 ms
        if fail_retrieval is not None:
            raise fail_retrieval
        return original(*args, **kwargs)

    monkeypatch.setattr(chat_route, "_retrieve", retrieve)
    return clock


def _model(client, stream) -> None:
    client.app.dependency_overrides[get_chat_stream_fn] = lambda: stream


def _post(client, headers: dict | None = None):
    with capture_logs() as entries:
        response = client.post("/chat", json={"query": QUERY, "k": 3}, headers=headers or {})
    return response, entries


def _lines(response) -> list[dict]:
    return [json.loads(line) for line in response.text.splitlines() if line.strip()]


def _timing(entries: list[dict]) -> dict:
    found = [entry for entry in entries if entry["event"] == EVENT]
    assert len(found) == 1, [entry["event"] for entry in entries]
    return found[0]


def _expected(retrieval_ms, first_token_ms, total_ms, failed_stage, error_type) -> dict:
    return {"event": EVENT, "log_level": "info", "retrieval_ms": retrieval_ms, "first_token_ms": first_token_ms,
            "total_ms": total_ms, "failed_stage": failed_stage, "error_type": error_type,
            "model_version": None, "thinking_tokens": None}


def test_a_complete_answer_logs_retrieval_first_token_and_total_once(api_client, monkeypatch):
    clock = _clock(monkeypatch)

    def stream(prompt):
        clock.now += 0.5
        yield "first "
        clock.now += 2.0
        yield "second"
        clock.now += 1.0

    _model(api_client, stream)
    response, entries = _post(api_client)
    assert response.status_code == 200
    lines = _lines(response)
    assert [line["type"] for line in lines] == ["meta", "token", "token", "done"]
    assert lines[0]["retrieval_ms"] == 250.0
    assert _timing(entries) == _expected(250.0, 750.0, 3750.0, None, None)


def test_the_line_says_which_model_answered_and_how_much_it_thought(api_client, monkeypatch):
    """Read when the answer ends, cut short or not: the counts come with the last chunks. 中文：回答结束时才读，中途断开也读：
    用量是跟着最后几块来的。"""
    clock = _clock(monkeypatch)

    class Stream:
        def __init__(self, cut: bool) -> None:
            self.cut, self.log_fields = cut, {}

        def __iter__(self):
            clock.now += 0.5
            yield "first"
            self.log_fields.update(model_version="gemini-9-test", thinking_tokens=40)
            if self.cut:
                raise GeminiError("synthetic upstream failure", kind="stream_interrupted")

    model = {"model_version": "gemini-9-test", "thinking_tokens": 40}
    for cut, failure in ((False, (None, None)), (True, ("answer", "upstream_error"))):
        _model(api_client, lambda prompt, cut=cut: Stream(cut))
        _, entries = _post(api_client)
        assert _timing(entries) == {**_expected(250.0, 750.0, 750.0, *failure), **model}


def test_an_answer_without_tokens_or_error_has_no_first_token_and_no_failure(api_client, monkeypatch):
    clock = _clock(monkeypatch)

    def stream(prompt):
        clock.now += 0.5
        return
        yield  # pragma: no cover - makes this a generator

    _model(api_client, stream)
    response, entries = _post(api_client)
    assert [line["type"] for line in _lines(response)] == ["meta", "done"]
    assert _timing(entries) == _expected(250.0, None, 750.0, None, None)


def test_a_model_failure_before_the_first_token(api_client, monkeypatch):
    clock = _clock(monkeypatch)

    def stream(prompt):
        clock.now += 0.5
        raise GeminiError(f"synthetic upstream failure {CANARY}", kind="stream_interrupted")
        yield  # pragma: no cover - makes this a generator

    _model(api_client, stream)
    response, entries = _post(api_client)
    lines = _lines(response)
    assert [line["type"] for line in lines] == ["meta", "error", "done"]
    assert lines[1]["error_type"] == "upstream_error"
    assert _timing(entries) == _expected(250.0, None, 750.0, "first_token", "upstream_error")
    assert CANARY not in repr(entries)


def test_an_empty_model_answer_is_a_first_token_failure_of_type_no_answer(api_client, monkeypatch):
    clock = _clock(monkeypatch)

    def stream(prompt):
        clock.now += 0.5
        raise GeminiError("synthetic empty answer", kind="empty_stream")
        yield  # pragma: no cover - makes this a generator

    _model(api_client, stream)
    response, entries = _post(api_client)
    assert [line["type"] for line in _lines(response)] == ["meta", "error", "done"]
    assert _timing(entries) == _expected(250.0, None, 750.0, "first_token", "no_answer")


def test_a_model_failure_after_some_tokens_is_an_answer_failure(api_client, monkeypatch):
    clock = _clock(monkeypatch)

    def stream(prompt):
        clock.now += 0.5
        yield "partial"
        clock.now += 1.0
        raise GeminiError(f"synthetic cut {CANARY}", kind="stream_interrupted")

    _model(api_client, stream)
    response, entries = _post(api_client)
    assert [line["type"] for line in _lines(response)] == ["meta", "token", "error", "done"]
    assert _timing(entries) == _expected(250.0, 750.0, 1750.0, "answer", "upstream_error")
    assert CANARY not in repr(entries)


def test_timing_identifies_an_incomplete_stream(api_client, monkeypatch):
    clock = _clock(monkeypatch)

    def stream(prompt):
        clock.now += 0.5
        yield "partial"
        clock.now += 1.0
        raise GeminiError("truncated answer", kind="incomplete_stream")

    _model(api_client, stream)
    response, entries = _post(api_client)
    assert [line["type"] for line in _lines(response)] == ["meta", "token"]
    assert _timing(entries) == _expected(250.0, 750.0, 1750.0, "answer", "incomplete_stream")


def test_an_unexpected_error_mid_answer_is_an_internal_answer_failure(api_client, monkeypatch):
    clock = _clock(monkeypatch)

    def stream(prompt):
        clock.now += 0.5
        yield "partial"
        clock.now += 1.0
        raise RuntimeError(f"synthetic bug {CANARY}")

    _model(api_client, stream)
    response, entries = _post(api_client)
    lines = _lines(response)
    assert [line["type"] for line in lines] == ["meta", "token", "error", "done"]
    assert lines[2]["error_type"] == "internal_error"
    assert _timing(entries) == _expected(250.0, 750.0, 1750.0, "answer", "internal_error")
    assert CANARY not in repr(entries)


def test_the_daily_limit_ends_before_the_first_token_without_calling_the_model(api_client, monkeypatch):
    _clock(monkeypatch)
    called = []

    class NoPlaceLeft:
        def acquire(self, user_id: str | None = None) -> bool:
            return False

    _model(api_client, lambda prompt: called.append(prompt) or iter(["unused"]))
    api_client.app.dependency_overrides[get_model_budget] = lambda: NoPlaceLeft()
    response, entries = _post(api_client)
    assert [line["type"] for line in _lines(response)] == ["meta", "error", "done"] and called == []
    assert _timing(entries) == _expected(250.0, None, 250.0, "first_token", "daily_limit")


def test_a_failure_in_retrieval_is_logged_as_the_retrieval_stage(api_client, monkeypatch):
    _clock(monkeypatch, fail_retrieval=RuntimeError(f"synthetic retrieval failure {CANARY}"))
    _model(api_client, lambda prompt: iter(["unused"]))
    response, entries = _post(api_client)
    assert response.status_code == 500 and response.json()["error_type"] == "internal_error"
    assert _timing(entries) == _expected(None, None, 250.0, "retrieval", "internal_error")
    assert CANARY not in repr(entries)


def test_a_failure_after_retrieval_but_before_the_stream_keeps_the_retrieval_time(api_client, monkeypatch):
    clock = _clock(monkeypatch)

    def broken_prompt(*args, **kwargs):
        clock.now += 0.5
        raise RuntimeError(f"synthetic prompt failure {CANARY}")

    monkeypatch.setattr(chat_route, "build_prompt", broken_prompt)
    _model(api_client, lambda prompt: iter(["unused"]))
    response, entries = _post(api_client)
    assert response.status_code == 500
    assert _timing(entries) == _expected(250.0, None, 750.0, "retrieval", "internal_error")
    assert CANARY not in repr(entries)


def test_a_refusal_on_purpose_is_not_a_failed_stage(api_client, monkeypatch):
    _clock(monkeypatch, fail_retrieval=ChatConflict("program_conflict", "synthetic conflict"))
    _model(api_client, lambda prompt: iter(["unused"]))
    response, entries = _post(api_client)
    assert response.status_code == 409
    assert [entry for entry in entries if entry["event"] == EVENT] == []


def test_the_new_event_carries_no_question_text_hash_or_identity(api_client, monkeypatch):
    _clock(monkeypatch)
    _model(api_client, lambda prompt: iter(["ok"]))
    response, entries = _post(api_client, headers={"x-eval-run": "synthetic-run-77"})
    assert response.status_code == 200
    timing = _timing(entries)
    assert set(timing) == KEYS
    assert CANARY not in repr(timing) and "synthetic-run-77" not in repr(timing)


def test_the_meta_line_and_query_log_written_keep_their_keys(api_client, monkeypatch):
    _clock(monkeypatch)
    _model(api_client, lambda prompt: iter(["ok"]))
    response, entries = _post(api_client)
    meta = _lines(response)[0]
    assert meta["type"] == "meta" and set(meta) <= META_KEYS
    [written] = [entry for entry in entries if entry["event"] == "query_log.written"]
    assert set(written) == {"event", "log_level", "query_log_id"}
    _timing(entries)


# --- my own extra checks (same interface, other ways to reach it) --------------------------------------


def test_an_unknown_program_id_is_a_refusal_with_no_timing_line(api_client, monkeypatch):
    _clock(monkeypatch)
    _model(api_client, lambda prompt: iter(["unused"]))
    with capture_logs() as entries:
        response = api_client.post("/chat", json={"query": QUERY, "k": 3, "program_id": "nope-99"})
    assert response.status_code == 404 and response.json()["error_type"] == "not_found"
    assert [entry for entry in entries if entry["event"] == EVENT] == []


def test_the_daily_limit_answer_still_logs_retrieval_and_writes_its_query_log(api_client, monkeypatch):
    _clock(monkeypatch)

    class NoPlaceLeft:
        def acquire(self, user_id: str | None = None) -> bool:
            return False

    _model(api_client, lambda prompt: iter(["unused"]))
    api_client.app.dependency_overrides[get_model_budget] = lambda: NoPlaceLeft()
    response, entries = _post(api_client)
    lines = _lines(response)
    assert lines[1]["error_type"] == "daily_limit" and lines[0]["retrieval_ms"] == 250.0
    assert _timing(entries) == _expected(250.0, None, 250.0, "first_token", "daily_limit")
    assert [entry["event"] for entry in entries if entry["event"].startswith("query_log.")] == ["query_log.written"]


def test_a_type_error_from_the_model_is_an_internal_first_token_failure(api_client, monkeypatch):
    clock = _clock(monkeypatch)

    def stream(prompt):
        clock.now += 0.5
        yield 1234  # not text at all
        yield "unused"

    _model(api_client, stream)
    response, entries = _post(api_client)
    assert [line["type"] for line in _lines(response)] == ["meta", "error", "done"]
    assert _lines(response)[1]["error_type"] == "internal_error"
    assert _timing(entries) == _expected(250.0, None, 750.0, "first_token", "internal_error")


def test_a_long_answer_logs_the_event_exactly_once(api_client, monkeypatch):
    clock = _clock(monkeypatch)

    def stream(prompt):
        for step in range(4):
            clock.now += 0.1
            yield f"part{step}"

    _model(api_client, stream)
    response, entries = _post(api_client)
    lines = _lines(response)
    assert [line["type"] for line in lines] == ["meta", "token", "token", "token", "token", "done"]
    assert _timing(entries) == _expected(250.0, 350.0, 650.0, None, None)
