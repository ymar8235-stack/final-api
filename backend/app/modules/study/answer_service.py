"""Asking a question about a document the student owns.

The order of operations is the security design, and it does not vary:

1. identity comes from the student session, never from the request;
2. the door confirms the caller owns the document, before the engine is opened;
3. only then is the engine called, and it is given one document, by blob id.

The engine has no idea whose book it is, and says so in its own integration
notes: ownership is the caller's responsibility, before any upload reaches it.
That is step 2, and it happens first because everything after it assumes it.

A refusal is a normal answer. The engine distinguishes `status == "refused"` in
code, not by reading Arabic, and we pass that through as a 200 so the client
renders a message rather than an error state.
"""

from __future__ import annotations

import uuid

import jsonschema
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.access import door
from app.core.errors import AppError, Conflict, NotFound
from app.modules.library.models import Document, DocumentBlob
from app.modules.study import engine_pool
from app.modules.study.models import StudyConversation
from app.modules.study.schemas import AnswerOut, CitationOut, PageRef, RefusalOut

# Every code the engine can emit, in words a student can use. A code shown to a
# student is a bug: these are the fallbacks when the engine's own sentence is
# missing or when a new code arrives that we have not translated yet.
REFUSAL_LABELS = {
    "term_not_in_book": "الكلمة دي مش موجودة في الكتاب",
    "core_term_missing": "الصفحة الأقرب مش فيها أهم كلمة في سؤالك",
    "low_coverage": "الصفحة فيها جزء قليل من سؤالك، مش كفاية للإجابة",
    "no_terms": "مفيش كلمة قابلة للبحث في سؤالك",
    "no_candidates": "مفيش قسم في الكتاب يجاوب على السؤال ده",
    "no_evidence": "لقيت الكلام بس من غير دليل أقدر أعرضه",
    "end_of_material": "وصلنا لآخر المادة في الكتاب",
    "no_citation": "الإجابة من غير مصدر، فمش هعرضها",
    "no_documents": "مفيش كتاب مرفوع لسه",
}

# A normal end of the topic, not a failure. The client should not paint these
# red: the student asked what comes next and the honest answer is "nothing".
TERMINAL_REASONS = {"end_of_material"}

GENERIC_REFUSAL = "مش قادر أجاوب على السؤال ده من الكتاب"


class EngineContractViolation(AppError):
    code = "engine_contract_violation"
    status_code = 500


def display_page(file_page: int, page_label: str | None) -> tuple[str, str]:
    """The one rule for what a student sees.

    Printed label when it exists, because that is the number on the page in their
    hand. Otherwise the file page, worded so it is unmistakably the file's own
    numbering rather than a printed one.
    """
    if page_label:
        return f"ص. {page_label}", "printed"
    return f"ص. {file_page} من ملف الكتاب", "file"


def _page_ref(document: Document, file_page: int, page_label: str | None) -> PageRef:
    shown, source = display_page(file_page, page_label)
    return PageRef(
        document_id=document.id,
        document_title=document.title,
        file_page=file_page,
        page_label=page_label,
        display_page=shown,
        page_source=source,
    )


def _validate_engine_result(result: object) -> dict:
    from final_engine import SCHEMA

    try:
        jsonschema.validate(instance=result, schema=SCHEMA)
    except jsonschema.ValidationError as exc:
        where = "/".join(str(p) for p in exc.absolute_path) or "<root>"
        raise EngineContractViolation(
            f"engine answer does not match its schema at {where}: {exc.message}"
        ) from exc
    return result  # type: ignore[return-value]


def _resolve_segment_id(db: Session, blob_id: uuid.UUID, page: int, quote: str) -> uuid.UUID | None:
    """Map a verbatim quote back to the stored segment it came from.

    The engine cites page and quote, not our ids, and it does not need to know
    them. The client does, so a tap can open the exact passage. Matching is by
    containment of a prefix, because the engine may collapse whitespace.

    Returning None is acceptable: the citation is still valid, it just cannot be
    deep-linked. Inventing an id would be worse.
    """
    rows = db.execute(
        text("SELECT id, text FROM segments WHERE blob_id = :b AND page_number = :p ORDER BY order_index"),
        {"b": blob_id, "p": page},
    ).all()
    if not rows:
        return None

    needle = " ".join(quote.split())
    for probe in (needle, needle[:40], needle[:20]):
        if not probe:
            continue
        for row in rows:
            if probe in " ".join(row.text.split()):
                return row.id
    return None


def _latest_ready_document(db: Session, profile_id: uuid.UUID) -> Document | None:
    return db.scalar(
        select(Document)
        .where(Document.student_profile_id == profile_id, Document.status == "ready")
        .order_by(Document.created_at.desc())
    )


def ask(
    db: Session,
    *,
    question: str,
    document_id: uuid.UUID | None = None,
    conversation_id: uuid.UUID | None = None,
) -> AnswerOut:
    profile = door.require_profile(db)

    conversation: StudyConversation | None = None
    if conversation_id is not None:
        conversation = db.scalar(select(StudyConversation).where(StudyConversation.id == conversation_id))
        if conversation is None:
            raise NotFound("conversation not found")
        document_id = conversation.document_id

    if document_id is None:
        latest = _latest_ready_document(db, profile.id)
        if latest is None:
            # Not an error: a student with no documents asked a question.
            conv = _new_conversation(db, profile.id, None)
            return AnswerOut(
                conversation_id=conv.id,
                status="refused",
                intent="refused",
                message="لم ترفع أي كتاب بعد. ارفع مادتك أولًا ثم اسألني عنها.",
                refusal=RefusalOut(
                    reason="no_documents",
                    label=REFUSAL_LABELS["no_documents"],
                    is_failure=False,
                    message="لا توجد ملفات جاهزة.",
                ),
                page_rule="file_page",
                session_state={},
            )
        document_id = latest.id

    # The ownership check. Everything after this line assumes it happened.
    document = door.get_document(db, document_id)

    if document.status != "ready":
        raise Conflict("this document is still being processed; try again when it is ready")

    blob = db.scalar(select(DocumentBlob).where(DocumentBlob.id == document.blob_id))
    if blob is None:
        raise NotFound("document not found")

    try:
        engine_pool.ensure_segments_file(db, blob.id)
        engine = engine_pool.get_engine(blob.id, document.title)
    except LookupError as exc:
        raise Conflict(str(exc)) from exc

    state = conversation.state if conversation else None
    result = engine.answer(question, str(blob.id), state)

    # The engine guarantees its own invariants as of 0.1.1: a boundary guard
    # inside it re-validates every citation and converts a bad one into a
    # refusal. We validate the schema and nothing more. A second guard here that
    # could disagree with theirs would be a workaround outliving its bug.
    result = _validate_engine_result(result)

    if conversation is None:
        conversation = _new_conversation(db, profile.id, document.id)
    # Stored verbatim. Never parsed, never rebuilt.
    conversation.state = result["session_state"]
    conversation.turns += 1
    db.commit()

    citations: list[CitationOut] = []
    for c in result.get("citations") or []:
        ref = _page_ref(document, int(c["page"]), c.get("page_label"))
        citations.append(
            CitationOut(
                **ref.model_dump(),
                segment_id=_resolve_segment_id(db, blob.id, int(c["page"]), c["quote"]),
                heading=c.get("heading") or None,
                quote=c["quote"],
            )
        )

    sources = [("printed" if c.page_label else "file") for c in citations]
    page_rule = (
        "printed_label"
        if sources and all(s == "printed" for s in sources)
        else ("file_page" if sources and all(s == "file" for s in sources) else "mixed")
    )
    if not sources:
        page_rule = "file_page"

    refusal = result.get("refusal")
    refusal_out = None
    if refusal:
        reason = refusal.get("reason", "no_candidates")
        refusal_out = RefusalOut(
            reason=reason,
            label=REFUSAL_LABELS.get(reason, GENERIC_REFUSAL),
            is_failure=reason not in TERMINAL_REASONS,
            unknown=list(refusal.get("unknown") or []),
            nearest=[
                _page_ref(document, int(p["page"]), p.get("page_label"))
                for p in (refusal.get("nearest") or [])
                if isinstance(p.get("page"), int)
            ],
            message=result.get("text"),
        )

    # The third state carries its own object: what could not be read, and how
    # badly. Dropping it would leave the client with a status it cannot explain.
    unreadable_out = None
    if (raw_unreadable := result.get("unreadable")) is not None:
        unreadable_out = UnreadableOut(
            scope=raw_unreadable.get("scope") or "document",
            page=raw_unreadable.get("page"),
            page_label=raw_unreadable.get("page_label"),
            confidence=raw_unreadable.get("confidence"),
            unreadable_segments=int(raw_unreadable.get("unreadable_segments") or 0),
            nearest=[
                _page_ref(document, int(p["page"]), p.get("page_label"))
                for p in (raw_unreadable.get("nearest") or [])
                if isinstance(p.get("page"), int)
            ],
        )

    return AnswerOut(
        conversation_id=conversation.id,
        status=result["status"],
        intent=result.get("intent") or "question",
        message=result["text"],
        citations=citations,
        binding=result.get("binding"),
        followup=result.get("followup"),
        refusal=refusal_out,
        unreadable=unreadable_out,
        page_rule=page_rule,
        document=_page_ref(
            document,
            citations[0].file_page if citations else 1,
            citations[0].page_label if citations else None,
        )
        if citations
        else None,
        session_state=result["session_state"],
    )


def _new_conversation(db: Session, profile_id: uuid.UUID, document_id: uuid.UUID | None) -> StudyConversation:
    conv = StudyConversation(student_profile_id=profile_id, document_id=document_id, state={}, turns=0)
    db.add(conv)
    db.commit()
    db.refresh(conv)
    return conv
