"""The assistant endpoint.

POST /v1/study/ask is the whole student-facing surface for tonight: text in, an
answer object out, with a page and a quote on every citation.

A refusal is a 200. The engine distinguishes `status == "refused"` in code, and
so does the client; turning it into an error would make the product's promise
look like a failure.

Voice is not built. When it is, it belongs in front of this endpoint: speech to
text produces a transcript, and a transcript is the `question` field. Nothing
here has to change.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import student_db
from app.modules.study import answer_service
from app.modules.study.schemas import AnswerOut, AskRequest

router = APIRouter(prefix="/study", tags=["study"])


@router.post("/ask", response_model=AnswerOut)
def ask(payload: AskRequest, db: Session = Depends(student_db)) -> AnswerOut:
    return answer_service.ask(
        db,
        question=payload.question,
        document_id=payload.document_id,
        conversation_id=payload.conversation_id,
    )
