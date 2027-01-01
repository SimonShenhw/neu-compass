"""Course codes across search, chat and shared links. 中文：搜索、聊天、分享链接里的课号。"""

import pytest

from api.dependencies import get_chat_stream_fn, get_class_schedule, get_hyde_rescue_fn
from config import settings
from db.alias_repository import AliasRepository
from db.repository import CourseRepository
from rag.followup import is_followup_query
from rag.query_normalizer import normalize_query_to_course_ids, plain_course_codes
from rag.rejection import query_has_code_pattern
from schemas.alias import Alias, AliasReviewStatus, AliasSource, AliasType
from schemas.class_schedule import ClassSchedule
from schemas.course import Course
from tests.test_api_resolve import SCHEDULE, _matches
from tests.test_retrieval_contract import _response


@pytest.fixture
def ask(api_client, empty_db, monkeypatch):
    monkeypatch.setattr(settings, "rejection_mode", "threshold")
    calls = []
    overrides = api_client.app.dependency_overrides
    overrides[get_chat_stream_fn] = lambda: lambda prompt: iter([])
    overrides[get_hyde_rescue_fn] = lambda: lambda q: calls.append(q) or "graph algorithms"
    for text, cid in [
        ("5800", "c-cs-5800"), ("5220", "c-ds-5220"),
        ("e-commerce", "c-ds-5220"), ("ＡＬＧＯ", "c-aai-6600"),
    ]:
        AliasRepository(empty_db).add(Alias(
            alias_text=text, alias_type=AliasType.SLANG, primary_course_id=cid,
            source=AliasSource.MANUAL, review_status=AliasReviewStatus.APPROVED,
        ))

    def request(route, query, **extra):
        calls.clear()
        body = _response(api_client, route, {"query": query, "k": 3, **extra})
        codes = [hit["primary_code"] for hit in body["results"]]
        return body["matched_via"], codes, len(calls)

    return request


@pytest.mark.parametrize("route", ["/search", "/chat"])
@pytest.mark.parametrize("query", [
    "DS-5800", "CS-5220", "AAI-9999", "ＡＡＩ ９９９９", "DS 5800", "AAI 9999",
    "IS 5800", "is5800", "TAKE 5800", "is 5800L",
    "DS  5800", "DS　5800", "ＤＳ 5800", "AAI_9999课", "AAI9999L", "AAI-9999L", "AAI-99999", "AAI－9999?",
    "ＤＳ＿５８００ 难吗", "ＤＳ＋５８００", "DS\u00a05800",
])
def test_unknown_code_never_uses_another_department_or_rewrite(ask, route, query):
    assert ask(route, query) == ("rejected", [], 0)


@pytest.mark.parametrize("route", ["/search", "/chat"])
@pytest.mark.parametrize("query", [
    "ＣＳ ５８００", "ＣＳ５８００", "ＣＳ＿５８００", "ＣＳ－５８００！", "is 5800 hard", "take 5800",
    "5800 难吗", "Is 5800 hard?", "can I take  5800?", "for 5800", "DS 5800 和 5800课",
])
def test_numeric_or_full_code_hits_without_rewrite(ask, route, query):
    assert ask(route, query) == ("alias", ["CS 5800"], 0)


@pytest.mark.parametrize("route", ["/search", "/chat"])
def test_department_first_then_only_missing_numbers(ask, empty_db, route):
    CourseRepository(empty_db).insert(Course(
        course_id="c-is-5800", primary_code="IS 5800", primary_name="Information Systems",
    ))
    for q in ("IS 5800", "is5800", "is-5800", "is 5800 hard"):
        assert ask(route, q) == ("alias", ["IS 5800"], 0)
    assert ask(route, "is 5800 or 5220") == ("alias", ["IS 5800", "DS 5220"], 0)


@pytest.mark.parametrize("route", ["/search", "/chat"])
def test_multiple_mentions_keep_their_own_department_and_order(ask, route):
    assert ask(route, "DS-5800 和 AAI6600") == ("alias", ["AAI 6600"], 0)
    for word in ("and", "vs", "or"):
        assert ask(route, f"CS 5800 {word} 5220") == ("alias", ["CS 5800", "DS 5220"], 0)
    assert ask(route, "take 5220 and CS 5800") == ("alias", ["CS 5800", "DS 5220"], 0)
    assert ask(route, "ＣＳ ５８００ vs ５２２０") == ("alias", ["CS 5800", "DS 5220"], 0)


@pytest.mark.parametrize("sep", [*"-_+‐‑‒–—−－", "  ", "　", " - "])
def test_separators_in_alias_and_rejection_checks(ask, empty_db, sep):
    repo = AliasRepository(empty_db)
    assert normalize_query_to_course_ids(f"那AAI{sep}6600课", alias_repo=repo) == ["c-aai-6600"]
    assert normalize_query_to_course_ids(f"DS{sep}5800?", alias_repo=repo) == []
    assert query_has_code_pattern(plain_course_codes(f"Fall 2026: AAI{sep}9999课", alias_repo=repo))


def test_rejection_keeps_wider_typo_pattern_and_lab_letter():
    assert query_has_code_pattern("ABCDE 12345")
    assert query_has_code_pattern("CHEM 1211L课")
    assert not query_has_code_pattern("CS 580012")


@pytest.mark.parametrize("route", ["/search", "/chat"])
@pytest.mark.parametrize("query, codes", [
    ("Algo-5800 难吗", ["CS 5800"]), ("Algo——5800 难吗", ["CS 5800"]), ("AA-5800 难吗", ["CS 5800"]), ("hi  5800 难吗", ["CS 5800"]),
    ("hi\n\n5800 难吗", ["CS 5800"]), ("my plan - 5800 and 5220", ["CS 5800", "DS 5220"]),
    ("core - 5800, 5220", ["CS 5800", "DS 5220"]),
    ("Algo-５８００ 难吗", ["CS 5800"]), ("Ａｌｇｏ－５８００ 作业几次", ["CS 5800"]), ("Ａｌｇｏ ５８００ 学什么", ["CS 5800"]),
])
def test_letters_that_are_no_department_leave_the_number_alone(ask, route, query, codes):
    assert ask(route, query) == ("alias", codes, 0)


@pytest.mark.parametrize("query", [
    "Sept-2026 入学先选什么课", "mid-2026 毕业还能选什么课", "SP-2027 有哪些数据库课", "CS-2026 入学能选什么", "ISO-27001 security course",
    "Ｍａｙ２０２６ 入学选什么", "ＳＰ２０２７ 能选算法吗", "Ｆａｌｌ－２０２６ 有什么课",
])
def test_letters_that_are_no_department_stay_as_typed(ask, empty_db, query):
    plain = plain_course_codes(query, alias_repo=AliasRepository(empty_db))
    assert plain == query and not query_has_code_pattern(plain)
    assert ask("/search", query)[0] == ask("/chat", query)[0] == "hybrid"


@pytest.mark.parametrize("route", ["/search", "/chat"])
def test_a_course_numbered_like_a_year_is_still_found(ask, empty_db, route):
    CourseRepository(empty_db).insert(Course(
        course_id="c-cs-2000", primary_code="CS 2000", primary_name="Principles of Information Science",
    ))
    for q in ("CS-2000 难吗", "ＣＳ２０００ 难吗", "cs  2000"):
        assert ask(route, q) == ("alias", ["CS 2000"], 0)


@pytest.mark.parametrize("route", ["/search", "/chat"])
def test_calendar_and_literal_aliases(ask, api_client, route):
    for q in ("Fall-2026", "Fall 2026", "for 2026"):
        assert not query_has_code_pattern(q)
        via, _, calls = ask(route, q)
        assert (via, calls) == ("hybrid", 1)
    for q, code in [("e-commerce", "DS 5220"), ("ＡＬＧＯ", "AAI 6600"), ("Algo", "CS 5800")]:
        assert ask(route, q) == ("alias", [code], 0)
        assert [m["primary_code"] for m in _matches(api_client, q)] == [code]


def test_only_questions_can_retry_numbers_outside_calendar_years(ask, empty_db, api_client):
    for number in ("1899", "1900", "2026", "2099", "2100"):
        AliasRepository(empty_db).add(Alias(
            alias_text=number, alias_type=AliasType.SLANG, primary_course_id="c-ds-5220",
            source=AliasSource.MANUAL, review_status=AliasReviewStatus.APPROVED,
        ))
    for route in ("/search", "/chat"):
        for year in ("1900", "2026", "2099"):
            via, _, calls = ask(route, f"for {year}")
            assert (via, calls) == ("hybrid", 1)
        for number in ("1899", "2100"):
            assert ask(route, f"for {number}") == ("alias", ["DS 5220"], 0)
    for ref in ("for 2026", "for 5800", "DS-5800", "DS+5800", "DS_5800"):
        assert _matches(api_client, ref) == []


def test_link_still_opens_schedule_only_course(ask, api_client):
    courses = {**SCHEDULE["courses"], "IS 5800": SCHEDULE["courses"]["CS 9999"]}
    schedule = ClassSchedule.model_validate({**SCHEDULE, "courses": courses})
    api_client.app.dependency_overrides[get_class_schedule] = lambda: schedule
    body = api_client.get("/resolve/course", params={"ref": "is 5800"}).json()
    assert body["matches"] == []
    assert body["scheduled"]["code"] == "IS 5800"


@pytest.mark.parametrize("query", [
    "CS-5800这门课怎么样", "ＣＳ５８００这门课怎么样", "5800课和它比呢",
    "5800这门怎么样", "５８００那门怎么样", "和 CS-5800 比它难吗",
    "5800 这门课难吗", "５８００ 这门课难吗", "Algo-５８００ 这门课难吗", "5800 那门课怎么样", "它和 5800 课哪个难",
])
def test_chat_switches_to_the_named_course(ask, query):
    assert ask("/chat", query, context_course_ids=["c-ds-5220"]) == ("alias", ["CS 5800"], 0)


@pytest.mark.parametrize("query", [
    "它难吗", "它值 5800 美元吗", "它在 Fall-2026 开吗", "9999课和它比呢", "15800课和它比呢",
    "这门课 May-2026 能选吗", "这门课 SP-2027 开吗", "它用 RTX-4090 跑得动吗", "它的 CRN-12345 对吗",
    "这门课 Ｍａｙ２０２６ 开吗", "它在 ＳＰ２０２７ 开吗",
])
def test_chat_keeps_context_without_an_identifiable_course(ask, query):
    assert ask("/chat", query, context_course_ids=["c-ds-5220"]) == ("context", ["DS 5220"], 0)


def test_followup_keeps_existing_three_digit_rule():
    assert not is_followup_query("它和 CS 123 比呢")


@pytest.mark.parametrize("route", ["/search", "/chat"])
def test_a_full_code_precedes_an_earlier_number_when_only_one_course_fits(ask, route):
    assert ask(route, "5220 和 CS 5800", k=1) == ("alias", ["CS 5800"], 0)


@pytest.mark.parametrize("route", ["/search", "/chat"])
def test_repeated_dashes_keep_the_department_on_a_missing_course(ask, route):
    assert ask(route, "DS--5800") == ("rejected", [], 0)


@pytest.mark.parametrize("route", ["/search", "/chat"])
def test_a_sentence_can_start_with_is_even_when_the_department_exists(ask, empty_db, route):
    CourseRepository(empty_db).insert(Course(
        course_id="c-is-6200", primary_code="IS 6200", primary_name="Systems",
    ))
    assert ask(route, "Is 5800 hard?") == ("alias", ["CS 5800"], 0)
    assert ask(route, "is5800") == ("alias", ["CS 5800"], 0)
    assert ask(route, "IS 5800") == ("rejected", [], 0)


def test_a_lowercase_lab_link_finds_the_schedule_only_section(ask, api_client):
    courses = {**SCHEDULE["courses"], "CHEM 1211L": SCHEDULE["courses"]["CS 9999"]}
    schedule = ClassSchedule.model_validate({**SCHEDULE, "courses": courses})
    api_client.app.dependency_overrides[get_class_schedule] = lambda: schedule
    body = api_client.get("/resolve/course", params={"ref": "chem-1211l"}).json()
    assert body["matches"] == [] and body["scheduled"]["code"] == "CHEM 1211L"

@pytest.fixture
def catalog(ask, empty_db):
    # These departments exist even when the particular number doesn't.
    # 中文：这些院系在目录里，所问的号码却不一定有。
    for code in ("IS 6200", "OR 6200", "ME 6200", "GET 6200", "MET 6200", "MUST 6200",
                 "SOC 6200", "INFO 6200", "BIOT 5800", "CS 6140", "CS 5800L"):
        CourseRepository(empty_db).insert(Course(
            course_id="c-" + code.lower().replace(" ", "-"), primary_code=code, primary_name=code,
        ))
    for number, cid in (("6600", "c-aai-6600"), ("6140", "c-cs-6140")):
        AliasRepository(empty_db).add(Alias(
            alias_text=number, alias_type=AliasType.SLANG, primary_course_id=cid,
            source=AliasSource.MANUAL, review_status=AliasReviewStatus.APPROVED,
        ))
    return ask


@pytest.mark.parametrize("route", ["/search", "/chat"])
@pytest.mark.parametrize("query, expected", [
    ("Does 5800 have a final?", "CS 5800"), ("Will 5800 be offered in fall?", "CS 5800"),
    ("can I get 5800 waived", "CS 5800"), ("tell me 5800 workload", "CS 5800"),
    ("Algo 5800", "CS 5800"), ("ml 6140", "CS 6140"), ("ece 5800", "CS 5800"),
    ("Should 5800 be my first course?", "CS 5800"), ("course 5800", "CS 5800"),
    ("BIOT 5800（简称5800）难吗", "BIOT 5800"), ("biot-5800 vs ５８００", "BIOT 5800"),
    ("ＥＣＥ６６００", None), ("ＥＣＥ　６６００", None), ("ECE6600", None),
    ("ece6600", None), ("ds 5800", None),
    ("ECE 5800", None), ("ECE\u00a05800", None), ("ece\u00a05800A", None),
    ("so 5800", "CS 5800"), ("in 5800", "CS 5800"),
    ("MSCS - 5800 难吗", "CS 5800"), ("ML-6140", "CS 6140"), ("MSDS-5220", "DS 5220"),
    ("ECE-6600", "AAI 6600"), ("ＡＡ－５８００", "CS 5800"),
    ("ECE-5800", "CS 5800"), ("ECE_5800", "CS 5800"), ("ECE+5800", "CS 5800"), ("ECE—5800", "CS 5800"),
    ("iS 5800", "CS 5800"), ("get 6200", "GET 6200"), ("is 5800", "CS 5800"),
    ("Or 5800", "CS 5800"), ("Met 5800", "CS 5800"), ("must 5800", "CS 5800"),
    ("ME 5800", None), ("GET 5800", None),
    ("eCe 5800", "CS 5800"), ("ece-5800", "CS 5800"), ("Algo_5800", "CS 5800"),
    ("eCe5800", None), ("iS-6200", "IS 6200"), ("mE-5800", "CS 5800"), ("cs-5800l", "CS 5800L"),
])
def test_short_words_and_department_codes_choose_the_right_course(catalog, route, query, expected):
    result = ("alias", [expected], 0) if expected else ("rejected", [], 0)
    assert catalog(route, query) == result


@pytest.mark.parametrize("query, cid", [
    ("ECE  6600", "c-aai-6600"), ("TAKE\t 5800", "c-cs-5800"), ("ECE\n\n6600", "c-aai-6600"),
    ("ECE\t5800", "c-cs-5800"), ("ECE　\u00a05800", "c-cs-5800"),
])
def test_only_a_single_space_marks_an_unknown_department(catalog, empty_db, query, cid):
    aliases = AliasRepository(empty_db)
    assert normalize_query_to_course_ids(query, alias_repo=aliases) == [cid]
    assert plain_course_codes(query, alias_repo=aliases) == query.replace("　", " ").replace("\u00a0", " ")


@pytest.mark.parametrize("route", ["/search", "/chat"])
@pytest.mark.parametrize("query, second", [
    ("FALL - 5800, SPRING - 6140", "CS 6140"),
    ("FALL\n5800\n5220", "DS 5220"),
])
def test_term_headings_leave_both_numbers_visible(catalog, route, query, second):
    assert catalog(route, query) == ("alias", ["CS 5800", second], 0)


@pytest.mark.parametrize("route", ["/search", "/chat"])
def test_only_a_later_number_repeating_a_found_code_is_redundant(catalog, route):
    for query, codes in [
        ("BIOT 5800 和 5800、5220", ["BIOT 5800", "DS 5220"]),
        ("BIOT 5800 和 CS 5800", ["BIOT 5800", "CS 5800"]),
        ("5800 和 BIOT 5800", ["BIOT 5800", "CS 5800"]),
        ("is 5800 harder than 5220", ["CS 5800", "DS 5220"]),
    ]:
        assert catalog(route, query) == ("alias", codes, 0), query


@pytest.mark.parametrize("ref, codes", [
    ("ＥＣＥ６６００", []), ("ＥＣＥ　６６００", []), ("ｅｃｅ ５８００", []),
    ("Does 5800", []), ("get 5800", []), ("Algo 5800", []), ("ml 6140", []),
    ("５８００", ["CS 5800"]), ("ＢＩＯＴ－５８００", ["BIOT 5800"]),
    ("BIOT 5800 和 5800", ["BIOT 5800", "CS 5800"]), ("66001", []), ("CRN 66001", []),
])
def test_links_accept_full_width_codes_but_do_not_read_prose(catalog, api_client, ref, codes):
    assert [m["primary_code"] for m in _matches(api_client, ref)] == codes


def test_full_width_links_can_open_a_schedule_without_a_catalog_entry(catalog, api_client):
    courses = {**SCHEDULE["courses"], "ECE 6600": SCHEDULE["courses"]["CS 9999"]}
    schedule = ClassSchedule.model_validate({**SCHEDULE, "courses": courses})
    api_client.app.dependency_overrides[get_class_schedule] = lambda: schedule
    for ref in ("ＥＣＥ６６００", "ＥＣＥ＿６６００", "ＣＳ＋９９９９", "ＣＳ－９９９９"):
        body = api_client.get("/resolve/course", params={"ref": ref}).json()
        code = "ECE 6600" if ref.startswith("Ｅ") else "CS 9999"
        assert body["scheduled"] is not None, ref
        assert body["matches"] == [] and body["scheduled"]["code"] == code, ref
