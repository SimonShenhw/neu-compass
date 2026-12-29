"""Tests for llm.gemini_client — uses fake client objects, no SDK / API calls.

Migrated to google.genai SDK shape per PLAN v2.3 §3.5: the SDK now exposes
client.models.generate_content / generate_content_stream (instead of
GenerativeModel.generate_content), so the fake mirrors that surface.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel

from llm.gemini_client import (
    GeminiError,
    error_log_fields,
    generate_structured,
    generate_text,
    generate_text_stream,
)


class _FakeResponse:
    def __init__(self, text: str = "", *, candidates: list | None = None):
        self.text = text
        self.candidates = candidates or []


class _FakeModels:
    """Replays a single response, raises on Exception, or yields stream chunks.

    `response` may be:
      - a _FakeResponse (one-shot generate_content)
      - an Exception (raised on call)
      - an iterable (used as stream chunks for generate_content_stream)
    """

    def __init__(self, response: Any):
        self._response = response
        self.calls: list[dict[str, Any]] = []

    def generate_content(
        self,
        *,
        model: str,
        contents: Any,
        config: Any | None = None,
    ) -> Any:
        self.calls.append({"model": model, "contents": contents, "config": config})
        if isinstance(self._response, Exception):
            raise self._response
        return self._response

    def generate_content_stream(
        self,
        *,
        model: str,
        contents: Any,
        config: Any | None = None,
    ) -> Any:
        self.calls.append({"model": model, "contents": contents, "config": config})
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


class _FakeClient:
    def __init__(self, response: Any):
        self.models = _FakeModels(response)


class _Sample(BaseModel):
    name: str
    count: int


# === generate_structured ===

def test_generate_structured_validates_against_schema() -> None:
    fake = _FakeClient(_FakeResponse(text='{"name": "foo", "count": 3}'))
    result = generate_structured("dummy prompt", schema=_Sample, client=fake)
    assert isinstance(result, _Sample)
    assert result.name == "foo"
    assert result.count == 3


def test_generate_structured_passes_stripped_schema_dict() -> None:
    """Schema goes through pydantic_to_gemini_schema → dict.
    Going through a Pydantic class directly trips a SDK-internal bug where it
    emits `additional_properties` (snake_case) at the protobuf layer and
    Gemini's API rejects it with INVALID_ARGUMENT. The dict path bypasses
    that re-serialization (cf. live smoke during Week 8 §3.5 migration)."""
    fake = _FakeClient(_FakeResponse(text='{"name": "x", "count": 1}'))
    generate_structured("p", schema=_Sample, client=fake, temperature=0.5)
    call = fake.models.calls[0]
    assert call["model"] == "gemini-3.5-flash-lite"
    assert call["contents"] == "p"
    config = call["config"]
    assert config.response_mime_type == "application/json"
    assert config.temperature == 0.5
    # response_schema is a stripped dict, not the Pydantic class
    schema = config.response_schema
    assert isinstance(schema, dict)
    assert schema["type"] == "object"
    assert set(schema["properties"].keys()) == {"name", "count"}


def test_generate_structured_invalid_json_raises_gemini_error() -> None:
    fake = _FakeClient(_FakeResponse(text="not json at all"))
    with pytest.raises(GeminiError, match="schema validation"):
        generate_structured("p", schema=_Sample, client=fake)


def test_generate_structured_schema_mismatch_raises() -> None:
    fake = _FakeClient(_FakeResponse(text='{"wrong_field": 1}'))
    with pytest.raises(GeminiError, match="schema validation"):
        generate_structured("p", schema=_Sample, client=fake)


def test_generate_structured_api_error_wrapped() -> None:
    fake = _FakeClient(RuntimeError("simulated quota error"))
    with pytest.raises(GeminiError, match="Gemini API call failed"):
        generate_structured("p", schema=_Sample, client=fake)


def test_generate_structured_handles_candidates_path() -> None:
    """When response.text is empty but candidates[].content.parts[].text has it."""
    candidate = MagicMock()
    candidate.content.parts = [MagicMock(text='{"name": "via_candidates", "count": 7}')]
    fake = _FakeClient(_FakeResponse(text="", candidates=[candidate]))

    result = generate_structured("p", schema=_Sample, client=fake)
    assert result.name == "via_candidates"


def test_generate_structured_empty_response_raises() -> None:
    """No text at all — likely safety block; should raise loud GeminiError."""
    fake = _FakeClient(_FakeResponse(text="", candidates=[]))
    with pytest.raises(GeminiError, match="no text content"):
        generate_structured("p", schema=_Sample, client=fake)


# === generate_text ===

def test_generate_text_returns_text() -> None:
    fake = _FakeClient(_FakeResponse(text="hello world"))
    assert generate_text("p", client=fake) == "hello world"


def test_generate_text_uses_default_temperature() -> None:
    fake = _FakeClient(_FakeResponse(text="x"))
    generate_text("p", client=fake, temperature=0.9)
    call = fake.models.calls[0]
    config = call["config"]
    assert config.temperature == 0.9
    # No JSON schema config in text mode
    assert config.response_mime_type is None
    assert config.response_schema is None


def test_generate_text_api_error_wrapped() -> None:
    fake = _FakeClient(ConnectionError("network down"))
    with pytest.raises(GeminiError, match="Gemini API call failed"):
        generate_text("p", client=fake)


# === generate_text_stream ===

def test_generate_text_stream_yields_chunks() -> None:
    """SDK yields chunks each with .text; wrapper passes them through, a blank or a line break on its own too.
    中文：每段原样往外给，单独一个空格或换行也算。"""
    texts = ["hello", " ", "world", "\n\n", "bye"]
    fake = _FakeClient([_FakeResponse(text=text) for text in texts])
    assert list(generate_text_stream("p", client=fake)) == texts


def test_a_short_answer_budget_still_sends_the_last_courses_evidence(monkeypatch) -> None:
    monkeypatch.setattr("llm.gemini_client._build_config", lambda **options: options)
    prompt = "CS 5800\n" + "课程资料\n" * 4000 + "DS 5220\nPrerequisite: CS 5800"
    fake = _FakeClient([_FakeResponse(text="CS 5800")])
    assert list(generate_text_stream(prompt, client=fake, max_output_tokens=64)) == ["CS 5800"]
    assert fake.models.calls[0]["contents"] == prompt


def test_generate_text_stream_empty_raises() -> None:
    """If no chunk has text (safety block) we raise rather than silently
    returning an empty string."""
    fake = _FakeClient([_FakeResponse(text="")])
    with pytest.raises(GeminiError, match="no text chunks"):
        list(generate_text_stream("p", client=fake))


def test_whitespace_is_sent_without_reading_ahead_even_before_the_first_word() -> None:
    texts = ["\n", " \t", "  first", "\n\n", "second ", "\n"]
    read = []

    def chunks():
        for text in texts:
            read.append(text)
            yield _FakeResponse(text)

    stream = generate_text_stream("p", client=_FakeClient(chunks()))
    for i, text in enumerate(texts):
        assert next(stream) == text
        assert read == texts[:i + 1]
    assert list(stream) == []


def test_safety_before_any_text_still_means_no_answer() -> None:
    blocked = SimpleNamespace(finish_reason="SAFETY", finish_message="private explanation")
    fake = _FakeClient([_FakeResponse(candidates=[blocked])])
    with pytest.raises(GeminiError) as info:
        list(generate_text_stream("p", client=fake))
    assert info.value.kind == "empty_stream"
    assert error_log_fields(info.value)["finish_reason"] == "SAFETY"
    assert "private" not in str(error_log_fields(info.value))


@pytest.mark.parametrize("first", [
    SimpleNamespace(), SimpleNamespace(finish_reason="UNKNOWN_REASON"),
    SimpleNamespace(finish_reason="STOP"),
])
def test_only_a_recognized_reason_for_the_returned_candidate_counts(first) -> None:
    other = SimpleNamespace(finish_reason="SAFETY")
    fake = _FakeClient([_FakeResponse("answer", candidates=[first, other])])
    assert list(generate_text_stream("p", client=fake)) == ["answer"]


@pytest.mark.parametrize(("tail", "expected"), [
    pytest.param(" more", ["answer", " more"], id="text"),
    pytest.param("", ["answer"], id="empty-candidate"),
])
def test_candidate_without_a_reason_preserves_stop(tail: str, expected: list[str]) -> None:
    fake = _FakeClient([
        _FakeResponse("answer", candidates=[SimpleNamespace(finish_reason="STOP")]),
        _FakeResponse(tail, candidates=[SimpleNamespace(finish_reason=None)]),
    ])
    assert list(generate_text_stream("p", client=fake)) == expected


def test_max_tokens_after_stop_marks_the_answer_incomplete() -> None:
    fake = _FakeClient([
        _FakeResponse("partial", candidates=[SimpleNamespace(finish_reason="STOP")]),
        _FakeResponse(candidates=[SimpleNamespace(finish_reason="MAX_TOKENS")]),
    ])
    stream = generate_text_stream("p", client=fake)
    assert next(stream) == "partial"
    with pytest.raises(GeminiError) as info:
        next(stream)
    assert info.value.kind == "incomplete_stream"
    assert error_log_fields(info.value)["finish_reason"] == "MAX_TOKENS"


def test_generate_text_stream_init_error_wrapped() -> None:
    fake = _FakeClient(RuntimeError("api unavailable"))
    with pytest.raises(GeminiError, match="stream init failed"):
        list(generate_text_stream("p", client=fake))


def _interrupted_stream() -> Any:
    yield _FakeResponse(text="partial ")
    raise RuntimeError("connection reset")


def _failing_before_text() -> Any:
    """The real SDK sends the request on the first iteration, so its errors come from next()."""
    raise RuntimeError("upstream status 429")
    yield  # pragma: no cover - makes this a generator


def _textless_then_failing() -> Any:
    yield _FakeResponse(text="")
    raise RuntimeError("connection reset")


def test_generate_text_stream_interruption_keeps_the_earlier_chunks() -> None:
    received: list[str] = []
    with pytest.raises(GeminiError, match="stream interrupted") as info:
        for chunk in generate_text_stream("p", client=_FakeClient(_interrupted_stream())):
            received.append(chunk)
    assert received == ["partial "]
    assert info.value.kind == "stream_interrupted"


class _Unreadable:
    """Every attribute but the text fails. 中文：除了文字，读哪个属性都会出错。"""

    text = "hi"

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError("synthetic")


def _chunk(text: str = "hi", version: Any = None, thinking: Any = None) -> Any:
    return SimpleNamespace(text=text, model_version=version,
                           usage_metadata=SimpleNamespace(thoughts_token_count=thinking))


@pytest.mark.parametrize(("chunks", "expected"), [
    ([_chunk(version="gemini-3.8-flash", thinking=12)], {"model_version": "gemini-3.8-flash", "thinking_tokens": 12}),
    # Counted so far: the last one stands, on a chunk without text too. 中文：累计的，以最后一块为准，没有文字的块也算。
    ([_chunk(version="m-1", thinking=5), _chunk(), _chunk("", "m-1", 90)],
     {"model_version": "m-1", "thinking_tokens": 90}),
    ([_chunk(version="m-1")], {"model_version": "m-1"}), ([_chunk(thinking=0)], {"thinking_tokens": 0}),
    ([_chunk()], {}), ([_FakeResponse(text="hi")], {}), ([_Unreadable()], {}), ([MagicMock(text="hi")], {}),
    # Nothing but a version name or a count. 中文：不是型号、不是个数的都不收。
    ([_chunk(version="Which course is easy?", thinking="12")], {}), ([_chunk(version="x" * 101, thinking=True)], {}),
    ([_chunk(version="student@example.edu")], {}),
])
def test_the_stream_tells_which_model_wrote_it_and_never_fails_for_it(chunks: list, expected: dict) -> None:
    stream = generate_text_stream("p", client=_FakeClient(chunks))
    assert stream.log_fields == {}
    assert "".join(stream) in ("hi", "hihi") and stream.log_fields == expected


def test_a_cut_stream_still_tells_the_model_and_a_closed_one_closes_geminis() -> None:
    closed = []

    def chunks() -> Any:
        try:
            yield _chunk(version="m-1")
            raise RuntimeError("connection reset")
        finally:
            closed.append(True)

    stream = generate_text_stream("p", client=_FakeClient(chunks()))
    with pytest.raises(GeminiError, match="stream interrupted"):
        list(stream)
    assert stream.log_fields == {"model_version": "m-1"} and closed == [True]
    upstream = chunks()
    stream = generate_text_stream("p", client=_FakeClient(upstream))
    assert next(stream) == "hi"
    stream.close()
    # At once, though someone still holds Gemini's. 中文：当场就关，不等别处放手。
    assert closed == [True, True] and list(stream) == [] and list(upstream) == []


def test_a_stream_that_will_not_close_spoils_no_answer() -> None:
    class Stubborn(list):
        def close(self) -> None:
            raise RuntimeError("already closed")

    assert "".join(generate_text_stream("p", client=_FakeClient(Stubborn([_chunk(), _chunk()])))) == "hihi"
    with pytest.raises(GeminiError, match="no text chunks"):
        list(generate_text_stream("p", client=_FakeClient(Stubborn())))


# === error kinds and log-safe fields ===

def _structured(client: Any) -> Any:
    return generate_structured("p", schema=_Sample, client=client)


def _text(client: Any) -> Any:
    return generate_text("p", client=client)


def _stream(client: Any) -> Any:
    return list(generate_text_stream("p", client=client))


@pytest.mark.parametrize(("call", "response", "kind"), [
    (_structured, RuntimeError("x"), "call_failed"),
    (_structured, _FakeResponse(text="not json"), "invalid_response"),
    (_structured, _FakeResponse(text='{"wrong_field": 1}'), "invalid_response"),
    (_structured, _FakeResponse(text=""), "empty_response"),
    (_text, ConnectionError("x"), "call_failed"),
    (_text, _FakeResponse(text=""), "empty_response"),
    (_stream, RuntimeError("x"), "stream_init_failed"),
    (_stream, _failing_before_text(), "stream_init_failed"),  # Before any text, as with the real SDK.
    (_stream, _textless_then_failing(), "stream_init_failed"),
    (_stream, [_FakeResponse(text="")], "empty_stream"),
    (_stream, _interrupted_stream(), "stream_interrupted"),
])
def test_each_failure_names_its_kind(call: Any, response: Any, kind: str) -> None:
    with pytest.raises(GeminiError) as info:
        call(_FakeClient(response))
    assert info.value.kind == kind


UPSTREAM_TEXT = "POST https://upstream.example/v1/models?key=placeholder-credential-123 body=request-body-sample"


class _StatusError(RuntimeError):
    def __init__(self, message: str, code: Any) -> None:
        super().__init__(message)
        self.code = code


class _Response:
    status_code = 503


class _ResponseError(RuntimeError):
    response = _Response()


def _wrapped(cause: BaseException) -> GeminiError:
    error = GeminiError(f"Gemini API call failed: {type(cause).__name__}: {cause}", kind="call_failed")
    error.__cause__ = cause
    return error


def test_error_log_fields_keep_types_kind_and_status_never_the_message() -> None:
    fields = error_log_fields(_wrapped(_StatusError(UPSTREAM_TEXT, 429)))
    assert fields == {"exc_type": "GeminiError", "error_kind": "call_failed",
                      "cause_type": "_StatusError", "upstream_status": 429}


@pytest.mark.parametrize(("status", "logged"), [
    ("RESOURCE_EXHAUSTED", "RESOURCE_EXHAUSTED"),
    ("Bad Gateway", None),  # google.genai's fallback for a body that is not JSON: a reason phrase.
    ("A" * 41, None),
    (429, None),
])
def test_error_log_fields_keep_only_a_status_name(status: Any, logged: str | None) -> None:
    cause = _StatusError(UPSTREAM_TEXT, 429)
    cause.status = status  # type: ignore[attr-defined]
    assert error_log_fields(_wrapped(cause)).get("upstream_reason") == logged


class _BrokenProperty(RuntimeError):
    @property
    def code(self) -> int:
        raise RuntimeError("property failed")


class _NoInitError(GeminiError):
    def __init__(self, message: str) -> None:  # Skips GeminiError.__init__, so no .kind.
        Exception.__init__(self, message)


def test_error_log_fields_never_raise() -> None:
    """It runs inside except blocks: a second error there would cut the chat stream off."""
    assert error_log_fields(_wrapped(_BrokenProperty(UPSTREAM_TEXT))) == {
        "exc_type": "GeminiError", "error_kind": "call_failed", "cause_type": "_BrokenProperty"}
    assert error_log_fields(_NoInitError(UPSTREAM_TEXT)) == {"exc_type": "_NoInitError", "error_kind": "error"}
    # A kind that is not text (callers compare it against string sets) is reported as the default.
    assert error_log_fields(GeminiError(UPSTREAM_TEXT, kind=5))["error_kind"] == "error"  # type: ignore[arg-type]


def test_error_log_fields_read_the_status_of_an_httpx_style_response() -> None:
    assert error_log_fields(_wrapped(_ResponseError(UPSTREAM_TEXT)))["upstream_status"] == 503


@pytest.mark.parametrize("code", [True, "429", None, 4.29])
def test_error_log_fields_skip_a_status_that_is_not_an_integer(code: Any) -> None:
    fields = error_log_fields(_wrapped(_StatusError(UPSTREAM_TEXT, code)))
    assert "upstream_status" not in fields and fields["cause_type"] == "_StatusError"


def test_error_log_fields_look_past_a_boolean_code_and_skip_a_boolean_status() -> None:
    cause = _StatusError(UPSTREAM_TEXT, True)
    cause.response = _Response()  # type: ignore[attr-defined]  # status_code 503
    assert error_log_fields(_wrapped(cause))["upstream_status"] == 503
    other = _StatusError(UPSTREAM_TEXT, None)
    other.response = type("_BoolResponse", (), {"status_code": True})()  # type: ignore[attr-defined]
    assert "upstream_status" not in error_log_fields(_wrapped(other))


def test_error_log_fields_of_other_errors() -> None:
    assert error_log_fields(RuntimeError(UPSTREAM_TEXT)) == {"exc_type": "RuntimeError"}
    assert error_log_fields(GeminiError(UPSTREAM_TEXT)) == {"exc_type": "GeminiError", "error_kind": "error"}


# === lazy SDK import ===

def test_module_imports_without_api_key() -> None:
    """Importing llm.gemini_client should not require GEMINI_API_KEY in env.
    The fact that we got here in test_gemini_client.py imports proves it.
    """
    import llm.gemini_client  # noqa: F401


def test_the_sdk_gets_distinct_answer_and_rescue_timeouts_in_milliseconds(monkeypatch):
    from google import genai  # noqa: PLC0415

    from llm import gemini_client  # noqa: PLC0415

    class Reply(_FakeResponse):
        def __iter__(self):
            yield self

    def client(*, api_key, http_options):
        return _FakeClient(Reply(text=str(http_options.timeout)))

    monkeypatch.setattr(genai, "Client", client)
    build = gemini_client._build_client_with_timeout
    build.cache_clear()
    try:
        assert list(generate_text_stream("p")) == ["120000"]
        assert generate_text("q", timeout_ms=12_000) == "12000"
    finally:
        build.cache_clear()
