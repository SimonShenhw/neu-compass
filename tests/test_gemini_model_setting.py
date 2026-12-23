"""Which Gemini model a call uses, and how much the answer's model thinks first, are settings, not fixed names.

generate_text_stream writes the chat answers: it asks for `Settings.gemini_answer_model` (GEMINI_ANSWER_MODEL) and sends
`Settings.gemini_answer_thinking` (GEMINI_ANSWER_THINKING) with every call. generate_text, which the HyDE rescue inside
a search uses, and generate_structured ask for `Settings.gemini_model` (GEMINI_MODEL), whose default is DEFAULT_MODEL,
and leave the thinking to the model. All three settings are read when the call is made, whether or not a client is
passed in; a `model_name` the caller does give still wins. Importing llm.gemini_client still needs no Gemini key.
No network: fake clients, and the real SDK over a mock transport for the request it sends.

中文：Gemini 用哪个模型、答题的模型先想多少，都是设置，不是写死的名字。答题（generate_text_stream）用自己的一套，思考
档位每次都发；补搜（generate_text）和结构化抽取用 GEMINI_MODEL，不另外说思考多少。都是调用时才读。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ValidationError

import llm.gemini_client
from config import settings
from config.settings import Settings
from llm.gemini_client import DEFAULT_MODEL, generate_structured, generate_text, generate_text_stream

DEFAULT = "gemini-3.5-flash-lite"
DEFAULT_ANSWER = "gemini-3.8-flash"
CHOSEN = "gemini-setting-model"
ANSWER = "gemini-answer-model"
EXPLICIT = "gemini-explicit-model"
VARIABLES = ("GEMINI_MODEL", "GEMINI_ANSWER_MODEL", "GEMINI_ANSWER_THINKING")


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text
        self.candidates: list[Any] = []


class _RecordingModels:
    """Records the model and the config of each call, and replays a canned response."""

    def __init__(self, response: Any) -> None:
        self._response = response
        self.asked_for: list[str] = []
        self.configs: list[Any] = []

    def generate_content(self, *, model: str, contents: Any, config: Any = None) -> Any:
        self.asked_for.append(model)
        self.configs.append(config)
        return self._response

    def generate_content_stream(self, *, model: str, contents: Any, config: Any = None) -> Any:
        self.asked_for.append(model)
        self.configs.append(config)
        return iter(self._response)

    def thinking(self) -> list[str | None]:
        """The thinking level each call sent; None where it sent no thinking setting at all."""
        return [None if config.thinking_config is None else config.thinking_config.thinking_level.name
                for config in self.configs]


class _RecordingClient:
    def __init__(self, response: Any) -> None:
        self.models = _RecordingModels(response)


class _Sample(BaseModel):
    name: str


def _three_calls(**kwargs: Any) -> list[_RecordingModels]:
    """Make each of the three calls with its own fake client: plain text, structured, the answer stream."""
    text = _RecordingClient(_Response("hello"))
    assert generate_text("p", client=text, **kwargs) == "hello"
    structured = _RecordingClient(_Response('{"name": "x"}'))
    assert generate_structured("p", schema=_Sample, client=structured, **kwargs).name == "x"
    stream = _RecordingClient([_Response("a"), _Response("b")])
    assert list(generate_text_stream("p", client=stream, **kwargs)) == ["a", "b"]
    return [text.models, structured.models, stream.models]


def _models_asked_for(**kwargs: Any) -> list[list[str]]:
    return [models.asked_for for models in _three_calls(**kwargs)]


def _at_defaults(monkeypatch) -> None:
    for name in ("gemini_model", "gemini_answer_model", "gemini_answer_thinking"):
        monkeypatch.setattr(settings, name, Settings.model_fields[name].get_default(call_default_factory=True))


def _built(monkeypatch, **environment: str) -> Settings:
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    return Settings(gemini_api_key="synthetic", _env_file=None)


def test_the_defaults(monkeypatch) -> None:
    built = _built(monkeypatch)
    assert built.gemini_model == DEFAULT == DEFAULT_MODEL
    assert (built.gemini_answer_model, built.gemini_answer_thinking) == (DEFAULT_ANSWER, "low")


def test_the_settings_have_defaults_so_only_the_key_is_required(monkeypatch) -> None:
    """tests/test_dev_api.py keeps gemini_api_key the only setting without one. 中文：gemini_api_key 仍是唯一没有
    默认值的设置。"""
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    assert not type(settings).model_fields["gemini_model"].is_required()
    assert [name for name, field in Settings.model_fields.items() if field.is_required()] == ["gemini_api_key"]


@pytest.mark.parametrize(("variable", "value"), [
    ("GEMINI_MODEL", CHOSEN), ("GEMINI_ANSWER_MODEL", ANSWER), ("GEMINI_ANSWER_THINKING", "medium"),
])
def test_each_variable_in_the_environment_sets_its_own_setting_only(monkeypatch, variable: str, value: str) -> None:
    before, after = _built(monkeypatch).model_dump(), _built(monkeypatch, **{variable: value}).model_dump()
    assert {name: after[name] for name in after if after[name] != before[name]} == {variable.lower(): value}


@pytest.mark.parametrize("level", ["minimal", "low", "medium", "high"])
def test_the_levels_taken_are_the_ones_the_sdk_knows(monkeypatch, level: str) -> None:
    from google.genai import types  # noqa: PLC0415

    assert _built(monkeypatch, GEMINI_ANSWER_THINKING=level).gemini_answer_thinking == level
    assert types.ThinkingLevel(level.upper()) in list(types.ThinkingLevel)


@pytest.mark.parametrize("level", ["", "none", "off", "LOW", "xhigh", "0"])
def test_a_level_written_wrong_stops_the_app_at_startup(monkeypatch, level: str) -> None:
    """The SDK takes any text as a level and only warns, and the answers would then fail one by one. 中文：SDK 什么写法
    都收，只给个警告，那样要到学生提问才一条条失败。"""
    with pytest.raises(ValidationError, match="gemini_answer_thinking"):
        _built(monkeypatch, GEMINI_ANSWER_THINKING=level)


def test_calls_that_name_no_model_use_the_settings_as_they_are_at_call_time(monkeypatch) -> None:
    monkeypatch.setattr(settings, "gemini_model", CHOSEN)
    monkeypatch.setattr(settings, "gemini_answer_model", ANSWER)
    assert _models_asked_for() == [[CHOSEN], [CHOSEN], [ANSWER]]


def test_with_the_settings_at_their_defaults_only_the_answer_uses_the_larger_model(monkeypatch) -> None:
    _at_defaults(monkeypatch)
    assert _models_asked_for() == [[DEFAULT], [DEFAULT], [DEFAULT_ANSWER]]


def test_a_model_name_the_caller_gives_still_wins(monkeypatch) -> None:
    monkeypatch.setattr(settings, "gemini_model", CHOSEN)
    monkeypatch.setattr(settings, "gemini_answer_model", ANSWER)
    assert _models_asked_for(model_name=EXPLICIT) == [[EXPLICIT], [EXPLICIT], [EXPLICIT]]


@pytest.mark.parametrize("level", ["low", "high"])
def test_only_the_answer_says_how_much_to_think(monkeypatch, level: str) -> None:
    """Left out, gemini-3.8-flash thinks at "medium" and the first words take several times as long. 中文：不发的话，
    3.8 Flash 按中档思考，等第一个字要多好几倍的时间。"""
    monkeypatch.setattr(settings, "gemini_answer_thinking", level)
    assert [models.thinking() for models in _three_calls()] == [[None], [None], [level.upper()]]


def test_settings_changed_between_two_calls_change_the_second_one(monkeypatch) -> None:
    """The lookup happens per call, not once at import. 中文：每次调用各查一次，不是 import 时查一次。"""
    text, stream = _RecordingClient(_Response("hello")), _RecordingClient([_Response("a")])
    for general, answer, level in ((CHOSEN, ANSWER, "medium"), (EXPLICIT, CHOSEN, "low")):
        monkeypatch.setattr(settings, "gemini_model", general)
        monkeypatch.setattr(settings, "gemini_answer_model", answer)
        monkeypatch.setattr(settings, "gemini_answer_thinking", level)
        assert generate_text("p", client=text) == "hello"
        assert list(generate_text_stream("p", client=stream)) == ["a"]
    assert text.models.asked_for == [CHOSEN, EXPLICIT]
    assert (stream.models.asked_for, stream.models.thinking()) == ([ANSWER, CHOSEN], ["MEDIUM", "LOW"])


def test_the_api_answers_with_the_answer_model_and_the_rescue_keeps_the_quick_one(monkeypatch) -> None:
    """/chat and the rescue as the API wires them. The rescue runs inside a search with 12 s to spend.
    中文：照 API 接线走一遍：回答用答题的模型；补搜在搜索里面跑，只有 12 秒，留在快的那个。"""
    from api.dependencies import get_chat_stream_fn  # noqa: PLC0415
    from rag.hyde import rescue_expand  # noqa: PLC0415

    _at_defaults(monkeypatch)
    answer, rescue = _RecordingClient([_Response("a")]), _RecordingClient(_Response("a course about x"))
    clients = {llm.gemini_client.DEFAULT_HTTP_TIMEOUT_MS: answer, 12_000: rescue}
    monkeypatch.setattr(llm.gemini_client, "_build_client_with_timeout", clients.__getitem__)
    assert list(get_chat_stream_fn()("p")) == ["a"]
    assert rescue_expand("x") == "a course about x"
    assert (answer.models.asked_for, answer.models.thinking()) == ([DEFAULT_ANSWER], ["LOW"])
    assert (rescue.models.asked_for, rescue.models.thinking()) == ([DEFAULT], [None])


def test_the_request_the_real_sdk_sends(monkeypatch) -> None:
    from google import genai  # noqa: PLC0415
    from google.genai import types  # noqa: PLC0415

    _at_defaults(monkeypatch)
    sent: list[tuple[str, dict[str, Any]]] = []
    reply = {"candidates": [{"content": {"role": "model", "parts": [{"text": "hello"}]}, "finishReason": "STOP"}]}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.path.rsplit("/", 1)[-1], json.loads(request.content)["generationConfig"]))
        if "stream" in request.url.path:
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=f"data: {json.dumps(reply)}\n\n".encode())
        return httpx.Response(200, json=reply)

    client = genai.Client(api_key="synthetic", http_options=types.HttpOptions(
        httpx_client=httpx.Client(transport=httpx.MockTransport(handler))))
    assert list(generate_text_stream("p", client=client)) == ["hello"]
    assert generate_text("p", client=client) == "hello"
    (answer, answer_config), (plain, plain_config) = sent
    assert answer == f"{DEFAULT_ANSWER}:streamGenerateContent"
    # The SDK writes the name inside with an underscore, and Google takes either spelling. 中文：SDK 里面这个名字带下划线，
    # 谷歌两种写法都收。
    assert [(name.replace("_", "").lower(), value) for name, value in answer_config["thinkingConfig"].items()] == [
        ("thinkinglevel", "LOW")]
    assert plain == f"{DEFAULT}:generateContent"
    assert "thinkingConfig" not in plain_config


def test_importing_the_client_still_needs_no_gemini_key(tmp_path) -> None:
    root = Path(llm.gemini_client.__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if key.upper() != "GEMINI_API_KEY"}
    env["PYTHONPATH"] = os.pathsep.join(part for part in (str(root), env.get("PYTHONPATH")) if part)
    done = subprocess.run([sys.executable, "-c", "import llm.gemini_client"], cwd=tmp_path, env=env,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-2000:]
