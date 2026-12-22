"""AAI standard and Connect plans: shape, source audit, draft, question scope and import.

中文：AAI 普通方案和 Connect 方案的结构、来源核对、草案、问句范围与导入；不读真实网页，用自拼的小表格。
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from schemas.plan_draft import DraftCourse, evaluate_draft
from schemas.program_plan import ProgramPlan
from schemas.program_scope import resolve_scope
from schemas.program_source import SourceCapture
from tests import test_retrieval_decision_parity as parity

decision_client = parity.decision_client
ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "data/program_plan_seed/boston_2026_2027_aai_rules.json"
CORE = ["AAI 6600", "AAI 6610", "AAI 6620", "AAI 6630"]
RESTRICTED = ["AAI 6640", "AAI 6650", "AAI 6655", "AAI 6665", "AAI 6740", "AAI 6790", "AAI 6850", "AAI 6900",
              "AAI 6983"]
POOL = ["AAI 6640", "AAI 6650", "AAI 6665", "AAI 6740", "AAI 6790", "AAI 6850", "AAI 6900"]
CHAT_POOL = ["AAI 6640", "AAI 6650", "AAI 6655", "AAI 6665", "AAI 6740", "AAI 6790", "AAI 6850", "AAI 6900"]
CONCENTRATIONS = [
    ("AI for 3D Imaging", ["AAI 6710", "AAI 6720", "AAI 6730"], "one", 3, POOL),
    ("Conversational AI and Chatbots", ["AAI 6660", "AAI 6670"], "two", 6, CHAT_POOL),
    ("Machine Learning for Cybersecurity", ["AAI 6680", "AAI 6690"], "two", 6, POOL),
]


def documents():
    return json.loads(SEED.read_text(encoding="utf-8"))


def plans():
    return [ProgramPlan.model_validate(item) for item in documents()]


def fake_page(connect: bool, total: int) -> str:
    """Rows as the catalog lays them out, not a copy of the page. 中文：照目录版式拼的小表格，不是原网页。"""
    def table(heading, rows, tag="h2"):
        return f"<{tag}>{heading}</{tag}><table class=\"sc_courselist\">" + "".join(
            f"<tr><td>{row}</td></tr>" for row in rows) + "</table>"
    title = "Applied AI—Connect, MPS (Boston)" if connect else "Applied AI, MPS (Boston)"
    page = f"<h1>{title}</h1><p>2026-2027 Edition</p>"
    if connect:
        page += table("Connect Courses", ["AAI 5015 Mathematical Concepts 3", "AAI 5025 Python 3",
                                          "AAI 5035 Research 3"])
    restricted = ["Restricted Electives 6"] if connect else [
        "Restricted Electives", "Complete six semester hours from the following: 6"]
    page += table("Core Courses", ["Complete the following:", *(f"{c} Title 3" for c in CORE), *restricted,
                                   *RESTRICTED, "Capstone", "AAI 6980 Integrated Experiential Capstone 4"])
    page += f"<p>{total} total semester hours required<br/>Minimum 3.000 GPA required</p>"
    for name, fixed, count, hours, pool in CONCENTRATIONS:
        page += table(f"{name} Concentration", ["Complete the following:", *(f"{c} Title 3" for c in fixed),
                                                f"Complete {count} of the following: {hours}", *pool], "h3")
    page += table("Electives Option", ["Complete any graduate-level courses in lieu of a concentration."], "h3")
    page += table("Optional Experiential Learning Opportunities", [
        "Co-op", "This option requires 1 additional semester hour of credit.", "INT 6200 Preparation 1",
        "COP 6945 Full Time 0", "or COP 6946 Global", "or COP 6954 Half-Time", "Integrative Experiential Learning",
        "This option substitutes for 3 semester hours of restricted elective credits, or requires 3 additional hours.",
        "INT 6943 IEL 3"])
    return page


@pytest.fixture
def fingerprints(monkeypatch):
    """Pin the fingerprints to the fake pages; call it to pin a changed page. 中文：把指纹换成自拼页面的；也可以换成改过的页面。"""
    from scripts import audit_program_rule_sources as audit

    def pin(index, page):
        tables = audit.tables_by_heading(page.encode())
        monkeypatch.setitem(audit.AAI_TABLES_SHA256, ("standard", "connect")[index], audit.tables_fingerprint(tables))

    for index in (0, 1):
        pin(index, fake_page(index == 1, 43 if index else 34))
    return pin


def fake_source(tmp_path, index, *, page=None):
    data = documents()[index]
    plan = ProgramPlan.model_validate(data)
    content = (page or fake_page(plan.pathway == "connect", 43 if plan.pathway == "connect" else 34)).encode()
    digest = hashlib.sha256(content).hexdigest()
    data["source_html_sha256"] = digest
    plan = ProgramPlan.model_validate(data)
    metadata = SourceCapture(url=plan.source_url, catalog_year=plan.catalog_year, sha256=digest,
                             captured_at=datetime(2026, 12, 22, tzinfo=UTC), byte_count=len(content),
                             page_title=plan.source_title.removesuffix(", 2026-2027 Edition"))
    (tmp_path / f"{digest}.html").write_bytes(content)
    (tmp_path / f"{digest}.json").write_text(metadata.model_dump_json(), encoding="utf-8")
    return plan


def credits(node) -> int:
    """Catalog hours of the curated tree, counting each course leaf at 3 and the capstone at 4.
    中文：按目录学分合计；选课组按最低学分，可选分支和文字条件不计。
    """
    if node.kind == "course":
        return 4 if node.course_code == "AAI 6980" else 3
    if node.kind == "select":
        return node.min_credits
    if node.kind == "any_of":
        values = {credits(child) for child in node.children if child.kind != "condition"}
        assert len(values) == 1
        return values.pop()
    if node.kind == "all_of":
        return sum(credits(child) for child in node.children)
    return 0


def test_both_plans_validate_with_expected_scope_and_manifest():
    standard, connect = plans()
    assert [(p.plan_id, p.pathway) for p in (standard, connect)] == [
        ("aai-ms-boston-2026-2027-standard", "standard"), ("aai-ms-boston-2026-2027-connect", "connect")]
    for plan in (standard, connect):
        assert (plan.program_id, plan.campus, plan.catalog_year, plan.concentration) == (
            "aai-ms", "boston", "2026-2027", None)
        assert (plan.coverage, plan.review_status, plan.checked_by, str(plan.checked_on)) == (
            "partial", "source_checked", "claude-source-crosscheck", "2026-12-22")
    manifest = [SourceCapture.model_validate(item) for item in json.loads(
        (SEED.parent / "boston_2026_2027_aai_source_manifest.json").read_text(encoding="utf-8"))]
    by_hash = {item.sha256: item for item in manifest}
    for plan in (standard, connect):
        source = by_hash[plan.source_html_sha256]
        assert (source.url, source.catalog_year, source.captured_at.date()) == (
            plan.source_url, plan.catalog_year, plan.captured_on)
        assert plan.source_title == f"{source.page_title}, 2026-2027 Edition"


def test_credits_add_up_and_connect_adds_nine():
    standard, connect = plans()
    assert credits(standard.requirements) == 12 + 6 + 4 + 12 == 34
    assert credits(connect.requirements) == 34 + 9
    assert [n.course_code for n in connect.requirements.children[0].children] == ["AAI 5015", "AAI 5025", "AAI 5035"]
    assert "总共 34 学分" in standard.requirements.children[4].label and "3.000" in standard.requirements.children[4].label
    assert "总共 43 学分" in connect.requirements.children[5].label


@pytest.mark.parametrize("index", [0, 1])
def test_concentrations_keep_each_page_pool_and_electives_stays_unverified(index):
    plan = plans()[index]
    options = next(n for n in plan.requirements.children if n.kind == "any_of")
    *branches, electives = options.children
    assert electives.kind == "condition" and "CPS" in electives.label
    shapes = []
    for branch, (name, fixed, count, hours, pool) in zip(branches, CONCENTRATIONS, strict=True):
        *courses, chosen = branch.children
        assert branch.label == f"{name} 方向" and [n.course_code for n in courses] == fixed
        assert (chosen.min_courses, chosen.min_credits, chosen.course_codes) == (
            {"one": 1, "two": 2}[count], hours, pool)
        shapes.append((tuple(fixed), chosen.min_courses, tuple(chosen.course_codes)))
    # The page gives 3D and Cybersecurity the same pool; the directions still differ in fixed courses and count.
    # 中文：网页上 3D 和网络安全两个方向候选相同，但固定课和门数不同；只有聊天机器人方向多 AAI 6655。
    assert len(set(shapes)) == 3
    assert "AAI 6655" in branches[1].children[-1].course_codes
    assert not any("AAI 6655" in b.children[-1].course_codes for b in (branches[0], branches[2]))
    assert not any("AAI 6983" in b.children[-1].course_codes for b in branches)


@pytest.mark.parametrize("index", [0, 1])
def test_source_audit_accepts_matching_tables(tmp_path, fingerprints, index):
    from scripts.audit_program_rule_sources import audit_plan

    result = audit_plan(fake_source(tmp_path, index), tmp_path)
    assert result["coverage"] == "partial" and "whole rule tree" in result["checks"][0]


def _swap_pools(options):
    first, second = options[0]["children"][-1], options[1]["children"][-1]
    first["course_codes"], second["course_codes"] = second["course_codes"], first["course_codes"]


def _relabel(node, old, new):
    assert old in node["label"]
    node["label"] = node["label"].replace(old, new)


# Each change breaks one thing the page fixes. r: the root; c: top-level groups after the Connect group; o: directions.
# 中文：每项只改坏一处。r 是根，c 是 Connect 组之后的顶层各组，o 是方向四选一的各项。
TAMPERS = {
    "core-missing": lambda r, c, o: c[0]["children"].pop(),
    "pool-extra": lambda r, c, o: c[1]["course_codes"].append("AAI 6962"),
    "credits": lambda r, c, o: c[1].update(min_credits=9),
    "extra-group": lambda r, c, o: r["children"].append({**c[1], "label": "多出来的一组"}),
    "capstone": lambda r, c, o: c[2].update(course_code="AAI 6983"),
    "swap-pools": lambda r, c, o: _swap_pools(o),
    "direction-name": lambda r, c, o: o[0].update(label="AI for 2D Imaging 方向"),
    "direction-fixed": lambda r, c, o: o[0]["children"][0].update(course_code="AAI 6711"),
    "direction-count": lambda r, c, o: o[0]["children"][-1].update(min_courses=2),
    "electives-rule": lambda r, c, o: o[-1].update(kind="unmodeled"),
    "coop-and": lambda r, c, o: c[5]["children"][0]["children"][1].update(kind="all_of"),
    "coop-code": lambda r, c, o: c[5]["children"][0]["children"][1]["children"][1].update(course_code="COP 6947"),
    "iel-code": lambda r, c, o: c[6]["children"][0].update(course_code="INT 6944"),
    # The shapes and labels the first audit let through. 中文：上一版核对放过的那几类。
    "root-or": lambda r, c, o: r.update(kind="any_of"),
    "core-or": lambda r, c, o: c[0].update(children=[
        {"kind": "any_of", "label": "二选一", "children": c[0]["children"][:2]}, *c[0]["children"][2:]]),
    "excluded": lambda r, c, o: c[1].update(excluded_course_codes=["AAI 6655"]),
    "ranges": lambda r, c, o: c[1].update(course_ranges=[{"start": "AAI 7000", "end": "AAI 7100"}]),
    "subject": lambda r, c, o: o[0]["children"][-1].update(subject_codes=["CS"]),
    "extra-optional": lambda r, c, o: r["children"].insert(-1, {**c[6], "label": "多一个可选"}),
    "course-credit": lambda r, c, o: _relabel(c[0]["children"][0], "3 学分", "4 学分"),
    "capstone-credit": lambda r, c, o: _relabel(c[2], "4 学分", "3 学分"),
    "group-credit": lambda r, c, o: _relabel(c[3], "共 12 学分", "共 15 学分"),
    "gpa": lambda r, c, o: _relabel(c[4], "3.000", "2.000"),
    "iel-credit": lambda r, c, o: c[6].update(activate_when=c[6]["activate_when"].replace("顶替 3", "顶替 6")),
    # Numbers in any group label, whole numbers only, nothing after the GPA. 中文：组标签的学分按整个数比，GPA 后不能再有数字。
    "prep-group-credit": lambda r, c, o: _relabel(c[5]["children"][0], "1 学分", "2 学分"),
    "decimal-credit": lambda r, c, o: _relabel(c[3], "共 12 学分", "共 1.12 学分"),
    "gpa-tail": lambda r, c, o: _relabel(c[4], "3.000", "3.0001"),
    # 「N学分」 without a space, credits in a note, and course counts. 中文：学分不带空格、说明里写学分、标签里写门数。
    "credit-no-space": lambda r, c, o: _relabel(c[0], "共 12 学分", "共 15学分"),
    "credit-in-note": lambda r, c, o: _relabel(r["children"][-1], "都没有核验", "都没有核验，另加 3 学分"),
    "count-in-label": lambda r, c, o: _relabel(c[0], "核心课", "核心课四门"),
    "count-in-digits": lambda r, c, o: _relabel(c[0], "核心课", "核心课 4 门"),
    "total-gone": lambda r, c, o: c[4].update(label=re.sub(r"总共 \d+ 学分", "学分见目录", c[4]["label"])),
}
# Each changes courses, counts, credits or what is required. 中文：每项都改了课、门数、学分或必修选修。
PAGE_TAMPERS = {
    "page-total": ("total semester", "1 total semester"),
    "page-gpa": ("Minimum 3.000", "Minimum 2.000"),
    "page-course-credit": ("AAI 6600 Title 3", "AAI 6600 Title 8"),
    "page-fixed-credit": ("AAI 6660 Title 3", "AAI 6660 Title 8"),
    "page-coop-credit": ("INT 6200 Preparation 1", "INT 6200 Preparation 8"),
    "page-iel": ("substitutes for 3", "substitutes for 6"),
    "page-extra-table": ("<h3>Electives Option", "<h2>Additional Required Courses</h2><table class=\"sc_courselist\">"
                         "<tr><td>AAI 6600 Title 3</td></tr></table><h3>Electives Option"),
    "page-core-pick": ("Complete the following:", "Complete three of the following:"),
    "page-extra-pick": ("Complete one of the following: 3", "Complete one of the following: 3</td></tr><tr><td>AAI 6983"
                        "</td></tr><tr><td>Complete one of the following: 3"),
    "page-or-dropped": ("or COP 6946", "COP 6946"),
    "page-electives-course": ("<tr><td>Complete any", "<tr><td>AAI 6600 Title 3</td></tr><tr><td>Complete any"),
    "page-two-amounts": ("Restricted Electives", "Restricted Electives 6</td></tr><tr><td>Restricted Electives"),
}


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize("index,tamper", [(i, t) for i in (0, 1) for t in PAGE_TAMPERS])
def test_changed_page_stops_the_audit(tmp_path, fingerprints, index, tamper, pinned):
    """The old fingerprint stops it. With the fingerprint updated but the plan left alone, the rule tree must.
    中文：指纹没更新，指纹那层就停；指纹换成新页面的、方案却没改（像是忘了改方案），规则树那层要拦住。
    """
    from scripts.audit_program_rule_sources import TablesChangedError, audit_plan

    old, new = PAGE_TAMPERS[tamper]
    page = fake_page(index == 1, 43 if index else 34)
    assert old in page
    page = page.replace(old, new, 1)
    if pinned:
        fingerprints(index, page)
    with pytest.raises((ValueError, StopIteration, KeyError)) as caught:
        audit_plan(fake_source(tmp_path, index, page=page), tmp_path)
    # Total and GPA sit outside the tables; the label check catches them. 中文：总学分和 GPA 不在课表里，由标签那层拦。
    assert isinstance(caught.value, TablesChangedError) is (not pinned and tamper not in ("page-total", "page-gpa"))


def test_wording_alone_passes_once_the_fingerprint_is_updated(tmp_path, fingerprints):
    from scripts.audit_program_rule_sources import audit_plan

    page = fake_page(False, 34).replace("in lieu of a concentration", "instead of a concentration")
    fingerprints(0, page)
    audit_plan(fake_source(tmp_path, 0, page=page), tmp_path)


def test_each_page_has_its_own_fingerprint_and_the_order_counts():
    from scripts.audit_program_rule_sources import AAI_TABLES_SHA256, tables_fingerprint

    assert len(set(AAI_TABLES_SHA256.values())) == 2
    assert tables_fingerprint({"A": ["1"], "B": ["2"]}) != tables_fingerprint({"B": ["2"], "A": ["1"]})


@pytest.mark.parametrize("changed", [True, False])
def test_command_line_shows_a_new_fingerprint_and_no_other_detail(tmp_path, monkeypatch, capsys, changed):
    """中文：课表变了，命令行打出新指纹；别的错只报类型，不带细节。"""
    from scripts import audit_program_rule_sources as audit

    def stop(*_args):
        raise (audit.TablesChangedError if changed else ValueError)("detail abc123")

    monkeypatch.setattr(audit, "audit_plan", stop)
    monkeypatch.setattr("sys.argv", ["audit", "--plan-file", str(SEED), "--source-dir", str(tmp_path)])
    assert audit.cli() == 1
    assert ("abc123" in capsys.readouterr().out) is changed


@pytest.mark.parametrize("index,tamper", [(i, t) for i in (0, 1) for t in TAMPERS]
                         + [(1, "connect-course"), (1, "connect-credit")])
def test_source_audit_rejects_one_changed_group(tmp_path, fingerprints, index, tamper):
    from scripts.audit_program_rule_sources import TablesChangedError, audit_plan

    plan = fake_source(tmp_path, index)
    data = plan.model_dump(mode="json")
    root = data["requirements"]
    children = root["children"]
    if tamper == "connect-course":
        children[0]["children"][1]["course_code"] = "AAI 5045"
    elif tamper == "connect-credit":
        _relabel(children[0]["children"][0], "3 学分", "4 学分")
    elif tamper in TAMPERS:
        TAMPERS[tamper](root, children[index:], children[index + 3]["children"])
    with pytest.raises((ValueError, StopIteration)) as caught:
        audit_plan(ProgramPlan.model_validate(data), tmp_path)
    assert not isinstance(caught.value, TablesChangedError)


@pytest.mark.parametrize("page", [
    fake_page(True, 34),  # Caught by the page title. 中文：页面标题先拦下。
    fake_page(True, 34).replace("Applied AI—Connect, MPS (Boston)", "Applied AI, MPS (Boston)"),
])
def test_audit_rejects_standard_plan_against_connect_page(tmp_path, fingerprints, page):
    from scripts.audit_program_rule_sources import audit_plan

    fingerprints(0, page)  # Even with the fingerprint pinned to it. 中文：指纹也换成这一页，照样要拦下。
    with pytest.raises(ValueError):
        audit_plan(fake_source(tmp_path, 0, page=page), tmp_path)


def test_draft_with_all_required_courses_is_not_a_pass_when_only_electives_option_remains():
    """Old code can run this: only the standard plan and the existing draft API.
    中文：旧代码也能跑：只用普通方案和现有草案接口。必修齐了、方向这一组只剩核不了的选修代替，不能算通过。
    """
    standard = ProgramPlan.model_validate(documents()[0])
    taken = [DraftCourse(course_id=c, code=c, name=c, credits=4 if c == "AAI 6980" else 3)
             for c in [*CORE, "AAI 6640", "AAI 6650", "AAI 6980"]]
    result = evaluate_draft(standard, taken)
    options = result.root.children[3]
    assert options.kind == "any_of" and options.status == "unknown"
    assert result.root.status != "met"
    # Restricted picks also sit in concentration pools, so that group may be "unknown" (possible double counting).
    # 中文：限选的课也在方向候选里，那一组可能因重复计入是 unknown；这里只要求核心和毕业项目已满足。
    assert (result.root.children[0].status, result.root.children[2].status) == ("met", "met")


@pytest.mark.parametrize("query,selected", [
    ("AAI Connect 的必修课有哪些", None),
    ("aai connect 的必修课有哪些", None),
    ("Connect 路径第一学期选什么", "AAI"),
    ("我是 connect 的，第一学期选什么", "AAI"),
    ("What are the core courses of the Applied AI Connect program?", None),
    ("What are the core courses of the Applied AI—Connect program?", "AAI"),
    ("What are the required courses for Connect?", "AAI"),
    # More wordings. 中文：更多说法。
    ("AAI CONNECT 的核心课是哪些", None),
    ("Applied AI connect 项目要修哪些课", None),
    ("应用人工智能的 Connect 必修课", None),
    ("我是 CONNECT 学生，第一学期选什么", "AAI"),
    ("connect 路径要修哪些核心课", "AAI"),
    ("What are the core courses for AAI-Connect?", None),
    ("what are the required courses for the Connect pathway", "AAI"),
    ("aai connect first semester courses", None),
    ("Connect 项目毕业要求是什么", "AAI"),
    ("I'm in AAI Connect. What are my core courses?", None),
])
def test_connect_questions_name_the_connect_pathway(query, selected):
    decision = resolve_scope(query, selected_program=selected)
    assert (decision.action, decision.program, decision.pathway) == ("plan", "AAI", "connect")


@pytest.mark.parametrize("query,selected", [
    ("How do AAI courses connect to robotics?", None),
    ("does AAI connect with industry", "AAI"),
    ("Does AAI Connect with industry partners?", "AAI"),
    ("connect me with an AAI advisor", "AAI"),
    ("Connect me with someone about AAI core courses", "AAI"),
    ("必修课之间怎么 connect 起来", "AAI"),
    ("AAI 的必修课有哪些", None),
    ("What are the core courses of the Cybersecurity Align program?", None),
    # More wordings. 中文：更多说法。
    ("How does AAI 6610 connect to AAI 6620?", "AAI"),
    ("Can I connect with AAI alumni?", None),
    ("AAI 必修课怎么 connect 起来", "AAI"),
    ("这些必修课能 connect 上业界项目吗", "AAI"),
    ("Help me CONNECT the core courses to my capstone", "AAI"),
    ("I want to connect my AAI electives to industry", "AAI"),
    ("Which core courses connect best with co-op?", None),
    ("必修课和选修课怎么 connect 在一起", "AAI"),
    ("Connecting AAI core courses with research", None),
    ("AAI 的必修课和 connected systems 有关吗", None),
])
def test_ordinary_connect_is_not_a_pathway(query, selected):
    decision = resolve_scope(query, selected_program=selected)
    assert decision.pathway is None and "plan:AAI-Connect" not in decision.candidates


def test_connect_from_another_program_asks_instead_of_answering_with_it():
    decision = resolve_scope("Connect 路径的必修课有哪些", selected_program="CS")
    assert decision.action == "clarify" and "plan:AAI-Connect" in decision.candidates
    picked = resolve_scope("Connect 路径的必修课有哪些", selected_program="CS", choices=["plan:AAI-Connect"])
    assert (picked.program, picked.pathway) == ("AAI", "connect")
    # Like CS Align: two plan buttons, never a program button mixed with a plan button.
    # 中文：跟 CS Align 一样只给「AAI Connect」「其他项目」，不再混一个项目按钮。
    named = resolve_scope("AAI Connect 的必修课有哪些", selected_program="CS")
    assert named.candidates == ("plan:AAI-Connect", "other_program")


ASK, TWO = ("plan:AAI-Connect", "other_program"), ("plan:AAI-standard", "plan:AAI-Connect")


CON = ("plan", "AAI", "connect", ())


# One or two sentences per rule. 中文：每条规则留一两句。
@pytest.mark.parametrize("page,query,expected", [
    # Right after an AAI name. 中文：紧跟 AAI。
    ("AAI", "How do the core courses in AAI Connect work?", CON),  # capitalised
    ("AAI", "list the required classes in aai-connect by term", CON),  # hyphen
    ("AAI", "核心课怎么在 AAI connect 起来", ("plan", "AAI", None, ())),  # verb tail
    ("AAI", "How do the core courses in AAI connect in practice?", ("clarify", None, None, TWO)),  # question
    ("AAI", "does AAI connect with employers in its required courses", ("clarify", None, None, TWO)),  # "with"
    ("AAI", "how do i finish the core courses in aai connect in boston?", CON),  # "i" is the subject
    (None, "which courses are required for aai connect", CON),
    # Not after AAI, rules 1–7 in order. 中文：不跟在 AAI 后面，按第 1–7 条。
    ("AAI", "i'm switching to connect, what are the required courses", CON),
    ("AAI", "我刚被connect录了，想看看培养方案", CON),
    ("AAI", "can the core courses connect me with employers", ("plan", "AAI", None, ())),
    ("AAI", "必修课太多了，想找人 connect 下", ("plan", "AAI", None, ())),
    ("AAI", "必修课上 connect 一下同学", ("plan", "AAI", None, ())),  # only the tail says verb
    ("AAI", "Do students need Connect to graduate and what are the core courses?", CON),  # "to graduate" is no tail
    ("AAI", "核心课和选修课怎么互相 connect", ("plan", "AAI", None, ())),
    ("AAI", "core courses connect pathway", CON),
    ("AAI", "请问 connect 路径的必修课有哪些", CON),
    ("AAI", "AAI core courses Connect", ("clarify", None, None, TWO)),  # capitalised after a subject
    ("AAI", "what core courses does connect have", CON),
    ("AAI", "想问一下connect有哪些必修呀", CON),
    ("AAI", "connect下学期有哪些必修课", CON),
    ("AAI", "请问connect下学期有哪些必修课", CON),
    ("AAI", "Connect: what are my core courses?", CON),
    ("AAI", "connect，第一学期选什么", CON),
    ("AAI", "connect 学长了解一下第一学期选什么课", ("plan", "AAI", None, ())),
    ("AAI", "核心课里 Connect 多几门", CON),
    ("AAI", "核心课里 connect 多几门", ("clarify", None, None, TWO)),
    ("AAI", "Connect 路径有哪些核心课，核心课里 connect 多几门", CON),  # one clear name is enough
    # Whether it is a plan question and which program. 中文：是不是问方案、问的是哪个项目。
    ("AAI", "Is AAI 5015 required for Connect?", CON),
    (None, "Connect 路径的必修课有哪些", ("clarify", None, None, ASK)),
    ("CS", "想问一下connect有哪些必修呀", ("clarify", None, None, ASK)),
    ("CS", "AAI Connect 的课程里，哪些是必修？", ("clarify", None, None, ASK)),
    (None, "在connect读书的话，CS 的课可以算进毕业学分吗", ("clarify", None, None, ASK)),
    (None, "AAI Connect 的课有哪些", ("filter", None, None, ())),
    (None, "我是 AAI Connect 学生，CS 的必修课有哪些？", ("plan", "CS", None, ())),
    (None, "AAI Connect 和 DS 的必修课有什么区别", ("clarify", None, None, ("program:AAI", "program:DS"))),
    (None, "Align 和 Connect 的必修课有什么不同", ("clarify", None, None, ("plan:CS-Align", "other_program"))),
    (None, "我是 CS 的学生，Connect 的必修课有哪些", ("clarify", None, None, ASK)),  # identity is not a target
    ("CS", "AAI Connect 的机器学习方向必修课有哪些", ("clarify", None, None, ASK)),  # nor is a topic
    # Both paths, or unsure which. 中文：两条都说到、或拿不准是哪条。
    ("AAI", "我不确定是普通 AAI 还是 Connect，必修课有哪些？", ("clarify", None, None, TWO)),
    ("CS", "AAI 和 AAI Connect 的必修课有什么区别", ("clarify", None, None, TWO)),
    ("AAI", "Connect 的必修课跟 AAI 的有什么区别", ("clarify", None, None, TWO)),
    ("AAI", "必修课怎么选，我不确定自己是不是 Connect", ("clarify", None, None, TWO)),
    ("CS", "AAI Connect 比普通版多哪些必修课", ("clarify", None, None, TWO)),
    ("AAI", "我是 AAI 的学生，Connect 的必修课有哪些", CON),
    ("AAI", "我是 AAI Connect 的，不确定 AAI 5015 是不是必修课", CON),
    ("AAI", "AAI Connect 核心课和限选课有啥区别", CON),
    ("AAI", "不知道 Connect 的必修课有哪些", CON),
    # Another AAI is not a comparison unless linked. 中文：另提一次 AAI 不等于比较，中间要有连接、比较的词。
    ("AAI", "i'm in the connect cohort for AAI, what are the required courses", CON),
    ("AAI", "AAI 选了 Connect，第一学期选什么", CON),
    # A negation asks. 中文：否定要问，不能照 Connect 答。
    ("AAI", "我不是 Connect 的，必修课有哪些", ("clarify", None, None, TWO)),
    ("AAI", "I'm not in connect, what are the core courses", ("clarify", None, None, TWO)),
    ("AAI", "i did not take any prereqs before starting connect, what are the core courses", CON),  # too far away
    ("AAI", "AAI 5015 是不是 Connect 的必修课", CON),  # 「是不是」 is not 「不是」
    # Unsure which path. 中文：拿不准自己是哪条。
    ("AAI", "第一学期没让我修基础课，是不是说明我没进 Connect 啊", ("clarify", None, None, TWO)),
    ("AAI", "the core courses depend on whether connect applies to me", ("clarify", None, None, TWO)),
    ("AAI", "how do i tell whether i'm in connect from the program requirements", ("clarify", None, None, TWO)),
    ("AAI", "Unsure if I'm in connect, what are the core courses?", ("clarify", None, None, TWO)),
    ("AAI", "我是否属于 Connect，必修课有哪些", ("clarify", None, None, TWO)),
    ("AAI", "怎么知道录取的是 Connect，必修课有哪些", ("clarify", None, None, TWO)),
    ("AAI", "我可能是 Connect，必修课有哪些", ("clarify", None, None, TWO)),
    ("AAI", "what are the core courses if i'm in connect", CON),  # a plain "if" is a condition
    # Other names for the standard path, and both paths. 中文：普通路径的别的说法、两条都问。
    ("AAI", "connect 和直录的培养方案能发我各一份吗", ("clarify", None, None, TWO)),
    ("AAI", "core courses for both tracks, connect included", ("clarify", None, None, TWO)),
    ("AAI", "What are the core courses for both paths? I'm in Connect.", ("clarify", None, None, TWO)),
    ("AAI", "Connect 和另一套方案的必修课差在哪", ("clarify", None, None, TWO)),
    ("AAI", "What are the core courses for regular and Connect tracks?", ("clarify", None, None, TWO)),
    ("AAI", "What are the core courses for non-Connect students?", ("clarify", None, None, TWO)),
    # Lowercase after AAI. 中文：紧跟 AAI 的小写 connect。
    ("AAI", "how do the core courses in AAI connect to what you actually do", ("clarify", None, None, TWO)),
    ("AAI", "list any of the AAI connect program requirements", CON),
    # A lone connect. 中文：单独的 connect。
    ("AAI", "how early can connect students start taking core courses?", ("clarify", None, None, TWO)),
    ("AAI", "我走的是 connect，必修课有哪些", CON),
    ("AAI", "核心课咋 connect 实际项目", ("plan", "AAI", None, ())),
])
def test_connect_reading_table(page, query, expected):
    d = resolve_scope(query, selected_program=page)
    assert (d.action, d.program, d.pathway, d.candidates) == expected


@pytest.mark.parametrize("query", ["What are the core courses for the MS in Connect?", "MPS in Connect 的必修课"])
def test_connect_is_not_reported_as_an_unlisted_program(query):
    """A name or unsure connect holds its place. 中文：判成路径名或拿不准的 connect 占住位置，不报成没收录的项目。"""
    assert resolve_scope(query, selected_program="AAI").unlisted_names == ()


# Without connect nothing changes; values copied from main. The two 「Align方向的必修课」 rows were wrong on main: they
# answered from the page's or the standard CS plan, so they now ask about CS Align.
# 中文：没有 connect 的句子跟 main 一样，期望值照 main 跑出来的写死。「Align方向的必修课」两条在 main 上是错的（照页面的或普通 CS
# 方案答），现在改成问是不是 CS Align。
@pytest.mark.parametrize("page,query,expected", [
    (None, "CS Align 的课里哪些是必修", ("filter", None, None, (), ("CS",))),
    ("AAI", "Align方向的必修课有哪些", ("clarify", None, None, ("plan:CS-Align", "other_program"), ())),
    (None, "CS Align方向的必修课有哪些？", ("clarify", None, None, ("plan:CS-Align", "other_program"), ())),
    (None, "我不确定是普通 CS 还是 Align，必修课有哪些", ("clarify", None, None, ("plan:CS-standard", "plan:CS-Align"), ())),
    ("AAI", "how do cs courses align with industry", ("filter", None, None, (), ("CS",))),
    ("DS", "AAI 的课能算进 DS 的毕业学分吗", ("plan", "DS", None, (), ())),
    ("CS", "AI方向的必修课有哪些", ("plan", "CS", None, (), ())),
])
def test_align_without_connect_matches_main(page, query, expected):
    d = resolve_scope(query, selected_program=page)
    assert (d.action, d.program, d.pathway, d.candidates, d.include) == expected


@pytest.mark.parametrize("query", ["AAI-Connect 的课有哪些", "AAI 的 Connect 的课有哪些", "AAI—Connect 的课有哪些"])
def test_any_joiner_between_aai_and_connect_reads_like_a_space(query):
    """A department search stays one AAI group. 中文：按院系搜课时，连字符、破折号、「的」跟空格判得一样。"""
    expected = resolve_scope("AAI Connect 的课有哪些")
    assert (expected.action, expected.include) == ("filter", ("AAI",))
    decision = resolve_scope(query)
    fields = ("action", "include", "exclude")
    assert [getattr(decision, f) for f in fields] == [getattr(expected, f) for f in fields]


@pytest.mark.parametrize("query,from_page", [
    ("Connect 路径第一学期选什么", True), ("我是 connect 的，第一学期选什么", True),
    ("AAI Connect 的必修课有哪些", False), ("What are the core courses for AAI-Connect?", False),
])
def test_connect_records_whether_the_page_or_the_question_named_aai(query, from_page):
    assert resolve_scope(query, selected_program="AAI").program_from_page is from_page


@pytest.fixture
def aai_world(decision_client):
    from api.dependencies import get_model_budget
    from db.program_plan_repository import ProgramPlanRepository
    from db.program_repository import ProgramRepository
    from schemas.program import Program

    state = decision_client
    ProgramRepository(state.conn).add_program(Program(program_id="aai-ms", prefix="AAI", full_name="Applied AI"))
    for plan in plans():
        ProgramPlanRepository(state.conn).store(plan)
    state.client.app.dependency_overrides[get_model_budget] = lambda: None
    return state


@pytest.mark.parametrize("route", ["/chat", "/search"])
@pytest.mark.parametrize("query", ["AAI Connect 的必修课有哪些", "Connect 路径第一学期选什么",
                                   "What are the core courses of the Applied AI Connect program?"])
def test_routes_answer_connect_even_when_the_page_picked_the_standard_plan(aai_world, route, query):
    from api.program_scope import plan_selection
    from tests.test_n4_program_routes import _post

    standard = plans()[0]
    for extra in ({}, {"plan": plan_selection(standard).model_dump(mode="json")}):
        body = _post(aai_world, route, {"query": query, "program_id": "aai-ms", **extra})
        assert body["plan_context"]["plan_id"] == "aai-ms-boston-2026-2027-connect"
    plain = _post(aai_world, route, {"query": "AAI 的必修课有哪些", "program_id": "aai-ms",
                                     "plan": plan_selection(standard).model_dump(mode="json")})
    assert plain["plan_context"]["plan_id"] == standard.plan_id


@pytest.mark.parametrize("route", ["/chat", "/search"])
@pytest.mark.parametrize("query", ["Connect 路径的必修课有哪些", "What are the required courses for the Connect pathway?"])
def test_connect_button_from_another_program_page_is_named_aai_connect(aai_world, route, query):
    from db.program_repository import ProgramRepository
    from schemas.program import Program
    from tests.test_n4_program_routes import _post

    ProgramRepository(aai_world.conn).add_program(Program(program_id="cs-ms", prefix="CS", full_name="CS"))
    body = _post(aai_world, route, {"query": query, "program_id": "cs-ms"}, 409)
    assert {item["id"]: item["label"] for item in body["candidates"]}["plan:AAI-Connect"] == "AAI Connect"


@pytest.mark.parametrize("route", ["/chat", "/search"])
def test_two_plans_ask_which_one_by_name_with_each_plan(aai_world, route):
    from api.program_scope import plan_selection
    from tests.test_n4_program_routes import _post

    body = _post(aai_world, route, {"query": "AAI 的必修课有哪些", "program_id": "aai-ms"}, 409)
    standard, connect = (plan_selection(plan).model_dump(mode="json") for plan in plans())
    assert {item["label"]: item["plan"] for item in body["candidates"]} == {"普通方向": standard, "Connect": connect}


@pytest.mark.parametrize("route", ["/chat", "/search"])
@pytest.mark.parametrize("page,query,labels,pick,plan_id", [
    ("cs-ms", "AAI Connect 的必修课有哪些", ["AAI Connect", "其他项目"], 0, "aai-ms-boston-2026-2027-connect"),
    ("cs-ms", "What are the required courses for Connect?", ["AAI Connect", "Other program"], 0,
     "aai-ms-boston-2026-2027-connect"),
    ("aai-ms", "我不确定是普通 AAI 还是 Connect，必修课有哪些？", ["普通 AAI", "AAI Connect"], 0,
     "aai-ms-boston-2026-2027-standard"),
    ("aai-ms", "What's the difference in required courses between standard AAI and AAI Connect?",
     ["Standard AAI", "AAI Connect"], 0, "aai-ms-boston-2026-2027-standard"),
])
def test_buttons_then_click_answers_the_chosen_plan(aai_world, route, page, query, labels, pick, plan_id):
    from db.program_repository import ProgramRepository
    from schemas.program import Program
    from tests.test_n4_program_routes import _click, _post

    ProgramRepository(aai_world.conn).add_program(Program(program_id="cs-ms", prefix="CS", full_name="CS"))
    payload = {"query": query, "program_id": page}
    buttons = _post(aai_world, route, payload, 409)["candidates"]
    assert [item["label"] for item in buttons] == labels
    chosen = _post(aai_world, route, {**payload, "scope_choices": [_click(buttons[pick])]})
    assert chosen["plan_context"]["plan_id"] == plan_id


@pytest.mark.parametrize("route", ["/chat", "/search"])
def test_selected_connect_plan_settles_the_unsure_question_without_buttons(aai_world, route):
    from api.program_scope import plan_selection
    from tests.test_n4_program_routes import _post

    connect = plans()[1]
    body = _post(aai_world, route, {"query": "我不确定是普通 AAI 还是 Connect，必修课有哪些？", "program_id": "aai-ms",
                                    "plan": plan_selection(connect).model_dump(mode="json")})
    assert body["plan_context"]["plan_id"] == connect.plan_id


def test_plan_list_filters_by_connect(aai_world):
    listed = aai_world.client.get("/programs/aai-ms/plans", params={"pathway": "connect"}).json()["plans"]
    assert [item["plan_id"] for item in listed] == ["aai-ms-boston-2026-2027-connect"]


def test_every_place_that_names_pathways_agrees_and_connect_policies_say_not_recorded(aai_world):
    """Adding a pathway later must touch all of these. 中文：以后再加一种路径，这几处漏改一处就失败。"""
    import re
    from typing import get_args

    from schemas.plan_selection import PlanSelection
    from schemas.program_policy import PlanPolicyLink
    from schemas.program_policy_view import PolicyScope

    kinds = {get_args(model.model_fields["pathway"].annotation)
             for model in (ProgramPlan, PlanSelection, PlanPolicyLink, PolicyScope)}
    init_sql = (ROOT / "db/init.sql").read_text(encoding="utf-8")
    check = re.search(r"pathway TEXT NOT NULL CHECK \(pathway IN \(([^)]*)\)\)", init_sql)
    assert kinds == {tuple(item.strip(" '") for item in check[1].split(","))}
    assert "connect" in kinds.pop()
    response = aai_world.client.get("/programs/aai-ms/plans/aai-ms-boston-2026-2027-connect/policies")
    assert response.status_code == 200
    assert response.json()["status"] == "not_linked" and response.json()["scope"]["pathway"] == "connect"


def test_plans_import_into_a_temporary_database_and_reimport_is_unchanged(tmp_path):
    from db.connection import connect
    from db.program_repository import ProgramRepository
    from schemas.program import Program
    from scripts.init_db import init_database

    path, file = tmp_path / "runtime.db", tmp_path / "plans.json"
    init_database(path)
    conn = connect(path)
    ProgramRepository(conn).add_program(Program(program_id="aai-ms", full_name="Applied AI", prefix="AAI"))
    conn.commit()
    conn.close()
    file.write_text(json.dumps([fake_source(tmp_path, i).model_dump(mode="json") for i in (0, 1)]), encoding="utf-8")
    command = [sys.executable, str(ROOT / "scripts/sync_program_plans.py"), "--db-path", str(path),
               "--plan-file", str(file), "--source-dir", str(tmp_path)]
    for extra, expected in [([], 0), (["--commit"], 2), (["--commit"], 0)]:
        result = subprocess.run([*command, *extra], capture_output=True, text=True, timeout=45)
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads(result.stdout)["stored"] == expected
    conn = connect(path)
    rows = conn.execute("SELECT pathway FROM program_plans ORDER BY pathway").fetchall()
    assert [row[0] for row in rows] == ["connect", "standard"]
    conn.close()


# The plan table as databases built before the Connect pathway have it. 中文：Connect 加进来以前的方案表，原样写死。
OLD_PLAN_TABLE = """CREATE TABLE program_plans (
    plan_id TEXT PRIMARY KEY,
    program_id TEXT NOT NULL,
    campus TEXT NOT NULL,
    catalog_year TEXT NOT NULL,
    pathway TEXT NOT NULL CHECK (pathway IN ('standard', 'align', 'bridge')),
    concentration TEXT NOT NULL DEFAULT '',
    document JSON NOT NULL CHECK (json_valid(document)),
    content_hash TEXT NOT NULL,
    FOREIGN KEY (program_id) REFERENCES programs(program_id) ON DELETE CASCADE,
    UNIQUE (program_id, campus, catalog_year, pathway, concentration)
)"""


def table_sql(path):
    from db.connection import connect

    conn = connect(path)
    try:
        return conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='program_plans'").fetchone()[0]
    finally:
        conn.close()


def plan_rows(path):
    from db.connection import connect

    conn = connect(path)
    try:
        return [tuple(row) for row in conn.execute("SELECT * FROM program_plans ORDER BY plan_id")]
    finally:
        conn.close()


@pytest.fixture
def old_database(tmp_path):
    """An existing database whose plan table predates Connect, holding the curated core plans.
    中文：方案表是 Connect 以前那版的已有库，里面存着现有的核心方案。
    """
    from db.connection import connect
    from db.program_plan_repository import ProgramPlanRepository
    from db.program_repository import ProgramRepository
    from schemas.program import Program
    from scripts.init_db import init_database

    path, file = tmp_path / "old.db", tmp_path / "plans.json"
    init_database(path)
    conn = connect(path)
    conn.execute("DROP TABLE program_plans")
    conn.execute(OLD_PLAN_TABLE)
    for family, prefix in [("aai-ms", "AAI"), ("cs-ms", "CS"), ("ds-ms", "DS"), ("info-ms", "INFO")]:
        ProgramRepository(conn).add_program(Program(program_id=family, full_name=family, prefix=prefix))
    core = json.loads((SEED.parent / "boston_2026_2027_core_fragments.json").read_text(encoding="utf-8"))
    for item in core:
        ProgramPlanRepository(conn).store(ProgramPlan.model_validate(item))
    conn.commit()
    conn.close()
    file.write_text(json.dumps([fake_source(tmp_path, i).model_dump(mode="json") for i in (0, 1)]), encoding="utf-8")
    return path, file, tmp_path


def test_old_plan_table_is_rebuilt_for_connect_without_touching_old_rows(old_database, tmp_path):
    from scripts.init_db import init_database
    from scripts.sync_program_plans import sync_plans

    path, file, sources = old_database
    rows = plan_rows(path)
    fresh = tmp_path / "fresh.db"
    init_database(fresh)
    dry = sync_plans(path, file, source_dir=sources)
    assert dry["rebuilt_for_connect"] is True and dry["would_store"] == 2 and table_sql(path) == OLD_PLAN_TABLE
    report = sync_plans(path, file, commit=True, source_dir=sources)
    assert report["rebuilt_for_connect"] is True and report["stored"] == 2
    assert table_sql(path) == table_sql(fresh)
    from db.connection import connect

    conn = connect(path)
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='program_plans_before_connect'").fetchone()
    conn.close()
    after = plan_rows(path)
    assert [row for row in after if row[0] in {r[0] for r in rows}] == rows
    assert {row[4] for row in after} == {"standard", "connect"}
    again = sync_plans(path, file, commit=True, source_dir=sources)
    assert "rebuilt_for_connect" not in again and again["stored"] == 0 and plan_rows(path) == after


def test_failure_after_rebuild_leaves_the_old_table_and_rows(old_database, monkeypatch):
    from db.program_plan_repository import ProgramPlanRepository
    from scripts.sync_program_plans import sync_plans

    path, file, sources = old_database
    rows, store = plan_rows(path), ProgramPlanRepository.store

    def fail_on_connect(self, plan, **kwargs):
        if plan.pathway == "connect":
            raise ValueError("Injected late failure")
        return store(self, plan, **kwargs)

    monkeypatch.setattr(ProgramPlanRepository, "store", fail_on_connect)
    with pytest.raises(ValueError, match="late failure"):
        sync_plans(path, file, commit=True, source_dir=sources)
    assert table_sql(path) == OLD_PLAN_TABLE and plan_rows(path) == rows
    from db.connection import connect

    conn = connect(path)
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='program_plans_before_connect'").fetchone()
    conn.close()


AAI_COURSES = b"""<h1>Applied Artificial Intelligence - CPS (AAI)</h1><p>2026-2027 Edition</p>
<div class="courseblock"><p class="courseblocktitle">AAI 6610. Applied Machine Learning. (3 Hours)</p></div>
<div class="courseblock"><p class="courseblocktitle">AAI 6620. Applied Natural Language Processing. (3 Hours)</p>
<p class="courseblockextra"><strong>Prerequisite(s): </strong>AAI 6610 with a minimum grade of C- </p></div>
<div class="courseblock"><p class="courseblocktitle">AAI 6665. Generative Artificial Intelligence. (3 Hours)</p>
<p class="courseblockextra"><strong>Prerequisite(s): </strong>AAI 6600 with a minimum grade of C- ; AAI 6640 with a
minimum grade of C- or (EAI 6600 with a minimum grade of C- ; EAI 6640 with a minimum grade of C- )</p></div>"""


def test_aai_requisites_import_into_a_temporary_database_and_reimport_is_unchanged(tmp_path):
    from db.connection import connect
    from db.repository import CourseRepository
    from schemas.course import Course
    from schemas.course_requisite_source import CourseRequisiteSource
    from scripts.init_db import init_database
    from scripts.sync_course_requisites import sync_requisites

    path = tmp_path / "runtime.db"
    init_database(path)
    conn = connect(path)
    for code, name in [("AAI 6610", "Applied Machine Learning"), ("AAI 6620", "Applied Natural Language Processing"),
                       ("AAI 6665", "Generative Artificial Intelligence")]:
        CourseRepository(conn).insert(Course(course_id=code.lower().replace(" ", "-"), primary_code=code,
                                             primary_name=name))
    conn.commit()
    conn.close()
    digest = hashlib.sha256(AAI_COURSES).hexdigest()
    source = CourseRequisiteSource(
        url="https://catalog.northeastern.edu/course-descriptions/aai/", catalog_year="2026-2027",
        captured_at=datetime(2026, 12, 22, tzinfo=UTC), sha256=digest, byte_count=len(AAI_COURSES),
        page_title="Applied Artificial Intelligence - CPS (AAI)")
    (tmp_path / f"{digest}.html").write_bytes(AAI_COURSES)
    (tmp_path / f"{digest}.json").write_text(source.model_dump_json(), encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([source.model_dump(mode="json")]), encoding="utf-8")
    codes = ["AAI 6610", "AAI 6620", "AAI 6665"]
    first = sync_requisites(path, manifest, tmp_path, codes, commit=True)
    # The mixed ";" and "or" clause stays unparsed rather than guessing precedence.
    # 中文：「;」和 or 同层混用的那条保持 unparsed，不猜优先级。
    assert (first["stored"], first["unparsed_sections"]) == (3, 1)
    assert sync_requisites(path, manifest, tmp_path, codes, commit=True)["stored"] == 0
