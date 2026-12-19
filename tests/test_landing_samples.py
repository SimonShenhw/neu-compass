"""The landing's sample questions (SAMPLE_QUESTIONS in web/src/models/landing.ts) go the same way with a program
picked in the selector as without one: none reads as a first-semester question, so none reaches the program tier or
gets the schedule notice. The samples are read from the web's source, so a sample that would fails here.

中文：首页的示例问题，在「项目」里选了项目和没选时走的路一样：没有一句会被当成问第一学期的课，所以都不进
培养方案那一层，也不带学期安排的提示。示例从前端源码里读，换成会被当成那种问题的句子，这里就会失败。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from api.routes.chat import _FOUNDATIONAL_INTENT_RE
from tests.program_plan_support import plans
from tests.test_chat_plan_core import stored
from tests.test_followup_chips import STRING, _legacy_aai, _meta, _no_model

LANDING = Path(__file__).resolve().parent.parent / "web" / "src" / "models" / "landing.ts"


def _array() -> str | None:
    match = re.search(
        r"export const SAMPLE_QUESTIONS = \[(.*?)\](?: as const)?;",
        LANDING.read_text(encoding="utf-8"),
        re.DOTALL,
    )
    return match.group(1) if match else None


def _samples() -> list[str]:
    body = _array()
    return [] if body is None else [text[1:-1] for text in re.findall(STRING, body)]


SAMPLES = _samples()


def test_the_samples_are_read_whole_from_the_web_source():
    body = _array()
    assert body is not None, f"SAMPLE_QUESTIONS is not an array literal in {LANDING.name}"
    assert SAMPLES, "SAMPLE_QUESTIONS has no question"
    assert SAMPLES[0] == "CS 5800 讲什么？"
    assert re.sub(STRING, "", body).strip(", \n") == "", "SAMPLE_QUESTIONS holds more than string literals"


@pytest.mark.parametrize("sample", SAMPLES)
def test_no_sample_reads_as_a_first_semester_question(sample):
    assert not _FOUNDATIONAL_INTENT_RE.search(sample)


@pytest.mark.parametrize("kind", ["legacy program", "program with version-scoped rules"])
def test_a_picked_program_does_not_change_where_a_sample_goes(api_client, empty_db, kind):
    program_id = _legacy_aai(empty_db)["program_id"] if kind == "legacy program" else stored(empty_db, plans()[0]).program_id
    _no_model(api_client)
    assert SAMPLES
    for sample in SAMPLES:
        plain = _meta(api_client, sample, [], {})
        picked = _meta(api_client, sample, [], {"program_id": program_id})
        assert picked["matched_via"] == plain["matched_via"] != "program", sample
        assert [result["course_id"] for result in picked["results"]] == [
            result["course_id"] for result in plain["results"]
        ], sample
        assert "program_schedule_unverified" not in picked.get("notices", []), sample
