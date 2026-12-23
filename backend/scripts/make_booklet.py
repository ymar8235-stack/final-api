#!/usr/bin/env python3
"""Build a مذكرة from an ingested book: model -> HTML -> PDF (+ page one PNG).

    python3 scripts/make_booklet.py --segments out/amgs.json \
        --title-ar "المحاسبة المالية" --title-en "Financial Accounting" \
        --pages 1008 --student "أحمد عمار" --out /downloads/booklet.pdf
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from final_engine import booklet, booklet_render  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--segments", required=True, help="ingest contract JSON for the book")
    ap.add_argument("--title-ar", required=True)
    ap.add_argument("--title-en", default="")
    ap.add_argument("--pages", type=int, default=0)
    ap.add_argument("--student", default="أحمد عمار")
    ap.add_argument("--chapters-en", default="", help="JSON file: {chapter number: English title}")
    ap.add_argument("--points", type=int, default=30)
    ap.add_argument("--definitions", type=int, default=8)
    ap.add_argument("--questions", type=int, default=20)
    ap.add_argument("--out", required=True, help="PDF path")
    ap.add_argument("--model-out", default="", help="where to write the content model JSON")
    ap.add_argument("--page1-png", default="", help="also write page one as a PNG")
    args = ap.parse_args()

    raw = json.load(open(args.segments, encoding="utf-8"))
    segments = raw["segments"] if isinstance(raw, dict) else raw
    pages = args.pages or (raw.get("document", {}).get("page_count") if isinstance(raw, dict) else 0)
    chapters_en = {}
    if args.chapters_en:
        chapters_en = {int(k): v for k, v in json.load(open(args.chapters_en, encoding="utf-8")).items()}

    t0 = time.time()
    model = booklet.build(
        segments,
        title_ar=args.title_ar,
        title_en=args.title_en,
        source_pages=pages,
        student=args.student,
        chapters_en=chapters_en,
        points_per_chapter=args.points,
        definitions_per_chapter=args.definitions,
        questions_per_chapter=args.questions,
    )
    t_model = time.time() - t0

    t1 = time.time()
    doc_html = booklet_render.html(model)
    t_html = time.time() - t1

    t2 = time.time()
    booklet_render.to_pdf(doc_html, args.out)
    t_pdf = time.time() - t2

    pages_out = booklet_render.page_count(args.out)
    if args.model_out:
        json.dump(model, open(args.model_out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if args.page1_png:
        booklet_render.page_png(args.out, args.page1_png, page=1, dpi=200)

    print(json.dumps({
        "pdf": args.out,
        "pages": pages_out,
        "bytes": os.path.getsize(args.out),
        "seconds": {"model": round(t_model, 1), "html": round(t_html, 2), "pdf": round(t_pdf, 1),
                    "total": round(t_model + t_html + t_pdf, 1)},
        "totals": model["totals"],
        "grounded": [
            {"n": c["n"], "points": len(c["points"]), "definitions": len(c["definitions"]),
             "questions": len(c["questions"]), "table": bool(c["table"]),
             "sentences": c["grounded"]["sentences"]}
            for c in model["chapters"]
        ],
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
