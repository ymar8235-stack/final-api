from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict


class CountryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    iso2: str
    name_ar: str
    name_en: str
    timezone: str


class UniversityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    slug: str
    name_ar: str
    name_en: str | None
    kind: str
    city: str | None
    is_verified: bool


class FacultyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    slug: str
    name_ar: str
    name_en: str | None


class DepartmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    slug: str
    name_ar: str
    name_en: str | None


class ProgrammeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    slug: str
    name_ar: str
    name_en: str | None
    degree: str
    level_kind: str
    duration_levels: int
    terms_per_level: int
    total_credit_hours: int | None


class CurriculumOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    version: str
    is_current: bool


class TermOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    level: int
    term_index: int
    name_ar: str | None
    name_en: str | None


class CourseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    code: str
    name_ar: str
    name_en: str | None
    credit_hours: float | None
