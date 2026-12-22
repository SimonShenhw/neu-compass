"""Frozen whole-tree snapshots plus named semantic checks; snapshots alone are not an oracle."""

import json

import pytest

from schemas.plan_draft import DraftCourse, evaluate_draft
from schemas.program_plan import ProgramPlan
from tests.plan_draft_support import (
    ROOT,
    SNAPSHOT,
    seed_documents,
    snapshot_text,
    synthetic_courses,
)

CORE = ["AAI 6600", "AAI 6610", "AAI 6620", "AAI 6630", "AAI 6980"]
SPLIT = "按每门课只算一组，你填的课分得开，这几组都够。具体算进哪一组、学校是否认可，以项目为准。"
ESCAPE = "你还没填那边的必修课，按不走那边算，这一组够；以后要走，『方向选修』得另外修够。以项目为准。"


def aai(pathway, *codes):
    """Evaluate the real AAI plan; every drafted course is 3 credits, as in the catalog."""
    raw = json.loads((ROOT / "data/program_plan_seed/boston_2026_2027_aai_rules.json").read_text(encoding="utf-8"))
    plan = next(ProgramPlan.model_validate(p) for p in raw if p["pathway"] == pathway)
    return evaluate_draft(plan, [DraftCourse(course_id="synthetic-" + c.replace(" ", "-"), code=c, name="Synthetic",
                                             credits=3) for c in codes]).root


def restricted_and_concentrations(root):
    """(Restricted Electives, [3D, Chatbot, Cybersecurity concentration electives], the OR above them)."""
    choice = next(n for n in root.children if n.kind == "any_of")
    return next(n for n in root.children if n.label.startswith("Restricted")), \
        [branch.children[-1] for branch in choice.children if branch.kind == "all_of"], choice


def walk(node):
    yield node
    for child in node.children:
        yield from walk(child)


def test_ten_seed_snapshots_byte_identical_and_all_partial_roots_non_met():
    assert snapshot_text() == SNAPSHOT.read_text(encoding="utf-8")
    records = json.loads(snapshot_text())
    assert len(records) == 10 and len({(r["seed"], r["plan_id"]) for r in records}) == 10
    assert all(r["result"]["root"]["status"] != "met" for r in records)
    assert all(p.coverage == "partial" and p.review_status == "source_checked" for _, p in seed_documents())
    assert any("align" in r["plan_id"] for r in records)
    assert any("general" in r["plan_id"] for r in records)
    assert any("engineering-theory-modeling" in r["plan_id"] for r in records)


def test_etm_actual_shared_candidate_is_unknown_when_needed_by_both_groups():
    plan = next(p for _, p in seed_documents() if "engineering-theory-modeling" in p.plan_id)
    result = evaluate_draft(plan, [DraftCourse(course_id="synthetic-eece", code="EECE 5360", name="Synthetic", credits=12)])
    pools = [n for n in walk(result.root) if n.kind == "select" and "EECE 5360" in n.counted]
    assert len(pools) == 2 and all(n.status == "unknown" for n in pools)
    assert all(any("重复计入" in reason for reason in n.reasons) for n in pools)


def test_msis_open_pool_and_align_optional_conditions_do_not_become_met():
    general = next(p for seed, p in seed_documents() if seed == "boston_2026_2027_extended_rules.json" and "standard-general" in p.plan_id)
    result = evaluate_draft(general, synthetic_courses(general))
    opened = [n for n in walk(result.root) if n.kind == "select" and n.possible]
    assert opened and all(n.status != "met" for n in opened)
    align = next(p for _, p in seed_documents() if p.pathway == "align")
    result = evaluate_draft(align, synthetic_courses(align))
    options = [n for n in walk(result.root) if n.kind == "optional"]
    assert options and all(n.status == "not_evaluated" for n in options)
    assert all(child.status is None for n in options for child in n.children)


@pytest.mark.parametrize("extra", [[], ["AAI 6655", "CS 5800"]])
def test_aai_restricted_electives_alone_are_met_when_no_concentration_is_started(extra):
    """Fails on the pre-split code: the shared candidates kept Restricted Electives "unknown"."""
    restricted, concentrations, _ = restricted_and_concentrations(aai("standard", *CORE, "AAI 6640", "AAI 6650", *extra))
    assert restricted.status == "met"
    assert restricted.reasons == ["AAI 6640、AAI 6650" + ("、AAI 6655" if extra else "") + " 也是『方向选修』的候选；" + ESCAPE]
    assert [n.status for n in concentrations] == ["unknown"] * 3


def test_aai_one_concentration_course_brings_back_the_strict_rule():
    restricted, _, _ = restricted_and_concentrations(aai("standard", *CORE, "AAI 6640", "AAI 6650", "AAI 6710"))
    assert restricted.status == "unknown" and all("重复计入" in r for r in restricted.reasons)


@pytest.mark.parametrize("index,required,electives,status", [
    (0, ["AAI 6710", "AAI 6720", "AAI 6730"], ["AAI 6640", "AAI 6650", "AAI 6740"], "met"),
    (0, ["AAI 6710", "AAI 6720", "AAI 6730"], ["AAI 6640", "AAI 6650"], "unknown"),
    (1, ["AAI 6660", "AAI 6670"], ["AAI 6640", "AAI 6650", "AAI 6740", "AAI 6790"], "met"),
    (1, ["AAI 6660", "AAI 6670"], ["AAI 6640", "AAI 6650", "AAI 6740"], "unknown"),
    (2, ["AAI 6680", "AAI 6690"], ["AAI 6640", "AAI 6650", "AAI 6740", "AAI 6790"], "met"),
    (2, ["AAI 6680", "AAI 6690"], ["AAI 6640", "AAI 6650", "AAI 6740"], "unknown"),
])
def test_aai_each_concentration_is_met_with_enough_courses_and_unknown_one_short(index, required, electives, status):
    restricted, concentrations, choice = restricted_and_concentrations(aai("standard", *CORE, *required, *electives))
    assert restricted.status == concentrations[index].status == status
    assert choice.status == ("met" if status == "met" else "unknown")
    if status == "met":
        assert restricted.reasons == ["、".join(electives) + " 也是『方向选修』的候选；" + SPLIT]
        assert concentrations[index].reasons == ["、".join(electives) + " 也是『Restricted Electives（限选课）』的候选；" + SPLIT]
    else:
        assert all("重复计入" in r for r in restricted.reasons)


def test_aai_a_concentration_without_its_required_courses_is_not_borrowed_to_split():
    # Chatbot is started, so neither "switch to 3D" (needs one elective) nor "no concentration" may meet the group.
    restricted, concentrations, _ = restricted_and_concentrations(
        aai("standard", *CORE, "AAI 6660", "AAI 6640", "AAI 6650", "AAI 6740"))
    assert restricted.status == "unknown"
    assert concentrations[0].status == "unknown"


def test_aai_connect_example_splits_the_same_way():
    restricted, concentrations, choice = restricted_and_concentrations(aai(
        "connect", "AAI 5015", "AAI 5025", "AAI 5035", *CORE, "AAI 6710", "AAI 6720", "AAI 6730",
        "AAI 6640", "AAI 6650", "AAI 6740"))
    assert restricted.status == concentrations[0].status == choice.status == "met"
    assert restricted.reasons == ["AAI 6640、AAI 6650、AAI 6740 也是『方向选修』的候选；" + SPLIT]


def test_aai_int_6943_points_at_restricted_electives_and_softens_missing():
    restricted, _, _ = restricted_and_concentrations(aai("standard", *CORE, "AAI 6655"))
    assert restricted.status == "missing" and not any("INT 6943" in r for r in restricted.reasons)
    restricted, concentrations, _ = restricted_and_concentrations(aai("standard", *CORE, "AAI 6655", "INT 6943"))
    assert restricted.status == "unknown" and restricted.shortfall == {"credits": 3} and restricted.missing == []
    assert restricted.reasons[-1] == ("你填了 INT 6943：可选分支『Integrative Experiential Learning』写着「选这一项时；"
                                      "顶替 3 学分 Restricted Electives，不另加学分；限选已修完的，要另加 3 学分（和学费）」；"
                                      "草案不自动把它算进这一组，要项目确认。")
    assert concentrations[1].status == "missing"  # "方向选修" is not named by the branch


@pytest.mark.parametrize("count,status", [(4, "met"), (3, "unknown")])
def test_etm_shared_candidates_split_between_foundational_and_translational(count, status):
    plan = next(p for _, p in seed_documents() if "engineering-theory-modeling" in p.plan_id)
    codes = ["EECE 5360", "EECE 5612", "EECE 7204", "EECE 7323"][:count]
    result = evaluate_draft(plan, [DraftCourse(course_id="synthetic-" + c.replace(" ", "-"), code=c, name="Synthetic",
                                               credits=4) for c in codes])
    pools = [n for n in walk(result.root) if n.kind == "select"]
    assert [n.status for n in pools] == [status, status]
