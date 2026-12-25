"""A block chapter has to reach the gate in a shape the gate can check.

The block writer keeps topics with typed blocks - that is how extraction and the
model divide the work - while the gate and the store read prose sections and a
plan. Refusing a block chapter for having no plan was the gate being right about
a builder that did not hand over what it already knew: the plan of a block chapter
is its own sections' names, in order.

So the mapping happens once, at the point the chapter is returned, and this is the
test that it happens at all.
"""

from __future__ import annotations

from final_engine import booklet_admission as admission, booklet_agent, llm


def _built() -> dict:
    chapter = {
        "n": 1,
        "title_ar": "الارتباط",
        "thesis": "الارتباط بيوصف علاقة متغيرين.",
        "page_start": 6,
        "page_end": 12,
        "topics": [
            {"title": "شكل الانتشار", "blocks": [
                {"type": "para", "page": 8, "paragraphs": [
                    "شكل الانتشار بيرسم النقط عشان تشوف العلاقة بين متغيرين. "
                    "ولو النقط ماشية في خط واحد يبقى في علاقة قوية. "
                    "ولو مبعثرة يبقى مفيش علاقة واضحة."]},
            ]},
            {"title": "معامل الارتباط", "blocks": [
                {"type": "para", "page": 10, "paragraphs": [
                    "معامل الارتباط رقم بين سالب واحد وواحد. "
                    "والرقم ده بيقول قوة العلاقة واتجاهها. "
                    "والسالب معناه علاقة عكسية."]},
            ]},
        ],
        "questions": [
            {"q": f"سؤال رقم {i} عن الارتباط؟", "a": "لأنه بيوصف العلاقة.",
             "page": 8, "kind": "short"}
            for i in range(1, 10)
        ],
    }
    return {
        "chapter": chapter,
        "drops": [],
        "call_count": 2,
        "topics": 2,
        "extracted_topics": 2,
    }


def test_a_block_chapter_carries_the_sections_and_the_plan_the_gate_reads(monkeypatch):
    monkeypatch.setattr(booklet_agent, "write_chapter_blocks", lambda **_kw: _built())
    chapter, _report = booklet_agent._chapter_extraction_first(
        span={"n": 1, "title_ar": "الارتباط", "page": 6, "page_end": 12},
        pages_text={8: "نص", 10: "نص"}, segments=[], brief={}, page_budget=6,
    )
    assert [s["title"] for s in chapter["sections"]] == ["شكل الانتشار", "معامل الارتباط"]
    assert [t["title"] for t in chapter["plan"]["topics"]] == ["شكل الانتشار", "معامل الارتباط"]
    assert chapter["plan"]["source"] == "extraction_first"
    # and the gate admits it: every planned topic has a section, by construction
    verdict = admission.admit(chapter, brief={"questions_per_chapter": 15})
    assert verdict["admitted"] is True, verdict["reasons"]


def test_the_block_writer_still_keeps_its_own_topics_for_the_renderer(monkeypatch):
    """The prose view is for the gate and the store; the block view is what the
    renderer reads. Mapping must not replace what the writer produced."""
    monkeypatch.setattr(booklet_agent, "write_chapter_blocks", lambda **_kw: _built())
    chapter, _report = booklet_agent._chapter_extraction_first(
        span={"n": 1, "title_ar": "الارتباط", "page": 6, "page_end": 12},
        pages_text={8: "نص", 10: "نص"}, segments=[], brief={}, page_budget=6,
    )
    assert [t["title"] for t in chapter["topics"]] == ["شكل الانتشار", "معامل الارتباط"]
    assert chapter["topics"][0]["blocks"][0]["type"] == "para"
