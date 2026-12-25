"""Academic endpoints.

Every route here runs on the RLS-bound session. None of them accepts a student
or profile id from the request.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.access import door
from app.api.deps import student_db
from app.modules.academic import service
from app.modules.academic.schemas import (
    AcademicProfileIn,
    AssessmentPatch,
    AcademicProfileOut,
    AssessmentIn,
    AssessmentOut,
    SessionIn,
    SessionOut,
    SubjectIn,
    SubjectOut,
)

router = APIRouter(prefix="/me", tags=["academic"])


@router.put("/academic-profile", response_model=AcademicProfileOut)
def put_profile(payload: AcademicProfileIn, db: Session = Depends(student_db)) -> AcademicProfileOut:
    return AcademicProfileOut.model_validate(service.upsert_profile(db, payload))


@router.get("/academic-profile", response_model=AcademicProfileOut)
def get_profile(db: Session = Depends(student_db)) -> AcademicProfileOut:
    return AcademicProfileOut.model_validate(door.require_profile(db))


@router.get("/stats")
def get_stats(db: Session = Depends(student_db)) -> dict:
    """The three numbers on the home screen, with what each is computed from.

    `basis` is part of the payload on purpose: the screen can label a number
    honestly, and nobody has to read this file to find out that a streak counts
    days with activity rather than hours of study.
    """
    return service.stats(db)


@router.get("/subjects", response_model=list[SubjectOut])
def list_subjects(db: Session = Depends(student_db)):
    return [SubjectOut.model_validate(s) for s in door.list_subjects(db)]


@router.post("/subjects", response_model=SubjectOut, status_code=status.HTTP_201_CREATED)
def add_subject(payload: SubjectIn, db: Session = Depends(student_db)) -> SubjectOut:
    return SubjectOut.model_validate(service.add_subject(db, payload))


@router.get("/subjects/{subject_id}/assessments", response_model=list[AssessmentOut])
def get_assessments(subject_id: uuid.UUID, db: Session = Depends(student_db)) -> list[AssessmentOut]:
    """What the app can write, it can read back.

    A plan built from a real exam date needs that date back, and until this route
    existed the app could create an assessment and never see it again - a write
    with no reader is the same dead path as a function nothing calls.
    """
    return [AssessmentOut.model_validate(a) for a in service.list_assessments(db, subject_id)]


@router.get("/subjects/{subject_id}/sessions", response_model=list[SessionOut])
def get_sessions(subject_id: uuid.UUID, db: Session = Depends(student_db)) -> list[SessionOut]:
    """The student's week for one subject: what has already been scheduled."""
    return [SessionOut.model_validate(s) for s in service.list_sessions(db, subject_id)]


@router.post(
    "/subjects/{subject_id}/sessions",
    response_model=SessionOut,
    status_code=status.HTTP_201_CREATED,
)
def add_session(subject_id: uuid.UUID, payload: SessionIn, db: Session = Depends(student_db)) -> SessionOut:
    return SessionOut.model_validate(service.add_session(db, subject_id, payload))


@router.post(
    "/subjects/{subject_id}/assessments",
    response_model=AssessmentOut,
    status_code=status.HTTP_201_CREATED,
)
def add_assessment(
    subject_id: uuid.UUID,
    payload: AssessmentIn,
    response: Response,
    db: Session = Depends(student_db),
) -> AssessmentOut:
    """Create it, or hand back the identical one that is already there.

    `201` for a new row, `200` for an existing one: the client can tell "saved"
    from "already saved", and a double tap cannot leave a student with two finals.
    """
    assessment, created = service.add_assessment(db, subject_id, payload)
    if not created:
        response.status_code = status.HTTP_200_OK
    return AssessmentOut.model_validate(assessment)


@router.patch(
    "/subjects/{subject_id}/assessments/{assessment_id}", response_model=AssessmentOut
)
def patch_assessment(
    subject_id: uuid.UUID,
    assessment_id: uuid.UUID,
    payload: AssessmentPatch,
    db: Session = Depends(student_db),
) -> AssessmentOut:
    """Correct a date the student mistyped. Every field is optional."""
    return AssessmentOut.model_validate(
        service.update_assessment(db, subject_id, assessment_id, payload)
    )


@router.delete(
    "/subjects/{subject_id}/assessments/{assessment_id}", status_code=status.HTTP_204_NO_CONTENT
)
def remove_assessment(
    subject_id: uuid.UUID, assessment_id: uuid.UUID, db: Session = Depends(student_db)
) -> Response:
    service.delete_assessment(db, subject_id, assessment_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
