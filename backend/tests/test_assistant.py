"""The assistant: a real question about a real stored document, with a real page.

The fixture is a three-page Arabic notes file. Page 2 defines شدة التيار, page 3
carries قانون أوم, and page 1 is an introduction. So "where is the answer" has a
known right answer, and a citation pointing anywhere else is a failure.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from sqlalchemy import text

from app.jobs import ingest_worker
from app.modules.study import answer_service
from tests.conftest import signup

NOTES = Path(__file__).resolve().parent / "fixtures" / "arabic_notes.pdf"


def _student(client, email="asker@example.com"):
    res = signup(client, email=email)
    assert res.status_code == 201, res.text
    headers = {"Authorization": f"Bearer {res.json()['tokens']['access_token']}"}
    client.put(
        "/v1/me/academic-profile",
        json={
            "university_slug": "cairo-university",
            "faculty_slug": "engineering",
            "department_slug": "computer-engineering",
            "current_level": 1,
            "current_term_index": 1,
        },
        headers=headers,
    )
    return headers


def _upload_and_process(client, headers, path=NOTES, title="مذكرة الفيزياء"):
    res = client.post(
        "/v1/library/documents",
        files={"file": (path.name, path.read_bytes(), "application/pdf")},
        data={"kind": "lecture_notes", "title": title},
        headers=headers,
    )
    assert res.status_code == 202, res.text
    ingest_worker.run_once()
    return res.json()["document_id"]


def _ask(client, headers, question, **kw):
    return client.post("/v1/study/ask", json={"question": question, **kw}, headers=headers)


def test_answers_a_question_from_the_right_page(client):
    headers = _student(client)
    document_id = _upload_and_process(client, headers)

    res = _ask(client, headers, "إيه تعريف شدة التيار الكهربائي؟", document_id=document_id)
    assert res.status_code == 200, res.text
    body = res.json()

    assert body["status"] == "answered"
    assert body["citations"], body
    first = body["citations"][0]
    # The definition is on page 2 of the file, and the citation must say so.
    assert first["file_page"] == 2, first
    assert first["quote"].strip()
    assert "شدة التيار" in first["quote"]
    assert first["segment_id"]


def test_every_citation_carries_a_page_and_a_quote(client):
    headers = _student(client)
    document_id = _upload_and_process(client, headers)
    body = _ask(client, headers, "ما هو قانون أوم؟", document_id=document_id).json()
    assert body["status"] == "answered"
    for c in body["citations"]:
        assert isinstance(c["file_page"], int) and c["file_page"] >= 1
        assert c["quote"].strip()
        assert c["display_page"]


def test_page_display_follows_the_rule(client):
    """No printed labels in this fixture, so every citation says file page."""
    headers = _student(client)
    document_id = _upload_and_process(client, headers)
    body = _ask(client, headers, "ما هو قانون أوم؟", document_id=document_id).json()
    for c in body["citations"]:
        assert c["page_source"] == "file"
        assert "من ملف الكتاب" in c["display_page"]
    assert body["page_rule"] == "file_page"


def test_printed_label_wins_when_it_exists():
    """The rule itself, without needing a book that has printed numbers."""
    shown, source = answer_service.display_page(30, "٤٢")
    assert source == "printed"
    assert "٤٢" in shown
    assert "من ملف الكتاب" not in shown

    shown, source = answer_service.display_page(30, None)
    assert source == "file"
    assert "30" in shown
    assert "من ملف الكتاب" in shown


def test_refusal_is_a_normal_answer_not_an_error(client):
    headers = _student(client)
    document_id = _upload_and_process(client, headers)

    res = _ask(client, headers, "ما هي عاصمة فرنسا؟", document_id=document_id)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "refused"
    assert body["refusal"] is not None
    assert body["refusal"]["reason"]
    assert body["message"]
    # No citation is offered for something the book does not say.
    assert body["citations"] == []


def test_followup_uses_the_stored_session_state(client, db):
    headers = _student(client)
    document_id = _upload_and_process(client, headers)

    first = _ask(client, headers, "إيه تعريف شدة التيار الكهربائي؟", document_id=document_id).json()
    assert first["status"] == "answered"

    stored = db.execute(text("SELECT state, turns FROM study_conversations")).one()
    assert stored[1] == 1
    # Stored verbatim: the same object the engine handed back.
    assert stored[0] == first["session_state"]

    second = _ask(client, headers, "وبعدين؟", conversation_id=first["conversation_id"])
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["conversation_id"] == first["conversation_id"]
    assert db.execute(text("SELECT turns FROM study_conversations")).scalar() == 2

    # Engine 0.1.1 fixes this at the source. The fixture has no section after
    # page 2, so "what's next" is an end-of-material refusal, not a 500 and not
    # an uncited answer. If this regresses, it fails here rather than in a
    # student's face.
    assert body["status"] == "refused", body
    assert body["refusal"]["reason"] == "end_of_material", body["refusal"]
    assert body["citations"] == []
    # An end of material is a normal ending, not a failure: the client must not
    # paint it red.
    assert body["refusal"]["is_failure"] is False
    assert body["refusal"]["label"]
    assert body["refusal"]["label"] != body["refusal"]["reason"]


def test_engine_handles_the_uncited_case_itself(client, db):
    """Proof the workaround is gone and the engine does it.

    The old code converted an answered-with-no-citations into a refusal inside
    our service. That code is deleted. This test calls the engine directly and
    pins the behaviour to it, so if it ever regresses we find out here rather
    than in a student's face, and nobody is tempted to re-add a local workaround.
    """
    headers = _student(client)
    document_id = _upload_and_process(client, headers)

    # One ask through the API materialises the engine input.
    _ask(client, headers, "إيه تعريف شدة التيار الكهربائي؟", document_id=document_id)

    import jsonschema

    from final_engine import SCHEMA, Engine

    blob_id = str(db.execute(text("SELECT blob_id FROM documents LIMIT 1")).scalar())
    engine = Engine.open(
        str(answer_service.engine_pool.segments_path(uuid.UUID(blob_id)).parent),
        [blob_id],
        dense=False,
        doc_names={blob_id: "مذكرة"},
    )

    first = engine.answer("إيه تعريف شدة التيار الكهربائي؟", blob_id, None)
    assert first["status"] == "answered" and first["citations"]

    second = engine.answer("وبعدين؟", blob_id, first["session_state"])
    # The engine's own contract, enforced by the engine.
    jsonschema.validate(second, SCHEMA)
    if second["status"] == "answered":
        assert second["citations"], "engine answered without a citation"
    else:
        assert second["citations"] == []
        assert second["refusal"]["reason"] in ("end_of_material", "no_candidates")


def test_session_state_survives_a_round_trip_unchanged(client, db):
    headers = _student(client)
    document_id = _upload_and_process(client, headers)
    body = _ask(client, headers, "ما هو قانون أوم؟", document_id=document_id).json()
    state = body["session_state"]
    assert isinstance(state, dict)
    assert db.execute(text("SELECT state FROM study_conversations")).scalar() == state


def test_another_student_cannot_ask_about_someone_elses_document(client):
    owner = _student(client, "askowner@example.com")
    intruder = _student(client, "askintruder@example.com")
    document_id = _upload_and_process(client, owner)

    res = _ask(client, intruder, "ما هو قانون أوم؟", document_id=document_id)
    assert res.status_code == 404


def test_asking_before_the_document_is_ready_is_a_conflict(client):
    headers = _student(client)
    res = client.post(
        "/v1/library/documents",
        files={"file": (NOTES.name, NOTES.read_bytes(), "application/pdf")},
        data={"kind": "lecture_notes"},
        headers=headers,
    )
    document_id = res.json()["document_id"]  # worker has not run
    ask = _ask(client, headers, "ما هو قانون أوم؟", document_id=document_id)
    assert ask.status_code == 409


def test_asking_with_no_documents_refuses_in_a_real_conversation(client):
    headers = _student(client)
    res = _ask(client, headers, "إيه تعريف الرصيد؟")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "refused"
    assert body["refusal"]["reason"] == "no_documents"
    assert body["conversation_id"]


def test_defaults_to_the_latest_ready_document(client):
    headers = _student(client)
    _upload_and_process(client, headers)
    res = _ask(client, headers, "ما هو قانون أوم؟")
    assert res.status_code == 200
    assert res.json()["document"] is not None


def test_the_local_workaround_is_gone_and_stays_gone():
    """No local copy of an invariant the engine owns.

    Engine 0.1.0 returned answered-with-no-citations; we converted it to a
    refusal locally. 0.1.1 fixes it at the source, so the local conversion was
    deleted. This test exists so it cannot come back: a workaround that outlives
    its bug is how a system quietly stops trusting its own contract.
    """
    import pathlib as _pathlib

    from app.modules.study import answer_service

    assert not hasattr(answer_service, "_normalise_uncited")
    assert not hasattr(answer_service, "_enforce_citable")

    source = _pathlib.Path(answer_service.__file__).read_text(encoding="utf-8")
    assert "_normalise_uncited" not in source
    assert "reclassified as a refusal" not in source


def test_every_refusal_code_has_arabic_and_no_code_leaks(client, db):
    """A student must never see a reason code, and end-of-material is not a failure."""
    from app.modules.study.answer_service import (
        GENERIC_REFUSAL,
        REFUSAL_LABELS,
        TERMINAL_REASONS,
    )

    # Every code the engine's schema can emit.
    codes = {
        "term_not_in_book",
        "core_term_missing",
        "low_coverage",
        "no_terms",
        "no_candidates",
        "no_evidence",
        "end_of_material",
        "no_citation",
    }
    for code in codes:
        assert code in REFUSAL_LABELS, f"no Arabic label for {code}"
        assert REFUSAL_LABELS[code] != code
    assert TERMINAL_REASONS == {"end_of_material"}
    assert GENERIC_REFUSAL not in REFUSAL_LABELS.values()


def test_refusal_response_carries_a_label_not_a_code(client):
    headers = _student(client)
    document_id = _upload_and_process(client, headers)
    body = _ask(client, headers, "ما هي عاصمة فرنسا؟", document_id=document_id).json()
    assert body["status"] == "refused"
    r = body["refusal"]
    assert r["label"] and r["label"] != r["reason"]
    assert r["is_failure"] is True


def test_engine_contract_violation_is_caught_at_the_boundary(client, monkeypatch):
    """An answer missing a page or a quote must never reach a student."""
    headers = _student(client)
    document_id = _upload_and_process(client, headers)

    from app.modules.study import engine_pool

    real_get = engine_pool.get_engine

    class BadEngine:
        def answer(self, question, doc_id, state=None):
            return {
                "status": "answered",
                "text": "إجابة بلا مصدر",
                "citations": [{"page": None, "page_label": None, "heading": "", "quote": ""}],
                "binding": None,
                "intent": "question",
                "followup": None,
                "refusal": None,
                "session_state": {},
            }

    monkeypatch.setattr(engine_pool, "get_engine", lambda *a, **k: BadEngine())
    res = _ask(client, headers, "ما هو قانون أوم؟", document_id=document_id)
    assert res.status_code == 500
    assert res.json()["error"]["code"] == "engine_contract_violation"
    monkeypatch.setattr(engine_pool, "get_engine", real_get)


def test_reversed_text_layer_document_is_repaired_and_flagged(client, db):
    """The 0.1.1 repair must reach storage and the client, not stop at the package."""
    headers = _student(client)
    sample = Path(__file__).resolve().parent.parent / "ingest" / "tests" / "fixtures" / "sample_ar.pdf"
    document_id = _upload_and_process(client, headers, path=sample, title="ملف معكوس")

    doc = client.get(f"/v1/library/documents/{document_id}", headers=headers).json()
    assert any("معكوس" in w for w in doc["quality"]["warnings"]), doc["quality"]["warnings"]
    assert doc["quality"]["engine"]

    flags = db.execute(text("SELECT DISTINCT unnest(flags) FROM segments")).scalars().all()
    assert "text_reversed_repaired" in flags

    # And the text is readable, so a question about it can be answered.
    text_row = db.execute(
        text("SELECT text FROM segments WHERE page_number = 1 ORDER BY order_index LIMIT 1")
    ).scalar()
    assert "الوحدة" in text_row
