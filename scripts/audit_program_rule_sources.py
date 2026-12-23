"""Offline cross-check of this curated Boston bundle against frozen tables.

Checks candidate sets and group amounts, NOT complete policies or eligibility.
中文：不访问网络/数据库；未知页面结构失败，不自动猜规则或改 seed。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from schemas.program_plan import ProgramPlan  # noqa: E402
from schemas.program_source import verify_archived_source  # noqa: E402

CODE_RE = re.compile(r"\b([A-Z]{2,4})\s+(\d{4}[A-Z]?)\b")
DS_HEADINGS = {
    "computer-science": "Computer Science Concentration—Khoury College of Computer Sciences",
    "data-design-visualization": "Data Design and Visualization Concentration—College of Arts, Media and Design",
    "engineering-theory-modeling": "Engineering Theory and Modeling Concentration—College of Engineering",
}


def row_codes(text: str) -> list[str]:
    return [f"{subject} {number}" for subject, number in CODE_RE.findall(text)]


def tables_by_heading(content: bytes) -> dict:
    soup = BeautifulSoup(content, "html.parser", from_encoding="utf-8")
    tables = {}
    for table in soup.select("table.sc_courselist"):
        heading = table.find_previous(["h2", "h3"])
        if heading is None:
            raise ValueError("Source course table has no heading")
        name = " ".join(heading.get_text(" ", strip=True).split())
        if name in tables:
            raise ValueError("Ambiguous source heading")
        tables[name] = [" ".join(row.get_text(" ", strip=True).split()) for row in table.select("tr")]
    return tables


def credit_groups(rows: list[str], *, allow_leading_courses: bool = False) -> list[tuple[int, list[str]]]:
    groups = []
    for row in rows:
        if row == "Optional Co-op":
            break
        minimum = re.search(r"Complete (?:the remaining )?(\d+) semester hours", row)
        if minimum:
            groups.append((int(minimum.group(1)), []))
        elif row_codes(row):
            if not groups:
                if allow_leading_courses:
                    continue  # Fixed project/thesis rows precede the elective groups.
                raise ValueError("Unattached selection candidates")
            groups[-1][1].extend(row_codes(row))
    return groups


def subject_pool(rows: list[str]) -> tuple[set, set, set]:
    subjects, codes, exclusions = set(), set(), set()
    for row in rows:
        subject = re.match(r"^([A-Z]{2,4})\b", row)
        if not subject:
            continue
        found = row_codes(row)
        if "except" in row:
            subjects.add(subject.group(1))
            exclusions.update(found)
        elif found:
            codes.update(found)
        else:
            subjects.add(subject.group(1))
    if not (subjects or codes):
        raise ValueError("Empty source candidate set")
    return subjects, codes, exclusions


def assert_equal(actual, expected, context):
    if actual != expected:
        raise ValueError(f"Source/curated mismatch: {context}")


def required_groups(node) -> list[tuple[str, ...]]:
    """Keep main-course/recitation pairs; never accept OR as mandatory AND."""
    if node.kind == "course":
        return [(node.course_code,)]
    if node.kind != "all_of":
        raise ValueError("Expected mandatory course groups")
    groups = []
    for child in node.children:
        if child.kind == "condition":
            continue  # Textual grade/waiver conditions are not evaluated here.
        if child.kind == "course":
            groups.append((child.course_code,))
        elif child.kind == "all_of" and all(leaf.kind == "course" for leaf in child.children):
            groups.append(tuple(leaf.course_code for leaf in child.children))
        else:
            raise ValueError("Required course pair cannot become an alternative/unknown group")
    return groups


def source_required_groups(rows: list[str]) -> list[tuple[str, ...]]:
    # Course titles repeat the main code (e.g. "Lab for INFO 5100"); do not
    # turn that repeated reference into a second copy of the same course.
    return [tuple(dict.fromkeys(row_codes(row))) for row in rows if row_codes(row)]


AAI_PICK = re.compile(r"Complete (one|two|three) of the following:? (\d+)")


def codes_in(rows: list[str]) -> list[str]:
    return [code for row in rows for code in row_codes(row)]


def shape(node) -> tuple:
    """Everything the audit compares on a node except its wording. 中文：节点上除措辞外要比的全部字段。"""
    return (node.kind, node.course_code, node.min_courses, node.min_credits, node.min_areas, tuple(node.course_codes),
            tuple(node.subject_codes), tuple((r.start, r.end) for r in node.course_ranges),
            tuple(node.excluded_course_codes), tuple((k, tuple(v)) for k, v in node.areas.items()),
            tuple(shape(child) for child in node.children))


def _node(kind, *children, code=None, count=None, credits=None, pool=()):
    return (kind, code, count, credits, None, tuple(pool), (), (), (), (), children)


def _credits(row: str) -> int | None:
    found = re.search(r"\s(\d+)$", row)
    return int(found[1]) if found and row_codes(row) and not row.startswith("or ") else None


# The course tables a person last read, as a SHA-256 of their text. Any change stops the audit.
# 中文：人最后看过的课表文字的指纹。有一个字不同就停，请人重看网页、改方案，再更新这里。
AAI_TABLES_SHA256 = {"standard": "fdb6030e856d51436067d603d67571eea89781af1d3681d3fd2d4913a327b135",
                     "connect": "3fc168270d52812c65e27d50fe2df94d7551d863febe92d1042b0540a8e8c604"}
_AMOUNT = r"(\d+(?:\.\d+)?)\s*学分"  # The whole number: 1.3 is not 3. 中文：按整个数比，1.3 不能当成 3。


class TablesChangedError(ValueError):
    """Its message carries only the new fingerprint. 中文：报错里只带新指纹，命令行照样打出来。"""


def page_totals(content: bytes) -> tuple[list[str], list[str]]:
    """Every total-hours and minimum-GPA figure on the page. 中文：页面上写的总学分和最低 GPA，全部取出。"""
    text = " ".join(BeautifulSoup(content, "html.parser", from_encoding="utf-8").get_text(" ").split())
    return re.findall(r"(\d+) total semester hours required", text), re.findall(r"Minimum (\d\.\d+) GPA required", text)


def tables_fingerprint(tables: dict) -> str:
    return hashlib.sha256(json.dumps(tables, ensure_ascii=False).encode()).hexdigest()


def audit_aai(plan: ProgramPlan, tables: dict, content: bytes) -> list[str]:
    """Stop if the tables changed, then rebuild the whole tree the page implies and compare it, and the labels.
    中文：课表文字变了就停；再从页面推出整棵树一次比完，核标签里写的学分和 GPA，防的是方案写错。
    """
    if (found := tables_fingerprint(tables)) != AAI_TABLES_SHA256[plan.pathway]:
        raise TablesChangedError(f"AAI course tables changed ({plan.pathway}: {found}). "
                         "中文：课表文字变了，请人重看网页、改方案，再更新指纹。")
    concentrations = [name for name in tables if name.endswith(" Concentration")]
    course = lambda code: _node("course", code=code)  # noqa: E731
    rows = tables["Core Courses"]
    restricted_at = next(i for i, row in enumerate(rows) if row.startswith("Restricted Electives"))
    capstone_at = rows.index("Capstone")
    # The amount is on the header (Connect) or on a "Complete six semester hours" line (standard).
    # 中文：限选学分在 Connect 页写在标题行，普通页写在 "Complete six semester hours" 那行。
    block = rows[restricted_at:capstone_at]
    amounts = [int(m[1]) for row in block if not row_codes(row) and (m := re.search(r"\b(\d+)$", row))]
    if len(amounts) != 1:
        raise ValueError("AAI restricted electives need one amount")
    directions = []
    for heading in concentrations:
        rows_c = tables[heading]
        pick = next(i for i, row in enumerate(rows_c) if AAI_PICK.fullmatch(row))
        count, hours = AAI_PICK.fullmatch(rows_c[pick]).groups()
        directions.append(_node("all_of", *map(course, codes_in(rows_c[:pick])), _node(
            "select", count={"one": 1, "two": 2, "three": 3}[count], credits=int(hours), pool=codes_in(rows_c[pick:]))))
    extra = tables["Optional Experiential Learning Opportunities"]
    iel_at = extra.index("Integrative Experiential Learning")
    prep, *work = codes_in(extra[extra.index("Co-op"):iel_at])
    expected = _node("all_of", *(
        [_node("all_of", *map(course, codes_in(tables["Connect Courses"])))] if plan.pathway == "connect" else []),
        _node("all_of", *map(course, codes_in(rows[:restricted_at]))),
        _node("select", credits=amounts[0], pool=codes_in(block)),
        *map(course, codes_in(rows[capstone_at:])),
        _node("any_of", *directions, _node("condition")),
        _node("condition"),
        _node("optional", _node("all_of", course(prep), _node("any_of", *map(course, work)))),
        _node("optional", *map(course, codes_in(extra[iel_at:]))),
        _node("unmodeled"))
    # The tree must read the page whole: every course once, choose-from rows only in directions, "or" only in Co-op.
    # 中文：树要把页面读全：每个课号进树一次，「选几门」只在方向里，以 or 开头的只有工作经历的备选。
    page_rows = [row for rows_t in tables.values() for row in rows_t]

    def used(node) -> Counter:
        return Counter([node[1]] if node[1] else []) + Counter(node[5]) + sum(map(used, node[10]), Counter())

    assert_equal(used(expected), Counter(codes_in(page_rows)), "AAI courses on the page")
    assert_equal(sum("of the following" in row for row in page_rows), len(concentrations), "AAI choose-from rows")
    assert_equal([row for row in page_rows if row.startswith("or ")],
                 [row for row in extra[extra.index("Co-op"):iel_at] if row_codes(row)][2:], "AAI Co-op alternatives")
    assert_equal(shape(plan.requirements), expected, "AAI rule tree")
    options = next(node for node in plan.requirements.children if node.kind == "any_of")
    assert_equal([b.label for b in options.children[:-1]],
                 [h.removesuffix("Concentration") + "方向" for h in concentrations], "AAI concentration names")
    # Credits written in labels must be the page's. 中文：标签里写的学分要跟页面一致。
    hours = {code: value for rows_t in tables.values() for row in rows_t
             if (value := _credits(row)) is not None for code in row_codes(row)[:1]}

    def worth(node) -> int:
        if node.kind == "course":
            return hours.get(node.course_code, 0)
        if node.kind == "select":
            return node.min_credits
        values = {worth(child) for child in node.children if child.kind not in ("condition", "unmodeled", "optional")}
        if node.kind == "any_of" and len(values) != 1:
            raise ValueError("AAI alternatives differ in credits")
        return values.pop() if node.kind == "any_of" else sum(worth(c) for c in node.children if c.kind != "optional")

    totals, gpas = page_totals(content)
    stack = [plan.requirements]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        if re.search(r"(?:\d+|[一二两三四五六七八九十]+)\s*门", node.label):
            raise ValueError(f"Course counts in labels are not checked: {node.label}")
        stated = re.findall(_AMOUNT, node.label)
        if node.kind == "course":
            page_hours = hours.get(node.course_code)
            assert_equal(stated, [str(page_hours)] if page_hours else [], node.course_code)
        elif node.kind in ("all_of", "any_of", "select"):
            assert_equal(set(stated), {str(worth(node))} if stated else set(), f"credits of {node.label}")
        else:
            # Only the total line may state credits elsewhere. 中文：别的标签里只有总学分那行能写学分。
            assert_equal(stated, totals[:1] if node.label.startswith("总共") else [], f"credits of {node.label}")
    for node, section in zip([n for n in plan.requirements.children if n.kind == "optional"],
                             [extra[:iel_at], extra[iel_at:]], strict=True):
        page = {n for row in section if not row_codes(row)
                for n in re.findall(r"(\d+) (?:\w+ )?(?:semester )?hours?\b", row)}
        assert_equal(set(re.findall(_AMOUNT, node.activate_when)), page, node.label)
    if len(totals) != 1 or len(gpas) != 1 or not any(
            n.kind == "condition" and re.search(rf"总共 {totals[0]} 学分.*GPA 至少 {re.escape(gpas[0])}(?![\d.])", n.label)
            for n in plan.requirements.children):
        raise ValueError("Source/curated mismatch: AAI total semester hours or GPA")
    return ["whole rule tree: kinds, codes, amounts, pools and order", "credits and GPA written in labels",
            f"total {totals[0]} semester hours, GPA {gpas[0]}"]


def ds_total_and_gpa(plan: ProgramPlan, content: bytes) -> list[str]:
    """Everything is required; the page's total hours and minimum GPA are stated once, and no other label mentions them.
    中文：根节点是全都要；总学分和最低 GPA 照页面写一次，整份方案别处不再提总要求和 GPA。"""
    assert_equal(plan.requirements.kind, "all_of", "DS root kind")
    totals, gpas = page_totals(content)
    stack, labels = [plan.requirements], ""
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        labels += node.label + "\n"
    if len(totals) != 1 or len(gpas) != 1:
        raise ValueError("Source/curated mismatch: DS total semester hours or GPA on the page")
    gpa = re.escape(gpas[0]) + r"(?!\d)"
    rest, found = re.subn(rf"总要求 {totals[0]} 学分、最低 GPA {gpa}", "", labels, count=1)
    # The core GPA may repeat the minimum. 中文：core 的 GPA 可以再写一遍，数字一样。
    rest = re.sub(rf"core 累计 GPA 至少 {gpa}", "", rest)
    if not found or re.search("总要求|GPA", rest):
        raise ValueError("Source/curated mismatch: DS total semester hours or GPA")
    return [f"total {totals[0]} semester hours, GPA {gpas[0]}"]


def audit_plan(plan: ProgramPlan, source_dir: Path) -> dict:
    verify_archived_source(plan, source_dir)
    content = (source_dir / f"{plan.source_html_sha256}.html").read_bytes()
    tables = tables_by_heading(content)
    children = plan.requirements.children
    checks = []
    if plan.program_id == "cs-ms" and plan.pathway in {"standard", "align"}:
        if plan.pathway == "align":
            assert_equal(required_groups(children[0]), source_required_groups(tables["Align Bridge Coursework"]), "CS Align bridge groups")
            assert_equal(required_groups(children[1]), source_required_groups(tables["Core Requirements"]), "CS Align core")
            checks.append("Align bridge main/recitation groups and separate core")
        breadth = next(node for node in children if node.kind == "select" and node.min_areas)
        source_areas, area = {}, None
        rows = tables["Breadth Areas"]
        if not any(re.search(r"(?:Complete|Select) three courses from at least two", row) and row.endswith("12") for row in rows):
            raise ValueError("Missing breadth amount/area rule")
        for row in rows:
            if row in breadth.areas:
                area = row
                source_areas[area] = []
            elif row_codes(row):
                if area is None:
                    raise ValueError("Unattached breadth course")
                source_areas[area].extend(row_codes(row))
        assert_equal(breadth.areas, source_areas, "CS breadth memberships")
        assert_equal((breadth.min_courses, breadth.min_credits, breadth.min_areas), (3, 12, 2), "CS breadth minima")
        elective = next(node for node in children if node.kind == "select" and not node.min_areas)
        groups = credit_groups(tables["Electives"])
        if len(groups) != 1:
            raise ValueError("Unexpected CS elective groups")
        range_rows = [row for row in tables["Electives"] if " to " in row and len(row_codes(row)) == 2]
        assert_equal([(r.start, r.end) for r in elective.course_ranges], [tuple(row_codes(row)) for row in range_rows], "CS intervals")
        endpoints = {code for row in range_rows for code in row_codes(row)}
        assert_equal(set(elective.course_codes), set(groups[0][1]) - endpoints, "CS explicit elective pool")
        assert_equal(elective.min_credits, groups[0][0], "CS elective credits")
        assert_equal((elective.subject_codes, elective.excluded_course_codes), ([], []), "CS extra filters")
        checks.extend(["breadth: 25 codes / 3 areas / 3 courses / 12 credits / 2 areas minimum", "electives: 12 credits / explicit codes and numeric interval"])
    elif plan.program_id == "ds-ms" and plan.pathway == "standard" and plan.concentration is None:
        # Page rows starting with "or" are alternatives to the row above. 中文：以 or 开头的行是上一行的备选。
        source_core: list[tuple[str, ...]] = []
        for row in tables["Data Science Core"]:
            if not row_codes(row):
                continue
            if row.startswith("or "):
                if not source_core:
                    raise ValueError("Unattached DS core alternative")
                source_core[-1] += tuple(row_codes(row))
            else:
                source_core.append(tuple(row_codes(row)))

        def core_group(node) -> tuple[str, ...]:
            if node.kind == "course":
                return (node.course_code,)
            if node.kind == "any_of" and all(child.kind == "course" for child in node.children):
                return tuple(child.course_code for child in node.children)
            raise ValueError("Unexpected DS core node")

        plan_core = [core_group(node) for node in children if node.kind not in ("condition", "unmodeled")]
        assert_equal(plan_core, source_core, "DS core groups")
        checks = ["core groups with OR alternatives", *ds_total_and_gpa(plan, content)]
    elif plan.program_id == "ds-ms" and plan.pathway == "standard" and plan.concentration in DS_HEADINGS:
        rows = tables[DS_HEADINGS[plan.concentration]]
        groups = credit_groups(rows)
        selections = [node for node in children if node.kind == "select"]
        assert_equal([(node.min_credits, node.course_codes) for node in selections], groups, "DS concentration groups")
        if any(node.subject_codes or node.course_ranges or node.excluded_course_codes for node in selections):
            raise ValueError("Unexpected DS candidate filters")
        coop = next(node for node in children if node.kind == "optional")
        stack, coop_codes = [coop], []
        while stack:
            node = stack.pop()
            if node.course_code:
                coop_codes.append(node.course_code)
            stack.extend(node.children)
        start = rows.index("Optional Co-op")
        assert_equal(set(coop_codes), {code for row in rows[start + 1:] for code in row_codes(row)}, "DS optional co-op codes")
        checks = [f"concentration groups: {[(amount, len(codes)) for amount, codes in groups]}", "optional co-op pool",
                  *ds_total_and_gpa(plan, content)]
    elif plan.program_id == "info-ms" and plan.pathway == "standard" and plan.concentration == "general":
        options = next(node for node in children if node.kind == "any_of")
        assert_equal([branch.label for branch in options.children], ["Coursework Option", "Project Option", "Thesis Option"], "INFO alternatives")
        restricted = subject_pool(tables["Restricted Electives Course List"])
        other = subject_pool(tables["Other Electives Course List"])
        for branch in options.children:
            rows = tables[branch.label]
            source_minima = [amount for amount, _ in credit_groups(rows, allow_leading_courses=True)]
            selections = [node for node in branch.children if node.kind == "select"]
            assert_equal([node.min_credits for node in selections], source_minima, "INFO branch credits")
            assert_equal([node.course_code for node in branch.children if node.kind == "course"],
                         [code for row in rows if row.startswith("INFO") for code in row_codes(row)], "INFO branch project/thesis")
            if len(selections) != 2:
                raise ValueError("INFO branch must retain two pools")
            for node, source_pool in zip(selections, [restricted, other], strict=True):
                assert_equal((set(node.subject_codes), set(node.course_codes), set(node.excluded_course_codes)), source_pool, "INFO subjects/exclusions")
                assert_equal(node.course_ranges, [], "INFO unexpected ranges")
        checks = ["3 alternative exits / project-thesis courses / branch credit amounts", "2 subject pools / exact named exclusions"]
    elif plan.program_id == "info-ms" and plan.pathway == "bridge" and plan.concentration is None:
        assert_equal(required_groups(children[0]), source_required_groups(tables["Core Requirements"]), "INFO Bridge core groups")
        selections = [node for node in children if node.kind == "select"]
        if len(selections) != 2:
            raise ValueError("INFO Bridge must retain restricted and other groups")
        restricted, elective = selections
        assert_equal([(restricted.min_credits, restricted.course_codes)], credit_groups(tables["Restricted Electives"]), "INFO Bridge restricted pool")
        assert_equal((restricted.subject_codes, restricted.course_ranges, restricted.excluded_course_codes), ([], [], []), "INFO Bridge restricted filters")
        assert_equal((set(elective.subject_codes), set(elective.course_codes), set(elective.excluded_course_codes)),
                     subject_pool(tables["Electives"]), "INFO Bridge elective subjects/exclusions")
        assert_equal(elective.course_ranges, [], "INFO Bridge unexpected ranges")
        elective_amounts = [amount for amount, _ in credit_groups(tables["Electives"])]
        assert_equal([elective.min_credits], elective_amounts, "INFO Bridge elective credits")
        coop = next(node for node in children if node.kind == "optional")
        group = coop.children[0]
        if group.kind != "all_of" or len(group.children) != 2 or group.children[0].kind != "course" or group.children[1].kind != "any_of":
            raise ValueError("INFO Bridge optional Co-op needs preparation AND one alternative experience")
        work = group.children[1]
        if any(node.kind != "course" for node in work.children):
            raise ValueError("Unexpected Co-op experience shape")
        assert_equal({group.children[0].course_code, *(node.course_code for node in work.children)},
                     {code for row in tables["Optional Co-op Experience"] for code in row_codes(row)}, "INFO Bridge optional Co-op")
        checks = ["Bridge core main/lab groups", "12-credit restricted and elective pools with exact exclusions", "optional Co-op preparation AND alternative experience"]
    elif plan.program_id == "aai-ms" and plan.pathway in {"standard", "connect"} and plan.concentration is None:
        checks = audit_aai(plan, tables, content)
    else:
        raise ValueError("No source-table audit adapter for this scope")
    return {"plan_id": plan.plan_id, "checks": checks, "coverage": plan.coverage,
            "limitation": "Candidate-table checks only, not full policy or eligibility verification"}


def cli() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-file", required=True, type=Path)
    parser.add_argument("--source-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        data = json.loads(args.plan_file.read_text(encoding="utf-8-sig"))
        if not isinstance(data, list) or not data:
            raise ValueError("Expected nonempty plan array")
        results = [audit_plan(ProgramPlan.model_validate(item), args.source_dir) for item in data]
        print(json.dumps(results, ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, StopIteration) as exc:
        detail = f": {exc}" if isinstance(exc, TablesChangedError) else ""
        print(f"Offline source-table audit failed ({type(exc).__name__}){detail}; no files or database changed.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
