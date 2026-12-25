"""Profile and subject writes.

No function here takes a user id or a profile id. Identity comes from the
session through app.access.door, which is the only place that resolves who the
caller is. A write cannot be aimed at another student because there is no
argument in which to aim it.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.access import door
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.modules.academic.models import Assessment, ClassSession, StudentProfile, Subject
from app.modules.library.models import Document
from app.modules.academic.schemas import (
    AcademicProfileIn,
    AssessmentIn,
    AssessmentPatch,
    SessionIn,
    SubjectIn,
)
from app.modules.catalog import service as catalog_service


def upsert_profile(db: Session, payload: AcademicProfileIn) -> StudentProfile:
    country = catalog_service.get_country_by_iso2(db, payload.country_code)

    university = faculty = department = programme = curriculum = None
    if payload.university_slug:
        university = catalog_service.resolve_university(db, payload.university_slug, payload.country_code)
    if payload.faculty_slug:
        if university is None:
            raise ValidationFailed("faculty_slug requires university_slug")
        faculty = catalog_service.resolve_faculty(db, university.id, payload.faculty_slug)
    if payload.department_slug:
        if faculty is None:
            raise ValidationFailed("department_slug requires faculty_slug")
        department = catalog_service.resolve_department(db, faculty.id, payload.department_slug)
    if payload.programme_slug:
        if department is None:
            raise ValidationFailed("programme_slug requires department_slug")
        programme = catalog_service.resolve_programme(db, department.id, payload.programme_slug)
    if programme is not None:
        curriculum = catalog_service.resolve_curriculum(db, programme.id, payload.curriculum_version)

    profile = door.find_profile(db)
    if profile is None:
        profile = StudentProfile(user_id=door.student_id(db))
        db.add(profile)

    profile.country_id = country.id if country else None
    profile.university_id = university.id if university else None
    profile.faculty_id = faculty.id if faculty else None
    profile.department_id = department.id if department else None
    profile.programme_id = programme.id if programme else None
    profile.curriculum_id = curriculum.id if curriculum else None

    profile.university_name_raw = payload.university_name_raw or (university.name_ar if university else None)
    profile.faculty_name_raw = payload.faculty_name_raw or (faculty.name_ar if faculty else None)
    profile.department_name_raw = payload.department_name_raw or (department.name_ar if department else None)
    # Unlisted = the student typed a name we have no catalogue row for.
    profile.needs_catalog_review = university is None

    profile.current_level = payload.current_level
    profile.current_term_index = payload.current_term_index
    profile.academic_year = payload.academic_year
    profile.credit_hours_required = payload.credit_hours_required or (
        programme.total_credit_hours if programme else None
    )
    profile.credit_hours_completed = payload.credit_hours_completed
    profile.gpa = payload.gpa
    profile.gpa_scale = payload.gpa_scale
    profile.goal_kind = payload.goal_kind
    profile.goal = payload.goal
    profile.target_gpa = payload.target_gpa

    db.commit()
    db.refresh(profile)
    return profile


def add_subject(db: Session, payload: SubjectIn) -> Subject:
    profile = door.require_profile(db)
    title_ar = payload.title_ar.strip()
    term_index = payload.term_index or profile.current_term_index
    academic_year = payload.academic_year or profile.academic_year

    if payload.course_id is not None:
        # A catalogue id we do not have used to reach the foreign key and come back
        # as an unhandled IntegrityError: a 500 where every other bad field is a 422
        # with a sentence. Checked here so the student is told which field is wrong.
        from app.modules.catalog.models import Course

        if db.get(Course, payload.course_id) is None:
            raise ValidationFailed(
                "المادة دي مش في الكتالوج عندنا. اختار مادة من القائمة، "
                "أو ضيفها باسمها من غير كود."
            )

    duplicate = db.scalar(
        select(Subject.id).where(
            Subject.student_profile_id == profile.id,
            Subject.academic_year.is_not_distinct_from(academic_year),
            Subject.term_index.is_not_distinct_from(term_index),
            Subject.title_ar == title_ar,
        )
    )
    if duplicate:
        raise Conflict("المادة دي موجودة عندك في الترم ده بالفعل.")

    subject = Subject(
        student_profile_id=profile.id,
        course_id=payload.course_id,
        code=payload.code,
        title_ar=title_ar,
        title_en=payload.title_en,
        # title_ar_normalized is filled by the trg_subjects_normalize trigger.
        title_ar_normalized="",
        credit_hours=payload.credit_hours,
        level=payload.level or profile.current_level,
        term_index=term_index,
        academic_year=academic_year,
        instructor=payload.instructor,
        color_hex=payload.color_hex,
        notes=payload.notes,
    )
    db.add(subject)
    db.commit()
    db.refresh(subject)
    return subject


POINTS = {"document": 10, "artifact": 5, "subject": 2}


def stats(db: Session) -> dict:
    """The three numbers on the home screen, each with what it is made of.

    **Every number here is a count of rows the student actually created.** There is
    no activity log and no task table yet, so `streak_days` and
    `weekly_completion_pct` are days-with-activity rather than days-with-study -
    and the response says so in `basis`, because a number whose derivation is
    hidden is a number we invented.

    - `points`: 10 per uploaded document, 5 per study artifact, 2 per subject.
    - `streak_days`: consecutive days up to today with any of those rows created.
    - `weekly_completion_pct`: days with activity in the last seven, out of seven.
    """
    from datetime import date, datetime, timedelta, timezone

    from app.modules.study.models import StudyArtifact

    profile = door.require_profile(db)
    documents = db.scalar(
        select(func.count(Document.id)).where(Document.student_profile_id == profile.id)
    ) or 0
    subjects = db.scalar(
        select(func.count(Subject.id)).where(Subject.student_profile_id == profile.id)
    ) or 0
    artifacts = db.scalar(
        select(func.count(StudyArtifact.id)).where(
            StudyArtifact.student_profile_id == profile.id
        )
    ) or 0

    stamps: list = []
    stamps += list(
        db.scalars(
            select(Document.created_at).where(Document.student_profile_id == profile.id)
        )
    )
    stamps += list(
        db.scalars(
            select(Subject.created_at).where(Subject.student_profile_id == profile.id)
        )
    )
    stamps += list(
        db.scalars(
            select(StudyArtifact.created_at).where(
                StudyArtifact.student_profile_id == profile.id
            )
        )
    )
    days = {stamp.date() for stamp in stamps if stamp is not None}
    today = datetime.now(timezone.utc).date()

    streak = 0
    cursor = today if today in days else today - timedelta(days=1)
    while cursor in days:
        streak += 1
        cursor -= timedelta(days=1)

    week = [today - timedelta(days=offset) for offset in range(7)]
    active_week = sum(1 for day in week if day in days)

    return {
        "points": documents * POINTS["document"]
        + artifacts * POINTS["artifact"]
        + subjects * POINTS["subject"],
        "streak_days": streak,
        "weekly_completion_pct": round(active_week / 7 * 100),
        "basis": {
            "points": (
                f"{POINTS['document']} per uploaded document, {POINTS['artifact']} per study "
                f"artifact, {POINTS['subject']} per subject - {documents} documents, "
                f"{artifacts} artifacts, {subjects} subjects"
            ),
            "streak_days": "consecutive days, up to today, on which you added something",
            "weekly_completion_pct": f"{active_week} of the last 7 days had activity",
        },
        "counts": {"documents": documents, "subjects": subjects, "artifacts": artifacts},
    }


def list_assessments(db: Session, subject_id: uuid.UUID) -> list[Assessment]:
    """The caller's assessments for one subject, soonest first.

    A subject that is not the caller's is a 404, not an empty list: "no exam
    scheduled" and "not your subject" are different answers and the plan screen
    shows them differently. `get_subject` decides which, under the same policy the
    POST beside this uses.
    """
    door.get_subject(db, subject_id)
    return list(
        db.scalars(
            select(Assessment)
            .where(Assessment.subject_id == subject_id)
            .order_by(Assessment.due_at.asc().nulls_last(), Assessment.kind)
        )
    )


def list_sessions(db: Session, subject_id: uuid.UUID) -> list[ClassSession]:
    """The caller's weekly sessions for one subject, in the order a week runs."""
    door.get_subject(db, subject_id)
    return list(
        db.scalars(
            select(ClassSession)
            .where(ClassSession.subject_id == subject_id)
            .order_by(ClassSession.weekday, ClassSession.starts_at)
        )
    )


def add_session(db: Session, subject_id: uuid.UUID, payload: SessionIn) -> ClassSession:
    subject = door.get_subject(db, subject_id)
    session = ClassSession(subject_id=subject.id, **payload.model_dump())
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def add_assessment(
    db: Session, subject_id: uuid.UUID, payload: AssessmentIn
) -> tuple[Assessment, bool]:
    """The assessment, and whether it is new.

    **A second identical POST returns the row that is already there.** Without that,
    a student who taps save twice - or retries after a timeout - has two finals on
    the same day, and until now there was no route that could remove one. The tuple
    lets the route answer 201 for a new row and 200 for the one it found, which is
    the difference the client needs to tell "saved" from "already saved".
    """
    subject = door.get_subject(db, subject_id)
    existing = db.scalar(
        select(Assessment).where(
            Assessment.subject_id == subject.id,
            Assessment.kind == payload.kind,
            Assessment.title.is_not_distinct_from(payload.title),
            Assessment.due_at.is_not_distinct_from(payload.due_at),
        )
    )
    if existing is not None:
        return existing, False
    assessment = Assessment(subject_id=subject.id, **payload.model_dump())
    db.add(assessment)
    db.commit()
    db.refresh(assessment)
    return assessment, True


def _own_assessment(db: Session, subject_id: uuid.UUID, assessment_id: uuid.UUID) -> Assessment:
    """One assessment, if it belongs to this subject and this student."""
    door.get_subject(db, subject_id)
    assessment = db.scalar(
        select(Assessment).where(
            Assessment.id == assessment_id, Assessment.subject_id == subject_id
        )
    )
    if assessment is None:
        raise NotFound("مفيش امتحان بالرقم ده في المادة دي.")
    return assessment


def update_assessment(
    db: Session, subject_id: uuid.UUID, assessment_id: uuid.UUID, payload: "AssessmentPatch"
) -> Assessment:
    assessment = _own_assessment(db, subject_id, assessment_id)
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(assessment, key, value)
    db.commit()
    db.refresh(assessment)
    return assessment


def delete_assessment(db: Session, subject_id: uuid.UUID, assessment_id: uuid.UUID) -> None:
    assessment = _own_assessment(db, subject_id, assessment_id)
    db.delete(assessment)
    db.commit()
