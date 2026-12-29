"""Exercise the public routes with the N4 fixtures. 中文：用原有合成库和假流测试两个入口。"""

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import structlog
from structlog.testing import capture_logs

from api import program_scope as api_scope
from api.dependencies import get_chat_stream_fn, get_model_budget
from api.program_scope import _NO_PLAN_USED, plan_selection
from api.routes import chat
from config import settings
from llm.gemini_client import GeminiError
from llm.prompts.chat_v4 import _NO_PLAN_NOTE, PROMPT_VERSION, build_prompt
from schemas import program_scope
from tests import test_chat_stage_timing as timing
from tests import test_n4_program_routes as n4

decision_client = n4.decision_client
world = n4.world
CODE = "program_not_recorded"
ZH = "MSAI 的核心课有哪些？"
EN = "What are the core courses for the MS in Cybersecurity?"
PAGE = "本站没有收录 MSAI 的培养方案。本问按你在页面上选的数据科学（DS）项目回答，不代表 MSAI 的要求。\n\n"
SEARCH = "No MS in Cybersecurity plan is available here, so the answer below does not describe its requirements.\n\n"


@pytest.mark.parametrize("payload,lead", [({"query": ZH, "program_id": "ds"}, PAGE), ({"query": EN}, SEARCH)])
def test_chat_first_paragraph(world, payload, lead, monkeypatch):
    n4._plan(world, "one")
    # A fresh logger avoids processors cached by earlier tests.
    # 中文：换用新日志器，避免沿用先前测试缓存的处理链。
    monkeypatch.setattr(api_scope, "log", structlog.get_logger("neu_compass.scope"))
    with capture_logs() as logs:
        meta = n4._post(world, "/chat", payload)
    assert [frame["text"] for frame in world.frames[1:-1]] == [lead, "fixed ", "answer"]
    assert meta["notices"] == [CODE]
    assert len(world.prompts) == 1 and CODE not in world.prompts[0]
    row = next(entry for entry in logs if entry["event"] == "scope.resolved")
    assert row["unlisted_count"] == 1
    assert "MSAI" not in repr(row) and "Cybersecurity" not in repr(row)


# A longer name around one of ours gets the same paragraph as any unlisted program.
# 中文：包着本站名称的别的项目名，跟其他未收录项目一样出提醒段。
@pytest.mark.parametrize("payload,lead", [
    ({"query": "地理信息系统专业第一学期选什么课"},
     "本站没有收录 地理信息系统 的培养方案，下面的回答不代表 地理信息系统 的要求。\n\n"),
    ({"query": "What are the core courses of the Business Analytics program?"},
     "No Business Analytics plan is available here, so the answer below does not describe its requirements.\n\n"),
    ({"query": "地理信息系统专业的核心课有哪些", "program_id": "ds"},
     "本站没有收录 地理信息系统 的培养方案。本问按你在页面上选的数据科学（DS）项目回答，不代表 地理信息系统 的要求。\n\n"),
])
def test_longer_name_paragraph(world, payload, lead):
    n4._plan(world, "one")
    meta = n4._post(world, "/chat", payload)
    assert [frame["text"] for frame in world.frames[1:-1]] == [lead, "fixed ", "answer"]
    assert meta["notices"] == [CODE]


@pytest.mark.parametrize("route", n4.ROUTES)
@pytest.mark.parametrize("page", [None, "ds"])
def test_catalog_hours_keeps_search_notice(world, route, page):
    payload = {"query": "CS 5800 在 MSAI 里算几个学分？", "program_id": page}
    body = n4._post(world, route, payload)
    assert body["notices"] == [CODE] and not body.get("scope")
    if route == "/chat":
        assert world.frames[1]["text"] == "本站没有收录 MSAI 的培养方案，下面的回答不代表 MSAI 的要求。\n\n"


@pytest.mark.parametrize("route", n4.ROUTES)
@pytest.mark.parametrize("query,source", [
    ("MSAI 和 CS Align 的必修课有哪些？", "你在页面上选的"),
    ("Core courses for MSAI and CS Align?", "the program selected on this page,"),
])
def test_verified_cs_path_uses_page(world, route, query, source):
    plan = n4._plan(world, "align", program="cs", pathway="align")
    payload = {"query": query, "program_id": "cs"}
    conflict = n4._post(world, route, payload, 409)
    assert "plan:CS-Align" in [item["id"] for item in conflict["candidates"]]
    body = n4._post(world, route, {**payload, "plan": plan_selection(plan).model_dump()})
    assert body["notices"] == [CODE] and body["plan_context"]["pathway"] == "align"
    if route == "/chat":
        assert source in world.frames[1]["text"]


@pytest.mark.parametrize("route", n4.ROUTES)
def test_cs_shortcut_checks_program_words(world, route):
    plan = n4._plan(world, "align", program="cs", pathway="align")
    payload = {"query": "MS in Computer, CS Align core courses", "program_id": "cs",
               "plan": plan_selection(plan).model_dump()}
    body = n4._post(world, route, payload)
    assert body["plan_context"]["pathway"] == "align"
    assert CODE not in body.get("notices", [])


@pytest.mark.parametrize("route", n4.ROUTES)
def test_schedule_keeps_both_notices(world, route, monkeypatch):
    prompt = Mock(wraps=chat.build_prompt)
    monkeypatch.setattr(chat, "build_prompt", prompt)
    n4._plan(world, "schedule")
    body = n4._post(world, route, {"query": "MSAI 第一学期选什么？", "program_id": "ds"})
    assert body["notices"] == ["program_schedule_unverified", CODE]
    if route == "/chat":
        assert prompt.call_args.kwargs["notices"] == ["program_schedule_unverified"]
        assert "program_schedule_unverified" in world.prompts[0] and CODE not in world.prompts[0]


@pytest.mark.parametrize("route", n4.ROUTES)
def test_search_notice_without_scope(world, route):
    body = n4._post(world, route, {"query": EN})
    assert not body.get("scope") and body.get("notices") == [CODE]
    assert not n4._post(world, route, {"query": "MSAI 有什么特点？"}).get("notices")


@pytest.mark.parametrize("route", n4.ROUTES)
def test_conflict_then_confirmed_target(world, route):
    n4._plan(world, "one")
    payload = {"query": "MSAI 和 MSDS 的核心课有什么区别", "program_id": "cs"}
    conflict = n4._post(world, route, payload, 409)
    assert [item["id"] for item in conflict["candidates"]] == ["program:CS", "program:DS"]
    assert CODE not in repr(conflict) and "本站没有" not in repr(conflict) and not world.prompts
    meta = n4._post(world, route, {**payload, "scope_choices": [{"id": "program:DS"}]})
    assert meta["notices"] == [CODE] and meta["scope"]["program_id"] == "ds"
    if route == "/chat":
        assert world.frames[1]["text"] == PAGE.replace("你在页面上选的", "")


@pytest.mark.parametrize("route", n4.ROUTES)
@pytest.mark.parametrize("suffix,notice", [("", "no_plan_only"), ("，给点参考", "no_plan_reference")])
def test_fixed_answer_takes_precedence(world, route, suffix, notice):
    payload = {"query": "MSAI 和 EECE 必修课" + suffix}
    assert n4._post(world, route, payload)["notices"] == [notice]
    if route == "/chat":
        assert world.frames[1]["text"] == "本站没有 EECE 培养方案。"
        text = "".join(frame["text"] for frame in world.frames[1:-1])
        assert "本站没有收录" not in text and "MSAI" not in text
    assert not world.prompts


def _events(world, *, capture=False):
    response = world.client.post("/chat", json={"query": EN, "allow_feedback_capture": capture})
    assert response.status_code == 200
    return [json.loads(line) for line in response.text.splitlines()]


def test_daily_limit_keeps_only_code(world):
    world.client.app.dependency_overrides[get_model_budget] = lambda: SimpleNamespace(acquire=lambda user_id: False)
    frames = _events(world)
    assert [f["type"] for f in frames] == ["meta", "error", "done"]
    assert frames[0]["notices"] == [CODE] and frames[1]["error_type"] == "daily_limit"
    assert not world.prompts


def test_failure_before_first_model_token(world, monkeypatch):
    def fail(prompt):
        raise GeminiError("synthetic failure", kind="stream_interrupted")

    world.client.app.dependency_overrides[get_chat_stream_fn] = lambda: fail
    # A fresh logger avoids processors cached by earlier tests.
    # 中文：换用新日志器，避免沿用先前测试缓存的处理链。
    monkeypatch.setattr(chat, "log", structlog.get_logger("neu_compass.chat"))
    with capture_logs() as logs:
        frames = _events(world)
    assert [f["type"] for f in frames] == ["meta", "token", "error", "done"]
    assert frames[1]["text"] == SEARCH
    row = next(item for item in logs if item["event"] == "chat.timing")
    assert row["failed_stage"] == "first_token" and row["first_token_ms"] is None
    assert next(item for item in logs if item["event"] == "chat.stream_failed")["tokens_sent"] == 0


def test_partial_model_failure_counts_only_model_tokens(world, monkeypatch):
    clock = timing._clock(monkeypatch)
    monkeypatch.setattr(settings, "answer_feedback_enabled", True)

    def partial(prompt):
        clock.now += 0.5
        yield "one"
        raise GeminiError("synthetic failure", kind="stream_interrupted")

    world.client.app.dependency_overrides[get_chat_stream_fn] = lambda: partial
    # A fresh logger avoids processors cached by earlier tests.
    # 中文：换用新日志器，避免沿用先前测试缓存的处理链。
    monkeypatch.setattr(chat, "log", structlog.get_logger("neu_compass.chat"))
    with capture_logs() as logs:
        frames = _events(world, capture=True)
    assert "feedback" not in frames[-1]
    assert world.conn.execute("SELECT count(*) FROM chat_answers").fetchone()[0] == 0
    assert [f["type"] for f in frames] == ["meta", "token", "token", "error", "done"]
    assert frames[1]["text"] == SEARCH and frames[2]["text"] == "one"
    row = next(item for item in logs if item["event"] == "chat.timing")
    assert row["failed_stage"] == "answer" and row["first_token_ms"] == 750.0
    assert next(item for item in logs if item["event"] == "chat.stream_failed")["tokens_sent"] == 1


@pytest.mark.parametrize("chunks", [(), ("  \n",)])
def test_notice_alone_is_not_a_completed_answer(world, monkeypatch, chunks):
    monkeypatch.setattr(settings, "answer_feedback_enabled", True)
    world.client.app.dependency_overrides[get_chat_stream_fn] = lambda: lambda prompt: iter(chunks)
    n4._post(world, "/chat", {"query": EN, "allow_feedback_capture": True})
    assert world.frames[1]["text"] == SEARCH and "feedback" not in world.frames[-1]
    assert world.conn.execute("SELECT count(*) FROM chat_answers").fetchone()[0] == 0


def test_saved_answer_and_returned_history(world, monkeypatch):
    monkeypatch.setattr(settings, "answer_feedback_enabled", True)
    n4._post(world, "/chat", {"query": EN, "allow_feedback_capture": True})
    answer = "".join(frame["text"] for frame in world.frames[1:-1])
    assert answer == SEARCH + "fixed answer"
    assert "feedback" in world.frames[-1]
    assert world.conn.execute("SELECT answer_text FROM chat_answers").fetchone()[0] == answer
    history = [{"role": "user", "content": EN}, {"role": "assistant", "content": answer}]
    meta = n4._post(world, "/chat", {"query": "And its electives?", "history": history})
    assert CODE not in meta.get("notices", [])
    assert json.dumps(answer)[1:-1] in world.prompts[-1]


def test_original_prompt_digest():
    prompt = build_prompt(ZH, [], program_prefix="DS", program_name="Test DS", retrieval_mode="empty")
    assert PROMPT_VERSION == "4.13"
    assert hashlib.sha256(prompt.encode()).hexdigest() == "161e4ab2deac9b0550dd91377f31ef311bf153308d22918043cdbd489bb492d8"


@pytest.mark.parametrize("payload", [{"query": ZH, "program_id": "ds"}, {"query": EN},
                                     {"query": "MSAI 第一学期选什么？", "program_id": "ds"}])
def test_same_model_input_with_or_without_notice(world, monkeypatch, payload):
    n4._plan(world, "one")
    before = n4._post(world, "/chat", payload)
    assert CODE in before["notices"]
    monkeypatch.setattr(program_scope, "find_unlisted", lambda *_: ())
    after = n4._post(world, "/chat", payload)
    assert CODE not in after.get("notices", [])
    # Without this notice a plain search may get the no-plan note instead, and nothing else.
    # 中文：没有这句时，普通搜课可能换成「没有用到培养方案」那句，别的不许多。
    texts = [frame["text"] for frame in world.frames[1:-1]]
    assert texts[-2:] == ["fixed ", "answer"] and texts[:-2] in ([], [_NO_PLAN_USED["zh"]], [_NO_PLAN_USED["en"]])
    # 4.10: with that note the prompt also gets its section, and nothing else. 中文：4.10 起有那句时提示词多那一节，别的不变。
    assert len(world.prompts) == 2 and world.prompts[1].count(_NO_PLAN_NOTE) == int(bool(texts[:-2]))
    assert world.prompts[0] == world.prompts[1].replace(_NO_PLAN_NOTE, "")
    for key in ("matched_via", "results", "scope", "plan_context"):
        assert before.get(key) == after.get(key)


@pytest.mark.parametrize("route", n4.ROUTES)
def test_unavailable_page_plan_takes_precedence(world, route):
    n4._plan(world, "draft", checked=False)
    payload = {"query": ZH, "program_id": "ds"}
    assert n4._post(world, route, payload)["notices"] == ["program_unavailable"]
    if route == "/chat":
        assert world.frames[1]["text"] == "本站暂时无法核对 DS 的培养方案。"
        text = "".join(frame["text"] for frame in world.frames[1:-1])
        assert "本站没有收录" not in text and "MSAI" not in text
    assert not world.prompts
