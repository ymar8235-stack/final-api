from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.modules.catalog import service
from app.modules.catalog.schemas import (
    CountryOut,
    CurriculumOut,
    DepartmentOut,
    FacultyOut,
    ProgrammeOut,
    TermOut,
    UniversityOut,
)

router = APIRouter(prefix="/catalog", tags=["catalog"])


@router.get("/countries", response_model=list[CountryOut])
def countries(db: Session = Depends(get_db)):
    return service.list_countries(db)


@router.get("/universities", response_model=list[UniversityOut])
def universities(
    country: str | None = Query(default=None, description="ISO-2, e.g. EG"),
    q: str | None = Query(default=None, description="Arabic or English name fragment"),
    db: Session = Depends(get_db),
):
    return service.list_universities(db, country, q)


@router.get("/universities/{university_id}/faculties", response_model=list[FacultyOut])
def faculties(university_id: uuid.UUID, db: Session = Depends(get_db)):
    return service.list_faculties(db, university_id)


@router.get("/faculties/{faculty_id}/departments", response_model=list[DepartmentOut])
def departments(faculty_id: uuid.UUID, db: Session = Depends(get_db)):
    return service.list_departments(db, faculty_id)


@router.get("/departments/{department_id}/programmes", response_model=list[ProgrammeOut])
def programmes(department_id: uuid.UUID, db: Session = Depends(get_db)):
    return service.list_programmes(db, department_id)


@router.get("/programmes/{programme_id}/curricula", response_model=list[CurriculumOut])
def curricula(programme_id: uuid.UUID, db: Session = Depends(get_db)):
    return service.list_curricula(db, programme_id)


@router.get("/curricula/{curriculum_id}/terms", response_model=list[TermOut])
def terms(curriculum_id: uuid.UUID, db: Session = Depends(get_db)):
    return service.list_terms(db, curriculum_id)
