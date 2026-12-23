"""A course search that names one pathway of a site program uses that pathway's plan, not the page's.

中文：搜课的句子点名了本站项目的一条路（INFO Bridge、CS Align、AAI Connect），就用那条路的方案，不用页面选的那份。
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from tests import test_plan_facts as facts
from tests import test_retrieval_decision_parity as parity
from tests.test_n4_program_routes import _post
from tests.test_plan_facts import NOTE_EN, NOTE_ZH, S_ZH, _page_plan, _what_the_model_gets

decision_client, world = parity.decision_client, facts.world
ROUTES = ["/chat", "/search"]
B, A, C = "info-ms-boston-2026-2027-bridge", "cs-ms-boston-2026-2027-align", "aai-ms-boston-2026-2027-connect"
TO = {B: ("info-ms", "INFO Bridge"), A: ("cs-ms", "CS Align"), C: ("aai-ms", "AAI Connect")}
LAST_TURN = {"context_course_ids": ["c-aai-6600"]}


def _payload(state, page, query, **extra):
    program, _, pathway = page.partition("+")
    payload = {"query": query, "program_id": f"{program.lower()}-ms", **extra}
    if pathway:
        payload["plan"] = _page_plan(state, payload["program_id"], pathway)
    return payload


def _plan_block(prompt):
    """The plan block the model gets. 中文：给模型的方案块。"""
    return next(json.loads(line) for line in prompt.splitlines() if line.startswith('{"program_id"'))


def _answer(state):
    return "".join(frame.get("text", "") for frame in state.frames[1:-1])


# Page, sentence, the plan it names. 中文：页面、句子、点名的那份方案。
SWITCH = [
    ("INFO+standard", "INFO Bridge 那边大家一般先上哪门课", B),
    ("CS+standard", "What do INFO Bridge students usually take first?", B),
    ("INFO+standard", "bridge 那边听说挺难的，有啥课推荐", B),
    ("CS+standard", "CS Align 的同学一般先上哪门课", A),
    ("AAI+standard", "What do CS Align students usually take first?", A),
    ("CS+standard", "align 的同学一般先上哪门", A),
    ("AAI+standard", "AAI Connect 的同学一般先上哪门课", C),
    ("DS+standard", "What do AAI Connect students usually take first?", C),
    ("AAI+standard", "CS align 的课推荐几门", A),
    ("INFO+standard", "CS align 的课难不难", A),
    ("AAI+standard", "is connect hard", C),
    ("INFO+standard", "想转去 bridge，要补哪些课", B),
    ("INFO+standard", "how can bridge students skip INFO 5100", B),
    ("CS+standard", "CS Align 方向的课难不难", A),
    ("DS+standard", "info bridge 的课推荐几门", B),
    ("DS+standard", "MSIS bridge 的课推荐几门", B),
    ("CS+standard", "align 方向的课推荐几门", A),
    ("INFO+standard", "INFO 6205 算 bridge 吗", B),
    # Right after 跟, or with CS named, align is still the pathway. 中文：紧跟「跟」，或者点了 CS，照样是路名。
    ("CS+standard", "想跟 align 的同学一起选课", A),
    ("AAI+standard", "跟 CS align 的同学选哪门课比较好", A),
    # Align's own bridge courses, another department's courses, 不知道 as a question. 中文：Align 自己的衔接课、
    # 提到别系的课、「不知道」只是在问，都照样换。
    ("CS+standard", "align 的 bridge 课有顺序吗", A),
    ("CS+standard", "align 能选 DS 的课吗", A),
    ("CS+standard", "CS align 能选 CS 的课吗", A),
    ("CS+standard", "align 和 CS 5800 有关系吗", A),
    ("CS+standard", "我本科学 CS 和数学，align 的课会不会太简单", A),
    ("CS+standard", "align 的课我不太懂怎么选", A),
    ("CS+standard", "If I'm in Align, which courses should I take first?", A),
    ("CS+standard", "Align 的课我没编程基础能跟上吗", A),
    ("AAI+standard", "AAI Connect 我没学过线代能跟上吗？", C),
    ("CS+standard", "What electives should I take in CS Align to prepare for co-op?", A),
    ("CS+standard", "想跟 Align 的同学一起选课，哪门更适合新手？", A),
    ("CS+standard", "what do students from Align usually take first", A),
    ("CS+standard", "帮我算下 align 一般先上哪几门", A),
    ("INFO+standard", "Bridge courses with little homework", B),
    ("CS+standard", "Am I required to take CS 5001 in Align", A),
    ("INFO+standard", "我读 bridge 要上 INFO 5001 吗", B),
    ("AAI+standard", "Connect 的桥课和专业课能一起上吗", C),
    # Its own students, career changers, earlier study. 中文：这条路自己的学生、转专业的、以前学什么。
    ("INFO+standard", "do students in the Bridge track take INFO 5100 first?", B),
    ("INFO+standard", "INFO Bridge 专业的学生先上哪门", B),
    ("CS+standard", "我是转专业的，align 先上什么", A),
    ("CS+standard", "我本科是生物专业的，align 先上哪门", A),
    ("CS+standard", "不知道 align 的课难不难", A),
]


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("page,query,plan_id", SWITCH)
def test_a_named_pathway_replaces_the_page_plan(world, route, page, query, plan_id):
    body = _post(world, route, _payload(world, page, query))
    # Still a search (a filter for 「CS align 的课」), now with the named plan. 中文：仍是搜课，只是换了方案。
    assert body["plan_context"]["plan_id"] == plan_id and body.get("scope", {}).get("action") in (None, "filter")


@pytest.mark.parametrize("page,query,plan_id", SWITCH)
def test_the_model_and_the_student_hear_the_same_pathway(world, page, query, plan_id):
    from db.program_repository import ProgramRepository

    program_id, name = TO[plan_id]
    world.prompts.clear()
    body = _post(world, "/chat", _payload(world, page, query))
    block = _plan_block(world.prompts[-1])
    assert body["plan_context"]["plan_id"] == plan_id
    assert (block["program_id"], block["pathway"]) == (program_id, plan_id.rsplit("-", 1)[1])
    assert block["program_name"] == ProgramRepository(world.conn).get_program(program_id).full_name
    assert block["selection_source"] == (
        "The student's question names this pathway, so the server used its plan, not the one selected on the page. "
        "The app has already told the student so above your answer; do not repeat it.")
    line = (f"You asked about {name}, so this answer uses that plan, not the one selected on this page."
            if query.isascii() else f"你问的是 {name}，下面按这条路的方案答，不是页面上选的那份。")
    assert _answer(world) == f"{line}\n\nfixed answer"
    # 4.10's no-plan section is not set off by this paragraph. 中文：这段话不会带出 4.10 那节「没用到方案」。
    assert "# No program plan used (instructions)" not in world.prompts[-1].splitlines()
    assert not _answer(world).startswith((NOTE_ZH, NOTE_EN))


def test_a_follow_up_on_the_last_courses_also_switches(world):
    body = _post(world, "/chat", _payload(world, "INFO+standard", "这几门里 Bridge 的同学先上哪门好", **LAST_TURN))
    assert body["plan_context"]["plan_id"] == B and body["matched_via"] == "context"


# Page, sentence, extra request fields, clicks. 中文：页面、句子、请求里另加的字段、点的按钮。
KEEP = [
    ("CS+standard", "没走 align，我这种要修桥课吗", {}, []),  # negation 中文：否定
    ("CS+standard", "我没选 CS Align，大家一般先上哪门课", {}, []),
    ("INFO+standard", "别给我推荐 Bridge 的课", {}, []),
    ("AAI+standard", "我没选 AAI Connect，有啥好课推荐", {}, []),
    ("AAI+standard", "不读 connect 的话需要补什么课", {}, []),
    ("CS+standard", "没进 INFO Bridge，有哪些课适合转码", {}, []),
    ("INFO+standard", "Bridge 以外还有哪些课推荐", {}, []),
    ("INFO+standard", "non-bridge MSIS classes", {}, []),
    # Two pathway words. 中文：两个路名。
    ("CS+standard", "INFO Bridge 跟 CS Align 哪条路的课更多", {}, []),
    ("AAI+standard", "Which is lighter, CS Align or AAI Connect?", {}, []),
    ("INFO+standard", "bridge 和 connect 的同学一般先上哪门", {}, []),
    # Set against the ordinary pathway. 中文：跟普通方向比。
    ("AAI+standard", "CS align 的课跟普通 CS 的课差别大吗", {}, []),
    ("INFO+standard", "INFO Bridge 和普通 INFO 的同学先上的课一样吗", {}, []),
    ("INFO+standard", "bridge 和 standard 有什么不一样", {}, []),
    ("INFO+standard", "普通方向能选 bridge 的课吗", {}, []),
    ("CS+standard", "align 和训练营学的东西一样吗", {}, []),
    ("INFO+standard", "bridge 跟训练营比，先学哪门课好", {}, []),
    ("INFO+standard", "is INFO Bridge lighter than a bootcamp", {}, []),
    ("CS+standard", "本科是数学，我该看 cs 还是 cs align 的课表", {}, []),
    ("INFO+standard", "INFO bridge 和 INFO 哪个作业少", {}, []),
    ("AAI+standard", "读 AAI 还是走 connect 轻松", {}, []),
    ("CS+standard", "CS Align，和 CS 比哪个更难？", {}, []),
    ("INFO+standard", "is INFO Bridge better than an MBA", {}, []),
    ("CS+standard", "CS Align/MSCS 选课有什么建议", {}, []),
    ("CS+standard", "MSCS 的课和 align 的课，有推荐吗", {}, []),
    ("CS+standard", "What classes do CS Align students and MSCS students take together?", {}, []),
    ("CS+standard", "CS Align 的选修课和 MSCS 的选修课一样吗？", {}, []),
    ("CS+standard", "would you recommend Align or a bootcamp", {}, []),
    ("INFO+standard", "Trying to decide between INFO Bridge and a coding bootcamp. Any classes to try first?", {}, []),
    # And with another program. 中文：跟别的项目比。
    ("CS+standard", "CS Align 和 MSDS 的课哪个更难？", {}, []),
    ("CS+standard", "CS Align 和 MS in Cybersecurity 哪个适合转码？", {}, []),
    ("CS+standard", "CS Align 和 MSDS 的选课建议", {}, []),
    ("CS+standard", "DS、INFO 以及 CS Align 的课，推荐几门", {}, []),
    # Its courses not wanted. 中文：说了不要它的课。
    ("CS+standard", "CS Align 的课我不要，想看 DS 的课", {}, []),
    ("AAI+standard", "AAI Connect 我没选，怎么选课？", {}, []),
    ("CS+standard", "align 我不考虑，有什么推荐", {}, []),
    ("CS+standard", "CS Align 的课先不考虑，能推荐别的吗", {}, []),
    ("INFO+standard", "Please leave out INFO Bridge courses when suggesting electives.", {}, []),
    ("INFO+standard", "想找门周五的课，Bridge 的先别推给我", {}, []),
    ("AAI+standard", "AAI Connect isn't for me. What other beginner courses are there?", {}, []),
    ("INFO+standard", "Can you filter out Bridge courses and show me what's open on Mondays?", {}, []),
    # Unsure which one. 中文：拿不准自己是哪条。
    ("INFO+standard", "怎么知道自己是不是 bridge", {}, []),
    ("AAI+standard", "不知道我算不算 connect", {}, []),
    ("CS+standard", "怎么知道自己是不是 CS Align？", {}, []),
    ("CS+standard", "我到底算不算 align，先选哪门课", {}, []),
    ("CS+standard", "How do I know I'm in Align? Need to pick classes", {}, []),
    ("CS+standard", "can you check if I'm in Align, need to pick classes", {}, []),
    ("CS+standard", "My letter lists CS 5001. Does that mean I'm in Align?", {}, []),
    ("AAI+standard", "Am I in AAI Connect?", {}, []),
    ("CS+standard", "How do I know if I'm in Align?", {}, []),
    ("AAI+standard", "我是不是 AAI Connect 的学生？选课页面没写", {}, []),
    ("INFO+standard", "是不是被录到 INFO Bridge 了？该怎么选课", {}, []),
    ("INFO+standard", "给我加了门编程基础，这就说明我是 INFO Bridge 吗？还得选啥", {}, []),
    ("AAI+standard", "我被分到 AAI Connect 了吗？系统只让我选两门课", {}, []),
    ("INFO+standard", "Did I get placed in INFO Bridge? My advisor told me to add a programming class.", {}, []),
    ("INFO+standard", "How can I tell if I got into INFO Bridge? I'm trying to pick classes.", {}, []),
    ("AAI+standard", "Does being admitted to AAI mean I'm in Connect? Trying to pick classes.", {}, []),
    ("CS+standard", "我可能是 align 的，该选什么课", {}, []),
    ("CS+standard", "我从 CS Align 转到 MSCS 了，应该怎么选课", {}, []),  # left it 中文：已经转出来了
    ("INFO+standard", "我已经退出 INFO Bridge 了，现在选什么课合适？", {}, []),
    ("CS+standard", "我刚从 align 换出来，该选什么课", {}, []),
    ("INFO+standard", "I left INFO Bridge last term. What electives should I take now?", {}, []),
    ("CS+standard", "我之前读的是 Align，现在有什么课推荐？", {}, []),
    ("CS+standard", "我在读 MSCS，align 的课有推荐吗", {}, []),  # says it is the ordinary one 中文：说了自己是普通方向
    # Used as a verb or a plain word. 中文：当动词、普通词用。
    ("CS+standard", "有没有跟我的实习方向 align 的课", {}, []),
    ("CS+standard", "和我兴趣 align 的课有吗", {}, []),
    ("CS+standard", "does CS align with my interests", {}, []),
    ("INFO+standard", "courses that bridge business and tech", {}, []),
    ("INFO+standard", "想找能 bridge 技术和商业的课", {}, []),
    ("AAI+standard", "how does AAI connect with industry", {}, []),
    ("AAI+standard", "Does AAI Connect with industry partners?", {}, []),
    ("CS+standard", "how do i align my classes with my co-op schedule", {}, []),
    ("CS+standard", "Which courses align best with my interests?", {}, []),
    ("CS+standard", "How can I align courses with my career goals?", {}, []),
    ("INFO+standard", "哪门课讲 Bridge 模式？", {}, []),
    ("AAI+standard", "What courses use McGraw Hill Connect?", {}, []),  # a homework site 中文：交作业的网站
    ("AAI+standard", "how do I connect with classmates in my courses?", {}, []),
    ("INFO+standard", "有没有讲 bridge pattern 的课", {}, []),
    ("CS+standard", "Which courses help bridge the gap for beginners?", {}, []),
    ("CS+standard", "align 和 DS 哪个好", {}, []),  # another program asked about 中文：点了别的项目
    ("CS+standard", "DS align 的课推荐几门", {}, []),
    ("CS+standard", "Cybersecurity Align 的课推荐几门", {}, []),
    ("CS+standard", "我是网络安全专业的，能选 align 的课吗", {}, []),
    ("AAI+standard", "I'm in the MBA program. Can I get elective credit for an AAI Connect class?", {}, []),
    ("CS+standard", "I'm doing a cybersecurity master's, any Align courses worth taking?", {}, []),
    ("INFO+standard", "Business Analytics 的学生能上 INFO Bridge 的课吗", {}, []),
    ("INFO+bridge", "INFO Bridge 那边大家一般先上哪门课", {}, []),  # already on the page 中文：页面本来就是那条路
    ("CS+align", "CS Align 的同学一般先上哪门课", {}, []),
    ("AAI+standard", "跟岗位比较 align 啊，哪门课好", {}, []),  # lone align off a CS page 中文：单独 align、页面不是 CS
    ("AAI+standard", "align 的同学一般先上哪门", {}, []),
    ("CS+standard", "CS Align毕业到底要多少学分", {}, [S_ZH]),  # the search button 中文：点过「搜课」
    ("INFO", "INFO Bridge 那边大家一般先上哪门课", {}, []),  # no plan sent 中文：没带方案
    ("CS", "CS Align 的同学一般先上哪门课", {}, []),
]


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("page,query,extra,labels", KEEP)
def test_everything_else_reads_as_before(world, monkeypatch, route, page, query, extra, labels):
    """Same retrieval, body and prompt as with the named pathway ignored. 中文：跟不认点名时一字不差。"""
    from api import program_scope as api_scope

    payload = _payload(world, page, query, **extra)
    now = _what_the_model_gets(world, route, payload, labels)
    monkeypatch.setattr(api_scope, "named_pathway", lambda *args: None, raising=False)
    assert now == _what_the_model_gets(world, route, payload, labels) and len(now[3]) == len(labels)
    assert (now[0].get("plan_context") or {}).get("plan_id") == (payload.get("plan") or {}).get("plan_id")
    assert "question names this pathway" not in (now[2] or "")  # nor is the model told so 中文：也没跟模型说换了


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("copies", [0, 2])
def test_no_switch_unless_exactly_one_checked_plan(world, monkeypatch, route, copies):
    """Zero or two checked Bridge plans: keep the page's. 中文：Bridge 核得过的方案零份或两份，都照旧用页面的。"""
    from db.program_plan_repository import ProgramPlanRepository

    real = ProgramPlanRepository.list_for_program

    def plans(self, program_id, **kw):
        rows = real(self, program_id, **kw)
        return rows * copies if kw.get("pathway") == "bridge" else rows

    monkeypatch.setattr(ProgramPlanRepository, "list_for_program", plans)
    payload = _payload(world, "INFO+standard", "INFO Bridge 那边大家一般先上哪门课")
    assert _post(world, route, payload)["plan_context"]["plan_id"] == payload["plan"]["plan_id"]


@pytest.mark.parametrize("route", ROUTES)
def test_an_unchecked_draft_beside_it_does_not_count(world, route):
    """中文：旁边另有一份没核过的草稿时，照样换成核过的那份。"""
    from db.program_plan_repository import ProgramPlanRepository

    plans = ProgramPlanRepository(world.conn)
    checked, = plans.list_for_program("info-ms", pathway="bridge")
    plans.store(checked.model_copy(update={"plan_id": "draft", "campus": "seattle", "coverage": "partial",
                                           "review_status": "draft", "checked_by": None, "checked_on": None}))
    assert len(plans.list_for_program("info-ms", pathway="bridge")) == 2
    body = _post(world, route, _payload(world, "INFO+standard", "INFO Bridge 那边大家一般先上哪门课"))
    assert body["plan_context"]["plan_id"] == B


def test_both_paragraphs_when_an_unlisted_program_is_named(world, monkeypatch):
    """Forced into a plan question, so the unlisted-program paragraph shows too; it comes first.
    中文：强制当成问方案，让「没收录」那段也出现；两段都要，原来那段在前。"""
    from api import program_scope as api_scope

    real = api_scope.resolve_scope
    monkeypatch.setattr(api_scope, "resolve_scope", lambda *a, **kw: replace(
        real(*a, **kw), plan_question=True, unlisted_names=("Business Analytics",)))
    world.prompts.clear()
    body = _post(world, "/chat", _payload(world, "INFO+standard",
                                          "INFO Bridge 那边大家一般先上哪门课"))
    assert body["plan_context"]["plan_id"] == B
    assert _answer(world).startswith("本站没有收录") and _answer(world).endswith(
        "的要求。\n\n你问的是 INFO Bridge，下面按这条路的方案答，不是页面上选的那份。\n\nfixed answer")
    assert "# No program plan used (instructions)" not in world.prompts[-1].splitlines()
