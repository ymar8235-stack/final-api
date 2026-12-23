"""Reading quality: when the engine must say "I could not read this".

The distinction that matters to a student is not "answer vs no answer". It is
"the book does not say this" versus "I could not read the page". Confusing the
second with the first tells a student their own book is wrong, and from then on
nothing the app says is trusted.

What the extractor's numbers actually mean (from the ingest lane, 0.1.4):
  - a PDF text layer reports confidence 1.0, and that means "no recogniser ran",
    not "certain". A scrambled text layer is still 1.0.
  - Tesseract reports mean word confidence, PaddleOCR mean line confidence.
    Those are real readings of a real reading.
  - table rows from a text layer report 0.9, office files 1.0, figures 1.0:
    structural values, not readings. A figure is a region that was NOT read.

So confidence is used here in one direction only: a low number can withhold
trust, and a high number never grants it. The rules:

  * a page is unreadable when it produced nothing (`empty_page` gap, or no
    segments at all), when what it did produce is mostly unreadable regions,
    or when it is an OCR page whose confidence is below the threshold;
  * a page whose text came from a text layer is never called unreadable on
    confidence, because its 1.0 carries no information;
  * figures and table containers are not evidence of anything and are removed
    before assembly, whatever their confidence says.

Thresholds come from the ingest lane's own measurements: a genuine old Arabic
lithograph came in at mean OCR confidence 0.355 with 32 unreadable segments
across 3 pages; this project's clean digital book sits at 0.99 with none.
"""
OCR_METHODS = {"ocr", "tesseract", "paddle", "paddleocr", "paddle_ocr", "ocr_paddle"}
PAGE_MIN_OCR_CONFIDENCE = 0.60
DOC_MIN_OCR_CONFIDENCE = 0.55
UNREADABLE_KINDS = {"unreadable"}
UNREADABLE_FLAGS = {"not_read", "unreadable"}
NON_EVIDENCE_KINDS = {"figure", "figure_caption", "table", "table_container"}
NON_EVIDENCE_FLAGS = {"table_container", "table_unparsed", "not_read", "low_confidence"}
MIN_READABLE_WORDS = 10


def _words(seg):
    return max(1, seg.get("n_words") or len((seg.get("text") or "").split()) or 1)


def page_quality(segments, page_meta=None):
    """Per-page reading quality.

    `page_meta` is the extractor's page list, when the caller has it:
    {page: {"method": "text" | "ocr", "gaps": [{"type": "empty_page"}]}}. It
    carries two things segments cannot: how the page was read, and whether it
    produced nothing at all.
    """
    page_meta = page_meta or {}
    pages = {}

    def rec(page):
        meta = page_meta.get(page) or {}
        if page not in pages:
            pages[page] = {
                "page": page,
                "page_label": None,
                "method": meta.get("method"),
                "gaps": meta.get("gaps") or [],
                "words": 0, "weighted": 0.0, "confidences": [],
                "readable_words": 0,
                "text_words": 0,
                "unreadable_segments": 0,
                "figure_segments": 0,
                "container_segments": 0,
                "segments": 0,
            }
        return pages[page]

    for s in segments:
        r = rec(s["page"])
        if r["page_label"] is None and s.get("page_label"):
            r["page_label"] = s["page_label"]
        r["segments"] += 1
        kind = s.get("kind")
        flags = set(s.get("flags") or [])
        conf = s.get("confidence")
        words = _words(s)
        if kind in NON_EVIDENCE_KINDS or (flags & NON_EVIDENCE_FLAGS):
            if kind in ("figure", "figure_caption") or "not_read" in flags:
                r["figure_segments"] += 1
            else:
                # A table container is not quotable, but its page still has text:
                # the page is readable, we simply do not answer from the frame.
                r["container_segments"] += 1
                r["text_words"] += words
            continue
        if s.get("unreadable") is True or kind in UNREADABLE_KINDS or (flags & UNREADABLE_FLAGS):
            r["unreadable_segments"] += 1
            continue
        if conf is not None:
            r["words"] += words
            r["weighted"] += conf * words
            r["confidences"].append(conf)
        if (s.get("text") or "").strip():
            r["readable_words"] += words
            r["text_words"] += words

    for page in page_meta:
        rec(page)                       # a page that produced nothing produces no segments

    out = {}
    for page, r in pages.items():
        empty_gap = any((g or {}).get("type") == "empty_page" for g in r["gaps"])
        # A figure gap means "there is a region here we did not read", not "this
        # page is unreadable". On the accounting book 106 of 151 pages carry one,
        # and every one of them has hundreds of readable words. The page boolean
        # the extractor sends folds these together, so the page verdict is made
        # here from text presence, not taken from that boolean.
        figure_gaps = sum(1 for g in r["gaps"]
                          if (g or {}).get("type") in ("figure", "possible_unread_figure"))
        mean = r["weighted"] / r["words"] if r["words"] else None
        method = (r["method"] or "").lower()
        # Confidence is a reading only on the OCR path. Unknown method is treated
        # as OCR for the purpose of withholding trust, never for granting it.
        ocr = method in OCR_METHODS or method == ""
        out[page] = {
            "page": page,
            "page_label": r["page_label"],
            "method": r["method"],
            "mean_confidence": round(mean, 3) if mean is not None else None,
            "ocr_confidence": round(mean, 3) if (ocr and mean is not None) else None,
            "min_confidence": round(min(r["confidences"]), 3) if r["confidences"] else None,
            "unreadable_segments": r["unreadable_segments"],
            "figure_segments": r["figure_segments"],
            "container_segments": r["container_segments"],
            "readable_words": r["readable_words"],
            "text_words": r["text_words"],
            "segments": r["segments"],
            "figure_gaps": figure_gaps,
            "empty": bool(empty_gap or (r["segments"] == 0)),
        }
    return out


def document_quality(pages):
    vals = [p["mean_confidence"] for p in pages.values() if p["mean_confidence"] is not None]
    ocr = [p["ocr_confidence"] for p in pages.values() if p.get("ocr_confidence") is not None]
    doc = {
        "mean_confidence": round(sum(vals) / len(vals), 3) if vals else None,
        "ocr_confidence": round(sum(ocr) / len(ocr), 3) if ocr else None,
        "pages": len(pages),
        "pages_below_threshold": sum(1 for v in ocr if v < PAGE_MIN_OCR_CONFIDENCE),
        "pages_unreadable": sum(1 for p in pages.values() if page_is_unreadable(p)),
        "pages_empty": sum(1 for p in pages.values() if p.get("empty")),
        "figure_segments": sum(p.get("figure_segments") or 0 for p in pages.values()),
        "container_segments": sum(p.get("container_segments") or 0 for p in pages.values()),
    }
    doc["pages_readable"] = doc["pages"] - doc["pages_unreadable"]
    return doc


def page_is_unreadable(rec):
    if not rec:
        return False
    if rec.get("empty"):
        return True
    if (rec.get("unreadable_segments") or 0) and (rec.get("readable_words") or 0) < MIN_READABLE_WORDS:
        return True
    # A page whose only segments are figures or containers has no text a quote
    # could come from, whatever its confidence says.
    if (rec.get("segments") or 0) and not (rec.get("text_words") or 0):
        return True
    conf = rec.get("ocr_confidence")
    return conf is not None and conf < PAGE_MIN_OCR_CONFIDENCE


def document_is_unreadable(doc):
    if not doc:
        return False
    if doc.get("pages") and not doc.get("pages_readable", 1):
        return True
    conf = doc.get("ocr_confidence")
    return conf is not None and conf < DOC_MIN_OCR_CONFIDENCE
