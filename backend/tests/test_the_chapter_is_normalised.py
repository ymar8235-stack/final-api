"""The renderer's contract with the chapter dict, in one place.

The renderer used to guard field by field - `is_arabic_line` on `explain`, on
`points`, on `definitions` - and per-field guards are why the field nobody thought
of is the one that prints wrong. `normalise_chapter()` is the single place a
chapter becomes something the renderer can trust, and these are the promises it
makes: the keys exist, the pages are numbers, a block with no Arabic is gone, and
the chapter it was given is not edited.
"""

from __future__ import annotations

from final_engine import booklet_render as render


def test_every_key_the_renderer_reads_exists():
    out = render.normalise_chapter({"n": 1, "title_ar": "فصل"})

    for key in ("n", "title_ar", "title_en", "intro", "sections", "points",
                "definitions", "questions", "page_start", "page_end"):
        assert key in out
    assert out["sections"] == []
    assert out["points"] == []


def test_an_arabic_indic_page_is_still_a_page():
    out = render.normalise_chapter(
        {"n": 3, "title_ar": "فصل", "page_start": "٥٢",
         "sections": [{"title": "قسم", "page": "٥٤", "explanation": ["شرح عربي"]}]}
    )

    assert out["page_start"] == 52
    assert out["sections"][0]["page"] == 54
    assert out["page_end"] == 54


def test_a_section_with_no_arabic_is_dropped():
    out = render.normalise_chapter(
        {"n": 1, "title_ar": "فصل", "sections": [
            {"title": "قسم", "page": 5, "explanation": ["شرح عربي"]},
            {"title": "Introduction", "page": 6, "explanation": ["English only"]},
        ]}
    )

    assert [s["title"] for s in out["sections"]] == ["قسم"]


def test_a_backwards_span_collapses_instead_of_claiming_a_range():
    out = render.normalise_chapter({"n": 1, "title_ar": "فصل", "page_start": 87, "page_end": 52})

    assert out["page_start"] == 87
    assert out["page_end"] == 87


def test_a_block_without_a_page_is_placed_inside_the_chapter():
    out = render.normalise_chapter(
        {"n": 1, "title_ar": "فصل", "page_start": 52,
         "points": [{"text": "نقطة عربية"}]}
    )

    assert out["points"][0]["page"] == 52


def test_the_chapter_it_was_given_is_not_edited():
    ch = {"n": 1, "title_ar": "فصل", "page_start": 87, "page_end": 52,
          "sections": [{"title": "English", "explanation": ["no arabic"]}]}

    render.normalise_chapter(ch)

    assert ch["page_end"] == 52
    assert len(ch["sections"]) == 1


def test_a_broken_chapter_still_renders():
    """The renderer's job is to print the chapter it has, not to raise on it."""
    out = render._chapter({"n": "x", "title_ar": "", "sections": [{"explanation": None}]})

    assert 'class="chapter"' in out
