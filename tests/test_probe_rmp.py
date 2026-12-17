"""scripts/probe_rmp.py keeps what RateMyProfessors returns out of git.

With --save it writes both responses under data/raw/rmp_probe/, which .gitignore covers, or under --out-dir; without
--save it writes nothing. RMP is mocked with the synthetic responses in tests/fixtures/rmp/.

中文：probe_rmp.py 存下的 RMP 响应不进 git：--save 默认写到 .gitignore 覆盖的 data/raw/rmp_probe/，或者
--out-dir；不带 --save 什么都不写。RMP 用 tests/fixtures/rmp/ 里编的响应替身。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest

from scripts import probe_rmp

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "rmp"
SCHOOLS = json.loads((FIXTURES / "school_search.json").read_text(encoding="utf-8"))
TEACHERS = json.loads((FIXTURES / "teacher_search.json").read_text(encoding="utf-8"))


def _serve(monkeypatch: pytest.MonkeyPatch, schools: dict) -> list[dict]:
    """Every request body the probe sends; schools answer the school search, the synthetic teachers the other.
    中文：替身 RMP：学校搜索回 schools，老师搜索回编的老师；返回探测发出的每个请求体。"""
    sent: list[dict] = []
    original = httpx.Client

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        return httpx.Response(200, json=schools if "SearchSchool" in body["query"] else TEACHERS)

    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)
    )
    return sent


def _schools(*nodes: dict) -> dict:
    return {"data": {"newSearch": {"schools": {"edges": [{"node": node} for node in nodes]}}}}


@pytest.fixture
def rmp(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    return _serve(monkeypatch, SCHOOLS)


def test_the_default_folder_is_ignored_by_git() -> None:
    assert probe_rmp.OUT_DIR == ROOT / "data" / "raw" / "rmp_probe"
    for name in ("school_search.json", "teacher_search.json"):
        check = subprocess.run(
            ["git", "-C", str(ROOT), "check-ignore", "-q", f"data/raw/rmp_probe/{name}"]
        )
        assert check.returncode == 0, name


def test_save_writes_both_responses_to_the_default_folder(rmp, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(probe_rmp, "OUT_DIR", tmp_path / "default")
    assert probe_rmp.main(["--save"]) == 0
    assert (
        json.loads((tmp_path / "default" / "school_search.json").read_text(encoding="utf-8"))
        == SCHOOLS
    )
    assert (
        json.loads((tmp_path / "default" / "teacher_search.json").read_text(encoding="utf-8"))
        == TEACHERS
    )
    # No school with legacyId 696 among the synthetic ones: the first is searched. 中文：没有 696，就用第一个。
    first_school = SCHOOLS["data"]["newSearch"]["schools"]["edges"][0]["node"]["id"]
    assert [body["variables"]["query"].get("schoolID") for body in rmp] == [None, first_school]


def test_save_writes_to_out_dir_when_given(rmp, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(probe_rmp, "OUT_DIR", tmp_path / "default")
    assert probe_rmp.main(["--save", "--out-dir", str(tmp_path / "chosen")]) == 0
    assert sorted(path.name for path in (tmp_path / "chosen").iterdir()) == [
        "school_search.json",
        "teacher_search.json",
    ]
    assert not (tmp_path / "default").exists()


def test_the_boston_campus_is_searched_when_it_is_listed(tmp_path, monkeypatch) -> None:
    """legacyId 696, scrapers.rmp's NEU_SCHOOL_ID, wins over the first school listed. 中文：列出 696 时用它。"""
    monkeypatch.setattr(probe_rmp, "OUT_DIR", tmp_path / "default")
    first = {"city": "Springfield", "id": "School-synthetic-first", "legacyId": 1, "name": "Example College",
             "state": "MA"}  # fmt: skip
    boston = {"city": "Boston", "id": "School-synthetic-696", "legacyId": 696, "name": "Example University",
              "state": "MA"}  # fmt: skip
    sent = _serve(monkeypatch, _schools(first, boston))
    assert probe_rmp.main([]) == 0
    assert sent[1]["variables"]["query"]["schoolID"] == "School-synthetic-696"


def test_no_school_found_stops_before_the_teacher_search_and_saves_nothing(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(probe_rmp, "OUT_DIR", tmp_path / "default")
    sent = _serve(monkeypatch, _schools())
    assert probe_rmp.main(["--save"]) == 1
    assert len(sent) == 1
    assert list(tmp_path.iterdir()) == []


def test_without_save_nothing_is_written(rmp, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(probe_rmp, "OUT_DIR", tmp_path / "default")
    assert probe_rmp.main(["--teacher", "example"]) == 0
    assert len(rmp) == 2 and rmp[1]["variables"]["query"]["text"] == "example"
    assert list(tmp_path.iterdir()) == []
