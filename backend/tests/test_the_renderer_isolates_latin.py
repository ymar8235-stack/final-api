"""The renderer's two paint-time fixes: Latin runs isolated, points said once.

Both are render-time, not write-time: they change what is painted from a stored
chapter, so a chapter written before them is fixed by re-rendering it and nothing
has to be filled again. That distinction is the reason they were worth doing today.

- **Isolation is by content, not by field.** A whitespace-separated token with no
  Arabic letter and at least one Latin letter or digit is Latin; a run of those
  tokens is one `<bdi dir="ltr">`. The field nobody thought of takes care of itself,
  which is the whole point: per-field guards are why the field nobody thought of
  is the one that prints wrong.
- **A point said twice is painted once.** Keyed on the normalised first sixty
  characters, the same key `build_questions` uses, and the longer of two collapsed
  points wins because the shorter one is the fragment.
"""

from __future__ import annotations

from final_engine import booklet_render as render


def test_a_latin_run_inside_an_arabic_sentence_is_one_isolate():
    out = render._esc("ده بندرس معامل Pearson correlation في الإحصاء.")

    assert '<bdi dir="ltr">Pearson correlation</bdi>' in out
    # one isolate, not one per word
    assert out.count("<bdi") == 1


def test_the_sentences_own_full_stop_stays_outside_the_isolate():
    out = render._esc("ثم نحسب R-squared.")

    assert '<bdi dir="ltr">R-squared</bdi>.' in out


def test_arabic_only_text_is_left_alone():
    out = render._esc("الارتباط بيقيس قوة العلاقة بين متغيرين.")

    assert "<bdi" not in out


def test_a_latin_run_is_isolated_wherever_it_arrives():
    """Not a list of known fields: any string that goes through the escaper."""
    assert "<bdi" in render._esc("SPSS")
    assert "<bdi" in render._esc("ثم نحسب p-value من الجدول")


def test_two_points_that_share_a_prefix_are_painted_once():
    long = "الارتباط بيقيس قوة العلاقة بين متغيرين واتجاهها في نفس الوقت وده مهم جدا"
    short = "الارتباط بيقيس قوة العلاقة بين متغيرين واتجاهها"
    other = "السببية مش شرط للارتباط، وده فرق مهم بين الاتنين"

    kept = render._one_of_each_point(
        [{"text": short, "page": 8}, {"text": long, "page": 8}, {"text": other, "page": 9}]
    )

    assert [p["text"] for p in kept] == [long, other]


def test_points_that_differ_early_are_two_points():
    a = "الارتباط مش سببية، وده أول فرق بينهم في الكتاب"
    b = "الانحدار بيستخدم معادلة خط مستقيم لتوقع قيمة"

    kept = render._one_of_each_point([{"text": a}, {"text": b}])

    assert len(kept) == 2
