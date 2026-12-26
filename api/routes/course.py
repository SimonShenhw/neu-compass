"""GET /course/{course_id} — full Course detail + program-ontology context.

GET /course/{course_id} —— 完整课程详情 + 培养方案本体上下文。

Returns the stored Course with instructor_contact limited to the name.
The response includes soft fields with their evidence_snippets for the UI's
source quotes, plus two ontology lists resolved at request time (Layer 3,
2026-06 UI round 2):

  - program_context: which seeded programs require this course, as what
    (core / foundation / elective_pool / capstone) and in which semester.
  - prerequisites: this course's prereq edges with display names resolved
    in one batched SELECT.

返回存储的课程详情，instructor_contact 只公开姓名。响应包括带 evidence_snippets 的软字段，
因为 UI 的证据气泡组件（Week 6 交付物）需要源引文 —— 外加两份在请求时
即时解析出的本体列表（Layer 3，2026-06 UI 第二轮）：

  - program_context：哪些预置培养方案要求本课程、以什么身份要求
    （core / foundation / elective_pool / capstone）、推荐第几学期。
  - prerequisites：本课程的先修边，用一次批量 SELECT 解析出显示名称。

Tier-aware Co-op data is intentionally NOT mixed in here. The UI calls
GET /coop?course_id=... separately, and that endpoint applies the
visibility filter. Keeping concerns separate avoids smearing two
authorization rules into one response shape.

分层可见的 Co-op 数据故意不混进这里。UI 会单独调用
GET /coop?course_id=...，由那个端点应用可见性过滤。关注点分离，避免把
两套授权规则揉进同一个响应形状里。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from api.dependencies import DbConn, get_alias_repo, get_class_schedule, get_course_repo, get_program_repo
from api.models import CourseDetailOut, CoursePrereqOut, CourseProgramEdgeOut
from db.alias_repository import AliasRepository
from db.program_repository import ProgramRepository
from db.repository import CourseNotFound, CourseRepository
from db.course_requisite_repository import CourseRequisiteRepository
from schemas.class_schedule import ClassSchedule
from schemas.course_requisite_document import CourseRequisiteListing
from schemas.course_requisite_source import CourseRequisiteSource
from rag.answer_evidence import build_answer_evidence
from rag.class_schedule import course_schedule

router = APIRouter(prefix="/course", tags=["course"])


@router.get(
    "/{course_id}",
    response_model=CourseDetailOut,
    summary="Get full Course detail (+ program context)",
    description=(
        "Returns course details with only the instructor's name in "
        "`instructor_contact`. Includes soft fields (workload, difficulty, "
        "skill_tags, career_relevance, controversial_signals) **with their "
        "evidence_snippets** when present — the UI's evidence-bubble "
        "component uses these for source-quote display.\n\n"
        "Additionally resolves the Layer 3 ontology context: "
        "`program_context` (programs whose curriculum lists this course) "
        "and `prerequisites` (prereq edges with display names). Both are "
        "`[]` for courses outside any seeded program.\n\n"
        "Co-op data is **not** mixed in; call `GET /coop?course_id=...` "
        "separately so visibility-tier authorization stays in one place."
        " `answer_evidence` adds recorded catalog provenance, extracted field "
        "quotes, missing fields and source/seed warnings; no raw_text is "
        "automatically labeled official."
        " `course_requisites` lists year-scoped clause documents separately; "
        "literal credit_hours preserve fixed/fractional/range title evidence "
        "without choosing section credits or changing the Course integer field. "
        "description keyword evidence is not an interpreted enrollment rule. "
        "Read-time program_contexts include only same-edition source-checked "
        "plans explicitly naming the course, not personal applicability or merged grades. "
        "No edition/path is auto-selected and legacy edges remain unverified."
        " `class_schedule` lists the classes on the university's public schedule for one "
        "term (`checked_on` says when it was read) and the earlier terms with a class; "
        "no seats or instructors, and null when this site has no schedule data."
    ),
    responses={
        200: {"description": "Course found and returned."},
        404: {"description": "course_id not in `courses` table."},
    },
)
def get_course(
    course_id: str,
    conn: DbConn,
    course_repo: Annotated[CourseRepository, Depends(get_course_repo)],
    program_repo: Annotated[ProgramRepository, Depends(get_program_repo)],
    alias_repo: Annotated[AliasRepository, Depends(get_alias_repo)],
    schedule: Annotated[ClassSchedule | None, Depends(get_class_schedule)],
) -> CourseDetailOut:
    try:
        course = course_repo.get(course_id)
    except CourseNotFound as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found",
        ) from e

    program_context = [
        CourseProgramEdgeOut(
            program_id=program.program_id,
            program_name=program.full_name,
            requirement_type=edge.requirement_type,
            semester_recommended=edge.semester_recommended,
        )
        for program, edge in program_repo.list_programs_for_course(course_id)
    ]

    prereq_edges = program_repo.list_prerequisites(course_id)
    prereq_courses = course_repo.get_batch(
        [p.prereq_course_id for p in prereq_edges],
    )
    cross_listed = alias_repo.cross_listed_codes(list(prereq_courses))
    prerequisites = []
    for p in prereq_edges:
        resolved = prereq_courses.get(p.prereq_course_id)
        codes = []
        if resolved:
            others = cross_listed.get(p.prereq_course_id, set()) - {resolved.primary_code}
            codes = [resolved.primary_code, *sorted(others)]
        prerequisites.append(
            CoursePrereqOut(
                course_id=p.prereq_course_id,
                primary_code=resolved.primary_code if resolved else None,
                primary_name=resolved.primary_name if resolved else None,
                codes=codes,
                requirement=p.requirement,
            )
        )

    return CourseDetailOut(
        **course.model_dump(),
        program_context=program_context,
        prerequisites=prerequisites,
        # The page no longer shows the legacy program list, so no warning about it here (chat/search still warn).
        # 中文：课程页已不显示旧课程表，这里不再提醒；聊天和搜索照旧。
        answer_evidence=build_answer_evidence(conn, [course], schedule_known=schedule is not None)[course.course_id],
        course_requisites=CourseRequisiteRepository(conn).list_for_course(course_id),
        class_schedule=course_schedule(schedule, course.primary_code, course.primary_name) if schedule else None,
    )


@router.get("/{course_id}/requisites", response_model=CourseRequisiteListing,
            summary="Read year-scoped prerequisite/corequisite clauses (not eligibility)")
def get_course_requisites(
    course_id: str, conn: DbConn,
    course_repo: Annotated[CourseRepository, Depends(get_course_repo)],
    catalog_year: Annotated[str | None, Query(pattern=r"^\d{4}-\d{4}$")] = None,
) -> CourseRequisiteListing:
    try:
        course_repo.get(course_id)
    except CourseNotFound as exc:
        raise HTTPException(status_code=404, detail="Course not found") from exc
    if catalog_year is not None:
        try:
            CourseRequisiteSource.edition(catalog_year)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Consecutive catalog edition required") from exc
    return CourseRequisiteRepository(conn).list_for_course(course_id, catalog_year=catalog_year)
