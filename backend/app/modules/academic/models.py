"""academic: one student's place in the catalogue, and their subjects.

The profile points into the catalogue with nullable foreign keys. Nullable on
purpose: at launch most Egyptian universities are not seeded yet, and a student
must still be able to sign up and use the product. When the catalogue catches
up, ops backfills the id and the raw name stays as an audit trail.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Numeric,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class StudentProfile(Base):
    __tablename__ = "student_profiles"
    __table_args__ = (
        CheckConstraint(
            "university_id IS NOT NULL OR university_name_raw IS NOT NULL",
            name="ck_student_profiles_university_known",
        ),
        CheckConstraint("current_level >= 1", name="ck_student_profiles_level"),
        CheckConstraint("current_term_index >= 1", name="ck_student_profiles_term"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )

    country_id: Mapped[int | None] = mapped_column(SmallInteger, ForeignKey("countries.id"))
    university_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("universities.id", ondelete="SET NULL")
    )
    faculty_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("faculties.id", ondelete="SET NULL")
    )
    department_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("departments.id", ondelete="SET NULL")
    )
    programme_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("programmes.id", ondelete="SET NULL")
    )
    curriculum_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("curricula.id", ondelete="SET NULL")
    )

    university_name_raw: Mapped[str | None] = mapped_column(String(200))
    faculty_name_raw: Mapped[str | None] = mapped_column(String(200))
    department_name_raw: Mapped[str | None] = mapped_column(String(200))
    needs_catalog_review: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))

    current_level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    current_term_index: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    academic_year: Mapped[str | None] = mapped_column(String(9))

    credit_hours_required: Mapped[int | None] = mapped_column(SmallInteger)
    credit_hours_completed: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    gpa: Mapped[float | None] = mapped_column(Numeric(3, 2))
    gpa_scale: Mapped[float] = mapped_column(Numeric(3, 1), nullable=False, server_default="4.0")

    goal_kind: Mapped[str | None] = mapped_column(String(30))
    goal: Mapped[str | None] = mapped_column(Text)
    target_gpa: Mapped[float | None] = mapped_column(Numeric(3, 2))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    subjects: Mapped[list[Subject]] = relationship(
        back_populates="profile", cascade="all, delete-orphan", order_by="Subject.created_at"
    )


class Subject(Base):
    """A subject this student is actually taking.

    Not the catalogue course: the student's instance of it. It links to a
    catalogue course when we know it and carries its own title either way, so
    an unlisted subject still works.
    """

    __tablename__ = "subjects"
    __table_args__ = (
        UniqueConstraint(
            "student_profile_id",
            "academic_year",
            "term_index",
            "title_ar",
            name="uq_subjects_once_per_term",
        ),
        CheckConstraint("credit_hours > 0", name="ck_subjects_credit_hours"),
        CheckConstraint("status IN ('active','completed','withdrawn')", name="ck_subjects_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    student_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("student_profiles.id", ondelete="CASCADE"), nullable=False
    )
    course_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("courses.id", ondelete="SET NULL")
    )
    code: Mapped[str | None] = mapped_column(String(30))
    title_ar: Mapped[str] = mapped_column(String(200), nullable=False)
    title_en: Mapped[str | None] = mapped_column(String(200))
    title_ar_normalized: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    credit_hours: Mapped[float] = mapped_column(Numeric(4, 1), nullable=False, server_default="3.0")
    level: Mapped[int | None] = mapped_column(SmallInteger)
    term_index: Mapped[int | None] = mapped_column(SmallInteger)
    academic_year: Mapped[str | None] = mapped_column(String(9))
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="active")
    grade: Mapped[str | None] = mapped_column(String(10))
    grade_points: Mapped[float | None] = mapped_column(Numeric(3, 2))
    instructor: Mapped[str | None] = mapped_column(String(200))
    color_hex: Mapped[str | None] = mapped_column(String(7))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    profile: Mapped[StudentProfile] = relationship(back_populates="subjects")
    sessions: Mapped[list[ClassSession]] = relationship(
        back_populates="subject", cascade="all, delete-orphan"
    )
    assessments: Mapped[list[Assessment]] = relationship(
        back_populates="subject", cascade="all, delete-orphan"
    )


class ClassSession(Base):
    """A weekly recurring lecture, section or lab.

    weekday is ISO-8601 (1=Monday .. 7=Sunday). The client renders the Egyptian
    week (Saturday first) from that number; storing a display order in the
    database would bake one country's week into the schema.
    """

    __tablename__ = "class_sessions"
    __table_args__ = (
        CheckConstraint("weekday BETWEEN 1 AND 7", name="ck_class_sessions_weekday"),
        CheckConstraint("ends_at > starts_at", name="ck_class_sessions_time_order"),
        CheckConstraint("kind IN ('lecture','section','lab','office_hours')", name="ck_class_sessions_kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    subject_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False, server_default="lecture")
    weekday: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    starts_at: Mapped[time] = mapped_column(Time, nullable=False)
    ends_at: Mapped[time] = mapped_column(Time, nullable=False)
    location: Mapped[str | None] = mapped_column(String(200))
    instructor: Mapped[str | None] = mapped_column(String(200))
    recurs_until: Mapped[date | None] = mapped_column(Date)

    subject: Mapped[Subject] = relationship(back_populates="sessions")


class Assessment(Base):
    """An exam or graded deadline."""

    __tablename__ = "assessments"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('midterm','final','quiz','assignment','project','practical')",
            name="ck_assessments_kind",
        ),
        CheckConstraint(
            "weight_pct IS NULL OR (weight_pct > 0 AND weight_pct <= 100)", name="ck_assessments_weight"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    subject_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str | None] = mapped_column(String(200))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    weight_pct: Mapped[float | None] = mapped_column(Numeric(5, 2))
    location: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)

    subject: Mapped[Subject] = relationship(back_populates="assessments")
