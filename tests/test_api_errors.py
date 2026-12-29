"""Tests for api.exceptions — structured error response + global handlers.

PLAN v2.3 Week 8 §3.7 follow-up. Verifies:
  1. HTTPException raised by routes gets the new {detail, error_type,
     status_code} shape (backward-compat: detail field preserved).
  2. Domain exceptions (OAuthError / CourseNotFound / GeminiError) get
     mapped to the right status code + error_type, even if raised deep
     in the call stack without a per-route try/except.
  3. Truly unhandled exceptions become structured 500 (not FastAPI default
     `{"detail": "Internal Server Error"}`) and don't leak the exception
     message to the client.

Uses a throwaway FastAPI app — keeps the tests isolated from project
routers / fixtures / DB / auth / model state.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, field_validator

from structlog.testing import capture_logs

from api.dependencies import get_chat_stream_fn
from api.exceptions import ChatConflict, register_exception_handlers
from api.google_oauth import OAuthError
from api.session_tokens import issue_session_token
from config import settings
from db.repository import CourseNotFound
from llm.gemini_client import GeminiError


@pytest.fixture
def app() -> FastAPI:
    """Tiny app with handlers + one route per exception type."""
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/raise-http-422")
    def _r422() -> None:
        raise HTTPException(status_code=422, detail="bad input")

    @app.get("/raise-http-503")
    def _r503() -> None:
        raise HTTPException(status_code=503, detail="warming")

    @app.get("/raise-http-404")
    def _r404() -> None:
        raise HTTPException(status_code=404, detail="missing")

    @app.get("/raise-http-409")
    def _r409() -> None:
        raise HTTPException(status_code=409, detail="duplicate")

    @app.get("/raise-chat-conflict")
    def _chat_conflict() -> None:
        raise ChatConflict("plan_stale", "所选方案的范围或内容版本已变化")

    @app.get("/raise-oauth")
    def _oauth() -> None:
        raise OAuthError("invalid grant")

    @app.get("/raise-not-found")
    def _nf() -> None:
        raise CourseNotFound("neu-cs-9999")

    @app.get("/raise-gemini")
    def _gem() -> None:
        raise GeminiError("rate limit exceeded")

    @app.get("/raise-unhandled")
    def _bad() -> None:
        raise RuntimeError("internal state corrupted")

    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    # raise_server_exceptions=False so the unhandled-exception handler can
    # return a 500 response instead of the test client re-raising.
    return TestClient(app, raise_server_exceptions=False)


# === HTTPException → structured shape ===


def test_http_exception_422_has_invalid_input_type(client: TestClient) -> None:
    r = client.get("/raise-http-422")
    assert r.status_code == 422
    body = r.json()
    assert body["detail"] == "bad input"
    assert body["error_type"] == "invalid_input"
    assert body["status_code"] == 422


def test_http_exception_503_has_service_unavailable_type(
    client: TestClient,
) -> None:
    r = client.get("/raise-http-503")
    assert r.status_code == 503
    assert r.json()["error_type"] == "service_unavailable"


def test_http_exception_404_has_not_found_type(client: TestClient) -> None:
    r = client.get("/raise-http-404")
    assert r.status_code == 404
    assert r.json()["error_type"] == "not_found"


def test_a_chat_conflict_carries_its_reason_next_to_the_unchanged_detail(client: TestClient) -> None:
    # R3e: /chat's 409s name their reason for the web front end; other 409s stay as they were.
    # 中文：/chat 的 409 给新前端带上原因；别的 409 照旧。
    assert client.get("/raise-chat-conflict").json() == {
        "detail": "所选方案的范围或内容版本已变化", "error_type": "conflict", "status_code": 409, "reason": "plan_stale"}
    plain = client.get("/raise-http-409")
    assert plain.status_code == 409 and plain.json() == {"detail": "duplicate", "error_type": "conflict",
                                                          "status_code": 409}


def test_a_chat_conflict_takes_only_its_seven_reasons() -> None:
    for reason in ChatConflict.REASONS:
        assert ChatConflict(reason, "x").reason == reason
    with pytest.raises(ValueError):
        ChatConflict("stale", "x")  # The draft check's spelling, without the prefix. 中文：草案核对那种不带前缀的写法。


# === Domain exceptions → handler-mapped types ===


def test_oauth_error_maps_to_401_unauthorized(client: TestClient) -> None:
    r = client.get("/raise-oauth")
    assert r.status_code == 401
    # R2b: the stable reason rides along with the fixed detail. 中文：固定 detail 之外带上稳定的原因。
    assert r.json() == {"detail": OAuthError.MESSAGES["claims_invalid"], "error_type": "unauthorized",
                        "status_code": 401, "reason": "claims_invalid"}


def test_course_not_found_maps_to_404(client: TestClient) -> None:
    r = client.get("/raise-not-found")
    assert r.status_code == 404
    body = r.json()
    assert body["error_type"] == "not_found"
    assert body["detail"] == "Course not found"


def test_gemini_error_maps_to_502_upstream(client: TestClient) -> None:
    with capture_logs() as entries:
        r = client.get("/raise-gemini")
    assert r.status_code == 502
    body = r.json()
    assert body["error_type"] == "upstream_error"
    # Fixed text: a GeminiError message can carry upstream URLs or bodies; the log keeps safe facts.
    assert body["detail"] == "LLM upstream failure. Retry later; the API log has the details by x-request-id."
    assert [entry for entry in entries if entry["event"] == "gemini_error"] == [{
        "event": "gemini_error", "log_level": "warning", "path": "/raise-gemini", "method": "GET",
        "exc_type": "GeminiError", "error_kind": "error",
    }]
    assert "rate limit" not in r.text and "rate limit" not in repr(entries)


# === Unhandled fallback ===


def test_unhandled_exception_maps_to_500(client: TestClient) -> None:
    r = client.get("/raise-unhandled")
    assert r.status_code == 500
    body = r.json()
    assert body["error_type"] == "internal_error"


def test_unhandled_exception_does_not_leak_internal_detail(
    client: TestClient,
) -> None:
    """Defense against leaking exception type / message / file paths to
    clients. The detail must be a fixed generic string — server logs are
    where the real diagnostic lives, correlated by x-request-id."""
    r = client.get("/raise-unhandled")
    body = r.json()
    assert "RuntimeError" not in body["detail"]
    assert "internal state corrupted" not in body["detail"]
    assert "Internal server error" in body["detail"]


# === Cross-cutting invariants ===


def test_response_always_includes_status_code_field(client: TestClient) -> None:
    """Every error response includes status_code for client convenience."""
    paths = [
        "/raise-http-422",
        "/raise-http-503",
        "/raise-oauth",
        "/raise-not-found",
        "/raise-gemini",
        "/raise-unhandled",
    ]
    for path in paths:
        r = client.get(path)
        assert r.json()["status_code"] == r.status_code, path


def test_detail_field_preserved_for_backward_compat(client: TestClient) -> None:
    """Existing clients reading response['detail'] (32+ tests across the
    project) still work — `detail` field is always present + a string."""
    paths = [
        "/raise-http-422",
        "/raise-oauth",
        "/raise-not-found",
        "/raise-gemini",
        "/raise-unhandled",
    ]
    for path in paths:
        r = client.get(path)
        body = r.json()
        assert "detail" in body, path
        assert isinstance(body["detail"], str), path
        assert len(body["detail"]) > 0, path


def test_error_type_is_in_taxonomy(client: TestClient) -> None:
    """error_type values come from a documented closed-ish set. Clients
    can rely on string equality for dispatch."""
    expected = {
        "invalid_input", "not_found", "unauthorized", "forbidden",
        "conflict", "service_unavailable", "upstream_error",
        "client_error", "server_error", "internal_error",
    }
    paths = [
        "/raise-http-422",
        "/raise-http-503",
        "/raise-http-404",
        "/raise-oauth",
        "/raise-not-found",
        "/raise-gemini",
        "/raise-unhandled",
    ]
    for path in paths:
        r = client.get(path)
        et = r.json()["error_type"]
        assert et in expected, f"{path}: unknown error_type {et!r}"


# === 2026-06 review sweep: validation 422s, starlette 404/405, request-id ===


def test_body_validation_422_uses_error_contract(api_client) -> None:
    """RequestValidationError previously bypassed the handlers entirely —
    detail came back as a LIST of pydantic error dicts. Exercised against
    the REAL app (/search with extra='forbid') so the wiring is tested."""
    r = api_client.post("/search", json={"query": "ml", "rogue": 1})
    assert r.status_code == 422
    body = r.json()
    assert body["error_type"] == "invalid_input"
    assert body["status_code"] == 422
    assert isinstance(body["detail"], str)  # flattened, not a list
    assert "rogue" in body["detail"]


@pytest.mark.parametrize("path", ["/search", "/chat"])
@pytest.mark.parametrize("content,media", [
    (None, None), (b"[]", "application/json"), (b'{"query":', "application/json"),
    (b'{"query":"CS 5800"}', "text/plain"), (b'{"query":"CS 5800"}', None),
])
def test_invalid_question_bodies_return_a_public_error(api_client, path, content, media):
    api_client.app.dependency_overrides[get_chat_stream_fn] = lambda: lambda _: iter(["ok"])
    headers = {"Content-Type": media} if media else {}
    response = api_client.post(path, content=content, headers=headers)
    assert response.status_code == 422
    body = response.json()
    assert set(body) == {"detail", "error_type", "status_code"}
    assert body["error_type"] == "invalid_input" and body["status_code"] == 422
    assert isinstance(body["detail"], str) and body["detail"]
    assert not any(s in response.text for s in ("CS 5800", "Traceback", "JSONDecodeError"))


@pytest.mark.parametrize("path", ["/search", "/chat"])
def test_only_well_formed_scope_choices_reach_the_program_lookup(api_client, path):
    choice = {"id": "x" * 180}
    body = {"query": "CS 5800", "program_id": "p" * 64, "scope_choices": [choice] * 64}
    assert api_client.post(path, json=body).status_code == 404
    for change in (
        {"program_id": "p" * 65}, {"scope_choices": [choice] * 65},
        {"scope_choices": [{"id": ""}]}, {"scope_choices": [{"id": "x" * 181}]},
    ):
        response = api_client.post(path, json={**body, **change})
        assert response.status_code == 422 and response.json()["error_type"] == "invalid_input"


@pytest.mark.parametrize("path", ["/search", "/chat"])
def test_nested_scope_errors_name_the_field_and_keep_the_value_private(api_client, path):
    private = "/private/example.py SELECT code FROM courses Traceback"
    body = {"query": "CS 5800", "scope_choices": [{"id": "x", "plan": {"campus": private}}]}
    response = api_client.post(path, json=body)
    assert response.status_code == 422 and response.json()["error_type"] == "invalid_input"
    assert "scope_choices.0.plan.campus" in response.json()["detail"]
    for part in ("/private/", "SELECT", "Traceback", "ValidationError", "pydantic"):
        assert part not in response.text


def test_router_404_unknown_path_uses_error_contract(
    client: TestClient,
) -> None:
    """Router-level 404 raises STARLETTE's HTTPException — the handler
    registration must cover it, not just the FastAPI subclass."""
    r = client.get("/no-such-route-anywhere")
    assert r.status_code == 404
    body = r.json()
    assert body["error_type"] == "not_found"
    assert body["status_code"] == 404


def test_405_wrong_method_uses_error_contract(client: TestClient) -> None:
    r = client.post("/raise-http-404")  # GET-only route
    assert r.status_code == 405
    assert r.json()["error_type"] == "client_error"


def test_500_carries_request_id_header_when_bound(client: TestClient) -> None:
    """The 500 body says 'correlate by x-request-id' — the header must
    actually be present when the middleware bound one."""
    import structlog

    structlog.contextvars.bind_contextvars(request_id="rid-test-123")
    try:
        r = client.get("/raise-unhandled")
    finally:
        structlog.contextvars.clear_contextvars()
    assert r.status_code == 500
    assert r.headers.get("x-request-id") == "rid-test-123"


def test_a_body_full_of_errors_gets_a_short_answer(api_client) -> None:
    """Every unknown field is one error: the answer names the first few and counts the rest.
    中文：每个多余的字段算一个错：只列头几个，其余报个数。"""
    r = api_client.post("/search", json={"query": "CS 5800", **{f"extra_{i}": 0 for i in range(3_000)}})
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert len(detail) < 1_000
    assert detail.startswith("extra_0: ") and detail.endswith("; 2990 more")
    assert "extra_9: " in detail and "extra_10: " not in detail


@pytest.mark.parametrize("wrong, tail", [(10, None), (11, "1 more")])
def test_the_rest_is_counted_only_when_there_is_one(api_client, wrong, tail) -> None:
    r = api_client.post("/search", json={"query": "CS 5800", **{f"extra_{i}": 0 for i in range(wrong)}})
    parts = r.json()["detail"].split("; ")
    assert [part.split(":")[0] for part in parts[:10]] == [f"extra_{i}" for i in range(10)]
    assert parts[10:] == ([tail] if tail else [])


def test_all_of_a_forms_wrong_fields_are_still_named(api_client, monkeypatch) -> None:
    """The Co-op form marks its fields from this text; it has nine. 中文：投稿表单照这段话标出填错的栏，一共九栏。"""
    fields = ("company", "role", "coop_term", "industry", "duration_months", "related_courses",
              "interview_summary", "technical_questions", "salary_range_usd")
    monkeypatch.setattr(settings, "session_secret", "synthetic")  # The session is checked first. 中文：先看登录。
    signed_in = {"Authorization": "Bearer " + issue_session_token("u", "u@husky.neu.edu")}
    r = api_client.post("/coop", json={field: {"not": "text"} for field in fields}, headers=signed_in)
    assert r.status_code == 422
    assert [part.split(":")[0] for part in r.json()["detail"].split("; ")] == list(fields)


class _Named(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def refuse(cls, value: str) -> str:
        raise ValueError(f"unknown name {value}")


def test_one_long_message_is_cut() -> None:
    app = FastAPI()
    register_exception_handlers(app)

    @app.post("/names")
    def names(body: _Named) -> None: ...

    r = TestClient(app).post("/names", json={"name": "x" * 50_000})
    assert r.status_code == 422
    assert r.json()["detail"] == "name: " + ("Value error, unknown name " + "x" * 200)[:200]
