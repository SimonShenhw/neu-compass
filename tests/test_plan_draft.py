"""Deterministic draft rules; no transcript, grades, eligibility or network inference."""

import importlib
import itertools
import random

import pytest

from schemas.plan_draft import parse_course_codes
from schemas.program_plan import RequirementNode
from tests.program_plan_support import plans


def node(kind, label="Synthetic", **fields):
    return RequirementNode(kind=kind, label=label, **fields)


def course(code="CS 5001", credits=4):
    return {"course_id": code.replace(" ", "-"), "code": code, "name": "Synthetic " + code, "credits": credits}


def evaluate(rule, courses=(), *, partial=False):
    module = importlib.import_module("schemas.plan_draft")
    plan = plans()[0].model_copy(update={"requirements": rule, "coverage": "partial" if partial else "complete"})
    return module.evaluate_draft(plan, [module.DraftCourse(**c) for c in courses])


def evaluate_rule(rule, courses=()):
    """Assert internal rule truth independently of the always-conservative plan root.

    L7 changes the public root policy, not course/select/AND/OR semantics. Use a valid
    partial plan container so the old affirmative rule assertions still exercise a child.
    """
    from schemas.program_plan import ProgramPlan

    module = importlib.import_module("schemas.plan_draft")
    wrapper = node("all_of", label="Unit rule container", children=[rule, node("condition", label="Personal conditions")])
    plan = ProgramPlan.model_validate({**plans()[0].model_dump(), "coverage": "partial", "requirements": wrapper.model_dump()})
    return module.evaluate_draft(plan, [module.DraftCourse(**c) for c in courses]).root.children[0]


@pytest.mark.parametrize("present,status", [(False, "missing"), (True, "met")])
def test_course_leaf_and_normalization(present, status):
    result = evaluate_rule(node("course", course_code="cs5001"), [course("cs5001")] if present else [])
    assert result.status == status
    assert result.counted == (["CS 5001"] if present else [])
    assert result.missing == ([] if present else ["CS 5001"])


@pytest.mark.parametrize("kind,courses,status", [("all_of", [], "missing"), ("all_of", [course()], "unknown"),
    ("any_of", [], "unknown"), ("any_of", [course()], "met")])
def test_composite_precedence(kind, courses, status):
    rule = node(kind, children=[node("course", course_code="CS 5001"), node("condition", label="GPA unknown")])
    assert evaluate_rule(rule, courses).status == status


def test_all_met_any_all_missing_and_optional_only_have_explicit_results():
    children = [node("course", course_code="CS 5001"), node("course", course_code="CS 5002")]
    assert evaluate_rule(node("all_of", children=children), [course(), course("CS 5002")]).status == "met"
    assert evaluate_rule(node("any_of", children=children)).status == "missing"
    opt = node("optional", activate_when="Thesis approval", children=[children[0]])
    result = evaluate(node("all_of", children=[opt, opt]), [course()])
    assert result.root.status == "unknown"  # Optional-only never creates an affirmative empty AND.
    assert result.root.children[0].status == "not_evaluated"
    assert result.root.children[0].children[0].status is None
    assert result.root.children[0].children[0].counted == ["CS 5001"]


def test_optional_does_not_count_as_owner_or_participate_in_summary():
    selected = node("select", course_codes=["CS 5001"], min_courses=1)
    optional = node("optional", activate_when="Only if selected", children=[selected])
    result = evaluate(node("all_of", children=[selected, optional]), [course()])
    assert result.root.status == "unknown" and result.root.children[0].status == "met"
    assert result.summary_counts == {"met": 1, "missing": 0, "unknown": 0}
    assert result.root.children[1].status == "not_evaluated"


@pytest.mark.parametrize("kind,phrase", [("condition", "GPA"), ("unmodeled", "没有建模")])
def test_text_conditions_and_unmodeled_never_pass(kind, phrase):
    result = evaluate(node(kind, label="GPA"), [course()])
    assert result.root.status == "unknown" and phrase in " ".join(result.root.reasons)


@pytest.mark.parametrize("credits,status,gap", [(4, "met", 0), (0, "missing", 4), (None, "unknown", 4)])
def test_credit_none_zero_and_known_are_distinct(credits, status, gap):
    result = evaluate_rule(node("select", course_codes=["CS 5001"], min_credits=4), [course(credits=credits)])
    assert result.status == status and result.shortfall["credits"] == gap
    if credits is None:
        assert "学分未知" in " ".join(result.reasons) and result.possible == ["CS 5001"]


def test_unknown_credit_upper_bound_can_prove_missing_and_known_suffices():
    pool = ["CS 5001", "CS 5002"]
    assert evaluate(node("select", course_codes=pool, min_credits=20), [course(credits=None)]).root.status == "missing"
    result = evaluate_rule(node("select", course_codes=pool, min_credits=4), [course(), course("CS 5002", None)])
    assert result.status == "met"


@pytest.mark.parametrize("courses,status,gap", [([], "missing", 2), ([course()], "missing", 1),
    ([course(), course("CS 5999")], "unknown", 0), ([course(), course("CS 5002")], "met", 0)])
def test_count_threshold_with_open_pool(courses, status, gap):
    result = evaluate_rule(node("select", course_codes=["CS 5001", "CS 5002"], subject_codes=["CS"], min_courses=2), courses)
    assert result.status == status and result.shortfall["courses"] == gap


def test_named_anywhere_including_exclusions_cannot_become_open_pool():
    root = node("all_of", children=[node("select", label="open", subject_codes=["CS"], min_courses=1),
        node("select", label="finite", course_codes=["CS 5001", "CS 5002"], excluded_course_codes=["CS 5001"], min_courses=1)])
    result = evaluate(root, [course()])
    assert result.root.children[0].status == "missing" and result.root.children[0].possible == []
    assert "明确排除" in " ".join(result.root.children[1].reasons)
    assert result.unplaced == []  # M2: explicitly excluded is mentioned, not eligible.


def test_shared_named_helper_does_not_use_truncated_four_placements():
    import schemas.course_program_context as shared

    leaf = node("course", course_code="CS 5001")
    root = node("all_of", children=[leaf] * 5 + [node("select", subject_codes=["CS"], min_courses=1)])
    assert shared.explicitly_named(root, "CS 5001") is True
    assert shared.explicitly_named(root, "CS 5999") is False
    result = evaluate(root, [course(), course("CS 5999")])
    assert result.root.children[-1].possible == ["CS 5999"]
    assert result.root.children[-1].status == "unknown"


def test_open_ranges_credits_and_excluded_courses():
    pool = node("select", course_ranges=[{"start": "CS 5100", "end": "CS 5999"}],
                excluded_course_codes=["CS 5200"], min_credits=4)
    result = evaluate(pool, [course("CS 5100"), course("CS 5200"), course("CS 6000")])
    assert result.root.status == "unknown" and result.root.possible == ["CS 5100"]
    assert result.unplaced == ["CS 6000"]


@pytest.mark.parametrize("codes,status,areas", [(["CS 5001", "CS 5002"], "missing", 1),
    (["CS 5001", "DS 5001"], "met", 0)])
def test_areas_are_counted_by_partition_not_course_count(codes, status, areas):
    pool = node("select", course_codes=["CS 5001", "CS 5002", "DS 5001"], min_courses=2, min_areas=2,
                areas={"CS": ["CS 5001", "CS 5002"], "DS": ["DS 5001"]})
    result = evaluate_rule(pool, [course(c) for c in codes])
    assert result.status == status and result.shortfall["areas"] == areas


@pytest.mark.parametrize("extra,status", [(False, "unknown"), (True, "met")])
def test_cross_group_dependency_removed_then_recomputed(extra, status):
    first = node("select", label="first", course_codes=["CS 5001", "CS 5002"], min_courses=1)
    other = node("course", label="other", course_code="CS 5001")
    result = evaluate(node("all_of", children=[first, other]), [course(), *([course("CS 5002")] if extra else [])])
    assert result.root.children[0].status == status
    if not extra:
        assert "重复计入" in " ".join(result.root.children[0].reasons)


def test_duplicate_leaves_unknown_and_ancestors_are_not_counted_twice():
    leaf = node("course", course_code="CS 5001")
    result = evaluate(node("all_of", children=[leaf, leaf]), [course()])
    assert all(c.status == "unknown" for c in result.root.children)
    simple = evaluate(node("all_of", children=[leaf, node("condition", label="unknown")]), [course()])
    assert simple.root.children[0].status == "met"


def test_partial_root_never_met_summary_excludes_root_and_optional():
    root = node("all_of", children=[node("course", course_code="CS 5001"), node("course", course_code="CS 5002")])
    result = evaluate(root, [course(), course("CS 5002")], partial=True)
    assert result.root.status == "unknown" and "部分规则" in " ".join(result.root.reasons)
    assert result.summary_counts == {"met": 0, "missing": 0, "unknown": 0}


def test_missing_lists_and_reasons_are_bounded_not_silently_dropped():
    root = node("all_of", children=[node("course", course_code=f"CS {5000+i}") for i in range(20)])
    result = evaluate(root).root
    assert len(result.missing) == 10 and result.missing_omitted == 10
    assert len(result.reasons) <= 10


def test_input_cap_duplicate_codes_and_strict_credit_types():
    mod = importlib.import_module("schemas.plan_draft")
    for bad in [True, -1, 13, "4", 4.5]:
        with pytest.raises(ValueError):
            mod.DraftCourse(**course(credits=bad))
    rule = node("condition", label="unknown")
    with pytest.raises(ValueError):
        evaluate(rule, [course(f"CS {5000+i}") for i in range(21)])
    with pytest.raises(ValueError):
        evaluate(rule, [course(), course("cs5001")])
    plan = plans()[0].model_copy(update={"review_status": "draft"})
    with pytest.raises(ValueError):
        mod.evaluate_draft(plan, [])


def test_result_extra_fields_rejected_and_inputs_unchanged():
    mod = importlib.import_module("schemas.plan_draft")
    plan = plans()[0]
    before = plan.model_dump_json()
    data = [mod.DraftCourse(**course())]
    result = mod.evaluate_draft(plan, data)
    assert plan.model_dump_json() == before and data[0].code == "CS 5001"
    with pytest.raises(ValueError):
        mod.DraftResult.model_validate({**result.model_dump(), "can_graduate": True})


def test_nested_missing_omissions_propagate_without_losing_counts():
    inner = node("all_of", children=[node("course", course_code=f"CS {5000+i}") for i in range(20)])
    outer = node("all_of", children=[inner, node("course", course_code="CS 5999")])
    result = evaluate(outer).root
    assert len(result.missing) == 10 and result.missing_omitted == 11


def test_satisfied_or_does_not_promote_unused_alternatives_to_group_missing():
    root = node("any_of", children=[node("course", course_code="CS 5001"), node("course", course_code="CS 5002")])
    result = evaluate_rule(root, [course()])
    assert result.status == "met" and result.missing == [] and result.missing_omitted == 0


def test_select_must_meet_each_dimension_and_both_overlap_owners_recompute():
    first = node("select", label="first", course_codes=["CS 5001", "CS 5002"], min_courses=2, min_credits=8)
    result = evaluate(first, [course(credits=0), course("CS 5002", 4)]).root
    assert result.status == "missing" and result.shortfall == {"courses": 0, "credits": 4}
    second = node("select", label="second", course_codes=["CS 5001", "CS 5003"], min_credits=4)
    overlap = evaluate(node("all_of", children=[first, second]), [course(), course("CS 5002")]).root
    assert [c.status for c in overlap.children] == ["unknown", "unknown"]


def test_unknown_rule_kind_fails_closed_and_optional_activation_is_preserved():
    future = node("condition", label="future").model_copy(update={"kind": "future_rule"})
    assert evaluate(future).root.status == "unknown"
    opt = node("optional", activate_when="Approval required", children=[node("course", course_code="CS 5001")])
    result = evaluate(opt, [course()]).root
    assert result.status == "not_evaluated" and "Approval required" in result.reasons[0]


def test_shared_candidates_that_can_be_split_one_per_group_meet_both_groups():
    # Renamed from ..._are_removed_together_for_reuse_audit: two groups needing one course each, with two shared
    # courses drafted, used to stay "unknown"; one course per group now meets both.
    first = node("select", label="first", course_codes=["CS 5001", "CS 5002"], min_courses=1)
    second = node("select", label="second", course_codes=["CS 5001", "CS 5002"], min_courses=1)
    result = evaluate(node("all_of", children=[first, second]), [course(), course("CS 5002")]).root
    assert [c.status for c in result.children] == ["met", "met"]
    assert result.children[0].reasons == ["CS 5001、CS 5002 也是『second』的候选；按每门课只算一组，你填的课分得开，"
                                          "这几组都够。具体算进哪一组、学校是否认可，以项目为准。"]
    only_one = evaluate(node("all_of", children=[first, second]), [course()]).root
    assert [c.status for c in only_one.children] == ["unknown", "unknown"]


@pytest.mark.parametrize("credits,statuses", [((None, 4), ["met", "met"]), ((None, None), ["unknown", "unknown"])])
def test_split_counts_unknown_credits_as_courses_but_zero_credits(credits, statuses):
    first = node("select", label="first", course_codes=["CS 5001", "CS 5002"], min_courses=1)
    second = node("select", label="second", course_codes=["CS 5001", "CS 5002"], min_credits=4)
    drafted = [course("CS 5001", credits[0]), course("CS 5002", credits[1])]
    assert [c.status for c in evaluate(node("all_of", children=[first, second]), drafted).root.children] == statuses


@pytest.mark.parametrize("other_codes,status", [(["CS 5001", "CS 5002", "CS 5003"], "met"), (["CS 5002"], "unknown")])
def test_split_respects_area_targets(other_codes, status):
    # By count "areas" could give CS 5002 away; its two-area target cannot, since CS 5002 is area y's only course.
    codes = ["CS 5001", "CS 5002", "CS 5003"]
    areas = node("select", label="areas", course_codes=codes, areas={"x": ["CS 5001", "CS 5003"], "y": ["CS 5002"]},
                 min_courses=2, min_areas=2)
    other = node("select", label="other", course_codes=other_codes, min_courses=1)
    result = evaluate(node("all_of", children=[areas, other]), [course(c) for c in codes]).root
    assert [c.status for c in result.children] == [status, status]


def test_a_required_course_leaf_keeps_its_course_out_of_the_split():
    pool = node("select", label="pool", course_codes=["CS 5001", "CS 5002", "CS 5003"], min_courses=2)
    result = evaluate(node("all_of", children=[node("course", course_code="CS 5001"), pool]),
                      [course(), course("CS 5002")]).root
    assert result.children[1].status == "unknown"
    assert evaluate_rule(pool, [course(), course("CS 5002")]).status == "met"


def test_open_pool_courses_are_not_given_away_in_a_split():
    named = node("select", label="named", course_codes=["CS 5001"], min_courses=1)
    ranged = node("select", label="ranged", course_codes=["CS 5001"], course_ranges=[{"start": "CS 5100", "end": "CS 5199"}],
                  min_courses=1)
    result = evaluate(node("all_of", children=[named, ranged]), [course(), course("CS 5150")]).root
    assert result.children[0].status == "unknown"


def test_optional_branch_courses_do_not_compete_in_a_split():
    group = node("select", label="group", course_codes=["CS 5001"], min_courses=1)
    branch = node("optional", activate_when="Approval required",
                  children=[node("select", label="inside", course_codes=["CS 5001"], min_courses=1)])
    result = evaluate(node("all_of", children=[group, branch]), [course()]).root
    assert result.children[0].status == "met" and result.children[0].reasons == []


def test_not_taking_an_exit_needs_a_group_free_exit_and_a_real_split_comes_first():
    shared = ["CS 5001", "CS 5002"]
    tracks = node("any_of", children=[
        node("all_of", label="track x", children=[node("course", course_code="CS 6001"),
                                                  node("select", label="x", course_codes=shared, min_courses=1)]),
        node("all_of", label="track y", children=[node("course", course_code="CS 6002"),
                                                  node("select", label="y", course_codes=shared, min_courses=1)])])
    first = node("select", label="first", course_codes=shared, min_courses=2)
    drafted = [course(), course("CS 5002")]
    # Every exit holds a competing group, so "take none of them" is not a way out.
    assert evaluate(node("all_of", children=[first, tracks]), drafted).root.children[0].status == "unknown"
    # A group exit with no required course is always open; splitting with it beats leaving through the condition.
    single = node("select", label="first", course_codes=shared, min_courses=1)
    exits = node("any_of", children=[node("select", label="x", course_codes=shared, min_courses=1),
                                     node("condition", label="electives instead")])
    result = evaluate(node("all_of", children=[single, exits]), drafted).root.children[0]
    assert result.status == "met" and "分得开" in result.reasons[0]


def both_courses(first, second):
    return node("all_of", label="two courses", children=[node("course", course_code=code) for code in (first, second)])


def both_in_a_group(first, second):
    return node("select", label="one group", course_codes=[first, second], min_courses=2)


@pytest.mark.parametrize("first,second,enough", [
    (both_in_a_group, both_in_a_group, "met"),
    # A single course below an OR reads "met" without being split, so what needs it elsewhere stays "unknown".
    # 中文：「任选其一」里的单门课不经过分课就写「满足」，别的组也要用它时照旧「不确定」。
    (both_in_a_group, both_courses, "unknown"), (both_courses, both_courses, "unknown"),
])
def test_every_group_is_met_in_one_and_the_same_route(first, second, enough):
    """One route is A+B, the other C+D; X takes 4 credits from A/C, Y from B/D."""
    a, b, c, d = "CS 5001", "CS 5002", "CS 5003", "CS 5004"
    rule = node("all_of", children=[node("any_of", label="G", children=[first(a, b), second(c, d)]),
                                    node("select", label="X", course_codes=[a, c], min_credits=4),
                                    node("select", label="Y", course_codes=[b, d], min_credits=4)])

    def statuses(*credits):
        drafted = [course(code, n) for code, n in zip([a, b, c, d], credits, strict=True)]
        return [child.status for child in evaluate(rule, drafted).root.children[1:]]

    # X needs A and Y needs D: neither route is left with both of its courses. 中文：两条走法都凑不齐。
    assert statuses(4, 3, 3, 4) == ["unknown", "unknown"]
    assert statuses(4, 4, 4, 4) == [enough, enough]


def test_groups_linked_through_a_third_are_split_together():
    # Each neighbouring pair splits, all three do not: 2 courses, 3 groups. 中文：两两都分得开，三组一起不够分。
    first, second = "CS 5001", "CS 5002"
    rule = node("all_of", children=[node("select", label=label, course_codes=codes, min_courses=1) for label, codes in (
        ("one", [first]), ("middle", [first, second]), ("other", [second]))])
    assert [child.status for child in evaluate(rule, [course(first), course(second)]).root.children] == ["unknown"] * 3


def test_a_required_course_outside_any_choice_joins_the_split():
    codes = ["CS 5001", "CS 5002", "CS 5003"]
    rule = node("all_of", children=[node("course", course_code=codes[0]),
                                    node("select", label="one", course_codes=codes[:2], min_courses=1),
                                    node("select", label="other", course_codes=codes[1:], min_courses=1)])
    assert [n.status for n in evaluate(rule, [course(c) for c in codes]).root.children] == ["met"] * 3
    two = evaluate(rule, [course(c) for c in codes[:2]]).root.children
    assert [n.status for n in two] == ["met", "unknown", "unknown"]


def test_a_required_course_inside_a_nested_or_counts_as_touching_that_exit():
    shared = ["CS 5001"]
    track = node("all_of", children=[
        node("any_of", children=[node("course", course_code="CS 5002"), node("course", course_code="CS 5003")]),
        node("select", label="track", course_codes=shared, min_courses=1)])
    rule = node("all_of", children=[node("select", label="group", course_codes=shared, min_courses=1),
                                    node("any_of", children=[track, node("course", course_code="CS 5004")])])
    assert evaluate(rule, [course()]).root.children[0].status == "met"  # nothing below the OR is drafted yet
    started = evaluate(rule, [course(), course("CS 5002")]).root.children[0]
    assert started.status == "unknown" and all("重复计入" in reason for reason in started.reasons)


def test_groups_below_two_choices_are_not_split():
    # Each choice alone has a workable exit; both together need CS 5001 twice. 中文：分开看都走得通，合起来同一门课要用两次。
    a, b, c, d = "CS 5001", "CS 5002", "CS 5003", "CS 5004"
    rule = node("all_of", children=[
        node("any_of", label=label, children=[node("select", label=label, course_codes=codes, min_courses=1) for codes in exits])
        for label, exits in (("first", ([a, b], [c, d])), ("second", ([a, c], [b, d])))])
    assert [n.status for n in evaluate(rule, [course(a)]).root.children] == ["unknown", "unknown"]


CODES = [f"CS 500{i}" for i in range(1, 6)]


def random_rule(rng, depth):
    kind = rng.choice(["select"] * 5 + ["course"] + (["all_of"] * 2 + ["any_of"] * 4 if depth else []))
    if kind == "course":
        return node("course", course_code=rng.choice(CODES))
    if kind == "select":
        need = rng.choice([{"min_courses": 1}, {"min_courses": 2}, {"min_credits": 4}, {"min_credits": 7}])
        return node("select", course_codes=rng.sample(CODES, rng.randint(2, 3)), **need)
    return node(kind, children=[random_rule(rng, depth - 1) for _ in range(2)])


def met_on_each_route(rule, result):
    """For every way through the ORs: the groups and single courses shown as met. 中文：每种走法下写了「满足」的组和单门课。"""
    if rule.kind in ("course", "select"):
        return [[rule] if result.status == "met" else []]
    parts = [met_on_each_route(*pair) for pair in zip(rule.children, result.children, strict=True)]
    if rule.kind == "any_of":
        return [route for part in parts for route in part]
    return [[rule for route in routes for rule in route] for routes in itertools.product(*parts)]


def all_met_at_once(rules, credits):
    """Brute force: give each drafted course to one rule. 中文：穷举每门课给谁。"""
    wants = [[i for i, r in enumerate(rules) if code in (r.course_codes or [r.course_code])] or [None] for code in credits]
    for owners in itertools.product(*wants):
        given = [[n or 0 for n, owner in zip(credits.values(), owners, strict=True) if owner == i] for i in range(len(rules))]
        if all(got if rule.kind == "course" else len(got) >= (rule.min_courses or 0) and sum(got) >= (rule.min_credits or 0)
               for rule, got in zip(rules, given, strict=True)):
            return True
    return False


def test_everything_shown_as_met_can_be_met_at_once():
    """Random rule shapes: on every route, one course per group is enough for all of them. 中文：随机造方案形状，逐一穷举核对。"""
    from schemas.plan_draft import DraftCourse, evaluate_draft

    rng, plan, split = random.Random(20261222), plans()[0], 0
    for _ in range(3000):
        rule = node("all_of", children=[random_rule(rng, 2) for _ in range(2)])
        credits = {code: rng.choice([None, 3, 4, 4]) for code in rng.sample(CODES, rng.randint(1, 5))}
        result = evaluate_draft(plan.model_copy(update={"requirements": rule}), [
            DraftCourse(**course(code, n)) for code, n in credits.items()]).root
        split += "分得开" in str(result)
        for route in met_on_each_route(rule, result):
            assert all_met_at_once(route, credits), (rule.model_dump(exclude_defaults=True), credits)
    assert split > 20


def test_split_step_bound_keeps_the_old_unknown(monkeypatch):
    module = importlib.import_module("schemas.plan_draft")
    rule = node("all_of", children=[node("select", label=label, course_codes=["CS 5001", "CS 5002"], min_courses=1)
                                    for label in ("first", "second")])
    drafted = [course(), course("CS 5002")]
    assert evaluate(rule, drafted).root.children[0].status == "met"
    monkeypatch.setattr(module, "MAX_SPLIT_STEPS", 1)
    assert evaluate(rule, drafted).root.children[0].status == "unknown"


def test_reason_cap_counts_omitted_exclusions():
    excluded = [f"CS {5000+i}" for i in range(20)]
    pool = node("select", course_codes=[*excluded, "CS 5999"], excluded_course_codes=excluded, min_courses=1)
    result = evaluate(pool, [course(code) for code in excluded]).root
    assert len(result.reasons) == 10 and result.reasons_omitted == 11


def test_same_course_in_mutually_exclusive_or_exits_is_not_double_counting():
    leaf = node("course", course_code="CS 5001")
    result = evaluate_rule(node("any_of", children=[leaf, leaf]), [course()])
    assert result.status == "met" and all(c.status == "met" for c in result.children)
    first = node("select", course_codes=["CS 5001"], min_courses=1)
    second = node("select", course_codes=["CS 5001"], min_credits=4)
    result = evaluate_rule(node("any_of", children=[first, second]), [course()])
    assert result.status == "met" and all(c.status == "met" for c in result.children)


def test_or_exit_does_not_hide_reuse_with_a_separate_all_of_requirement():
    selected = node("select", course_codes=["CS 5001"], min_courses=1)
    alternatives = node("any_of", children=[selected, node("course", course_code="CS 5999")])
    result = evaluate(node("all_of", children=[alternatives, node("course", course_code="CS 5001")]), [course()]).root
    assert result.children[0].children[0].status == "unknown"


def test_valid_partial_unmodeled_child_never_claims_met():
    from schemas.plan_draft import DraftCourse, evaluate_draft
    from schemas.program_plan import ProgramPlan

    root = node("all_of", children=[node("unmodeled", label="Policy not captured"), node("course", course_code="CS 5001")])
    plan = ProgramPlan.model_validate({**plans()[0].model_dump(), "coverage": "partial", "requirements": root.model_dump()})
    result = evaluate_draft(plan, [DraftCourse(**course())]).root
    assert result.children[0].status == "unknown" and result.status == "unknown"


@pytest.mark.parametrize("optional", [False, True])
def test_exclusion_only_mention_blocks_other_open_pools(optional):
    from schemas.course_program_context import course_placements, explicitly_named
    from schemas.plan_draft import DraftCourse, evaluate_draft
    from schemas.program_plan import ProgramPlan

    membership = ({"course_ranges": [{"start": "CS 5000", "end": "CS 5999"}]} if optional
                  else {"subject_codes": ["CS"]})
    excluded = node("select", label="exclusion only", excluded_course_codes=["CS 5001"],
                    min_courses=1, **membership)
    other = node("optional", activate_when="Project approval", children=[excluded]) if optional else excluded
    rules = node("all_of", children=[node("select", label="other open pool", subject_codes=["CS"], min_courses=1), other])
    plan = ProgramPlan.model_validate({**plans()[0].model_dump(), "coverage": "partial", "requirements": rules.model_dump()})
    assert explicitly_named(plan.requirements, "cs5001") is True
    placements, omitted = course_placements(plan.requirements, "CS 5001")
    assert [p.relation for p in placements] == ["excluded"] and omitted == 0
    result = evaluate_draft(plan, [DraftCourse(**course())])
    assert result.root.children[0].status == "missing" and result.root.children[0].possible == []
    assert result.unplaced == []  # Exclusion-only mention still blocks other open pools (H3 unchanged).


def test_valid_partial_condition_child_never_claims_met():
    from schemas.plan_draft import DraftCourse, evaluate_draft
    from schemas.program_plan import ProgramPlan

    rules = node("all_of", children=[node("condition", label="GPA approval"), node("course", course_code="CS 5001")])
    plan = ProgramPlan.model_validate({**plans()[0].model_dump(), "coverage": "partial", "requirements": rules.model_dump()})
    result = evaluate_draft(plan, [DraftCourse(**course())])
    assert result.root.status == "unknown" and result.root.children[0].status == "unknown"
    assert "文字条件" in " ".join(result.root.children[0].reasons)


# Batch L (10-21), L4: the parser the draft route uses. Moved here from test_page_state_l.py when R8
# deleted the Streamlit tests. 中文：草案接口用的解析器；R8 删 Streamlit 测试时从 test_page_state_l.py 搬来。
@pytest.mark.parametrize(("raw", "codes"), [
    ("CS 5800.", ["CS 5800"]),
    ("CS 5800。", ["CS 5800"]),
    ("CS 5800, CS 5004.", ["CS 5800", "CS 5004"]),
    ("CS 5800。CS 5004。", ["CS 5800", "CS 5004"]),
    ("CS 5800\u200b", ["CS 5800"]),
    ("\ufeffCS\u200c 5800\u2060", ["CS 5800"]),
    ("CS 58\u200d00", ["CS 5800"]),
    # A23 NIT-3: the soft hyphen and the direction marks are invisible on copy too.
    ("CS 58\N{SOFT HYPHEN}00", ["CS 5800"]),
    ("CS 5800\N{LEFT-TO-RIGHT MARK}", ["CS 5800"]),
    ("\N{RIGHT-TO-LEFT MARK}CS 5800", ["CS 5800"]),
    ("cs5800.", ["CS 5800"]),
    ("ＣＳ　５８００．", ["CS 5800"]),
])
def test_l4_a_closing_period_or_zero_width_character_does_not_break_the_last_code(raw, codes):
    assert parse_course_codes(raw) == (codes, [])


def test_l4_invalid_tokens_are_still_reported_once_without_the_period():
    assert parse_course_codes("neu-cs-6130.") == ([], ["neu-cs-6130"])
    assert parse_course_codes("CS 5800 XYZ.") == (["CS 5800"], ["XYZ"])
    assert parse_course_codes("CS 5800 .") == (["CS 5800"], [])


def test_a_matching_number_from_another_subject_cannot_fill_a_range():
    pool = node("select", min_credits=8, course_ranges=[{"start": "CS 5100", "end": "CS 5999"}])
    result = evaluate(pool, [course("CS 5999"), course("DS 5999")])
    assert result.root.status == "missing"
    assert result.root.possible == ["CS 5999"]
    assert result.unplaced == ["DS 5999"]


@pytest.mark.parametrize("credits, status", [(3, "unknown"), (4, "met")])
def test_splitting_shared_courses_must_preserve_both_count_and_credits(credits, status):
    # Giving CS 5002 to Theory leaves two courses, but they must still total eight credits.
    # 中文：把 CS 5002 给理论组后还剩两门，但两门加起来也得够八学分。
    breadth = node("select", label="Breadth", min_courses=2, min_credits=8,
                   course_codes=["CS 5001", "CS 5002", "CS 5003"])
    theory = node("select", label="Theory", min_courses=1, course_codes=["CS 5002"])
    rule = node("all_of", children=[breadth, theory])
    result = evaluate(rule, [course(), course("CS 5002"), course("CS 5003", credits)])
    assert [child.status for child in result.root.children] == [status, status]
