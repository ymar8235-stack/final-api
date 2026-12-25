from __future__ import annotations

import uuid
from datetime import date, datetime, time

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AcademicProfileIn(BaseModel):
    """Either catalogue slugs (preferred) or raw names (unlisted university).

    The validator enforces the rule the database also enforces: we must know
    where the student studies, even if it is only free text.
    """

    country_code: str = Field(default="EG", min_length=2, max_length=2)

    university_slug: str | None = None
    faculty_slug: str | None = None
    department_slug: str | None = None
    programme_slug: str | None = None
    curriculum_version: str | None = None

    university_name_raw: str | None = None
    faculty_name_raw: str | None = None
    department_name_raw: str | None = None

    current_level: int = Field(ge=1, le=12)
    current_term_index: int = Field(ge=1, le=4)
    academic_year: str | None = Field(default=None, pattern=r"^\d{4}/\d{4}$")

    credit_hours_required: int | None = Field(default=None, ge=1, le=400)
    credit_hours_completed: int = Field(default=0, ge=0, le=400)
    gpa: float | None = Field(default=None, ge=0, le=100)
    gpa_scale: float = Field(default=4.0, gt=0, le=100)

    goal_kind: str | None = None
    goal: str | None = None
    target_gpa: float | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def university_or_raw(self) -> AcademicProfileIn:
        if not self.university_slug and not (self.university_name_raw or "").strip():
            raise ValueError("provide university_slug or university_name_raw")
        if self.faculty_slug and not self.university_slug:
            raise ValueError("faculty_slug requires university_slug")
        if self.department_slug and not self.faculty_slug:
            raise ValueError("department_slug requires faculty_slug")
        return self


class AcademicProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    country_id: int | None
    university_id: uuid.UUID | None
    faculty_id: uuid.UUID | None
    department_id: uuid.UUID | None
    programme_id: uuid.UUID | None
    curriculum_id: uuid.UUID | None
    university_name_raw: str | None
    faculty_name_raw: str | None
    department_name_raw: str | None
    needs_catalog_review: bool
    current_level: int
    current_term_index: int
    academic_year: str | None
    credit_hours_required: int | None
    credit_hours_completed: int
    gpa: float | None
    gpa_scale: float
    goal_kind: str | None
    goal: str | None
    target_gpa: float | None
    created_at: datetime
    updated_at: datetime


class SessionIn(BaseModel):
    kind: str = "lecture"
    weekday: int = Field(ge=1, le=7, description="ISO-8601: 1=Monday .. 7=Sunday")
    starts_at: time
    ends_at: time
    location: str | None = None
    instructor: str | None = None
    recurs_until: date | None = None

    @model_validator(mode="after")
    def times_ordered(self) -> SessionIn:
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        if self.kind not in ("lecture", "section", "lab", "office_hours"):
            raise ValueError("kind must be lecture, section, lab or office_hours")
        return self


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    weekday: int
    starts_at: time
    ends_at: time
    location: str | None
    instructor: str | None


class AssessmentIn(BaseModel):
    kind: str
    title: str | None = None
    due_at: datetime | None = None
    weight_pct: float | None = Field(default=None, gt=0, le=100)
    location: str | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def known_kind(self) -> AssessmentIn:
        allowed = {"midterm", "final", "quiz", "assignment", "project", "practical"}
        if self.kind not in allowed:
            raise ValueError(f"kind must be one of {sorted(allowed)}")
        return self


class AssessmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    title: str | None
    due_at: datetime | None
    weight_pct: float | None
    location: str | None


class AssessmentPatch(BaseModel):
    """Every field optional: a patch says what changed, not what the row is."""

    kind: str | None = None
    title: str | None = None
    due_at: datetime | None = None
    weight_pct: float | None = Field(default=None, gt=0, le=100)
    location: str | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def known_kind(self) -> AssessmentPatch:
        allowed = {"midterm", "final", "quiz", "assignment", "project", "practical"}
        if self.kind is not None and self.kind not in allowed:
            raise ValueError(f"kind must be one of {sorted(allowed)}")
        return self


class SubjectIn(BaseModel):
    title_ar: str = Field(min_length=1, max_length=200)
    title_en: str | None = Field(default=None, max_length=200)
    code: str | None = Field(default=None, max_length=30)
    course_id: uuid.UUID | None = None
    credit_hours: float = Field(default=3.0, gt=0, le=30)
    level: int | None = Field(default=None, ge=1, le=12)
    term_index: int | None = Field(default=None, ge=1, le=4)
    academic_year: str | None = Field(default=None, pattern=r"^\d{4}/\d{4}$")
    instructor: str | None = Field(default=None, max_length=200)
    color_hex: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    notes: str | None = None


class SubjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str | None
    title_ar: str
    title_en: str | None
    credit_hours: float
    level: int | None
    term_index: int | None
    academic_year: str | None
    status: str
    grade: str | None
    instructor: str | None
    color_hex: str | None
    created_at: datetime
    sessions: list[SessionOut] = []
    assessments: list[AssessmentOut] = []
