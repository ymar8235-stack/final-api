"""Read-only catalogue queries plus slug resolution.

Resolution is here, not in the academic module, because it is catalogue
knowledge: academic code passes slugs and gets ids back, and never builds its
own joins into these tables.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.modules.catalog.models import (
    Country,
    Curriculum,
    CurriculumCourse,
    CurriculumTerm,
    Department,
    Faculty,
    Programme,
    University,
)


def list_countries(db: Session) -> list[Country]:
    return list(db.scalars(select(Country).order_by(Country.name_en)))


def list_universities(db: Session, country_iso2: str | None = None, q: str | None = None):
    stmt = select(University)
    if country_iso2:
        stmt = stmt.join(Country).where(Country.iso2 == country_iso2.upper())
    if q:
        stmt = stmt.where(University.name_ar.ilike(f"%{q}%") | University.name_en.ilike(f"%{q}%"))
    return list(db.scalars(stmt.order_by(University.name_en)))


def list_faculties(db: Session, university_id: uuid.UUID) -> list[Faculty]:
    stmt = select(Faculty).where(Faculty.university_id == university_id)
    return list(db.scalars(stmt.order_by(Faculty.name_ar)))


def list_departments(db: Session, faculty_id: uuid.UUID) -> list[Department]:
    stmt = select(Department).where(Department.faculty_id == faculty_id)
    return list(db.scalars(stmt.order_by(Department.name_ar)))


def list_programmes(db: Session, department_id: uuid.UUID) -> list[Programme]:
    stmt = select(Programme).where(Programme.department_id == department_id)
    return list(db.scalars(stmt.order_by(Programme.name_ar)))


def list_curricula(db: Session, programme_id: uuid.UUID) -> list[Curriculum]:
    stmt = select(Curriculum).where(Curriculum.programme_id == programme_id)
    return list(db.scalars(stmt.order_by(Curriculum.version.desc())))


def list_terms(db: Session, curriculum_id: uuid.UUID) -> list[CurriculumTerm]:
    return list(
        db.scalars(
            select(CurriculumTerm)
            .where(CurriculumTerm.curriculum_id == curriculum_id)
            .order_by(CurriculumTerm.level, CurriculumTerm.term_index)
        )
    )


def list_term_courses(db: Session, curriculum_term_id: uuid.UUID):
    return list(
        db.scalars(select(CurriculumCourse).where(CurriculumCourse.curriculum_term_id == curriculum_term_id))
    )


def resolve_university(db: Session, slug: str, country_iso2: str | None) -> University:
    stmt = select(University).where(University.slug == slug)
    if country_iso2:
        stmt = stmt.join(Country).where(Country.iso2 == country_iso2.upper())
    uni = db.scalar(stmt)
    if uni is None:
        raise ValidationFailed(f"unknown university slug '{slug}'", details={"field": "university_slug"})
    return uni


def resolve_faculty(db: Session, university_id: uuid.UUID, slug: str) -> Faculty:
    row = db.scalar(select(Faculty).where(Faculty.university_id == university_id, Faculty.slug == slug))
    if row is None:
        raise ValidationFailed(f"unknown faculty slug '{slug}'", details={"field": "faculty_slug"})
    return row


def resolve_department(db: Session, faculty_id: uuid.UUID, slug: str) -> Department:
    row = db.scalar(select(Department).where(Department.faculty_id == faculty_id, Department.slug == slug))
    if row is None:
        raise ValidationFailed(f"unknown department slug '{slug}'", details={"field": "department_slug"})
    return row


def resolve_programme(db: Session, department_id: uuid.UUID, slug: str) -> Programme:
    row = db.scalar(select(Programme).where(Programme.department_id == department_id, Programme.slug == slug))
    if row is None:
        raise ValidationFailed(f"unknown programme slug '{slug}'", details={"field": "programme_slug"})
    return row


def resolve_curriculum(db: Session, programme_id: uuid.UUID, version: str | None) -> Curriculum | None:
    stmt = select(Curriculum).where(Curriculum.programme_id == programme_id)
    if version:
        stmt = stmt.where(Curriculum.version == version)
    else:
        stmt = stmt.where(Curriculum.is_current.is_(True))
    row = db.scalar(stmt)
    if row is None and version:
        raise ValidationFailed(
            f"unknown curriculum version '{version}'", details={"field": "curriculum_version"}
        )
    return row


def get_country_by_iso2(db: Session, iso2: str) -> Country | None:
    return db.scalar(select(Country).where(Country.iso2 == iso2.upper()))
