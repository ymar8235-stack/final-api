"""catalog: the shared academic reference data.

This module answers "what universities, faculties, departments and curricula
exist". It is not per-student and it is not edited by students. Adding a
university is inserting rows, never a migration, because every level below
country is a row and not an enum.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class Country(Base):
    __tablename__ = "countries"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=True)
    iso2: Mapped[str] = mapped_column(String(2), nullable=False, unique=True)
    iso3: Mapped[str | None] = mapped_column(String(3))
    name_ar: Mapped[str] = mapped_column(String(120), nullable=False)
    name_en: Mapped[str] = mapped_column(String(120), nullable=False)
    default_locale: Mapped[str] = mapped_column(String(5), nullable=False, server_default="ar")
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)


class University(Base):
    __tablename__ = "universities"
    __table_args__ = (UniqueConstraint("country_id", "slug", name="uq_universities_country_slug"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    country_id: Mapped[int] = mapped_column(SmallInteger, ForeignKey("countries.id"), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False)
    name_ar: Mapped[str] = mapped_column(String(200), nullable=False)
    name_en: Mapped[str | None] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20), nullable=False, server_default="public")
    city: Mapped[str | None] = mapped_column(String(120))
    website: Mapped[str | None] = mapped_column(String(200))
    is_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Faculty(Base):
    __tablename__ = "faculties"
    __table_args__ = (UniqueConstraint("university_id", "slug", name="uq_faculties_university_slug"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    university_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("universities.id", ondelete="CASCADE"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(120), nullable=False)
    name_ar: Mapped[str] = mapped_column(String(200), nullable=False)
    name_en: Mapped[str | None] = mapped_column(String(200))


class Department(Base):
    __tablename__ = "departments"
    __table_args__ = (UniqueConstraint("faculty_id", "slug", name="uq_departments_faculty_slug"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    faculty_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("faculties.id", ondelete="CASCADE"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(120), nullable=False)
    name_ar: Mapped[str] = mapped_column(String(200), nullable=False)
    name_en: Mapped[str | None] = mapped_column(String(200))


class Programme(Base):
    """A degree track inside a department.

    level_kind is the load-bearing field. Egyptian universities run both
    year-based programmes (4 levels x 2 terms) and credit-hour programmes
    (8-10 levels x 1 term). Storing that shape per programme is what stops
    "year" being hardcoded in the app.
    """

    __tablename__ = "programmes"
    __table_args__ = (UniqueConstraint("department_id", "slug", name="uq_programmes_department_slug"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    department_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("departments.id", ondelete="CASCADE"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(120), nullable=False)
    name_ar: Mapped[str] = mapped_column(String(200), nullable=False)
    name_en: Mapped[str | None] = mapped_column(String(200))
    degree: Mapped[str] = mapped_column(String(20), nullable=False, server_default="bachelor")
    level_kind: Mapped[str] = mapped_column(String(20), nullable=False, server_default="year")
    duration_levels: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="4")
    terms_per_level: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="2")
    total_credit_hours: Mapped[int | None] = mapped_column(SmallInteger)

    department: Mapped[Department] = relationship()


class Curriculum(Base):
    """A programme's study plan, versioned by cohort.

    Plans change. A 2023 cohort and a 2026 cohort read different courses, and
    both keep working because the version is a row.
    """

    __tablename__ = "curricula"
    __table_args__ = (UniqueConstraint("programme_id", "version", name="uq_curricula_programme_version"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    programme_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("programmes.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[str] = mapped_column(String(20), nullable=False)
    effective_from: Mapped[date | None] = mapped_column(Date)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    notes: Mapped[str | None] = mapped_column(Text)


class CurriculumTerm(Base):
    """One slot in a curriculum: level N, term M."""

    __tablename__ = "curriculum_terms"
    __table_args__ = (
        UniqueConstraint("curriculum_id", "level", "term_index", name="uq_curriculum_terms_slot"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    curriculum_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("curricula.id", ondelete="CASCADE"), nullable=False
    )
    level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    term_index: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    name_ar: Mapped[str | None] = mapped_column(String(120))
    name_en: Mapped[str | None] = mapped_column(String(120))


class Course(Base):
    """A catalogue course. Reusable across curricula and students."""

    __tablename__ = "courses"
    __table_args__ = (UniqueConstraint("university_id", "code", name="uq_courses_university_code"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    university_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("universities.id", ondelete="CASCADE")
    )
    department_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("departments.id", ondelete="SET NULL")
    )
    code: Mapped[str] = mapped_column(String(30), nullable=False)
    name_ar: Mapped[str] = mapped_column(String(200), nullable=False)
    name_en: Mapped[str | None] = mapped_column(String(200))
    credit_hours: Mapped[float | None] = mapped_column(Numeric(4, 1))
    description_ar: Mapped[str | None] = mapped_column(Text)


class CurriculumCourse(Base):
    """Which course fills which slot of which curriculum, and is it required."""

    __tablename__ = "curriculum_courses"
    __table_args__ = (UniqueConstraint("curriculum_term_id", "course_id", name="uq_curriculum_courses_slot"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    curriculum_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("curricula.id", ondelete="CASCADE"), nullable=False
    )
    curriculum_term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("curriculum_terms.id", ondelete="CASCADE"), nullable=False
    )
    course_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    requirement: Mapped[str] = mapped_column(String(30), nullable=False, server_default="core")
    credit_hours: Mapped[float] = mapped_column(Numeric(4, 1), nullable=False)
