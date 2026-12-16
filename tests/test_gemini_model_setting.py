"""The Gemini model is a setting (GEMINI_MODEL), not a fixed name; its default stays gemini-2.5-flash.

`Settings.gemini_model` defaults to DEFAULT_MODEL. A call of generate_structured, generate_text or
generate_text_stream that names no model uses that setting as it is when the call is made, whether or not a client is
passed in; a `model_name` the caller does give still wins. Importing llm.gemini_client still needs no Gemini key.
Fake clients only: no SDK request, no network.

中文：Gemini 用哪个模型是一个设置（GEMINI_MODEL），不是写死的名字；默认值仍是 gemini-2.5-flash。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel

import llm.gemini_client
from config import settings
from config.settings import Settings
from llm.gemini_client import DEFAULT_MODEL, generate_structured, generate_text, generate_text_stream

DEFAULT = "gemini-2.5-flash"
CHOSEN = "gemini-setting-model"
EXPLICIT = "gemini-explicit-model"


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text
        self.candidates: list[Any] = []


class _RecordingModels:
    """Records the model each call asks for, and replays a canned response."""

    def __init__(self, response: Any) -> None:
        self._response = response
        self.asked_for: list[str] = []

    def generate_content(self, *, model: str, contents: Any, config: Any = None) -> Any:
        self.asked_for.append(model)
        return self._response

    def generate_content_stream(self, *, model: str, contents: Any, config: Any = None) -> Any:
        self.asked_for.append(model)
        return iter(self._response)


class _RecordingClient:
    def __init__(self, response: Any) -> None:
        self.models = _RecordingModels(response)


class _Sample(BaseModel):
    name: str


def _models_asked_for(**kwargs: Any) -> list[list[str]]:
    """Make each of the three calls with its own fake client; return the models each client was asked for."""
    text = _RecordingClient(_Response("hello"))
    assert generate_text("p", client=text, **kwargs) == "hello"
    structured = _RecordingClient(_Response('{"name": "x"}'))
    assert generate_structured("p", schema=_Sample, client=structured, **kwargs).name == "x"
    stream = _RecordingClient([_Response("a"), _Response("b")])
    assert list(generate_text_stream("p", client=stream, **kwargs)) == ["a", "b"]
    return [text.models.asked_for, structured.models.asked_for, stream.models.asked_for]


def test_the_setting_defaults_to_the_client_module_default(monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    built = Settings(gemini_api_key="synthetic", _env_file=None)
    assert built.gemini_model == DEFAULT == DEFAULT_MODEL


def test_the_setting_has_a_default_so_only_the_key_is_required(monkeypatch) -> None:
    """tests/test_dev_api.py keeps gemini_api_key the only setting without one. 中文：gemini_api_key 仍是唯一没有
    默认值的设置。"""
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    assert not type(settings).model_fields["gemini_model"].is_required()
    assert [name for name, field in Settings.model_fields.items() if field.is_required()] == ["gemini_api_key"]


def test_gemini_model_in_the_environment_sets_it(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_MODEL", CHOSEN)
    assert Settings(gemini_api_key="synthetic", _env_file=None).gemini_model == CHOSEN


def test_calls_that_name_no_model_use_the_setting_as_it_is_at_call_time(monkeypatch) -> None:
    monkeypatch.setattr(settings, "gemini_model", CHOSEN)
    assert _models_asked_for() == [[CHOSEN], [CHOSEN], [CHOSEN]]


def test_with_the_setting_at_its_default_calls_still_use_gemini_2_5_flash(monkeypatch) -> None:
    default = Settings.model_fields["gemini_model"].get_default(call_default_factory=True)
    monkeypatch.setattr(settings, "gemini_model", default)
    assert _models_asked_for() == [[DEFAULT], [DEFAULT], [DEFAULT]]


def test_a_model_name_the_caller_gives_still_wins(monkeypatch) -> None:
    monkeypatch.setattr(settings, "gemini_model", CHOSEN)
    assert _models_asked_for(model_name=EXPLICIT) == [[EXPLICIT], [EXPLICIT], [EXPLICIT]]


def test_a_setting_changed_between_two_calls_changes_the_second_one(monkeypatch) -> None:
    """The lookup happens per call, not once at import. 中文：每次调用各查一次，不是 import 时查一次。"""
    monkeypatch.setattr(settings, "gemini_model", CHOSEN)
    client = _RecordingClient(_Response("hello"))
    assert generate_text("p", client=client) == "hello"
    monkeypatch.setattr(settings, "gemini_model", EXPLICIT)
    assert generate_text("p", client=client) == "hello"
    assert client.models.asked_for == [CHOSEN, EXPLICIT]


def test_importing_the_client_still_needs_no_gemini_key(tmp_path) -> None:
    root = Path(llm.gemini_client.__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if key.upper() != "GEMINI_API_KEY"}
    env["PYTHONPATH"] = os.pathsep.join(part for part in (str(root), env.get("PYTHONPATH")) if part)
    done = subprocess.run([sys.executable, "-c", "import llm.gemini_client"], cwd=tmp_path, env=env,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-2000:]
