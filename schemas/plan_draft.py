"""Pure, bounded interpretation of self-entered course codes, NOT degree eligibility.
中文：只按用户填写的课号解释已记录规则，不推断成绩、减免、审批、个人资格或开课。
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from schemas.program_plan import ProgramPlan, RequirementNode, normalize_code

MAX_DRAFT_COURSES = 20
# Bounds for the split search over shared candidates; past either one the group stays "unknown", as before.
# 中文：共用候选分配搜索的上限；超了就照旧「不确定」，不会卡住。
MAX_SPLIT_STEPS = 30_000  # per draft, shared by every group
MAX_SPLIT_WORLDS = 64
Status = Literal["met", "missing", "unknown", "not_evaluated"]
# The API's draft answer always carries every field, so its OpenAPI schema marks the defaulted ones required too
# (R4b); validation is unchanged. 中文：API 的草案回答总带着每个字段，OpenAPI 里有默认值的也标成必有（R4b）；校验不变。
_DRAFT = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)


class DraftCourse(BaseModel):
    model_config = _DRAFT
    course_id: str = Field(min_length=1, max_length=200)
    code: str
    name: str = Field(min_length=1, max_length=500)
    credits: int | None = Field(default=None, strict=True, ge=0, le=12)

    @field_validator("code")
    @classmethod
    def canonical_code(cls, value: str) -> str:
        return normalize_code(value)


class DraftNode(BaseModel):
    model_config = _DRAFT
    kind: str = Field(min_length=1, max_length=32)
    label: str = Field(min_length=1, max_length=1000)
    status: Status | None
    reasons: list[str] = Field(default_factory=list, max_length=10)
    reasons_omitted: int = Field(default=0, ge=0)
    counted: list[str] = Field(default_factory=list, max_length=MAX_DRAFT_COURSES)
    possible: list[str] = Field(default_factory=list, max_length=MAX_DRAFT_COURSES)
    missing: list[str] = Field(default_factory=list, max_length=10)
    missing_omitted: int = Field(default=0, ge=0)
    shortfall: dict[str, int] = Field(default_factory=dict)
    children: list[DraftNode] = Field(default_factory=list, max_length=40)


class DraftResult(BaseModel):
    model_config = _DRAFT
    root: DraftNode
    unplaced: list[str] = Field(default_factory=list, max_length=MAX_DRAFT_COURSES)
    summary_counts: dict[str, int]


def _selection(node: RequirementNode, certain: list[DraftCourse], opened: list[DraftCourse],
               elsewhere: frozenset[str] = frozenset()):
    """Lower bound: explicit known values; upper bound: unknown credits at schema cap 12.
    `elsewhere`: pool courses already counted by another group; the caller names them in their own reason.
    中文：开放池不成为确定候选，未知学分不变成零；某维已足够时不被无关未知拖低。已算进别组的开放池课程由调用方另写原因。
    The range line appears once, at the first unmet count or credit target. 中文：范围那一行每组只写一次。
    """
    statuses, reasons, gaps = [], [], {}
    pool = [c.code for c in opened if c.code not in elsewhere]
    for dimension, target, known, upper in (
        ("courses", node.min_courses, len(certain), len(certain) + len(opened)),
        ("credits", node.min_credits, sum(c.credits or 0 for c in certain),
         sum(c.credits if c.credits is not None else 12 for c in [*certain, *opened])),
        ("areas", node.min_areas, sum(any(c.code in codes for c in certain) for codes in node.areas.values()),
         sum(any(c.code in codes for c in certain) for codes in node.areas.values())),
    ):
        if target is None:
            continue
        gaps[dimension] = max(0, target - (upper if dimension == "courses" else known))
        status = "met" if known >= target else "missing" if upper < target else "unknown"
        statuses.append(status)
        if status != "met":
            if dimension == "credits":
                reasons.append(f"按已知确定学分距目标差 {max(0, target-known)} 学分；不是确认还需补修的学分。")
                if any(c.credits is None for c in [*certain, *opened]):
                    reasons.append("学分未知：" + "、".join(c.code for c in [*certain, *opened] if c.credits is None))
            elif dimension == "courses":
                reasons.append(f"还差 {target-upper} 门（含可能候选的门数上限）。" if upper < target else
                               f"确定计入 {known} 门，其余要靠范围内可能计入的课，需项目确认。")
            else:
                reasons.append(f"还差 {target-known} 个领域。")
            if pool and dimension != "areas":
                reasons.append("范围内可能计入：" + "、".join(pool) + "；是否能算，要项目确认。")
                pool = []
    status = "missing" if "missing" in statuses else "unknown" if "unknown" in statuses else "met"
    return status, gaps, reasons


def _meets(node: RequirementNode, chosen: list[DraftCourse]) -> bool:
    """The same lower bound as `_selection`'s "met": certain courses only, unknown credits count as 0.
    中文：和 `_selection` 判「满足」同一个下界：只算确定候选，未知学分按 0。"""
    if node.kind == "course":
        return any(c.code == node.course_code for c in chosen)
    if node.min_courses is not None and len(chosen) < node.min_courses:
        return False
    if node.min_credits is not None and sum(c.credits or 0 for c in chosen) < node.min_credits:
        return False
    return node.min_areas is None or sum(any(c.code in codes for c in chosen)
                                         for codes in node.areas.values()) >= node.min_areas


def _can_split(members: list[tuple[RequirementNode, list[DraftCourse]]], budget: list[int]) -> bool | None:
    """Can each course go to at most one member so that every member is met? None when the step budget ran out.
    Giving a course away never hurts the one that gets it, so every shared course goes to one of its owners.
    中文：能不能把每门课只给一组、让每组都够？预算用完返回 None，调用方照旧「不确定」。
    """
    holders = defaultdict(list)
    for index, (_, candidates) in enumerate(members):
        for course in candidates:
            holders[course.code].append(index)
    by_code = {c.code: c for _, candidates in members for c in candidates}
    shared = sorted((code for code, owners in holders.items() if len(owners) > 1), key=lambda code: len(holders[code]))
    given = [[c for c in candidates if len(holders[c.code]) == 1] for _, candidates in members]

    def search(position):
        budget[0] -= 1
        if budget[0] < 0:
            return None
        rest = shared[position:]
        # Prune when a member cannot be met even with every remaining course it could still get.
        # 中文：某组把剩下能拿的课全拿到也不够，就剪掉。
        for index, (node, _) in enumerate(members):
            if not _meets(node, given[index] + [by_code[code] for code in rest if index in holders[code]]):
                return False
        if all(_meets(node, given[index]) for index, (node, _) in enumerate(members)):
            return True
        if position == len(shared):
            return False
        course = by_code[shared[position]]
        for index in holders[course.code]:
            given[index].append(course)
            found = search(position + 1)
            given[index].pop()
            if found is not False:
                return found
        return False

    return search(0)


def _reach(start: tuple, edges: dict) -> frozenset:
    """Groups connected to `start` through shared candidates. 中文：经共用候选连到 `start` 的组。"""
    found, frontier = {start}, [start]
    while frontier:
        for other in edges.get(frontier.pop(), set()) - found:
            found.add(other)
            frontier.append(other)
    return frozenset(found)


def _required_codes(node: RequirementNode) -> set[str]:
    """Course leaves that mark an OR exit as started: the ones reached through AND and nested OR groups.
    中文：标志「走了这个出口」的必修课：经过 AND 和里层「任选其一」能走到的课号叶子。"""
    found, stack = set(), [node]
    while stack:
        current = stack.pop()
        if current.kind == "course":
            found.add(current.course_code)
        elif current.kind in {"all_of", "any_of"}:
            stack.extend(current.children)
    return found


def _live_sets(node: RequirementNode, at: tuple, closure: frozenset, above: set, asked: tuple, drafted: set[str]):
    """Every (set of closure groups live together below `at`, took an escape exit?). At an OR, only exits that hold
    such a group and whose required courses the draft touches (or that have none) are taken. When the asked group is
    outside that OR and the draft touches no exit's required courses, an exit holding no competing group may also be
    taken (e.g. "electives instead of a concentration").
    中文：OR 只在「含竞争组、且你填过它的必修课」的出口里挑；看的这组在这个 OR 外面、且学生没填过任何出口的必修课时，
    也可以走没有竞争组的出口。
    """
    if at in closure:
        return [(frozenset({at}), False)]
    if at not in above:
        return [(frozenset(), False)]
    if node.kind == "any_of":
        out = []
        for i, child in enumerate(node.children):
            required = _required_codes(child)
            if (*at, i) in above and (not required or required & drafted):
                out += _live_sets(child, (*at, i), closure, above, asked, drafted)
        untouched = not any(_required_codes(child) & drafted for child in node.children)
        if asked[:len(at)] != at and untouched and any((*at, i) not in above for i in range(len(node.children))):
            out.append((frozenset(), True))
        return out[:MAX_SPLIT_WORLDS + 1]
    out = [(frozenset(), False)]
    for i, child in enumerate(node.children):
        out = [(left | right, a or b) for left, a in out
               for right, b in _live_sets(child, (*at, i), closure, above, asked, drafted)]
        out = out[:MAX_SPLIT_WORLDS + 1]
    return out


def _split_verdict(path: tuple, root: RequirementNode, edges: dict, groups: dict, loose: set[tuple],
                   drafted: set[str], cache: dict, budget: list[int]):
    """Returns "split" (or "escape", met only by taking an exit with no competing group) when, in one way of taking
    the OR exits, every live group sharing candidates with this one (directly or through others) can be met with each
    course used once; False otherwise, also when a bound is hit. Escape-free ways come first, so a real split is
    preferred. `cache` keeps the answer per live group set, which other groups of the same set ask again.
    中文：共用候选连成一片的组放在同一种走法下一起分，每门课只算一组也都够就返回 "split"（靠走没有竞争组的出口才够时
    返回 "escape"）；分不开或超上限返回 False。
    """
    closure = _reach(path, edges)
    if closure & loose:
        return False
    above = {member[:depth] for member in closure for depth in range(len(member) + 1)}
    worlds = _live_sets(root, (), closure, above, path, drafted)
    if len(worlds) > MAX_SPLIT_WORLDS:
        return False
    for live, escaped in sorted(worlds, key=lambda w: w[1]):
        if path not in live:
            continue
        # Every live group of this way is split together, so every "met" comes from one workable way.
        # 中文：同一种走法下活着的组全部一起分，所有「满足」都来自同一种走得通的走法。
        if live not in cache:
            cache[live] = _can_split([groups[member] for member in sorted(live)], budget)
        if cache[live] is None:
            return False
        if cache[live]:
            return "escape" if escaped else "split"
    return False


def _codes_below(node: RequirementNode, courses: list[DraftCourse]) -> list[str]:
    drafted = {c.code for c in courses}
    found = [node.course_code] if node.kind == "course" and node.course_code in drafted else []
    if node.kind == "select":
        found += [c.code for c in courses if c.code in node.course_codes and c.code not in node.excluded_course_codes]
    for child in node.children:
        found += _codes_below(child, courses)
    return found


def _optional_courses(node: RequirementNode, courses: list[DraftCourse]) -> list[tuple[RequirementNode, list[str]]]:
    """(optional branch, draft codes below it), so a group named in its activation text can point back at it.
    中文：每个可选分支下学生填了的课；分支启用条件里写了某组的名字时，那一组要提一句。"""
    found = []
    if node.kind == "optional":
        codes = list(dict.fromkeys(_codes_below(node, courses)))
        if codes:
            found.append((node, codes))
    for child in node.children:
        found += _optional_courses(child, courses)
    return found


def _blocked_codes(node: RequirementNode) -> set[str]:
    """Codes no open pool may take: `course` leaves and exclusions anywhere in the plan.
    Another group's finite candidates are not blocked: a spare one may still count here (H3, 2026-10-20).
    中文：任何开放池都不收的课号：整份方案里的 `course` 叶子和任何位置的排除项。别组的有限候选不在此列，
    多修的那门仍可能计入本组（H3，2026-10-20）。
    """
    found = {node.course_code} if node.kind == "course" else set(node.excluded_course_codes)
    for child in node.children:
        found |= _blocked_codes(child)
    return found


def evaluate_draft(plan: ProgramPlan, courses: list[DraftCourse]) -> DraftResult:
    if plan.review_status != "source_checked":
        raise ValueError("Draft requires a source_checked plan")
    courses = [DraftCourse.model_validate(c.model_dump() if isinstance(c, DraftCourse) else c) for c in courses]
    if len(courses) > MAX_DRAFT_COURSES or len({c.code for c in courses}) != len(courses):
        raise ValueError("At most 20 distinct course codes are allowed")
    blocked = _blocked_codes(plan.requirements)
    by_code = {c.code: c for c in courses}
    owners = defaultdict(list)
    node_kinds = {}
    placed = set()
    groups = {}  # path -> (node, its certain draft courses) for every active course leaf / select holding one

    def candidates(node):
        certain = [c for c in courses if c.code in node.course_codes and c.code not in node.excluded_course_codes]
        opened = [c for c in courses if c.code not in blocked and c.code not in node.course_codes
                  and (c.code.split()[0] in node.subject_codes or any(r.contains(c.code) for r in node.course_ranges))]
        return certain, opened

    def collect(node, path=(), active=True):
        node_kinds[path] = node.kind
        active = active and node.kind != "optional"
        certain, opened = candidates(node) if node.kind == "select" else ([], [])
        codes = [node.course_code] if node.kind == "course" and node.course_code in by_code else [c.code for c in certain]
        placed.update(codes)
        placed.update(c.code for c in opened)
        placed.update(c.code for c in courses if c.code in node.excluded_course_codes)
        if active and node.kind in {"course", "select"}:
            for code in codes:
                owners[code].append((path, node.label, node.kind))
            if codes:
                groups[path] = (node, [by_code[code] for code in codes] if node.kind == "course" else certain)
        for i, child in enumerate(node.children):
            collect(child, (*path, i), active)

    collect(plan.requirements)
    optional_courses = _optional_courses(plan.requirements, courses)
    drafted = set(by_code)
    # A single course that is an OR exit's requirement reads "met" without this search, so it cannot be weighed against
    # a group that needs the same course: such groups stay "unknown".
    # 中文：「任选其一」里的单门课不经过分课就写「满足」，别的组也要用这门课时判不准，所以照旧「不确定」。
    loose = {path for path, (node, _) in groups.items() if node.kind == "course"
             and any(node_kinds[path[:i]] == "any_of" for i in range(len(path)))}
    split_cache, split_budget = {}, [MAX_SPLIT_STEPS]  # one budget for the whole draft bounds the total time

    def group_missing(child):
        if child.kind == "any_of":
            return child.label + "（任选其一，见子项）"
        if child.kind == "all_of":
            return child.label + "（全部子项，见下方）"
        if child.kind == "course":
            return child.label + "（" + "、".join(child.missing) + "）"
        gaps = child.shortfall
        parts = ([f"还差 {gaps['courses']} 门"] if gaps.get("courses") else [])
        if gaps.get("credits"):
            parts.append(f"按已知确定学分距目标差 {gaps['credits']} 学分")
        if gaps.get("areas"):
            parts.append(f"还差 {gaps['areas']} 个领域")
        return child.label + ("（" + "；".join(parts) + "）" if parts else "")

    def coactive(first, second):
        common = ()
        for left, right in zip(first, second):
            if left != right:
                return node_kinds[common] != "any_of"
            common = (*common, left)
        return True

    edges = {}
    for holders in owners.values():
        for (left, _, _), (right, _, _) in itertools.combinations(holders, 2):
            if left != right and coactive(left, right):
                edges.setdefault(left, set()).add(right)
                edges.setdefault(right, set()).add(left)

    def visit(node, path=(), active=True):
        children = [visit(child, (*path, i), active and node.kind != "optional") for i, child in enumerate(node.children)]
        reasons, counted, possible, missing, gaps = [], [], [], [], {}
        inherited_missing = 0
        if node.kind == "course":
            counted = [node.course_code] if node.course_code in by_code else []
            status = "met" if counted else "missing"
            missing = [] if counted else [node.course_code]
            if active and counted and sum(kind == "course" and coactive(path, other) for other, _, kind in owners[node.course_code]) > 1:
                status = "unknown"
                reasons.append(f"{node.course_code} 重复计入多个规则位置；方案没有记录能否两边都算。")
        elif node.kind == "select":
            certain, opened = candidates(node)
            counted = [c.code for c in certain]
            possible = [c.code for c in [*certain, *opened] if c in opened or c.credits is None]
            # A pool course another active group already counts: one reason line per such group, never a ✅ here.
            # 中文：已算进另一个同时生效的组的开放池课程：每个组合成一行原因，这一组不会因此变成 ✅。
            elsewhere = defaultdict(list)
            for c in opened:
                for label in dict.fromkeys(label for other, label, _ in owners[c.code]
                                           if other != path and coactive(path, other)):
                    elsewhere[label].append(c.code)
            status, gaps, reasons = _selection(node, certain, opened,
                                               frozenset(code for codes in elsewhere.values() for code in codes))
            if status != "met":
                reasons += [f"{'、'.join(codes)} 已算进『{label}』；能不能同时算这一组，要项目确认。"
                            for label, codes in elsewhere.items()]
            shared = [c for c in certain if any(other != path and coactive(path, other) for other, _, _ in owners[c.code])]
            if active and status == "met" and shared:
                alone = [c for c in certain if c not in shared]
                if _selection(node, alone, opened)[0] != "met":
                    labels_of = {c.code: list(dict.fromkeys(label for other, label, _ in owners[c.code]
                                                            if other != path and coactive(path, other)))
                                 for c in shared}
                    split = _split_verdict(path, plan.requirements, edges, groups, loose, drafted, split_cache,
                                           split_budget)
                    others = "、".join(dict.fromkeys(label for c in shared for label in labels_of[c.code]))
                    if split:
                        reasons.append(f"{'、'.join(c.code for c in shared)} 也是『{others}』的候选；" + (
                            f"你还没填那边的必修课，按不走那边算，这一组够；以后要走，『{others}』得另外修够。以项目为准。"
                            if split == "escape" else
                            "按每门课只算一组，你填的课分得开，这几组都够。具体算进哪一组、学校是否认可，以项目为准。"))
                    else:
                        status = "unknown"
                        for c in shared:
                            reasons.append(f"{c.code} 重复计入『{'、'.join(labels_of[c.code])}』；能否两边都算，方案没有记录。")
            if active and status != "met":
                # An optional branch whose activation text names this group (e.g. INT 6943 replacing Restricted
                # Electives) is mentioned, and "missing" softens to "unknown".
                # 中文：可选分支的启用条件写了这一组时提一句，「还缺」改「不确定」。
                short = node.label.split("（")[0].strip()
                for option, codes in optional_courses:
                    if short and short in option.activate_when:
                        reasons.append(f"你填了 {'、'.join(codes)}：可选分支『{option.label}』写着「{option.activate_when}」；"
                                       "草案不自动把它算进这一组，要项目确认。")
                        if status == "missing":
                            status = "unknown"
            for c in courses:
                if c.code in node.excluded_course_codes:
                    reasons.append(f"{c.code} 在这一组被明确排除，不算。")
            if status == "missing":
                missing = [code for code in node.course_codes if code not in by_code and code not in node.excluded_course_codes]
        elif node.kind == "optional":
            status = "not_evaluated"
            reasons = ["可选分支，不自动判断：" + node.activate_when]
        elif node.kind in {"condition", "unmodeled"}:
            status = "unknown"
            reasons = [("文字条件，草案不判断：" if node.kind == "condition" else "方案里这部分没有建模：") + node.label]
        elif node.kind in {"all_of", "any_of"}:
            applicable = [child for child in children if child.status != "not_evaluated"]
            states = [child.status for child in applicable]
            if not states:
                status, reasons = "unknown", ["只有可选分支，没有可自动计算的规则。"]
            elif node.kind == "all_of":
                status = "missing" if "missing" in states else "unknown" if "unknown" in states else "met"
            else:
                status = "met" if "met" in states else "unknown" if "unknown" in states else "missing"
            counted = list(dict.fromkeys(code for child in applicable for code in child.counted))
            possible = list(dict.fromkeys(code for child in applicable for code in child.possible))
            if status != "met":
                missing = list(dict.fromkeys(item for child in applicable if child.status == "missing"
                    for item in ([group_missing(child)] if node.kind == "any_of" or child.kind in {"select", "any_of"} else child.missing or [child.label])))
                inherited_missing = sum(child.missing_omitted for child in applicable
                    if child.status == "missing" and node.kind != "any_of" and child.kind not in {"select", "any_of"})
        else:
            status, reasons = "unknown", ["未支持的规则，未自动判定。"]
        if not active:
            status, reasons, missing, gaps = None, [], [], {}
            inherited_missing = 0
        return DraftNode(kind=node.kind, label=node.label, status=status, reasons=[r[:3000] for r in reasons[:10]],
            reasons_omitted=max(0, len(reasons)-10), counted=counted, possible=possible, missing=missing[:10],
            missing_omitted=max(0, len(missing)-10) + inherited_missing, shortfall=gaps, children=children)

    root = visit(plan.requirements)
    if root.status == "met":
        root.status = "unknown"
        note = "这个方案只记录了部分规则。" if plan.coverage == "partial" else "只按已记录规则计算，不作个人学位或注册审核。"
        reasons = [note, *root.reasons]
        root.reasons_omitted += max(0, len(reasons)-10)
        root.reasons = reasons[:10]
    counts = {"met": 0, "missing": 0, "unknown": 0}

    def summarize(result, is_root=False):
        if not is_root and result.kind in {"all_of", "any_of", "select"} and result.status in counts:
            counts[result.status] += 1
        if result.kind == "any_of":
            return  # One choice group, not every alternative as a simultaneous requirement.
        for child in result.children:
            summarize(child)
    summarize(root, True)
    return DraftResult(root=root, unplaced=[c.code for c in courses if c.code not in placed], summary_counts=counts)


def parse_course_codes(raw: str) -> tuple[list[str], list[str]]:
    """NFKC folds full-width letters, digits and spaces; `、`, `/` and `。` separate codes too. Invisible
    characters copied from a web page (zero-width ones, the left-to-right and right-to-left marks, the soft hyphen)
    are dropped, and a sentence's closing `.` is ignored. A dash or underscore joins subject and number only at the
    start of a token, so an internal ID such as `neu-cs-6130` stays one invalid token. The API's draft check (R4b)
    reads input with it, as the Streamlit draft did until R8. 中文：全角字母、数字、空格
    先归一；「、」「/」「。」也能分隔；从网页复制来的隐形字符（零宽字符、左右方向标记、软连字符）去掉，句末的「.」
    不算课号的一部分；内部 ID 只报一条格式错误。API 的草案核对（R4b）用它读输入，R8 以前 Streamlit 的草案也用这一份。
    """
    raw = unicodedata.normalize("NFKC", raw)
    raw = re.sub(r"[\N{SOFT HYPHEN}\N{ZERO WIDTH SPACE}-\N{RIGHT-TO-LEFT MARK}\N{WORD JOINER}\N{ZERO WIDTH NO-BREAK SPACE}]", "", raw)
    raw = re.sub(r"(?i)(?<![\w-])([a-z]{2,4})[-_](?=\d{4}[a-z]?\b)", r"\1 ", raw)
    tokens = [token.rstrip(".") for token in re.split(r"[,，;；、/。\s]+", raw.strip())]
    codes, invalid = [], []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if re.fullmatch(r"[A-Za-z]{2,4}", token) and i + 1 < len(tokens) and re.fullmatch(r"\d{4}[A-Za-z]?", tokens[i+1]):
            token += " " + tokens[i+1]
            i += 1
        if token:
            try:
                codes.append(normalize_code(token))
            except ValueError:
                invalid.append(token[:200])
        i += 1
    return list(dict.fromkeys(codes)), invalid
