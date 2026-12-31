"""Text boundaries for search, chat, the v4 prompt and plan questions.

中文：搜索、对话、v4 提示词和方案问题的文字边界。
"""

import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from api import program_scope
from api.dependencies import get_chat_stream_fn, get_hyde_rescue_fn
from api.models import ChatRequest, SearchRequest
from db.alias_repository import AliasRepository
from db.repository import CourseRepository
from llm.prompts.chat_v4 import build_prompt
from schemas.course import Course
from schemas.program_scope import ScopeDecision, _normalized_query
from tests.conftest import build_test_app


@pytest.fixture
def client(empty_db):
    app = build_test_app(empty_db)
    app.dependency_overrides[get_chat_stream_fn] = lambda: lambda prompt: iter(())
    app.dependency_overrides[get_hyde_rescue_fn] = lambda: None
    with TestClient(app, raise_server_exceptions=False) as session:
        yield session


def assert_invalid(client, route, field, **changes):
    # Send JSON escapes so the client encoder never sees a lone surrogate.
    # 中文：手动转义，避免客户端编码器先拒绝孤立代理字符。
    data = json.dumps({"query": "CS 5800", **changes}, ensure_ascii=True)
    response = client.post(route, content=data, headers={"content-type": "application/json"})
    assert response.status_code == 422
    body = response.json()
    assert set(body) == {"status_code", "error_type", "detail"}
    assert body["status_code"] == 422 and body["error_type"] == "invalid_input"
    assert body["detail"].startswith(f"{field}: ") and len(body["detail"]) < 256


@pytest.mark.parametrize("route", ["/search", "/chat"])
@pytest.mark.parametrize("field,size", [("term", 100_000), ("professor", 60_000), ("delivery_mode", 100_000)])
def test_oversized_filter(client, route, field, size):
    assert_invalid(client, route, field, **{field: "x" * size})


@pytest.mark.parametrize("route", ["/search", "/chat"])
@pytest.mark.parametrize("field", ["query", "program_id", "term", "professor", "delivery_mode"])
def test_invalid_unicode(client, route, field):
    for bad in ("\ud800", "\udfff"):
        assert_invalid(client, route, field, **{field: f"x{bad}y"})


def test_context_item_validation(client):
    for bad in ("x" * 100_000, "\ud800", "\udfff"):
        assert_invalid(client, "/chat", "context_course_ids.1", context_course_ids=["c-cs-5800", bad])


def test_nested_unicode(client):
    assert_invalid(client, "/chat", "history.0.content", history=[{"role": "user", "content": "\ud800"}])
    assert_invalid(client, "/search", "scope_choices.0.id", scope_choices=[{"id": "\udfff"}])


@pytest.mark.parametrize("model", [SearchRequest, ChatRequest])
@pytest.mark.parametrize("field,limit", [("term", 64), ("professor", 128), ("delivery_mode", 32)])
def test_filter_boundaries(model, field, limit):
    # DeliveryMode membership is still checked by the route.
    # 中文：授课方式是否属于枚举仍由路由检查。
    for value in (None, "", "a\0b", "🎓" * limit):
        assert getattr(model(query="x", **{field: value}), field) == value
    with pytest.raises(ValidationError):
        model(query="x", **{field: "x" * (limit + 1)})


def test_context_boundaries():
    ids = ["🎓" * 200] * 10
    assert ChatRequest(query="x", context_course_ids=ids).context_course_ids == ids
    with pytest.raises(ValidationError):
        ChatRequest(query="x", context_course_ids=["x" * 201])
    with pytest.raises(ValidationError):
        ChatRequest(query="x", context_course_ids=ids + ["x"])


def test_full_history_of_controls_does_not_expand_in_json():
    history = [{"role": "user", "content": "\x01" * 4000}] * 12
    assert build_prompt("CS 5800", [], history) == build_prompt("CS 5800", [])
    assert history[0]["content"] == "\x01" * 4000


def test_only_tab_and_lf_survive_c0_filtering():
    controls = "".join(map(chr, range(32)))
    for role in ("user", "assistant"):
        history = [{"role": role, "content": f"前{controls}后"}]
        prompt = build_prompt(f"X{controls}Y", [], history)
        speaker = "Student" if role == "user" else "Advisor"
        assert json.dumps(f"{speaker}: 前\t\n后", ensure_ascii=False) in prompt
        assert json.dumps("X\t\nY") in prompt


def test_language_uses_the_same_text_as_the_prompt():
    history = [{"role": "user", "content": "Is it hard?"}]
    assert build_prompt("C\x01S 5800", [], history) == build_prompt("CS 5800", [], history)
    broken = [{"role": "user", "content": "C\x01S 5800"}]
    clean = [{"role": "user", "content": "CS 5800"}]
    assert build_prompt("CS 5800", [], broken) == build_prompt("CS 5800", [], clean)


@pytest.mark.parametrize("query,expected", [
    pytest.param("is" + "\n" * 450 + "x", None, id="newlines"),
    pytest.param("\ufdfa" * 60 + ". Is CS 5800 required?", None, id="expanded"),
    pytest.param("已修 DS 5220。ＣＳ－５８００ 是否必修？", ("CS 5800",), id="subject"),
    pytest.param("Is  CS  5800\t required?", ("CS 5800",), id="spaces"),
])
def test_required_subject_sees_normalized_text(query, expected, monkeypatch, empty_db):
    # The hyphen in CS-5800 belongs to a department in this catalog.
    # 中文：让 CS 出现在目录里，CS-5800 的横线才是院系和课号的分隔符。
    CourseRepository(empty_db).insert(Course(
        course_id="cs-5100", primary_code="CS 5100", primary_name="Foundations",
    ))
    # Check the regex input directly instead of relying on a wall-clock threshold.
    # 中文：直接检查正则收到的文字，避免用耗时阈值判断。
    pattern = Mock(wraps=program_scope._REQUIRED_SUBJECT)
    monkeypatch.setattr(program_scope, "_REQUIRED_SUBJECT", pattern)
    decision = ScopeDecision("plan", intent="requirements")
    codes = program_scope._requested_codes(query, decision, AliasRepository(empty_db), empty_db)
    pattern.search.assert_called_once_with(_normalized_query(query))
    assert codes == expected
