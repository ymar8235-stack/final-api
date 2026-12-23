# Integration notes - ingest module

One function, one dict out. Nothing else in this package is public.

```python
from ingest import ingest_file

contract = ingest_file(
    "/srv/uploads/phys_book.pdf",
    document_id="doc_8f21",          # your id; also the segment-id prefix
    engine="tesseract",              # or "paddle" / "auto"
    tessdata_dir="/srv/tessdata",    # holds ara.traineddata
    dpi=300,
)
```

`ingest_file(path, document_id, *, pages=None, dpi=300, engine="tesseract",
tessdata_dir=None, ocr_lang="ara", psm=3, numeric_repair=True, native_docx=False)`

* `path` - any PDF, DOCX, PPTX or photo. The format is sniffed from the bytes, so a
  mislabelled upload still routes correctly.
* `document_id` - required, non-empty. Becomes `document.id` and the prefix of every
  segment id (`doc_8f21:p0007:s003`).
* `pages` - optional 1-based list for a partial read.
* `engine` - `"tesseract"` (light, default), `"paddle"` (better Arabic, ~700 MB extra),
  `"auto"` (paddle when importable).
* `tessdata_dir` - directory holding `ara.traineddata`. Nothing is read from the
  environment; pass it every call.

Errors: `ValueError` for bad arguments, `IngestError` for input it cannot read.

## Principle

**A citation is a crop and a coordinate, not a paraphrase.** The product does not
have to read a number to be trusted with it; it has to put the student's eye on the
exact place in the page. Every segment therefore carries `bbox` (and `crop_bbox`,
the same values under an obvious name) in PDF points, origin top-left, and every
number that could not be read is reported with its own bbox so the client can crop
the page and let the student read it. Nothing downstream should ever paraphrase a
number that was not read.

## What comes back

```
document   identity + how it was extracted
pages[]    physical page, printed page_label, per-page quality, gaps[]
segments[] flat, reading-ordered units - this is what answers are built from
quality    document-level counters, including the honesty flags
```

A segment:

```json
{"id": "doc_8f21:p0030:s004",
 "document_id": "doc_8f21",
 "page": 30,
 "page_label": null,
 "kind": "paragraph",
 "text": "اولا قراءة الفولتميتر والمفتاح مفتوح بفرض أن مقاومة الفولتميتر لانهائية (15V)",
 "confidence": 0.95,
 "bbox": [120.4, 318.2, 540.1, 340.9],
 "reading_order": 4,
 "chapter": "الوحدة الأولى الكهربية التيارية والكهرومغناطيسية",
 "section": null,
 "flags": [],
 "source": {"method": "ocr", "engine": "paddleocr", "line_height": 22.7}}
```

`block_id` groups segments the **engine** already treated as one block: the PDF text
block number for a digital PDF, `block.paragraph` for Tesseract OCR. It is null when
the engine gives no block structure (the PaddleOCR path, native DOCX/PPTX). Group on
this field when you need paragraph-sized evidence; do not infer paragraphs from
geometry, and do not treat a null as "each segment is its own paragraph".

`kind` is one of: title, heading, paragraph, list_item, definition, equation, table,
figure, figure_caption, footnote, unreadable. Header/footer/page-number lines are used
to derive `page_label` and are not emitted as segments.

`confidence` is 0-1. Text-layer pages are ~1.0 by construction; OCR pages are the mean
word confidence of the line. Do not treat it as calibrated probability - use the
thresholds below.

`bbox` is `[x0, y0, x1, y1]` in **PDF points (1/72 inch), origin top-left, x growing
right, y growing down**. These are page coordinates, never pixels: multiply by
`dpi/72` to crop a raster. `crop_bbox` carries the same values. Both are null for
native DOCX/PPTX, which have no page geometry.

Tables come in two shapes:

* one `table` segment per table, with `table.table_id`, `table.rows`, `table.cols`,
  `table.cells` and `table.header` (the header row, when one was detected);
* one `table_row` segment per body row, whose text is built as
  `"header: value | header: value"` and which carries `table.table_id`,
  `table.row`, `table.header` and `table.cells`. Retrieval matches a row with its
  own column names instead of a fragment of a large blob.

On a `table_row`, `rows` and `cols` are null by design and `cells` is that row's
flat list of values; on the `table` container `cells` is the full matrix. Both
shapes validate against the schema's `table.cells` (`oneOf`).

`table.parsed: false` means the cells could not be trusted. That happens when the
detector finds more than 12 columns (a layout it split badly): the table is then
emitted as one coarse segment, flagged `table_over_segmented`, with no rows at all.
A flagged coarse table is better than a confident wrong one.

## The quality block

| field | meaning | what to do |
|---|---|---|
| `mean_confidence` | mean segment confidence | below ~0.6: show a "low quality scan" warning to the student |
| `low_confidence_segments` | segments under 0.6 | exclude from answer generation |
| `unreadable_segments` | blocks we could not read | never quote |
| `figures_not_read` | image regions with no text | tell the student the page has a figure we did not read |
| `tables_parsed` / `tables_unparsed` | tables with/without cells | unparsed tables must not feed numeric answers |
| `pages_with_gaps` | pages carrying at least one gap | surface per page, not per document |
| `pages_without_page_label` | pages with no printed page number | citations on those pages fall back to the PDF page index |
| `numbers_detected` / `numbers_dropped` | OCR numbers found vs placed in text | **if non-zero, the page text is not safe for numeric answers** |
| `uncertain_numbers` | digit words read under 60% confidence (Tesseract path) | same warning |
| `numbers_dropped_warning`, `uncertain_numbers_warning` | ready-made strings | safe to show verbatim |
| `numeric_repairs` | number tokens re-read with the Latin model | audit trail, `numeric_repair_sample` has before/after |

Page-level `gaps[]` carry the same information with a bbox and a human-readable note.

## Flags on a segment

* `low_confidence` - confidence under 0.6.
* `mostly_non_arabic` - fewer than 35% Arabic letters (formula, Latin text, code).
* `not_read` - a visual region (figure) with no extracted text.
* `text_reversed_repaired` - the page came from a visual-order Arabic text layer (glyphs
  stored right to left), and the line was rebuilt. These segments are repaired text, not
  the layer's literal content; `source.reversal_repaired` is true on them.
* `table_container` - a `table` segment holding a whole table. It is the container, not a
  row: never quote it as an answer, quote its `table_row` segments.
* `table_unparsed` - a detected table region with no column-header row. It is emitted as
  one coarse segment and produces **no** rows, because a row without its column names
  reads as a bare value. Do not quote from it; `table.parsed` is false.
* `header_partial` - this row's table had at least one blank header cell (a merged or
  missing label). The value under it is named positionally in the row text
  (`العمود 3: ...`), which says where the column is, never what the book called it.
  `table.header_cells_unnamed` lists the column indexes.

## Coordinate space (v0.1.5)

Every `bbox` in this contract - segments, gaps, `uncertain_numbers` items - is in **PDF
points**, origin top-left, measured against the page's own box:

* `pages[].width_pt` / `height_pt` - the page size in points. Every bbox satisfies
  `0 <= x <= width_pt` and `0 <= y <= height_pt`.
* `pages[].width_px` / `height_px` - the raster size the OCR engine actually worked on
  (null on pages with a text layer). It is usually much larger: a 300 dpi A4 page is
  2480 x 3508 px against 595 x 842 pt.
* The engines convert once, at the boundary, by `width_pt / width_px` and
  `height_pt / height_px`. If you crop from the page image you must scale a point box
  back up by `width_px / width_pt`; if you draw an overlay on the PDF, use the point box
  as it is. `tests/test_contract.py::test_ocr_bbox_in_page_points` fails the build if a
  box ever leaves the point bounds.

## Confidence is present everywhere, but 1.0 does not mean certain

`confidence` is a float in `[0, 1]` on **every** segment on **every** path - it is never
absent and never null. What it means depends on the path, and the difference matters:

| path | value | meaning |
|---|---|---|
| PDF text layer (`method: "text"`) | `1.0` | no recogniser ran. The text is the file's own, not a reading. It says nothing about the *content* being right (a bad text layer is still 1.0). |
| OCR, Tesseract (`method: "ocr"`) | mean word confidence | a real reading confidence, 0.0-1.0. |
| OCR, PaddleOCR | mean line confidence | same, from a different engine. |
| tables / rows | source confidence (`0.9` from the text layer) | the table was read from the layer, not recognised. |
| office (DOCX/PPTX) | `1.0` | structural, not a reading. |
| `figure` segments | `1.0` | the segment is a *region we did not read*; its confidence is not a reading either. `quality.figures_not_read` counts them, and `unreadable` is the kind to use for text we tried and failed to read. |

So: always present, not always informative. Threshold on `confidence` **and**
`pages[].method`, or you will treat every text-layer page as a perfect read.

## `unreadable`: page and segment mean different things

* **Segment** `unreadable: true` - this region has no text: a `figure`, an `unreadable`
  block, or a region flagged `not_read`. Never quote it. This is the flag to gate on.
* **Page** `unreadable: true` - the page's *text* is unusable: fewer than 20 characters
  of readable text (about three words) or an `empty_page` gap. Only then may you tell a
  student "I could not read this page".
* **Page** `unread_figures` - how many things on the page we did not read (figure
  segments plus drawing regions with no text). This is the flag for "there is a figure
  on this page we did not read". It does **not** make the page unreadable.
* **Page** `has_readable_text` / `readable_chars` - whether there is usable text, and how
  much. Use these with `unread_figures` so the UI can say the true thing instead of
  refusing the page.

"Not in the book" and "I could not read it" must never be swapped, in either direction.

## Known defects (do not assume these are fixed)

1. **Numbers on scanned pages.** The Arabic recogniser drops numbers that sit inside
   Arabic text, and reinsertion is not reliable yet. The pipeline reports this per page
   (`gaps[].type == "numbers_dropped"`) and in `quality`, but it does not fix it. For a
   scanned accounting or statistics book, treat any number in the text as unverified
   and prefer the page image. Measured on one physics page against a hand
   transcription: prose-only placement puts 3 of 26 numbers in the text; the
   experimental number pass reaches 9 of 26 but costs prose accuracy (0.773 -> 0.732
   line similarity), so it ships off by default.
2. **Visual-order Arabic text layers.** The decision is per page (and per table for
   cells), because a book can mix both orders and a single line is too short to score.
   Reversal is decided on the largest
   unambiguous unit available, never on the smallest: a single short cell like
   «أساسي» carries no signal, a whole table or page does. Some Arabic PDFs store glyphs right to left, so the
   extracted text is reversed ("ةدحولا" for "الوحدة"). This is detected per document from
   the words themselves (definite article at the end, ta-marbuta at the start) and repaired
   line by line; repaired segments carry `text_reversed_repaired`. A document that looks
   reversed is also marked in `document.warnings`. If the repair cannot be trusted the text
   is still flagged, never silently emitted.
3. **`page_label` on Egyptian school books, and why it is not fixable tonight.** The
   printed number sits inside an orange badge at the bottom centre of the page. Two
   attempts: colour masking fails because the badge is the same orange as the footer
   band; dark-digit detection finds the right crop (a clean 43x33 px region, legible
   to a human) but Tesseract reads it as "١ 8" / "01" / "0" at every threshold from 70
   to 160, at psm 7, 8 and 13, in both polarities. The glyphs are a decorative display
   font at ~35 px and the free engine has no model for it. A fix needs a small
   hand-labelled set of badge crops and template matching, or a paid engine. Until
   then `page_label` is null there and citations fall back to the PDF page index.
## What is solid

* Routing: a PDF goes to the text path when a sampled page has more than 200
  characters, or more than 20 characters and no images - a one-page table handout
  is a text page, not a scan.
* Digital Arabic PDFs: text layer, RTL column order, headings, equations, tables
  (7 tables with cells on five pages of a real statistics textbook), plus repair of the
  text layer's own lam-alef damage.
* Scanned Arabic prose: PaddleOCR Arabic is the best free engine measured here
  (0.77 mean line similarity against a hand transcription, vs 0.66 for Tesseract).
* PPTX: native, slide = page.
* Every page states what it could not read.
* Visual-order Arabic text layers are detected per page and repaired, not passed through.
* Block membership is reported where the engine has it (`block_id`), and null where it
  does not, rather than guessed.

## Tests

```
python -m pytest tests/          # or: python -m unittest discover tests
```

The suite needs the Tesseract binary and, for the OCR test, `eng.traineddata`
(it runs the OCR branch with `ocr_lang="eng"` so it works without the Arabic model).

`tests/test_contract.py` builds nothing external: it ingests the bundled two-page
fixture, validates the result against `schema/segment_contract.schema.json` when
`jsonschema` is installed, and checks the shape by hand when it is not.
