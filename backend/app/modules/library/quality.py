"""Turning the ingest quality block into something a student can act on.

The rule from the files lane: a student must never get a confident answer built
on a page where the pipeline knows it dropped the numbers. So the counters are
not telemetry, they are product state, and they have to reach the client.
"""

from __future__ import annotations

# Below this, the scan is rough enough that the student should be told.
LOW_CONFIDENCE_MEAN = 0.6

# The pipeline reports document-level warnings as English sentences. The student
# reads Arabic, so the known ones are translated; anything unrecognised is passed
# through unchanged rather than dropped, because a warning we do not understand
# is still a warning.
_DOCUMENT_WARNINGS = {
    "visual-order Arabic text layer detected and repaired line by line": (
        "طبقة النص في هذا الملف كانت مخزنة بترتيب معكوس، وتم تصحيحها سطرًا بسطر."
    ),
    "some pages had a text layer; all pages were OCR'd for consistency": (
        "بعض الصفحات كان بها نص أصلي، وتم التعرف الضوئي على كل الصفحات لتوحيد النتيجة."
    ),
    "page == slide number": "رقم الشريحة هو رقم الصفحة.",
    "DOCX has no page numbers: citations need the PDF path": (
        "ملفات DOCX لا تحتوي أرقام صفحات، والاستشهاد يحتاج نسخة PDF."
    ),
    "page numbers come from LibreOffice pagination": ("أرقام الصفحات محسوبة من ترقيم LibreOffice."),
}


def level_for(quality: dict) -> str:
    """'degraded' when the text must not be trusted for precise answers.

    Deliberately not triggered by a missing page label: the printed number is a
    convenience, and citations fall back to the physical page, which is always
    right. It is triggered by anything that makes the text itself unreliable.
    """
    if not quality:
        return "failed"
    if (
        (quality.get("numbers_dropped") or 0) > 0
        or (quality.get("uncertain_numbers") or 0) > 0
        or (quality.get("unreadable_segments") or 0) > 0
        or (quality.get("tables_unparsed") or 0) > 0
        # A wide table arrives as one coarse block with the numbers inside
        # unverified, which is the same reason as an unparsed one.
        or (quality.get("tables_over_segmented") or 0) > 0
    ):
        return "degraded"
    mean = quality.get("mean_confidence")
    if mean is not None and mean < LOW_CONFIDENCE_MEAN:
        return "degraded"
    return "ok"


def warnings_for(quality: dict) -> list[str]:
    """Arabic strings ready to show. The pipeline supplies two verbatim; the rest
    are built here from counters it reports."""
    if not quality:
        return []
    out: list[str] = []

    if quality.get("numbers_dropped_warning"):
        out.append(quality["numbers_dropped_warning"])
    elif (quality.get("numbers_dropped") or 0) > 0:
        out.append(
            f"لم نتمكن من قراءة {quality['numbers_dropped']} رقمًا في هذا الملف. الأرقام في النص غير مؤكدة."
        )

    if quality.get("uncertain_numbers_warning"):
        out.append(quality["uncertain_numbers_warning"])
    elif (quality.get("uncertain_numbers") or 0) > 0:
        out.append("بعض الأرقام قُرئت بثقة منخفضة، راجعها من صورة الصفحة.")

    # A table too wide to split into rows is stored as one coarse block. It is
    # counted in tables_unparsed, but the advice is different: we did read it,
    # we just could not give it rows, so the student should read the numbers off
    # the page instead of trusting the block as a grid.
    wide = quality.get("tables_over_segmented") or 0
    if wide > 0:
        out.append(
            f"{wide} جدولًا عريضًا لم نقسمه إلى صفوف، لأنه أكبر من أن يُقرأ صفًا صفًا. "
            "سيظهر كنص واحد، والأرقام داخله تحتاج مراجعة من صورة الصفحة."
        )
    remaining_unparsed = (quality.get("tables_unparsed") or 0) - wide
    if remaining_unparsed > 0:
        out.append(f"{remaining_unparsed} جدولًا لم نتمكن من قراءة خلاياه. لا تعتمد على الأرقام داخله.")
    # What the engine excluded while assembling evidence. It drops mirrored text
    # silently by design; these two counters are the honest explanation, and they
    # are separate because they cost the student different things: a segment
    # dropped before assembly never becomes a unit, while a unit kept but never
    # quoted is evidence they will not get.
    stats = quality.get("engine_stats") or {}
    dropped = stats.get("excluded_mirrored_segments") or 0
    unquotable = stats.get("excluded_mirrored_units") or 0
    if dropped > 0:
        out.append(f"{dropped} سطرًا في الكتاب مقروء بالمقلوب، فمش مستخدم في الإجابة أصلًا.")
    if unquotable > 0:
        out.append(f"{unquotable} مقطعًا فيه سطور مقلوبة، ومش هقتبس منه حتى لو كان هو الأقرب للسؤال.")

    # A table the detector invented from noise: it had no readable cell, so it was
    # dropped. The count matters because a page of these means the scan defeated
    # the reader, which the student should hear as "this book is hard to read"
    # rather than as silence.
    if (quality.get("empty_tables_dropped") or 0) > 0:
        out.append(
            f"{quality['empty_tables_dropped']} جدولًا لم نقرأ فيه حرفًا واحدًا، فتجاهلناه بدل ما نعرضه فاضي."
        )

    if (quality.get("figures_not_read") or 0) > 0:
        out.append(f"{quality['figures_not_read']} شكلًا أو صورة لم نقرأ ما بداخلها.")
    if (quality.get("unreadable_segments") or 0) > 0:
        out.append(f"{quality['unreadable_segments']} مقطعًا لم نتمكن من قراءته ولن نقتبسه.")
    if (quality.get("pages_without_page_label") or 0) > 0:
        out.append("بعض الصفحات بلا رقم مطبوع، وسنستخدم ترتيب الصفحة في الملف.")
    mean = quality.get("mean_confidence")
    if mean is not None and mean < LOW_CONFIDENCE_MEAN:
        out.append("جودة المسح منخفضة، قد تحتوي الإجابات على أخطاء.")

    for raw in quality.get("document_warnings") or []:
        out.append(_DOCUMENT_WARNINGS.get(raw, raw))

    return out


# Which engine read a page matters to a student: measured on the same Arabic
# page, Tesseract places 6 of 26 numbers and scores 0.66 on prose, PaddleOCR
# places 3 of 26 and scores 0.77. Each is better at what the other is worse at.
ENGINE_LABELS = {
    "pymupdf": "طبقة نص أصلية",
    "tesseract": "Tesseract (أضعف في النثر العربي، أفضل في الأرقام)",
    "paddleocr": "PaddleOCR (أفضل في النثر العربي، أضعف في الأرقام)",
}


def engine_label(extraction: dict | None) -> str | None:
    if not extraction:
        return None
    engine = (extraction.get("engine") or "").lower()
    if not engine:
        return None
    for key, label in ENGINE_LABELS.items():
        if key in engine:
            return label
    return engine
