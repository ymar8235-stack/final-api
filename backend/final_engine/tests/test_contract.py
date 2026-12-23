"""Contract test for the engine package.

Runs with no test framework:  python -m final_engine.tests.test_contract
(pytest can collect it too, if installed.)

It asserts the schema on every shape the API can return, including a refusal.
"""
import json
import os
import sys

import jsonschema

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from final_engine import SCHEMA, Engine, answer, quality  # noqa: E402

_ENGINE = None


def engine():
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = Engine.open(os.path.join(os.path.dirname(HERE), "fixtures"), ["mini"], dense=False,
                              doc_names={"mini": "مذكرة تجريبية"})
    return _ENGINE


def test_answer_carries_page_and_quote():
    res = answer("إيه تعريف الرصيد؟", "mini", None, engine=engine())
    jsonschema.validate(res, SCHEMA)
    assert res["status"] == "answered"
    first = res["citations"][0]
    assert first["page"] == 2 and first["quote"], first


def test_two_page_question():
    res = answer("إيه الفرق بين ميزان المراجعة والجرد؟", "mini", None, engine=engine())
    jsonschema.validate(res, SCHEMA)
    assert res["status"] == "answered"
    assert len(res["citations"]) >= 1


def test_refusal_is_distinguishable_in_code():
    res = answer("إزاي أحسب الزكاة على أرباح الشركة؟", "mini", None, engine=engine())
    jsonschema.validate(res, SCHEMA)
    assert res["status"] == "refused"
    assert res["citations"] == []
    assert res["refusal"]["reason"] in {"term_not_in_book", "core_term_missing",
                                        "low_coverage", "no_terms", "no_candidates"}


def test_followup_binds_to_the_last_entity():
    first = answer("إيه تعريف الرصيد؟", "mini", None, engine=engine())
    second = answer("وبعدين؟", "mini", first["session_state"], engine=engine())
    jsonschema.validate(second, SCHEMA)
    assert second["followup"] is True
    assert second["binding"] is not None and second["binding"]["label"]
    assert second["citations"][0]["page"] >= 1


def test_state_is_json_serialisable():
    res = answer("إيه تعريف الرصيد؟", "mini", None, engine=engine())
    json.dumps(res["session_state"])
    assert res["session_state"]["entity"]["page"] == 2


def test_nextstep_at_the_end_of_the_material_refuses():
    first = answer("إيه هو ميزان المراجعة؟", "mini", None, engine=engine())
    assert first["status"] == "answered"
    last = answer("وبعدين؟", "mini", first["session_state"], engine=engine())
    jsonschema.validate(last, SCHEMA)
    assert last["status"] == "refused", last
    assert last["citations"] == []
    assert last["refusal"]["reason"] == "end_of_material"
    assert last["refusal"]["nearest"] and last["refusal"]["nearest"][0]["page"] >= 1


def test_every_answered_result_carries_evidence():
    """The invariant the schema states, checked across every intent path."""
    questions = [
        "إيه تعريف الرصيد؟",
        "إزاي بيتعمل ميزان المراجعة؟",
        "إيه الفرق بين ميزان المراجعة والجرد؟",
        "لخصلي الفصل الثاني",
        "اعملي سؤال اختبار من الفصل الثاني",
        "من فين أبدأ في الفصل الثاني",
        "إيه هو الحساب؟",
        "إزاي أحسب الزكاة؟",
    ]
    for q in questions:
        res = answer(q, "mini", None, engine=engine())
        jsonschema.validate(res, SCHEMA)
        if res["status"] == "answered":
            assert res["citations"], (q, res)
            for c in res["citations"]:
                assert isinstance(c["page"], int) and c["page"] >= 1, (q, c)
                assert c["quote"].strip(), (q, c)
        else:
            assert res["refusal"] and res["refusal"]["reason"], (q, res)


def test_line_level_input_is_assembled_into_paragraph_evidence():
    """The ingest lane sends lines; the engine must answer from paragraphs."""
    eng = Engine.open(os.path.join(os.path.dirname(HERE), "fixtures"), ["lines"], dense=False)
    units = eng.docs["lines"][0].segments
    assert len(units) < 11, f"lines were not grouped: {len(units)} units"
    longest = max(len(u["text"].split()) for u in units)
    assert longest >= 12, longest
    res = answer("إيه تعريف الحساب؟", "lines", None, engine=eng)
    jsonschema.validate(res, SCHEMA)
    assert res["status"] == "answered"
    assert len(res["citations"][0]["quote"].split()) >= 8, res["citations"][0]


def test_code_lookup_prefers_a_table_row():
    eng = Engine.open(os.path.join(os.path.dirname(HERE), "fixtures"), ["lines"], dense=False)
    res = answer("حساب 401 اسمه إيه؟", "lines", None, engine=eng)
    jsonschema.validate(res, SCHEMA)
    assert res["status"] == "answered"
    assert res["citations"][0]["page"] == 2
    assert "401" in res["citations"][0]["quote"]


def test_block_id_is_honoured_when_present():
    """The extractor's blocks are atoms; they are merged to paragraph size, never to a line."""
    eng = Engine.open(os.path.join(os.path.dirname(HERE), "fixtures"), ["blocks"], dense=False)
    units = eng.docs["blocks"][0].segments
    prose = [u for u in units if u.get("kind") not in ("heading", "title", "table", "table_row")]
    assert all(u["n_words"] >= 5 for u in prose), [u["n_words"] for u in prose]
    # the two blocks on page 1 must not become one unit per line
    p1 = [u for u in prose if u["page"] == 1]
    assert len(p1) == 1, len(p1)
    res = answer("إيه تعريف الحساب؟", "blocks", None, engine=eng)
    jsonschema.validate(res, SCHEMA)
    assert res["status"] == "answered"
    assert len(res["citations"][0]["quote"].split()) >= 8


def test_doc_stats_reports_silent_exclusions():
    eng = Engine.open(os.path.join(os.path.dirname(HERE), "fixtures"), ["mirror"], dense=False)
    st = eng.doc_stats("mirror")
    assert st["document_id"] == "mirror"
    assert st["segments_in"] == 6 and st["units"] >= 1
    assert st["excluded_mirrored_segments"] >= 1, st
    assert st["dropped_empty_segments"] == 0
    assert st["assembly"] in ("block_id", "geometry", "off")
    assert engine().doc_stats("mini")["excluded_mirrored_segments"] == 0
    try:
        eng.doc_stats("nope")
    except KeyError:
        pass
    else:
        raise AssertionError("stats for an unloaded document must raise KeyError")


def test_answer_text_has_no_meta_commentary():
    """The answer is what the book says. No notes about quotation marks."""
    eng = Engine.open(os.path.join(os.path.dirname(HERE), "fixtures"), ["mini"], dense=False)
    for q in ("إيه تعريف الرصيد؟", "إيه الفرق بين ميزان المراجعة والجرد؟",
              "لخصلي الفصل الثاني", "اعملي سؤال اختبار من الفصل الثاني"):
        res = answer(q, "mini", None, engine=eng)
        assert "الاقتباسات" not in res["text"], res["text"]
        assert "كلامي أنا" not in res["text"], res["text"]
        for line in res["text"].splitlines():
            if "«" in line and "»" in line:
                tail = line.rsplit("»", 1)[1]
                assert not any("\u0621" <= ch <= "\u064a" for ch in tail), line


def test_unreadable_book_is_not_a_refusal():
    """A scan the engine cannot read must not be reported as 'the book does not say it'."""
    eng = Engine.open(os.path.join(os.path.dirname(HERE), "fixtures"), ["scan"], dense=False)
    res = answer("إيه تعريف شدة التيار الكهربي؟", "scan", None, engine=eng)
    jsonschema.validate(res, SCHEMA)
    assert res["status"] == "unreadable", res["status"]
    assert res["status"] != "refused"
    assert res["refusal"] is None and res["citations"] == []
    assert res["unreadable"]["scope"] == "document"
    assert res["unreadable"]["confidence"] is not None
    assert "مش واضحة كفاية" in res["text"]
    assert "0." not in res["text"], "no confidence figures in student-facing copy"


def test_unreadable_page_while_the_rest_of_the_book_is_fine():
    eng = Engine.open(os.path.join(os.path.dirname(HERE), "fixtures"), ["mixed"], dense=False)
    bad = answer("إيه هو ميزان المراجعة؟", "mixed", None, engine=eng)
    jsonschema.validate(bad, SCHEMA)
    assert bad["status"] == "unreadable"
    assert bad["unreadable"]["scope"] == "page" and bad["unreadable"]["page"] == 2
    assert "مش هقول إن الكتاب مش فيه الإجابة" in bad["text"]
    assert "0." not in bad["text"]
    good = answer("إيه تعريف الحساب؟", "mixed", None, engine=eng)
    jsonschema.validate(good, SCHEMA)
    assert good["status"] == "answered" and good["citations"][0]["page"] == 1


FIXTURES = os.path.join(os.path.dirname(HERE), "fixtures")


def test_figure_is_never_evidence_whatever_its_confidence():
    """A figure is a region that was NOT read. Confidence 1.0 on it means nothing."""
    eng = Engine.open(FIXTURES, ["figures"], dense=False)
    stats = eng.doc_stats("figures")
    assert stats["excluded_figure_segments"] == 2, stats
    res = answer("إيه هي المؤونة؟", "figures", None, engine=eng)
    jsonschema.validate(res, SCHEMA)
    assert res["status"] != "answered", res
    assert all(c["page"] != 1 or "المؤونة" not in c["quote"] for c in res["citations"])


def test_table_container_is_never_quoted():
    eng = Engine.open(FIXTURES, ["container"], dense=False)
    assert eng.doc_stats("container")["excluded_container_segments"] == 1
    res = answer("إيه هو حساب الزبائن؟", "container", None, engine=eng)
    jsonschema.validate(res, SCHEMA)
    assert all("دائن | مدين" not in c["quote"] for c in res["citations"])


def test_a_page_that_produced_nothing_is_not_a_clean_page():
    eng = Engine.open(FIXTURES, ["empty"], dense=False)
    assert eng.doc_stats("empty")["pages_empty"] == 1
    good = answer("إيه هي الميزانية؟", "empty", None, engine=eng)
    assert good["status"] == "answered"
    bad = answer("إيه اللي في الصفحة التانية؟", "empty", None, engine=eng)
    jsonschema.validate(bad, SCHEMA)
    assert bad["status"] in {"unreadable", "refused"}
    q = eng.docs["empty"][0].page_quality[2]
    assert q["empty"] is True and quality.page_is_unreadable(q)


def test_section_gate_is_off_by_default_and_fires_when_switched_on():
    from final_engine import assistant as A
    eng = Engine.open(FIXTURES, ["sections"], dense=False)
    match = answer("إيه هي المؤونة؟", "sections", None, engine=eng)
    assert match["status"] == "answered", match
    wrong = answer("إيه هو الاهتلاك؟", "sections", None, engine=eng)
    assert wrong["status"] == "answered", "gate must be off by default"
    A.SECTION_GATE = True
    try:
        jsonschema.validate(answer("إيه هو الاهتلاك؟", "sections", None, engine=eng), SCHEMA)
        gated = answer("إيه هو الاهتلاك؟", "sections", None, engine=eng)
        assert gated["status"] == "refused", gated
        assert gated["refusal"]["reason"] == "section_mismatch"
        assert gated["citations"] == []
        still = answer("إيه هي المؤونة؟", "sections", None, engine=eng)
        assert still["status"] == "answered", "a matching section must not refuse"
        unknown = answer("إيه هو الرصيد؟", "sections", None, engine=eng)
        assert unknown["status"] == "answered", "unknown section is not evidence against"
    finally:
        A.SECTION_GATE = False


def test_text_layer_confidence_never_grants_trust():
    """A 1.0 text layer is 'no recogniser ran', so it cannot make a page good."""
    eng = Engine.open(FIXTURES, ["figures"], dense=False)
    q = eng.docs["figures"][0].page_quality[2]
    assert q["method"] == "text"
    assert q["ocr_confidence"] is None, q
    assert quality.page_is_unreadable(q) is True, "a figure-only page has no readable text"


def test_unknown_document_fails_loudly():
    try:
        answer("إيه تعريف الرصيد؟", "not-loaded", None, engine=engine())
    except KeyError:
        return
    raise AssertionError("an unloaded document id must raise KeyError")


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:                      # noqa: BLE001
                failures += 1
                print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"\n{len([n for n in globals() if n.startswith('test_')]) - failures} passed, {failures} failed")
    sys.exit(1 if failures else 0)
