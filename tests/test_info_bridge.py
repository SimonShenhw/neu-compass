"""A Bridge that names INFO's pathway answers from the INFO Bridge plan; every other Bridge reads as before.

中文：说的是 INFO 的 Bridge 路径，就照 INFO Bridge 那份方案答；别的 Bridge 照旧。
"""

from __future__ import annotations

import pytest

from tests import test_plan_facts as facts
from tests import test_retrieval_decision_parity as parity
from tests.test_n4_program_routes import _click, _post
from tests.test_plan_facts import S_ZH, _page_plan, _plain_search, _what_the_model_gets

decision_client, world = parity.decision_client, facts.world
ROUTES = ["/chat", "/search"]
PAGES = [None, "INFO", "INFO+standard", "INFO+bridge", "CS+standard"]
# B, G, C: answered from INFO Bridge, INFO general, CS standard. s: a search; s+X: a search with page plan X.
# 中文：B、G、C 是照 INFO Bridge、INFO 普通、CS 普通方案答；s 是搜课，s+X 是搜课并带上页面方案 X；[…] 是按钮。
PLANS = {"info-ms-boston-2026-2027-bridge": "B", "info-ms-boston-2026-2027-standard-general": "G",
         "cs-ms-boston-2026-2027-standard": "C"}
V, V_EN = "[Bridge|通用方向]", "[Bridge|General]"
TWO, TWO_EN = "[计算机科学（CS）|信息系统（INFO）]", "[Computer Science (CS)|Information Systems (INFO)]"
B5 = ["B", "B", "B", "B", TWO]


def _see(state, route, query, page, labels=()):
    """What the student sees, clicking buttons by label first. 中文：学生看到什么；先按字点完给的按钮。"""
    program, _, pathway = (page or "").partition("+")
    payload = {"query": query, **({"program_id": f"{program.lower()}-ms"} if program else {})}
    if pathway:
        payload["plan"] = _page_plan(state, f"{program.lower()}-ms", pathway)
    clicks = []
    while (response := state.client.post(route, json={**payload, "scope_choices": clicks})).status_code == 409:
        buttons = response.json()["candidates"]
        if len(clicks) == len(labels):
            return "[" + "|".join(item["label"] for item in buttons) + "]"
        clicks.append(_click(next(item for item in buttons if item["label"] == labels[len(clicks)])))
    body = _post(state, route, {**payload, "scope_choices": clicks})
    plan = PLANS.get((body.get("plan_context") or {}).get("plan_id"), "")
    if (body.get("scope") or {}).get("action") == "plan":
        return plan or "P"
    return "s" + ("+" + plan if plan else "")


# Pages: none, INFO without a plan, INFO general, INFO Bridge, CS standard. 中文：页面依次是没选、INFO 没选方案、INFO 普通、INFO Bridge、CS 普通。
@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("query,expected", [
    # A lone Bridge needs INFO on the page; on another page it reads as before. 中文：单独的 Bridge 要页面是 INFO；别的页面照旧。
    ("Bridge方向的必修课", ["s", "B", "B", "B", "C"]),
    ("Bridge方向的必修课有哪些？", ["s", "B", "B", "B", "C"]),
    ("Bridge 项目要修哪些课", ["s", "B", "B", "B", "s+C"]),
    ("我是 Bridge 的，毕业要多少学分", ["s", "B", "B", "B", "s+C"]),
    ("Bridge 要修多少学分", ["s", "B", "B", "B", "s+C"]),
    ("Bridge 有哪些限选课", ["s", "B", "B", "B", "s+C"]),
    ("What are the required courses for the Bridge program?", ["s", "B", "B", "B", "C"]),
    ("INFO 5200 是不是 Bridge 的必修课", ["s", "B", "B", "B", "C"]),  # a course code is not the program
    ("What are the required courses for Bridge this coming semester?", ["s", "B", "B", "B", "C"]),
    ("Bridge 到底要修多少学分", ["s", "[Bridge|不是问方案，搜课]", "[Bridge|不是问方案，搜课]", "s+B", "s+C"]),
    # Right after an INFO name. 中文：紧跟 INFO 的名字。
    ("INFO Bridge 的必修课有哪些", B5),
    ("INFO Bridge必修课", B5),
    ("信息系统 Bridge 毕业要多少学分", B5),
    ("MSIS Bridge 的核心课", B5),
    ("我读 INFO Bridge，必修课有哪些", B5),
    ("INFO Bridge 第一学期选什么课", B5),
    ("INFO 项目的 Bridge 必修课有哪些", B5),
    ("INFO（Bridge）的必修课有哪些", B5),
    ("What are the core courses for INFO Bridge?", ["B", "B", "B", "B", TWO_EN]),
    ("How many credits do I need for MSIS Bridge?", ["B", "B", "B", "B", TWO_EN]),
    ("INFO bridge required courses", ["B", "B", "B", "B", TWO_EN]),
    # Also with past study, a course provider or 有没有 in the sentence. 中文：句中有本科专业、开课方、「有没有」也认。
    ("我本科是 CS，INFO 5001 是不是 INFO Bridge 的必修课？", B5),
    ("非常想知道 INFO Bridge 的必修课有哪些", B5),
    ("我本科是 CS，Bridge 的必修课有哪些", ["s", "B", "B", "B", "C"]),
    ("INFO Bridge，CSYE 的课能计入毕业学分吗？", B5),
    ("有没有 INFO Bridge 的必修课清单", B5),
    ("Bridge 到毕业要修多少学分", ["s", "B", "B", "B", "s+C"]),
    # Unsure it asks about the plan: Bridge or the search, never the page's general plan.
    # 中文：看不准是不是问方案：给 Bridge 和「搜课」，不再拿页面的普通方案搜。
    ("INFO Bridge 毕业到底要多少学分", ["[Bridge|不是问方案，搜课]"] * 3 + ["s+B", TWO[:-1] + "|不是问方案，搜课]"]),
])
def test_bridge_of_info_reads_as_the_bridge_plan(world, route, query, expected):
    assert [_see(world, route, query, page) for page in PAGES] == expected


# Values copied from main. 中文：照 main 跑出来的写死，旧代码上也该过。
@pytest.mark.parametrize("query,expected", [
    ("我不是 Bridge，INFO 的必修课有哪些", [V, V, "G", "B", TWO]),
    ("我是 INFO 直录，没选 Bridge，必修课有哪些？", [V, V, "G", "B", TWO]),
    ("Bridge 不是我的方向，必修课有哪些", ["s", V, "G", "B", "C"]),
    ("不想读 INFO Bridge，必修课有哪些", ["s", V, "G", "B", "C"]),
    ("非 INFO Bridge 学生的必修课有哪些", ["s", V, "G", "B", "C"]),
    ("Bridge 没选，我的必修课有哪些？", ["s", V, "G", "B", "C"]),
    ("INFO Bridge 的必修课和 INFO 的一样吗？", [V, V, "G", "B", TWO]),
    ("常规班的必修课也包括 INFO Bridge 的课吗？", [V, V, "G", "B", TWO]),
    ("我是 INFO 的，不上 Bridge，必修课有哪些", [V, V, "G", "B", TWO]),
    ("我本科是 CS，INFO 直录（非 Bridge），INFO 5001 是必修吗？", [V, V, "G", "B", TWO]),
    ("我不走 INFO Bridge，必修课有哪些", [V, V, "G", "B", TWO]),
    ("What are the required courses, excluding INFO Bridge?", ["s", V_EN, "G", "B", "C"]),
    ("Bridge 以外还有哪些必修课", ["s", V, "G", "B", "C"]),
    # INFO named elsewhere: may be about someone else or not chosen. 中文：INFO 写在别处的，可能没选它，照旧。
    ("我现在读 INFO，但是没选 Bridge，INFO 5001 是必修吗？", [V, V, "G", "B", TWO]),
    ("我是 Bridge 的，INFO 的必修课有哪些", [V, V, "G", "B", TWO]),
    ("我读 INFO，室友读 Bridge，必修课有哪些", [V, V, "G", "B", TWO]),
    ("INFO 的必修课除了 Bridge 还有哪些", [V, V, "G", "B", TWO]),
    ("I'm in INFO but don't need the Bridge. What are the required courses?", [V_EN, V_EN, "G", "B", TWO_EN]),
    ("What are the required courses for INFO without the Bridge?", [V_EN, V_EN, "G", "B", TWO_EN]),
    ("普通 INFO 和 Bridge 的必修课有什么区别", [V, V, "G", "B", TWO]),
    ("要不要读 Bridge？INFO 必修课差别大吗", [V, V, "G", "B", TWO]),
    ("不确定自己是不是 Bridge，INFO 要修多少学分", [V, V, "G", "B", TWO]),
    ("INFO 的必修课，Bridge 的话要多修什么", [V, V, "G", "B", TWO]),
    ("怎么 bridge 到 INFO 项目，必修课有哪些", [V, V, "G", "B", TWO]),
    ("INFO non-Bridge required courses", [V_EN, V_EN, "G", "B", TWO_EN]),
    ("我是普通 INFO 的，不走 Bridge，要修多少学分", [V[:-1] + "|不是问方案，搜课]"] * 2 + ["s+G", "s+B", TWO[:-1] + "|不是问方案，搜课]"]),
    ("CS Align 的 bridge 课程必修吗", ["[CS Align|其他项目]"] * 5),
    ("INFO Bridge 机器学习方向的课能不能计入 DS 的毕业学分", ["[信息系统（INFO）|数据科学（DS）]"] * 5),
    # 4.11: a search naming INFO Bridge carries the Bridge plan instead of the page's. 中文：点名 INFO Bridge 的搜课带 Bridge 方案。
    ("INFO 的 bridge courses 有哪些", ["s", "s", "s+B", "s+B", "s+B"]),
    ("INFO Bridge 的课", ["s", "s", "s+B", "s+B", "s+B"]),
    ("有没有讲 bridge pattern 的课", ["s", "s", "s+G", "s+B", "s+C"]),
    ("Which courses help bridge the gap for non-CS students?", ["s", "s", "s+G", "s+B", "s+C"]),
    ("桥接课必修吗", ["s", V, "G", "B", "C"]),
    # A verb, or another program. 中文：当动词用，或者说的是别的项目。
    ("必修课里怎么 bridge 数据库和机器学习", ["s", V, "G", "B", "C"]),
    ("哪门必修课 bridge 一下编程和数据库", ["s", V, "G", "B", "C"]),
    ("What are the required courses that bridge the gap to data engineering?", ["s", V_EN, "G", "B", "C"]),
    ("What are the required courses that bridge this gap?", ["s", V_EN, "G", "B", "C"]),
    ("What core courses in INFO bridge the gap between business and technology?", [V_EN, V_EN, "G", "B", TWO_EN]),
    ("Business Analytics bridge 的必修课有哪些", ["s", V, "G", "B", "C"]),
    ("我读 Align，Bridge 要修多少学分", ["[CS Align|不是问方案，搜课]"] * 5),
])
def test_other_bridges_read_as_before(world, query, expected):
    assert [_see(world, "/search", query, page) for page in PAGES] == expected


@pytest.mark.parametrize("query,expected", [
    # Any lone Bridge on an INFO page unless used as a verb. 中文：INFO 页上单独的 Bridge，除了当动词用的都认。
    ("bridge那几门必修要按啥顺序上", "B"), ("BRIDGE 那门基础课算在毕业学分里吗", "B"), ("info bridge那门入门课可以免掉不", "B"),
    ("any courses that bridge the gap between business and coding?", "s+G"), ("有讲 bridge pattern 的课吗", "s+G"),
    ("想找门课 bridge 一下 Python 和机器学习", "s+G"),
])
def test_lone_bridge_on_the_info_general_page(world, query, expected):
    assert _see(world, "/search", query, "INFO+standard") == expected


@pytest.mark.parametrize("page", ["AAI+standard", "CS+standard", "DS"])
@pytest.mark.parametrize("query,info", [
    ("Do INFO Bridge courses meet my graduation requirements?", "Information Systems (INFO)"),
    ("INFO Bridge 课能不能计入 DS 的毕业学分？", "信息系统（INFO）"),
])
def test_another_program_page_still_asks_and_offers_info(world, query, info, page):
    """The re-read must be about INFO. 中文：重判的结果得跟 INFO 有关，不能照页面项目答，按钮里也不能少了 INFO。"""
    seen = _see(world, "/search", query, page)
    assert seen.startswith("[") and info in seen


def test_another_named_program_keeps_the_page_plan_after_a_click(world):
    """CS's bridge is not INFO's pathway. 中文：说的是 CS 的 bridge，点了 INFO 也照页面选的方案。"""
    assert _see(world, "/search", "CS 的 bridge 课哪些是必修", "INFO+standard", ["信息系统（INFO）"]) == "G"


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("query,page,labels", [
    ("INFO Bridge 的必修课有哪些", "CS+standard", ["信息系统（INFO）"]),
    ("What are the core courses for INFO Bridge?", "CS", ["Information Systems (INFO)"]),
    ("INFO Bridge 毕业到底要多少学分", "INFO+standard", ["Bridge"]),
    ("INFO Bridge 毕业到底要多少学分", None, ["Bridge"]),
])
def test_a_click_ends_on_the_bridge_plan_without_asking_which_version(world, route, query, page, labels):
    assert _see(world, route, query, page, labels) == "B"


@pytest.mark.parametrize("route", ROUTES)
def test_search_button_is_the_same_as_a_plain_search(world, monkeypatch, route):
    from api import program_scope as api_scope

    payload = {"query": "INFO Bridge 毕业到底要多少学分", "program_id": "info-ms",
               "plan": _page_plan(world, "info-ms", "standard")}
    *clicked, seen = _what_the_model_gets(world, route, payload, [S_ZH])
    assert seen == [["Bridge", S_ZH]]
    monkeypatch.setattr(api_scope, "resolve_scope", _plain_search)
    # A click keeps the page plan; an unclicked search naming Bridge would carry Bridge's. 中文：点了「搜课」不换方案。
    monkeypatch.setattr(api_scope, "named_pathway", lambda *args: None)
    *plain, _ = _what_the_model_gets(world, route, payload, [])
    assert clicked == plain


@pytest.mark.parametrize("route", ROUTES)
def test_aai_connect_on_a_standard_page_also_asks_instead_of_searching(world, route):
    """The same guard covers Connect. 中文：同一处也管 Connect：普通 AAI 页上问 AAI Connect 的总学分，不再拿普通方案搜。"""
    assert _see(world, route, "AAI Connect 毕业到底要多少学分", "AAI+standard") == f"[Connect|{S_ZH}]"


@pytest.mark.parametrize("query", ["MSIS Bridge 的核心课", "What are the core courses for the MS in Information Systems Bridge?"])
def test_bridge_is_not_reported_as_an_unlisted_program(query):
    from schemas.program_scope import resolve_scope

    assert resolve_scope(query, selected_program="INFO").unlisted_names == ()
