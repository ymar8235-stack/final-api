"""Contract test: the package must return the documented shape, on any machine.

The fixture is a two-page PDF with an Arabic text layer, built once and shipped in
tests/fixtures/ so the test needs no fonts, no OCR models and no network.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from ingest import SCHEMA_VERSION, IngestError, ingest_file

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "fixtures", "sample_ar.pdf")
SCANNED = os.path.join(HERE, "fixtures", "scanned_page.pdf")
TABLE = os.path.join(HERE, "fixtures", "table_ar.pdf")
MIXED = os.path.join(HERE, "fixtures", "mixed_order.pdf")
SCHEMA = os.path.join(os.path.dirname(HERE), "schema", "segment_contract.schema.json")

KINDS = {"title", "heading", "paragraph", "list_item", "definition", "equation",
         "table", "figure", "figure_caption", "footnote", "header", "footer",
         "page_number", "unreadable"}


class ContractTest(unittest.TestCase):
    def setUp(self):
        self.doc = ingest_file(FIXTURE, document_id="doc_test")

    def test_top_level(self):
        self.assertEqual(set(self.doc), {"document", "pages", "segments", "quality"})
        self.assertEqual(self.doc["document"]["id"], "doc_test")
        self.assertEqual(self.doc["document"]["schema_version"], SCHEMA_VERSION)
        self.assertEqual(self.doc["document"]["format"], "pdf")
        self.assertGreaterEqual(self.doc["document"]["page_count"], 2)
        self.assertEqual(self.doc["document"]["direction"], "rtl")

    def test_pages(self):
        self.assertEqual(len(self.doc["pages"]), self.doc["document"]["page_count"])
        for page in self.doc["pages"]:
            self.assertIsInstance(page["page"], int)
            self.assertIn("page_label", page)          # may be null, must exist
            self.assertIn(page["method"], {"text", "ocr", "native"})
            self.assertIsInstance(page["gaps"], list)
            self.assertIsInstance(page["segments"], int)

    def test_segments(self):
        segs = self.doc["segments"]
        self.assertTrue(segs, "no segments extracted from the fixture")
        for s in segs:
            for key in ("id", "document_id", "page", "page_label", "kind", "text",
                        "confidence", "bbox", "reading_order", "chapter", "section",
                        "flags", "source"):
                self.assertIn(key, s, f"segment missing {key}")
            self.assertTrue(s["id"].startswith("doc_test:p"))
            self.assertRegex(s["id"], r"^doc_test:p\d{4}:s\d{3,}$")
            self.assertEqual(s["document_id"], "doc_test")
            self.assertIn(s["kind"], KINDS)
            self.assertIsInstance(s["text"], str)
            self.assertGreaterEqual(s["confidence"], 0.0)
            self.assertLessEqual(s["confidence"], 1.0)
            if s["bbox"] is not None:
                self.assertEqual(len(s["bbox"]), 4)
                self.assertEqual(s.get("crop_bbox"), s["bbox"],
                                 "crop_bbox must mirror bbox for clients that cut crops")
            self.assertGreaterEqual(s["reading_order"], 1)

    def test_quality(self):
        q = self.doc["quality"]
        for key in ("segments", "kinds", "mean_confidence", "pages_with_gaps",
                    "numbers_detected", "numbers_dropped", "uncertain_numbers"):
            self.assertIn(key, q)
        self.assertEqual(q["segments"], len(self.doc["segments"]))
        self.assertIsInstance(q["numbers_dropped"], int)

    def test_arabic_survived(self):
        text = " ".join(s["text"] for s in self.doc["segments"])
        arabic = sum(1 for c in text if "\u0600" <= c <= "\u06ff")
        self.assertGreater(arabic, 50, "the Arabic text layer did not come through")

    def test_schema(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("jsonschema not installed")
        with open(SCHEMA, encoding="utf-8") as fh:
            schema = json.load(fh)
        jsonschema.validate(self.doc, schema)

    def test_reversed_text_layer_is_repaired(self):
        """The fixture stores glyphs in visual order; the package must not return
        reversed Arabic as if it were text."""
        text = " ".join(s["text"] for s in self.doc["segments"])
        self.assertIn("الوحدة", text, "visual-order text layer was not repaired")
        self.assertNotIn("ةدحولا", text, "reversed text leaked into the contract")
        repaired = [s for s in self.doc["segments"] if "text_reversed_repaired" in s["flags"]]
        self.assertTrue(repaired, "the repair must be flagged on the segments it touched")

    def test_ocr_branch(self):
        """The branch that produces most real data: a scan with no text layer."""
        import shutil
        if not shutil.which("tesseract"):
            self.skipTest("tesseract binary not installed")
        doc = ingest_file(SCANNED, document_id="doc_scan", engine="tesseract", ocr_lang="eng", dpi=200)
        self.assertEqual(doc["document"]["extraction"]["method"], "ocr")
        self.assertEqual(doc["pages"][0]["method"], "ocr")
        self.assertTrue(doc["segments"], "OCR returned no segments on a legible page")
        # the contract requires arrays; the OCR branch used to emit tuples
        for page in doc["pages"]:
            for gap in page["gaps"]:
                if gap.get("bbox") is not None:
                    self.assertIsInstance(gap["bbox"], list, "gap bbox must be a JSON array")
                    self.assertEqual(len(gap["bbox"]), 4)
        q = doc["quality"]
        self.assertIsInstance(q["numbers_detected"], int)
        self.assertIsInstance(q["uncertain_numbers"], int)
        for s in doc["segments"]:
            self.assertLessEqual(s["confidence"], 1.0)
            self.assertGreaterEqual(s["confidence"], 0.0)
            if s["bbox"] is not None:
                self.assertIsInstance(s["bbox"], list)
        try:
            import jsonschema
        except ImportError:
            return
        with open(SCHEMA, encoding="utf-8") as fh:
            jsonschema.validate(doc, json.load(fh))

    def test_table_rows(self):
        """A ruled Arabic table, written in visual order, with one single-word cell.

        The single-word cell is the regression case: it carries no reversal signal
        on its own, so reversal has to be decided once for the whole table.
        """
        doc = ingest_file(TABLE, document_id="doc_tbl")
        kinds = doc["quality"]["kinds"]
        self.assertIn("table", kinds)
        rows = [s for s in doc["segments"] if s["kind"] == "table_row"]
        self.assertTrue(rows, "no table_row segments emitted")
        text = " ".join(s["text"] for s in doc["segments"])
        self.assertIn("المصطلح", text)
        self.assertIn("أساسي", text, "short single-word cell was not repaired")
        self.assertNotIn("يساسأ", text, "reversed cell leaked into the contract")
        for s in rows:
            t = s["table"]
            self.assertIsNone(t["rows"], "table_row must not claim the container's row count")
            self.assertIsNone(t["cols"])
            self.assertTrue(all(isinstance(c, str) for c in t["cells"]),
                            "table_row cells must be a flat list of strings")
            self.assertTrue(t["header"], "column headers must be attached to every row")
            self.assertEqual(t["table_id"], rows[0]["table"]["table_id"])
        container = [s for s in doc["segments"] if s["kind"] == "table"][0]
        self.assertIn("table_container", container["flags"],
                      "table containers must be flagged so engines do not quote them as rows")
        self.assertTrue(all(isinstance(r, list) for r in container["table"]["cells"]))
        try:
            import jsonschema
        except ImportError:
            return
        with open(SCHEMA, encoding="utf-8") as fh:
            jsonschema.validate(doc, json.load(fh))

    def test_ocr_bbox_in_page_points(self):
        """Every OCR box must be inside the page's point bounds, not its pixel grid.

        The bug this pins: crop_bbox came back in raster pixels (x up to 2221) on a
        page the contract describes as 595 x 841.9 pt, so every citation crop was
        taken from the wrong place.
        """
        import shutil
        if not shutil.which("tesseract"):
            self.skipTest("tesseract binary not installed")
        doc = ingest_file(SCANNED, document_id="doc_units", engine="tesseract",
                          ocr_lang="eng", dpi=300)
        pages = {p["page"]: p for p in doc["pages"]}
        page = doc["pages"][0]
        self.assertIsNotNone(page.get("width_px"), "width_px must be reported for scans")
        self.assertIsNotNone(page.get("height_px"), "height_px must be reported for scans")
        self.assertGreater(page["width_px"], page["width_pt"])
        self.assertGreater(page["height_px"], page["height_pt"])
        tol = 1.0
        checked = 0
        for s in doc["segments"]:
            b = s["bbox"]
            if not b:
                continue
            pg = pages[s["page"]]
            self.assertGreaterEqual(b[0], -tol, f"{s['id']} left edge outside the page")
            self.assertGreaterEqual(b[1], -tol, f"{s['id']} top edge outside the page")
            self.assertLessEqual(b[2], pg["width_pt"] + tol,
                                 f"{s['id']} right edge {b[2]} outside a {pg['width_pt']}pt page")
            self.assertLessEqual(b[3], pg["height_pt"] + tol,
                                 f"{s['id']} bottom edge {b[3]} outside a {pg['height_pt']}pt page")
            checked += 1
        self.assertGreater(checked, 0, "no boxes to check: the OCR branch returned nothing")
        for p in doc["pages"]:
            for gap in p["gaps"]:
                b = gap.get("bbox")
                if not b:
                    continue
                self.assertLessEqual(b[2], p["width_pt"] + tol, "gap bbox in the wrong space")
                self.assertLessEqual(b[3], p["height_pt"] + tol, "gap bbox in the wrong space")

    def test_headerless_table_emits_no_rows(self):
        """A detected table with no column-header row must not produce quotable rows.

        A row without its column names reads as a bare value ("401") and answers
        nothing, so the region stays one coarse unparsed table instead.
        """
        from ingest.structure import Seg, _expand_tables
        prose = Seg("table", "x", (0, 0, 200, 100), 0.9, meta={"cells": [
            ["هذا نص طويل يمثل فقرة كاملة داخل صندوق وليس عمودا في جدول",
             "ونص آخر طويل يمثل فقرة كاملة أخرى داخل الصندوق نفسه"],
            ["وهذا سطر طويل آخر يشبه الفقرة داخل الصندوق تماما هنا",
             "وسطر آخر طويل يشبه الفقرة تماما في الصندوق نفسه"]],
            "parsed": True})
        out = _expand_tables([prose], 1)
        self.assertEqual([s.kind for s in out], ["table"],
                         "a headerless table emitted rows anyway")
        self.assertFalse(out[0].meta["parsed"])
        self.assertIn("table_unparsed", out[0].flags)

    def test_no_unlabelled_table_row(self):
        """No emitted row may carry a null header, on any path."""
        for path in (FIXTURE, TABLE):
            doc = ingest_file(path, document_id="doc_hdr")
            for s in doc["segments"]:
                if s["kind"] != "table_row":
                    continue
                self.assertIsNotNone(s["table"]["header"],
                                     f"{s['id']} is a row with no column names")

    def test_unreadable_boolean(self):
        """Every segment and every page carries an explicit `unreadable` boolean."""
        doc = ingest_file(FIXTURE, document_id="doc_unr")
        for s in doc["segments"]:
            self.assertIn("unreadable", s, "segment has no unreadable boolean")
            self.assertIsInstance(s["unreadable"], bool)
        for page in doc["pages"]:
            self.assertIn("unreadable", page, "page has no unreadable boolean")
            self.assertIsInstance(page["unreadable"], bool)
        # a figure is a region we did not read, so it must be marked unreadable
        for s in doc["segments"]:
            if s["kind"] == "figure":
                self.assertTrue(s["unreadable"])

    def test_caption_row_keeps_its_caption(self):
        """A row from a table with no header must carry its caption in the text."""
        from ingest.structure import Seg, _expand_tables
        tbl = Seg("table", "x", (0, 0, 200, 100), 0.9, meta={"cells": [
            ["الخصم أو االئتمان؟"],
            ["زيادة نقدية", "أ."],
            ["انخفاض اإلمدادات", "ب."]], "parsed": True})
        out = _expand_tables([tbl], 1)
        rows = [s for s in out if s.kind == "table_row"]
        self.assertTrue(rows, "a caption-only table lost its rows")
        for r in rows:
            self.assertTrue(r.text.startswith("الخصم أو االئتمان؟"),
                            f"row quoted without its caption: {r.text}")
            self.assertIn("header_missing", r.flags)
        self.assertIn("table_title_row", [s for s in out if s.kind == "table"][0].flags)

    def test_page_unreadable_means_unusable_text(self):
        """A readable page with an unread figure is NOT an unreadable page.

        The bug this pins: folding "possible_unread_figure" gaps into the page flag
        marked 106 of 151 readable pages as unreadable, which tells a student we
        could not read a page we read perfectly.
        """
        doc = ingest_file(FIXTURE, document_id="doc_pageunr")
        for page in doc["pages"]:
            for key in ("unreadable", "has_readable_text", "readable_chars", "unread_figures"):
                self.assertIn(key, page, f"page missing {key}")
            if page["readable_chars"] >= 20:
                self.assertTrue(page["has_readable_text"])
                self.assertFalse(page["unreadable"],
                                 f"page {page['page']} has {page['readable_chars']} readable "
                                 f"characters and was marked unreadable")
            self.assertGreaterEqual(page["unread_figures"], 0)

    def test_section_structure_present(self):
        """Every segment carries a typographic section, and unknown is stated as null."""
        doc = ingest_file(FIXTURE, document_id="doc_sec")
        for s in doc["segments"]:
            self.assertIn("section_title", s)
            self.assertIn("section_level", s)
            if s["section_title"] is not None:
                self.assertIsInstance(s["section_title"], str)
                self.assertIn(s["section_level"], (1, 2, 3))
            # a section is never borrowed from the chapter
            if s["chapter"] and s["section_title"] is not None:
                self.assertNotEqual(s["section_title"], s["chapter"])
        self.assertIn("section_titles", doc["quality"])

    def test_mixed_page_order(self):
        """One page logical, one page visual-order: only the second is repaired.

        This is the case the engines lane found in a 151-page book: a per-document
        decision is not enough, and a per-line decision is not reliable because a
        short line scores below the threshold.
        """
        doc = ingest_file(MIXED, document_id="doc_mix")
        by_page = {}
        for s in doc["segments"]:
            by_page.setdefault(s["page"], []).append(s)
        p1, p2 = by_page[1], by_page[2]
        self.assertFalse([s for s in p1 if "text_reversed_repaired" in s["flags"]],
                         "logical page must not be touched")
        self.assertIn("الوحدة الأولى", " ".join(s["text"] for s in p1))
        repaired = [s for s in p2 if "text_reversed_repaired" in s["flags"]]
        self.assertTrue(repaired, "visual-order page was not repaired")
        self.assertIn("الضرائب المحاسبية", " ".join(s["text"] for s in p2))
        self.assertNotIn("ةيبساحملا", " ".join(s["text"] for s in p2))
        rows = [s for s in doc["segments"] if s["kind"] == "table_row"]
        self.assertTrue(rows, "table on the visual page produced no rows")
        self.assertIn("أساسي", " ".join(r["text"] for r in rows))

    def test_block_id(self):
        """Blocks come from the engine, and are null when it has none."""
        doc = ingest_file(MIXED, document_id="doc_blk")
        self.assertTrue(all("block_id" in s for s in doc["segments"]))
        with_block = [s for s in doc["segments"] if s["block_id"]]
        self.assertTrue(with_block, "a text-layer PDF must report block ids")
        self.assertRegex(with_block[0]["block_id"], r"^p\d{4}b\d+$")

    def test_unsupported_input(self):
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as fh:
            fh.write(b"plain text, not a document")
            path = fh.name
        try:
            with self.assertRaises(IngestError):
                ingest_file(path, document_id="doc_bad")
        finally:
            os.unlink(path)

    def test_bad_arguments(self):
        with self.assertRaises(ValueError):
            ingest_file(FIXTURE, document_id="")
        with self.assertRaises(ValueError):
            ingest_file(FIXTURE, document_id="doc_x", engine="magic")
        with self.assertRaises(ValueError):
            ingest_file(FIXTURE, document_id="doc_x", dpi=5000)


if __name__ == "__main__":
    unittest.main()
