"""Tests for scrapers.rmp against synthetic GraphQL responses shaped like RMP's.

tests/fixtures/rmp/teacher_search.json is made up: five teachers at Example University, their ids and their reviews.
It keeps the shapes of the response scripts/probe_rmp.py saw on 2026-05-03 (codes with and without a space, in lower
case or with a letter suffix, codes the parser cannot read, empty, single and repeated tags, dates from 2008 to 2026,
whole and fractional percentages) and adds what a partial response can leave out. school_search.json is made up too.
Real responses that the probe saves stay outside git (data/raw/rmp_probe/).

中文：样本是编的：Example University 的五位老师、编号和评价都是假的，保留了 2026-05-03 探测到的真实响应的各种形状，
另加了不完整响应可能缺的字段。school_search.json 也是编的。probe_rmp.py 存下的真实响应放在 git 之外。
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path

import httpx
import pytest

from scrapers.rmp import (
    NEU_SCHOOL_ID,
    RMP_AUTH_HEADER,
    RMP_GRAPHQL_URL,
    RmpProfessorSummary,
    RmpQueryError,
    RmpReview,
    _clamp_percent,
    _clamp_rating,
    _normalize_course_code,
    _normalize_date,
    _parse_professor_node,
    _parse_rating_tags,
    _parse_review_node,
    search_professor,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "rmp"


def _fixture_json(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


# === Pydantic shape (kept here after stub graduation) ===


def test_review_minimal() -> None:
    r = RmpReview(review_id="rmp_1", comment="Tough but fair")
    assert r.overall_rating is None
    assert r.rating_tags == []


def test_review_rating_bounds() -> None:
    RmpReview(review_id="r1", comment="x", overall_rating=4.5, difficulty_rating=3.0)
    with pytest.raises(ValueError):
        RmpReview(review_id="r1", comment="x", overall_rating=5.5)
    with pytest.raises(ValueError):
        RmpReview(review_id="r1", comment="x", overall_rating=-1)


def test_review_extra_forbidden() -> None:
    with pytest.raises(ValueError):
        RmpReview(review_id="r1", comment="x", unexpected="x")  # type: ignore[call-arg]


def test_summary_minimal() -> None:
    s = RmpProfessorSummary(professor_id="p1", name="Dr. Smith")
    assert s.reviews == []
    assert s.num_ratings == 0
    assert s.would_take_again_percent is None


def test_summary_percent_bounds() -> None:
    RmpProfessorSummary(
        professor_id="p1", name="x", would_take_again_percent=75.0,
    )
    with pytest.raises(ValueError):
        RmpProfessorSummary(
            professor_id="p1", name="x", would_take_again_percent=120.0,
        )


def test_constants_present() -> None:
    assert RMP_GRAPHQL_URL.startswith("https://")
    assert RMP_AUTH_HEADER.startswith("Basic ")
    assert NEU_SCHOOL_ID  # non-empty


# === Pure helpers ===


def test_normalize_course_code_handles_variants() -> None:
    assert _normalize_course_code("PHTH2210") == "PHTH 2210"
    assert _normalize_course_code("AAI 6600") == "AAI 6600"
    assert _normalize_course_code("ds5230a") == "DS 5230A"
    assert _normalize_course_code("  cs 5800  ") == "CS 5800"


def test_normalize_course_code_rejects_garbage() -> None:
    assert _normalize_course_code(None) is None
    assert _normalize_course_code("") is None
    assert _normalize_course_code("N/A") is None
    assert _normalize_course_code("123") is None  # no dept letters
    assert _normalize_course_code("MATH99") is None  # only 2 digits


def test_normalize_date_extracts_calendar_date() -> None:
    assert _normalize_date("2025-04-24 16:44:51 +0000 UTC") == "2025-04-24"
    assert _normalize_date("2026-01-01") == "2026-01-01"
    assert _normalize_date(None) is None
    assert _normalize_date("") is None
    assert _normalize_date("not-a-date") is None


def test_parse_rating_tags_splits_on_double_dash() -> None:
    assert _parse_rating_tags("Clear grading criteria--Caring") == \
        ["Clear grading criteria", "Caring"]
    assert _parse_rating_tags("Lecture heavy") == ["Lecture heavy"]
    assert _parse_rating_tags("") == []
    assert _parse_rating_tags(None) == []


def test_clamp_rating_bounds() -> None:
    assert _clamp_rating(4.0) == 4.0
    assert _clamp_rating(0) == 0.0
    assert _clamp_rating(5) == 5.0
    assert _clamp_rating(None) is None
    assert _clamp_rating(-1) is None
    assert _clamp_rating(6) is None
    assert _clamp_rating("not a number") is None


def test_clamp_percent_bounds() -> None:
    assert _clamp_percent(75.0) == 75.0
    assert _clamp_percent(0) == 0.0
    assert _clamp_percent(100) == 100.0
    # RMP returns -1 for "not enough data" → None
    assert _clamp_percent(-1) is None
    assert _clamp_percent(150) is None
    assert _clamp_percent(None) is None


# === Pure parser against fixture ===


def test_parse_professor_node_against_fixture() -> None:
    """Sanity-check shape of parser output against the synthetic RMP response."""
    data = _fixture_json("teacher_search.json")
    edges = data["data"]["newSearch"]["teachers"]["edges"]
    assert edges, "fixture should have teacher matches"

    summary = _parse_professor_node(edges[0]["node"])
    assert summary.professor_id
    assert summary.name == "Ada Example"
    assert summary.department == "Computer Science"
    assert summary.avg_rating is not None
    assert 0 <= summary.avg_rating <= 5
    assert summary.num_ratings >= 1
    assert summary.reviews

    # First review should have comment, course code, and ratings
    r0 = summary.reviews[0]
    assert r0.review_id
    assert r0.comment
    assert r0.course_code_mentioned == "CS 5800"
    assert r0.overall_rating is not None
    assert r0.difficulty_rating is not None
    assert r0.created_date and r0.created_date.startswith("20")


def _key(encoded: str) -> str:
    return base64.b64decode(encoded).decode()


# What the parser makes of every teacher in the fixture: key, name, department, rating, difficulty, count, would take
# again; then each review kept: key, course code, date, tags, quality, difficulty.
# 中文：解析器对样本里每位老师的结果，以及留下的每条评价。
EXPECTED_TEACHERS = [
    ("A", "Ada Example", "Computer Science", 2.8, 2.4, 5, 60.0, [
        ("A1", "CS 5800", "2025-04-24", [], 1.0, 4.0),
        ("A2", "CS 5800", "2025-04-10", ["Clear grading criteria"], 4.0, 1.0),
        ("A3", "CS 5800", "2025-04-06", ["Clear grading criteria", "Caring"], 5.0, 1.0),
        ("A4", "CS 5800", "2024-12-05", ["Lecture heavy"], 2.0, 2.0),
        ("A5", "CS 5800", "2024-12-04", ["Lecture heavy", "Graded by few things", "Online Savvy"], 2.0, 4.0),
    ]),
    ("B", "Ben Placeholder", "Mathematics", 4.1, 3.0, 23, 82.6087, [
        ("B1", "MATH 1341", "2026-02-25", ["Tough grader", "Get ready to read", "Lecture heavy"], 2.0, 5.0),
        ("B2", "MATH 1342", "2024-11-06", ["Get ready to read", "Participation matters", "Amazing lectures"], 5.0, 4.0),
        ("B3", "DS 5230A", "2024-10-13", [], 1.0, 2.0),
        ("B4", "MATH 2331", "2024-04-20", ["Amazing lectures", "Gives good feedback", "Inspirational"], 5.0, 3.0),
        ("B5", "MATH 1341", "2023-11-01", ["Get ready to read", "Hilarious", "Accessible outside class"], 4.0, 3.0),
    ]),
    # C5 has no id and C7 an empty one, so both are dropped; C6 has no class, comment, date or tags.
    # 中文：C5 没有 id、C7 的 id 是空的，都被丢掉；C6 各项都是空的。
    ("C", "Cy Synthetic", "Music", 2.7, 3.8, 6, 0.0, [
        ("C1", None, "2024-12-15", [], 2.0, 4.0),
        ("C2", None, "2022-05-05", ["Tough grader", "Participation matters", "Hilarious"], 1.0, 5.0),
        ("C3", None, "2012-11-09", [], 5.0, 5.0),
        ("C4", None, "2008-06-26", [], 3.0, 2.0),
        ("C6", None, None, [], 4.0, 3.0),
    ]),
    # -1 is RMP's "not enough data". 中文：-1 是 RMP 的「数据不够」。
    ("D", "Dee Fixture", "Graphic Design", 4.3, 1.8, 4, None, [
        ("D1", "ARTG 2250", "2024-09-16", ["Respected"], 3.0, 2.0),
        ("D2", "ARTG 2250", "2021-04-27", ["Gives good feedback", "Respected", "Inspirational"], 5.0, 1.0),
        ("D3", "ARTG 2250", "2020-11-19", ["Participation matters", "Caring"], 4.0, 1.0),
        ("D4", "ARTG 2252", "2020-11-18", [], 5.0, 3.0),
    ]),
    ("E", "Eve Testcase", "Computer Science", 5.0, 3.7, 3, 100.0, [
        ("E1", "CS 6120", "2024-01-15", ["Tough grader", "Amazing lectures", "Lecture heavy"], 5.0, 4.0),
        ("E2", "CS 4100", "2023-04-24", ["Amazing lectures", "Lecture heavy"], 5.0, 3.0),
        ("E3", "CS 6120", "2016-07-19", [], 5.0, 4.0),
    ]),
]


def test_every_teacher_in_the_fixture_parses_as_expected() -> None:
    edges = _fixture_json("teacher_search.json")["data"]["newSearch"]["teachers"]["edges"]
    parsed = [_parse_professor_node(edge["node"]) for edge in edges]
    assert [(_key(s.professor_id), s.name, s.department, s.avg_rating, s.avg_difficulty, s.num_ratings,
             s.would_take_again_percent,
             [(_key(r.review_id), r.course_code_mentioned, r.created_date, r.rating_tags, r.overall_rating,
               r.difficulty_rating) for r in s.reviews]) for s in parsed] == [
        (f"Teacher-synthetic-{key}", name, department, rating, difficulty, count, again,
         [(f"Rating-synthetic-{review[0]}", *review[1:]) for review in reviews])
        for key, name, department, rating, difficulty, count, again, reviews in EXPECTED_TEACHERS]
    # Every comment is kept exactly as written (spaces, a line break, a trailing space), and a null one is "".
    # 中文：评语原样保留（空格、换行、末尾空格），null 变成空串。
    written = {_key(rating["node"]["id"]): rating["node"]["comment"]
               for edge in edges for rating in edge["node"]["ratings"]["edges"] if rating["node"].get("id")}
    reviews = {_key(r.review_id): r for s in parsed for r in s.reviews}
    assert {key: review.comment for key, review in reviews.items()} == {
        key: written[key] or "" for key in reviews}
    assert reviews["Rating-synthetic-A1"].comment.endswith("tests.) ")
    assert "two  spaces,\nthen" in reviews["Rating-synthetic-D1"].comment
    assert reviews["Rating-synthetic-C6"].comment == ""
    assert all(r.would_take_again is None for r in reviews.values())


def test_the_fixtures_are_synthetic() -> None:
    """Made-up teachers, schools, ids and reviews only; what scripts/probe_rmp.py saves stays outside git.

    中文：样本只有编的老师、学校、编号和评价；probe_rmp.py 存下的真实响应不进 git。
    """
    for edge in _fixture_json("teacher_search.json")["data"]["newSearch"]["teachers"]["edges"]:
        node = edge["node"]
        assert node["school"] == {"name": "Example University"} and node["legacyId"] == 0
        teacher = _key(node["id"]).removeprefix("Teacher-synthetic-")
        assert teacher in "ABCDE" and len(teacher) == 1
        for number, rating in enumerate(node["ratings"]["edges"], 1):
            review, key = rating["node"], f"{teacher}{number}"
            assert not review.get("id") or _key(review["id"]) == f"Rating-synthetic-{key}"
            # Each comment opens with its own key and closes with the marker. 中文：每条评语以自己的编号开头、以标记结尾。
            assert review["comment"] is None or re.fullmatch(
                rf"(?:Synthetic review|合成评语) {key}\b.*\(Synthetic text for parser tests\.\) ?",
                review["comment"], re.DOTALL)
    schools = _fixture_json("school_search.json")["data"]["newSearch"]["schools"]["edges"]
    assert schools
    for edge in schools:
        assert edge["node"]["name"].startswith("Example ")
        assert _key(edge["node"]["id"]).startswith("School-synthetic-")


def test_parse_review_node_returns_none_without_id() -> None:
    """Defensive against partial GraphQL responses (id missing)."""
    assert _parse_review_node({"comment": "x"}) is None


def test_parse_professor_node_handles_empty_ratings() -> None:
    summary = _parse_professor_node({
        "id": "T1", "firstName": "Jane", "lastName": "Doe",
        "department": "CS", "avgRating": None, "avgDifficulty": None,
        "numRatings": 0, "ratings": {"edges": []},
    })
    assert summary.reviews == []
    assert summary.avg_rating is None


def test_parse_professor_node_handles_a_node_without_ratings_department_or_count() -> None:
    summary = _parse_professor_node({"id": "T2", "firstName": " Jane ", "lastName": None,
                                     "department": None, "numRatings": None})
    assert (summary.name, summary.department, summary.num_ratings, summary.reviews) == ("Jane", None, 0, [])
    assert _parse_professor_node({"id": "T3"}).name == "Unknown"


# === HTTP layer (mocked transport) ===


def _client_serving(payload: dict, *, captured: dict | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured["url"] = str(request.url)
            captured["headers"] = dict(request.headers)
            captured["body"] = json.loads(request.content) if request.content else None
        return httpx.Response(200, json=payload)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_search_professor_returns_summary() -> None:
    payload = _fixture_json("teacher_search.json")
    with _client_serving(payload) as client:
        summary = search_professor("smith", client=client)
    assert summary is not None
    assert summary.name == "Ada Example"
    assert len(summary.reviews) == 5


def test_search_professor_attaches_auth_header() -> None:
    payload = _fixture_json("teacher_search.json")
    captured: dict = {}
    with _client_serving(payload, captured=captured) as client:
        search_professor("smith", client=client)
    # Auth header is required by RMP — without it we get 401.
    assert captured["headers"].get("authorization") == RMP_AUTH_HEADER


def test_search_professor_sends_school_id_in_variables() -> None:
    payload = _fixture_json("teacher_search.json")
    captured: dict = {}
    with _client_serving(payload, captured=captured) as client:
        search_professor("smith", school_id="custom-school", client=client)
    assert captured["body"]["variables"]["query"]["schoolID"] == "custom-school"
    assert captured["body"]["variables"]["query"]["text"] == "smith"


def test_search_professor_returns_none_on_no_match() -> None:
    empty_payload = {"data": {"newSearch": {"teachers": {"edges": []}}}}
    with _client_serving(empty_payload) as client:
        result = search_professor("nobody", client=client)
    assert result is None


def test_search_professor_raises_on_graphql_errors() -> None:
    err_payload = {
        "data": None,
        "errors": [{"message": "Field 'foo' not found"}],
    }
    with _client_serving(err_payload) as client:
        with pytest.raises(RmpQueryError, match="GraphQL"):
            search_professor("smith", client=client)
