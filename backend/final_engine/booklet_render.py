"""Draw a booklet model as an A4 PDF, and page one as an image.

Route: HTML + paged CSS, printed by headless Chrome. Chrome shapes Arabic with
HarfBuzz and resolves the bidi algorithm itself, so the text keeps its joined
letters, its RTL order and its embedded numbers without the caller reshaping
anything by hand. The output is vector text with the fonts embedded, which is
what a booklet that gets printed and zoomed needs.

The alternative, drawing with a canvas library, means feeding it pre-shaped,
pre-reversed strings: every diacritic, every parenthesis and every number then
becomes a bug of ours rather than a solved problem of the renderer.
"""
from __future__ import annotations
import re

import html as html_mod
import os
import shutil
import subprocess
import tempfile

from .booklet import arabic_digits, arabic_range

# The fonts ship with the package: an image without Cairo and Amiri renders the
# booklet in whatever fallback the system has, which for Arabic is usually a
# font nobody chose. FINAL_BOOKLET_FONTS overrides for a different house style.
FONT_DIR = os.environ.get(
    "FINAL_BOOKLET_FONTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
)

NAVY = "#12233f"
NAVY_SOFT = "#1d3357"
ORANGE = "#e8730c"
ORANGE_SOFT = "#fdf1e6"
INK = "#1b1f24"
MUTED = "#6b7280"
TINT = "#f3f5f9"

CSS = """
# Cairo transposes Arabic letters under this engine: «الإدارية» comes out
# «اإلدارية», «معايير» as «معايري», «الشركات» as «الرشكات», and the join in
# «المحاسبة» breaks. Measured, not assumed: the same words in Amiri render
# correctly on the same page, and Noto Kufi Arabic renders them correctly too.
@font-face { font-family: "KufiX"; src: url("FONTDIR/NotoKufiArabic.ttf"); font-weight: 100 900; }
@font-face { font-family: "AmiriX"; src: url("FONTDIR/Amiri-Regular.ttf"); font-weight: 400; }
@font-face { font-family: "AmiriX"; src: url("FONTDIR/Amiri-Bold.ttf"); font-weight: 700; }

@page {
  size: A4;
  margin: 16mm 15mm 18mm 15mm;
  @bottom-right {
    content: "FOOTER";
    font-family: "KufiX"; font-size: 7pt; color: #8a93a3; padding-top: 3mm;
  }
  /* The page number is stamped after pagination, in `number_pages`. A running
     CSS counter lost its place when the questions block added a page and the
     last page printed «٠»: a page numbered zero is worse than no number, and a
     counter cannot be argued with. */
}
@page cover { margin: 0 }
/* A named page applies to the whole fragmented box, so content that spills past a
   full-height cover lands on a page that inherits the cover's zero margins — which
   is why the questions section ran off the right edge with no margin at all. The
   chapter names its own page, so everything after the cover gets the normal ones. */
@page main { size: A4; margin: 16mm 15mm 18mm 15mm; }
.chapter, .map-page { page: main; }
/* A one-chapter booklet starts on page 1 instead of sitting on a cover with a
   band of air in it. Only the first page has no margin (so the navy band still
   reaches the edge); everything that follows it uses the normal margins. */
@page :first { margin: 0 }

html, body { margin: 0; padding: 0; }
ol, ul { list-style-type: arabic-indic; }
body {
  font-family: "AmiriX", serif; color: #1b1f24; font-size: 10.2pt;
  line-height: 1.62; direction: rtl;
  -webkit-print-color-adjust: exact; print-color-adjust: exact;
}
h1, h2, h3, .cairo { font-family: "KufiX", sans-serif; }
.small-en { font-family: "KufiX", sans-serif; font-size: 7.4pt; color: #8a93a3; }
.badge {
  font-family: "KufiX"; font-size: 6.9pt; font-weight: 600; color: #e8730c;
  border: .4pt solid #e8730c; border-radius: 2mm; padding: .2mm 1.4mm;
  white-space: nowrap; background: #fff;
}

/* ---------- cover + index ---------- */
.cover { page: cover; position: relative; height: 296mm; width: 210mm; display: flex; flex-direction: column; overflow: hidden; break-after: page; }
.cover-band { background: #12233f; color: #fff; padding: 15mm 18mm 10mm; position: relative; }
.cover-band .rule { position: absolute; top: 0; right: 0; left: 0; height: 2.6mm; background: #e8730c; }
.cover-label { font-family: "KufiX"; font-size: 9pt; font-weight: 600; color: #f2a768; }
.cover-title { font-family: "KufiX"; font-weight: 900; font-size: 42pt; line-height: 1.1; margin: 3mm 0 1mm; }
.cover-en { font-family: "KufiX"; font-weight: 400; font-size: 13pt; color: #f2b27e; }
.cover-chips { display: flex; gap: 3.4mm; margin-top: 6.5mm; }
.chip {
  border: .5pt solid rgba(255,255,255,.35); border-radius: 2mm; padding: 1.6mm 3mm;
  font-family: "KufiX"; font-size: 8pt; color: #dfe5ee;
}
.chip b { color: #fff; font-weight: 700; }
.cover-body { flex: 1; padding: 6.5mm 18mm 0; display: flex; flex-direction: column; justify-content: center; }
.sec-head { display: flex; align-items: baseline; gap: 3mm; border-bottom: 1.2pt solid #12233f; padding-bottom: 1.6mm; margin-bottom: 3.5mm; }
.sec-head .ar::before { content: ""; display: inline-block; width: 3.4mm; height: 3.4mm; background: #e8730c; margin-left: 2.8mm; vertical-align: middle; }
.sec-head .ar { font-family: "KufiX"; font-weight: 800; font-size: 13.5pt; color: #12233f; }
.sec-head .en { font-family: "KufiX"; font-size: 8pt; color: #8a93a3; letter-spacing: .4px; }
.sec-head .fill { flex: 1; }
.idx { width: 100%; border-collapse: collapse; table-layout: fixed; }
.idx tr { border-bottom: .4pt dotted #c9cfda; }
.idx td { padding: .95mm 0; vertical-align: middle; }
.idx .n span {
  display: inline-block; font-family: "KufiX"; font-weight: 800; font-size: 8.2pt; color: #fff;
  background: #12233f; width: 6.6mm; height: 5.8mm; line-height: 5.8mm; text-align: center;
  border-radius: 1.2mm;
}
.idx .t { font-family: "KufiX"; font-weight: 700; font-size: 9.6pt; color: #12233f; }
.idx .te { font-family: "KufiX"; font-size: 7.2pt; color: #8a93a3; padding-right: 3mm; text-align: right; }
.idx .p { font-family: "KufiX"; font-weight: 800; font-size: 9.6pt; color: #e8730c; text-align: left; width: 12mm; }
.src { margin-top: 0; border: .5pt solid #dde2ea; border-radius: 1.6mm; padding: 3mm 4mm; margin-bottom: 3mm; }
.src-h { font-family: "KufiX"; font-weight: 800; font-size: 9.4pt; color: #12233f; margin-bottom: 1mm; }
.src-b { font-size: 8.8pt; line-height: 1.5; color: #3a4250; }
.callout { margin-top: 4mm; background: #eefaf7; border-right: 1.4mm solid #0f766e; border-radius: 1.6mm; padding: 3mm 4mm; }
.callout-h { font-family: "KufiX"; font-weight: 800; font-size: 9.4pt; color: #0f766e; margin-bottom: 1.2mm; }
.callout ul { margin: 0; padding-right: 4.5mm; }
.callout li { font-size: 9pt; line-height: 1.55; color: #12233f; margin-bottom: .6mm; }
.howto { position: static; margin: 6mm 0 0; background: #fdf1e6; border-right: 1.4mm solid #e8730c; padding: 3.2mm 4.5mm; }
.howto h3 { margin: 0 0 2mm; font-size: 10.5pt; color: #12233f; font-weight: 800; }
.howto ul { margin: 0; padding-right: 4.5mm; }
.howto li { font-size: 8.6pt; line-height: 1.5; margin-bottom: .7mm; }
.cover-foot { background: #12233f; color: #fff; padding: 2.8mm 18mm; display: flex; justify-content: space-between; font-family: "KufiX"; font-size: 7.6pt; }
.cover-foot .o { color: #f2a768; }

/* ---------- written chapter: intro, sections, examples ---------- */
.lead {
  background: #f3f5f9; border-right: 1.6mm solid #12233f; padding: 3.4mm 4mm;
  font-size: 10.4pt; line-height: 1.7; margin-top: 4mm; break-inside: avoid;
}
.lead b { color: #12233f; }
/* The cover's intro block takes the band between the index and the how-to.
   His rule for these booklets is no empty space, and a first page that is two
   thirds air reads as unfinished — and it is the one page he judges. */
.cover-body .lead {
  flex: 0 0 auto; display: block;
}
.section { margin-top: 5mm; break-inside: auto; }
.sec-h {
  display: flex; align-items: baseline; gap: 2.4mm; margin-bottom: 2.2mm;
  break-after: avoid; break-inside: avoid;
}
.sec-h .t::before { content: ""; display: inline-block; width: 2.6mm; height: 2.6mm; background: #e8730c; border-radius: .6mm; margin-left: 2.2mm; vertical-align: middle; }
.sec-h .t { font-family: "KufiX"; font-weight: 800; font-size: 10.8pt; color: #12233f; }
.sec-h .line { flex: 1; border-bottom: .4pt dotted #c9cfda; }
.explain p { margin: 0 0 2mm; font-size: 10pt; line-height: 1.65; text-align: justify; }
.example {
  border: .5pt solid #cdd5e2; border-right: 1.4mm solid #e8730c; border-radius: 1.4mm;
  background: #fffdfa; padding: 2.6mm 3mm; margin: 2mm 0 2.4mm; break-inside: avoid;
}
.example .ttl { font-family: "KufiX"; font-weight: 800; font-size: 9pt; color: #e8730c; margin-bottom: 1.2mm; }
.example .pr { font-size: 9.4pt; line-height: 1.55; }
.example ol { margin: 1.2mm 0; padding-right: 5mm; }
.example li { font-size: 9.2pt; line-height: 1.5; }
.example .res { font-size: 9.4pt; font-weight: 700; color: #12233f; }
table.mcq2 { width: 100%; border-collapse: collapse; margin: 1mm 0 0; }
table.mcq2 td { width: 50%; font-size: 9pt; line-height: 1.5; padding: 0 0 .6mm; vertical-align: top; }
table.mcq2 td.right { color: #12233f; font-weight: 700; }

/* ---------- end map ---------- */
table.map { width: 100%; border-collapse: collapse; font-size: 9.4pt; }
table.map tr { break-inside: avoid; }
table.map th { background: #12233f; color: #fff; font-family: "KufiX"; font-weight: 700; font-size: 8.4pt; padding: 1.9mm 2.2mm; text-align: right; }
table.map td { padding: 2.15mm 2.4mm; border-bottom: .4pt solid #dde2ea; }
table.map tr:nth-child(even) td { background: #f3f5f9; }
table.map .mn span { display: inline-block; font-family: "KufiX"; font-weight: 800; font-size: 8pt; color: #fff; background: #12233f; width: 6mm; height: 5.4mm; line-height: 5.4mm; text-align: center; border-radius: 1.1mm; }
table.map .mt { font-family: "KufiX"; font-weight: 700; color: #12233f; }
.legend { display: flex; gap: 5mm; margin-top: 5mm; flex-wrap: wrap; break-inside: avoid; }
.legend .lg { flex: 1; font-size: 8.8pt; color: #3a4250; line-height: 1.5; }
.map-note { margin-top: 4mm; font-size: 8.6pt; color: #3a4250; background: #fdf1e6; border-right: 1.2mm solid #e8730c; padding: 2.6mm 3.4mm; }

/* ---------- chapters ---------- */
.chapter { margin-bottom: 7mm; }
.ch-head {
  background: #12233f; color: #fff; border-radius: 2.2mm; padding: 3.4mm 4mm;
  display: flex; align-items: center; gap: 4mm; break-after: avoid;
}
.ch-num {
  font-family: "KufiX"; font-weight: 900; font-size: 15pt; color: #fff; background: #e8730c;
  width: 11mm; height: 11mm; border-radius: 1.8mm; display: flex; align-items: center; justify-content: center;
}
.ch-t { flex: 1; }
.ch-t .ar { font-family: "KufiX"; font-weight: 800; font-size: 14pt; line-height: 1.25; }
.ch-t .en { font-family: "KufiX"; font-size: 7.6pt; color: #9fb0c9; letter-spacing: .3px; }
.ch-range { font-family: "KufiX"; font-size: 7.6pt; color: #dfe5ee; border: .5pt solid rgba(255,255,255,.3); border-radius: 1.6mm; padding: 1.2mm 2.4mm; }

.block { margin-top: 5mm; }
.block-head { display: flex; align-items: baseline; gap: 2.6mm; margin-bottom: 2.6mm; break-after: avoid; break-inside: avoid; }
.block-head .bar { width: 1.2mm; height: 4.6mm; background: #e8730c; }
.block-head .ar { font-family: "KufiX"; font-weight: 800; font-size: 11.4pt; color: #12233f; }
.block-head .en { font-family: "KufiX"; font-size: 7.4pt; color: #8a93a3; letter-spacing: .3px; }
.block-head .line { flex: 1; border-bottom: .4pt solid #dde2ea; }

.points { margin: 0; padding: 0; list-style: none; }
/* A flex row, not an absolutely positioned badge. Measured on a real chapter: the
   line started 5.6pt left of the content box and its badge another 5pt beyond
   that, because the badge was taken out of the flow at `right: 0` and the line
   was left to fend for itself. Nothing inside a flex row can leave it, and the
   logical start edge means the same rule works when anything renders LTR. */
.points li {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: 1.4mm;
  padding-inline-start: 6mm; margin-bottom: 2.2mm; font-size: 10pt; line-height: 1.6;
  break-inside: avoid;
}
.points li .mk {
  flex: 0 0 4.4mm; height: 4.4mm; background: #12233f;
  color: #fff; font-family: "KufiX"; font-weight: 700; font-size: 6.8pt; border-radius: 1mm;
  display: flex; align-items: center; justify-content: center;
  align-self: flex-start; margin-top: .6mm;
}
.points li .badge { margin-inline-start: .8mm; }

table.cols2 { width: 100%; max-width: 100%; border-collapse: collapse; table-layout: fixed; }
/* A fixed-layout table whose cells hold long Arabic runs expands past the page
   box unless the content is told it may wrap: the questions section ran off the
   right edge and clipped mid-sentence. */
table.cols2 td, table.cols2 td * { overflow-wrap: anywhere; word-break: break-word; }
table.mcq2 { max-width: 100%; }
/* border-box, because the gutter below is padding inside a 50% cell: with the
   default content-box the padding is ADDED to the 50%, the row becomes 100%+4mm,
   and the table hangs 11.3pt into the left margin. Measured on page 5 of a real
   chapter: two 255pt cards starting at x=31.2 against a 42.5 content edge, which
   is exactly 4mm. */
table.cols2 > tbody > tr > td { width: 50%; vertical-align: top; padding: 0; box-sizing: border-box; }
/* the gutter is padding inside the cell, not spacing between them: spacing adds to
   the 100% width in a fixed layout and pushes the right column past the page edge */
table.cols2 > tbody > tr > td:first-child { padding-inline-start: 4mm; }
.pane { break-inside: avoid; }
/* a pane of questions can be taller than the page: letting it break keeps the
   answers inside the bottom margin instead of printing them over the footer */
/* The questions flow in two columns rather than sitting in a fixed table. A table
   taller than the page cannot be fragmented by the print engine, so the answers
   printed 32 pt into the footer zone; a column flow fragments cleanly. */
.lead-stats { font-family: "KufiX"; font-size: 7.4pt; color: #8a93a3; margin-top: 4mm; }
.cover-what { list-style: none; margin: 3mm 0 0; padding: 0; }
.cover-what li { font-size: 9.4pt; line-height: 1.9; color: #12233f; border-bottom: .3pt dashed #dfe5ee; }
.cover-what li .p { font-family: "KufiX"; font-weight: 800; color: #e8730c; margin-left: 3mm; font-size: 8.4pt; }

.qpage { display: flex; gap: 6mm; break-after: auto; }
.qpage .qcol { flex: 1; min-width: 0; }
.qa-flow { column-count: 2; column-gap: 6mm; }
.qa-flow .item { break-inside: avoid; }
.def {
  border: .5pt solid #cdd5e2; border-top: 1.1mm solid #12233f; border-radius: 1.6mm;
  padding: 2.6mm 3mm; break-inside: avoid; background: #fff; margin: 0 0 3mm;
}
.def .term { font-family: "KufiX"; font-weight: 800; font-size: 9.6pt; color: #12233f; margin-bottom: .8mm; }
.def .body { font-size: 9.2pt; line-height: 1.55; }
.def .foot { display: flex; justify-content: space-between; align-items: center; margin-top: 1.6mm; }

table.cmp { width: 100%; border-collapse: collapse; font-size: 9.2pt; break-inside: avoid; }
table.cmp th {
  background: #12233f; color: #fff; font-family: "KufiX"; font-weight: 700; font-size: 8.6pt;
  padding: 1.8mm 2.2mm; text-align: right; border-left: .4pt solid rgba(255,255,255,.18);
}
table.cmp td { padding: 1.5mm 2.2mm; border-bottom: .4pt solid #dde2ea; border-left: .4pt solid #eceff4; }
table.cmp tr:nth-child(even) td { background: #f3f5f9; }
table.cmp tr:last-child td { border-bottom: .8pt solid #12233f; }
.cmp-foot { display: flex; justify-content: space-between; margin-top: 1.4mm; font-size: 7.4pt; color: #8a93a3; font-family: "KufiX"; }

.qa .item { break-inside: avoid; margin-bottom: 3.2mm; }
.qa .q { font-family: "KufiX"; font-weight: 700; font-size: 9pt; color: #12233f; margin-bottom: 1mm; }
.qa .q .num { color: #e8730c; }
.qa .a { font-size: 9pt; line-height: 1.5; background: #fdf1e6; border-right: .9mm solid #e8730c; padding: 1.8mm 2.4mm; }
.qa .a .badge { margin-right: 1.4mm; background: #fff; }
"""


_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")


def is_arabic_line(text: str) -> bool:
    """Whether a line belongs in an Arabic booklet.

    The student's rule is Arabic only, with English allowed on main and sub
    headings and nowhere else. A body line that is mostly Latin words came from a
    source the writer should not have quoted, and a student who hits five English
    sentences stops reading.
    """
    body = str(text or "")
    latin = len(_LATIN_WORD.findall(body))
    arabic = len(re.findall(r"[\u0621-\u064A]+", body))
    return arabic >= latin


def _cover_has_lead(ch: dict) -> bool:
    """Whether the cover already prints this chapter's intro.

    The cover prints it when the booklet is a single chapter and the chapter has
    one; the body then leaves it out. One paragraph, one place.
    """
    return bool((ch.get("intro") or "").strip())


def _one_of_each_point(points: list[dict]) -> list[dict]:
    """The same point stated twice, once.

    Two points collapse when one is the other said again: either their normalised
    forms share their first sixty characters, or one is a prefix of the other -
    which is the common shape, because a writer that says a thing twice usually
    says it more completely the second time and the shorter one is the fragment.
    The longer text is kept, and the survivor stays where it first appeared so the
    chapter still reads in the order it was written.

    The key is `arabic.normalize`, the same one `build_questions` uses, so the two
    agree about what "the same point" is.
    """
    from . import arabic

    kept: list[tuple[str, dict]] = []
    for point in points:
        text = str(point.get("text") or "").strip()
        if not text:
            continue
        norm = arabic.normalize(text)
        for i, (other_norm, other) in enumerate(kept):
            same = norm[:60] == other_norm[:60] or norm.startswith(other_norm) or other_norm.startswith(norm)
            if not same:
                continue
            if len(text) > len(str(other.get("text") or "")):
                kept[i] = (norm, point)
            break
        else:
            kept.append((norm, point))
    return [point for _, point in kept]


def _range_of(ch: dict) -> tuple:
    """The chapter's own pages, from its sections when it has them.

    The record was carrying the document's range, so a chapter of a 148-page book
    claimed «ص ١ – ١٤٨» while its own contents page listed sections at 8, 10, 12,
    20, 21, 23. Every citation in the booklet would point at the whole book.
    """
    pages = [s.get("page") for s in (ch.get("sections") or []) if isinstance(s, dict) and s.get("page")]
    cited = [
        item.get("page")
        for key in ("points", "definitions", "questions")
        for item in (ch.get(key) or [])
        if isinstance(item, dict) and item.get("page")
    ]
    # The span the book gives the chapter wins. The pages its sections cite are
    # what it explains, not what it covers: chapter 3 of the statistics book is
    # 52-87, and the sections inside it open on 54 because 52-53 are the unit's
    # opener. Printing the cited range made the cover claim «ص ٥٤ – ٨١» over a
    # chapter the book calls 52-87, and the contents table beside it already
    # carries each section's own page, so nothing is lost.
    start = ch.get("page_start") or (min(pages) if pages else "")
    end = ch.get("page_end") or (
        max([p for p in pages + cited if isinstance(p, int)] or [0]) or ""
    )
    return start, end


_MARKUP = re.compile(r"[\\$]")


def plain(text) -> str:
    """Drop any sentence carrying markup, instead of printing it literally.

    A line a student cannot read is worse than a missing line. The writer is told
    not to emit markup; this is the backstop for the run where it does anyway.
    """
    value = "" if text is None else str(text)
    if not _MARKUP.search(value):
        return value
    sentences = re.split(r"(?<=[.!؟:؛])\s+", value)
    return " ".join(s for s in sentences if not _MARKUP.search(s)).strip()


_AR_LETTER = re.compile(r"[\u0621-\u064A\u0660-\u0669]")
_LATIN_TOKEN = re.compile(r"[A-Za-z0-9]")


def _isolate_latin(escaped: str) -> str:
    """Wrap every Latin run in `<bdi dir="ltr">`, wherever it arrived from.

    A model name, an English term or a formula inside an Arabic paragraph is
    placed by the renderer's own bidi unless it is told otherwise, and the runs it
    gets wrong are the ones nobody predicted. So the rule is about what the text
    is and not about which field it came from: a whitespace-separated token with no
    Arabic letter and at least one Latin letter or digit is Latin, and a run of
    those tokens is one isolate. A field nobody thought of takes care of itself.
    """
    parts = re.split(r"(\s+)", escaped)
    out: list[str] = []
    run: list[str] = []

    def flush() -> None:
        if not run:
            return
        joined = "".join(run)
        # the sentence's own space and full stop belong to the Arabic sentence, not
        # to the Latin run inside it
        tail = ""
        while joined and (joined[-1].isspace() or joined[-1] in ".,;:!?"):
            tail = joined[-1] + tail
            joined = joined[:-1]
        out.append(f'<bdi dir="ltr">{joined}</bdi>{tail}' if joined else f"{tail}")
        run.clear()

    for part in parts:
        if not part:
            continue
        if part.isspace():
            # a run keeps its spaces: "Pearson correlation" is one isolate, not two
            if run:
                run.append(part)
            else:
                out.append(part)
            continue
        if not _AR_LETTER.search(part) and _LATIN_TOKEN.search(part):
            run.append(part)
        else:
            flush()
            out.append(part)
    flush()
    return "".join(out)


def _esc_text(text: str) -> str:
    """Escape only: for the places a `<bdi>` tag would be text, like `<title>`."""
    return html_mod.escape(arabic_digits(plain(text)))


def _esc(text: str) -> str:
    return _isolate_latin(_esc_text(text))


def _cover(model) -> str:
    """Cover and contents.

    A booklet of one chapter is the default shape, so its first page is that
    chapter's own contents with the book's page numbers - not a book index with
    a single entry, which reads as a booklet that failed to build.
    """
    scope = model.get("scope") or "book"
    chapters = model["chapters"]
    single = scope == "chapter" and len(chapters) == 1

    if single:
        ch = chapters[0]
        title = ch.get("title_ar") or model["title_ar"]
        book = (model.get("source") or {}).get("title_ar") or model["title_ar"]
        under = f'<div class="cover-en">من كتاب: {_esc(book)}</div>'
        label = "مذكرة فصل · CHAPTER BOOKLET"
        head_ar, head_en = "محتويات الفصل", "IN THIS CHAPTER"
        rows = []
        for i, section in enumerate(ch.get("sections") or [], 1):
            rows.append(
                f"""<tr><td class="n"><span>{arabic_digits(i)}</span></td>
<td class="t">{_esc(section.get('title', ''))}</td>
<td class="te"></td>
<td class="p">{arabic_digits(section.get('page', ''))}</td></tr>"""
            )
        if not rows:
            for i, point in enumerate([p for p in (ch.get("points") or [])
                                       if is_arabic_line(p.get("text"))][:8], 1):
                rows.append(
                    f"""<tr><td class="n"><span>{arabic_digits(i)}</span></td>
<td class="t">{_esc((point.get('text') or '')[:70])}</td>
<td class="te"></td>
<td class="p">{arabic_digits(point.get('page', ''))}</td></tr>"""
                )
        # A labelled chip with nothing after it reads as a bug, not as a design.
        # A reader with no name gets three chips, not a fourth one that says
        # «إعداد:» and then stops.
        chips = [
            *([f"إعداد: <b>{_esc(model['student'])}</b>"] if _name(model) else []),
            f"الفصل: <b>ص {arabic_range(*_range_of(ch))}</b>",
            f"الكتاب: <b>{arabic_digits(model['source']['pages'])} صفحة</b>",
            f"أسئلة: <b>{arabic_digits(len(ch.get('questions') or []))}</b>",
        ]
    else:
        title = model["title_ar"]
        under = (
            f'<div class="cover-en">{_esc(model["title_en"])}</div>' if model.get("title_en") else ""
        )
        label = "مذكرة مراجعة · STUDY BOOKLET"
        head_ar, head_en = "الفهرس", "CONTENTS"
        rows = []
        for ch in chapters:
            rows.append(
                f"""<tr><td class="n"><span>{arabic_digits(ch['n'])}</span></td>
<td class="t">{_esc(ch['title_ar'])}</td>
<td class="te">{_esc(ch.get('title_en', ''))}</td>
<td class="p">{arabic_digits(ch['page_start'])}</td></tr>"""
            )
        totals = model["totals"]
        chips = [
            *([f"إعداد: <b>{_esc(model['student'])}</b>"] if _name(model) else []),
            f"الكتاب: <b>{arabic_digits(model['source']['pages'])} صفحة</b>",
            f"الفصول: <b>{arabic_digits(totals['chapters'])}</b>",
            f"أسئلة: <b>{arabic_digits(totals['questions'])}</b>",
        ]

    chip_html = "".join(f'<div class="chip">{c}</div>' for c in chips)

    if single:
        # A one-chapter booklet has room on its first page for what the chapter
        # is about, so the page explains instead of sitting half empty.
        ch = chapters[0]
        # the whole intro, not the first 45 words: the cover has the room, and a
        # truncated lead left the box mostly empty under a rule about no empty space
        short = (ch.get("intro") or "").strip()
        from .booklet_blocks import arabic_count

        stats = [
            arabic_digits(arabic_count(len(ch.get("sections") or []), ("قسم", "قسمان", "أقسام", "قسمًا"))),
            arabic_digits(arabic_count(len(ch.get("points") or []), ("نقطة", "نقطتان", "نقاط", "نقطة"))),
            arabic_digits(arabic_count(len(ch.get("definitions") or []), ("تعريف", "تعريفان", "تعريفات", "تعريفًا"))),
            arabic_digits(arabic_count(len(ch.get("questions") or []), ("سؤال", "سؤالان", "أسئلة", "سؤالًا"))),
        ]
        if short:
            # the body prints this paragraph at the top of the chapter, so the
            # cover shows only the counts: the same text twice reads as a paste,
            # and an empty box under it reads as a page that failed to fill
            # the intro goes on the cover, once, and the chapter body skips it:
            # the front page is where the room is, and his rule is that no page
            # is left four-fifths white
            context_box = f"""<div class="lead" style="margin-top:5mm">
      <div class="small-en" style="margin-bottom:1.6mm">{" · ".join(stats)}</div>
      <b>الفصل ده عن إيه.</b> {_esc(short)}
    </div>"""
        else:
            context_box = f"""<div class="lead" style="margin-top:5mm">
      <div class="small-en">{" · ".join(stats)}</div>
    </div>"""
    else:
        context_box = f"""<div class="src">
      <div class="src-h">المصدر</div>
      <div class="src-b">كل كلمة في هذه المذكرة مأخوذة من كتاب «{_esc(model['title_ar'])}» ({arabic_digits(model['source']['pages'])} صفحة)، ومكتوب جنب كل نقطة وكل جواب رقم صفحته في الكتاب. المذكرة اختيار وترتيب، مش بديل عن الكتاب.</div>
    </div>"""
    howto_first = (
        "كل قسم: شرح بمصطلحات الكتاب، ومثال محلول، وجدول لو فيه تفريق، وبعده أسئلة القسم."
        if single
        else "كل فصل: شرح بمصطلحات الكتاب، وأمثلة محلولة، وجداول مقارنة، وأسئلة بإجاباتها."
    )
    callout = str(model.get("callout") or "").strip()
    callout_box = ""
    if callout:
        # The student's own words, once, at the top of what they read. This is the
        # only per-student thing in a booklet made once per book: the prose is
        # shared, the note is not.
        items = "".join(
            f"<li>{_esc(_callout_line(line))}</li>"
            for line in callout.splitlines() if line.strip()
        )
        callout_box = f"""<div class="callout">
      <div class="callout-h">ملاحظتك</div>
      <ul>{items}</ul>
    </div>"""
    return f"""
<section class="cover">
  <div class="cover-band">
    <div class="rule"></div>
    <div class="cover-label">{label}</div>
    <div class="cover-title">{_esc(title)}</div>
    {under}
    <div class="cover-chips">{chip_html}</div>
  </div>
  <div class="cover-body">
    <div class="sec-head"><span class="ar">{head_ar}</span><span class="en">{head_en}</span><span class="fill"></span><span class="en">صفحة الكتاب</span></div>
    <table class="idx"><colgroup><col style="width:9mm"><col><col style="width:58mm"><col style="width:14mm"></colgroup>{''.join(rows)}</table>
    {context_box}
    {callout_box}
    <div class="howto">
      <h3>كيف تستخدم المذكرة</h3>
      <ul>
        <li>{howto_first}</li>
        <li>كل نقطة وكل جواب مأخوذ من الكتاب، وجنبه رقم صفحته، ترجع له لما تحتاج التفصيل.</li>
        <li>ابدأ بالأسئلة قبل القراءة، ثم اقرأ الشرح: اللي وقفت عنده هو اللي ترجعه.</li>
      </ul>
    </div>
  </div>
  <div class="cover-foot">{f"<span>{_esc(model['student'])}</span>" if _name(model) else "<span></span>"}<span class="o">مذكرة من الكتاب · لا تُقرأ بدل الكتاب</span></div>
</section>
"""


def _name(model) -> str:
    """The reader's name, or nothing. The cover asks before it prints a label."""
    return str(model.get("student") or "").strip()


def _callout_line(line: str) -> str:
    """One line of the student's note, without the label the box already carries.

    The box is headed «ملاحظتك», so a first line that also opens with «ملاحظتك:»
    reads as a form letter: the same word twice, one above the other.
    """
    text = (line or "").strip()
    for label in ("ملاحظتك:", "ملاحظتك :", "ملاحظتي:", "ملاحظتي :"):
        if text.startswith(label):
            return text[len(label):].strip()
    return text


def _question_pages(items: list[str], per_page: int = 8) -> str:
    """The questions as pages of a sheet, balanced so no page is left a quarter full.

    A column flow ends wherever the content ends, which left four cards on a page
    that was four-fifths white. A printed revision sheet distributes its questions
    across the pages it needs: thirteen questions over two pages is seven and six,
    not eight and five with the rest of the sheet empty.
    """
    if not items:
        return ""
    pages = max(1, -(-len(items) // per_page))
    per = -(-len(items) // pages)
    chunks = [items[i:i + per] for i in range(0, len(items), per)]
    out = []
    for n, chunk in enumerate(chunks):
        split = (len(chunk) + 1) // 2
        right = "".join(chunk[:split])
        left = "".join(chunk[split:])
        style = ' style="break-before: page"' if n else ""
        out.append(
            f'<div class="qpage"{style}><div class="qcol">{right}</div>'
            f'<div class="qcol">{left}</div></div>'
        )
    return "".join(out)


def _column_panes(items: list[str], per_page: int) -> str:
    """Lay items out two columns per page, reading down the right column first.

    A numbered list in Arabic reads down the right column and then down the left,
    so a pane is one table row whose right cell holds the first half of the items
    and whose left cell holds the second half. Pairing 1 beside 2 would put the
    answer to question one next to question two, which is not how anyone works
    through a sheet.

    Panes are also the answer to the stranded page. Each pane is a page's worth of
    items and `break-inside: avoid` keeps it whole, so a block never migrates to
    the previous page and leaves two lines on the next one. Multi-column CSS was
    the other candidate and it is the one thing the two print engines disagree
    about once a block crosses a page: Chrome fragments the columns, WeasyPrint
    collapses to one.
    """
    if not items:
        return ""
    per_page = max(2, per_page)
    panes = [items[i : i + per_page] for i in range(0, len(items), per_page)]
    out = []
    for pane in panes:
        split = (len(pane) + 1) // 2
        # One cell per COLUMN, not one cell per item. A `<td>` per item made a
        # three-item pane a three-cell row of 50% cells - 150% of the content
        # width - and the third definitions card printed past the left margin,
        # clipped. Measured on the rendered page: three 255pt boxes starting at
        # 42.5, 31.2 and -223.9. The items live inside their column's cell now.
        right = "".join(f'<div class="cellitem">{c}</div>' for c in pane[:split])
        left = "".join(f'<div class="cellitem">{c}</div>' for c in pane[split:]) or '<div class="col-empty"></div>'
        out.append(
            f'<div class="pane"><table class="cols2"><tbody><tr>'
            f'<td>{right}</td><td>{left}</td></tr></tbody></table></div>'
        )
    return "".join(out)


def _section(section) -> str:
    """One written section: heading, explanation, worked example, table."""
    paragraphs = "".join(f"<p>{_esc(p)}</p>" for p in (section.get("explanation") or []))
    example = ""
    ex = section.get("example") or None
    if ex:
        steps = "".join(f"<li>{_esc(step)}</li>" for step in (ex.get("steps") or []))
        example = f"""
      <div class="example">
        <div class="ttl">مثال محلول · ص {arabic_digits(ex.get('page', section.get('page', 0)))}</div>
        <div class="pr">{_esc(ex.get('prompt', ''))}</div>
        {f'<ol>{steps}</ol>' if steps else ''}
        <div class="res">النتيجة: {_esc(ex.get('result', ''))}</div>
      </div>"""
    table = ""
    t = section.get("table") or None
    if t and t.get("header") and t.get("rows"):
        head = "".join(f"<th>{_esc(h)}</th>" for h in t["header"])
        rows = "".join(
            "<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row) + "</tr>" for row in t["rows"]
        )
        table = f"""
      <table class="cmp"><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>
      <div class="cmp-foot"><span>{_esc(t.get('caption', 'جدول من الكتاب'))}</span><span>ص {arabic_digits(t.get('page', section.get('page', 0)))}</span></div>"""
    return f"""
  <div class="section">
    <div class="sec-h"><span class="t">{_esc(section.get('title', ''))}</span><span class="line"></span><span class="badge">ص {arabic_digits(section.get('page', 0))}</span></div>
    <div class="explain">{paragraphs}</div>
    {example}
    {table}
  </div>"""


def normalise_chapter(ch: dict) -> dict:
    """One shape for a chapter, before anything reads it.

    The renderer used to guard field by field - `is_arabic_line` on `explain`, on
    `points`, on `definitions` - and per-field guards are why the field nobody
    thought of is the one that prints wrong. This is the single place a chapter
    becomes something the renderer can trust:

    - every key the renderer reads exists, with the empty value of its type;
    - every page number is an int of at least 1, because `arabic_digits("")` is an
      empty badge and a page badge that says nothing is worse than no badge;
    - `page_start` is never after `page_end`;
    - a block with no Arabic in it is dropped, because a heading over nothing is a
      block that failed to fill.

    It returns a new dict and never edits the one it was given: the chapter is the
    store's row, and a renderer that mutates what it is served is a renderer that
    changes the record.
    """
    def page(value, default=1) -> int:
        text = str(value if value is not None else "").strip()
        # a page that arrived as «٥٤» is still page 54: the digits are Arabic-Indic,
        # and int() on them raises rather than converting
        text = "".join(
            str(ord(c) - 0x0660) if "\u0660" <= c <= "\u0669" else c for c in text
        )
        try:
            number = int(text)
        except (TypeError, ValueError):
            return default
        return max(1, number)

    def arabic_or_empty(value) -> str:
        text = str(value or "").strip()
        return text if is_arabic_line(text) else ""

    out = dict(ch)
    # the chapter's own first page, computed before the blocks so a block that
    # arrived without a page is placed inside the chapter rather than on page 1
    _sections_pages = [
        page(s.get("page"), 0) for s in (ch.get("sections") or []) if isinstance(s, dict)
    ]
    _sections_pages = [p for p in _sections_pages if p]
    first = page(ch.get("page_start") or (min(_sections_pages) if _sections_pages else 1))
    out["n"] = page(ch.get("n"))
    out["title_ar"] = str(ch.get("title_ar") or "").strip()
    out["title_en"] = str(ch.get("title_en") or "").strip()
    out["intro"] = arabic_or_empty(ch.get("intro"))

    sections = []
    for section in ch.get("sections") or []:
        if not isinstance(section, dict):
            continue
        paragraphs = [p for p in (section.get("explanation") or []) if is_arabic_line(str(p or ""))]
        title = str(section.get("title") or "").strip()
        if not paragraphs and not is_arabic_line(title):
            continue
        clean = dict(section)
        clean["title"] = title
        clean["page"] = page(section.get("page"))
        clean["explanation"] = paragraphs
        if isinstance(clean.get("example"), dict):
            clean["example"] = {**clean["example"], "page": page(clean["example"].get("page"), clean["page"])}
        sections.append(clean)
    out["sections"] = sections

    out["points"] = [
        {**p, "page": page(p.get("page"), first)}
        for p in (ch.get("points") or [])
        if isinstance(p, dict) and is_arabic_line(str(p.get("text") or ""))
    ]
    out["definitions"] = [
        {**d, "page": page(d.get("page"), first)}
        for d in (ch.get("definitions") or [])
        if isinstance(d, dict) and is_arabic_line(f"{d.get('term') or ''} {d.get('text') or ''}")
    ]
    out["questions"] = [
        {**q, "page": page(q.get("page"), first)}
        for q in (ch.get("questions") or [])
        if isinstance(q, dict) and is_arabic_line(str(q.get("q") or ""))
    ]

    start = first
    end = page(ch.get("page_end") or max([s["page"] for s in sections] or [start]))
    out["page_start"] = start
    out["page_end"] = max(start, end)
    return out


def _chapter(ch) -> str:
    ch = normalise_chapter(ch)
    en_ch = f'<div class="en">{_esc(ch["title_en"])}</div>' if ch.get("title_en") else ""
    parts = [f"""
<section class="chapter">
  <div class="ch-head">
    <div class="ch-num">{arabic_digits(ch['n'])}</div>
    <div class="ch-t"><div class="ar">{_esc(ch['title_ar'])}</div>{en_ch}</div>
    <div class="ch-range">ص {arabic_range(*_range_of(ch))}</div>
  </div>"""]

    if ch.get("intro") and not _cover_has_lead(ch):
        parts.append(f'<div class="lead"><b>الفصل في سطور.</b> {_esc(ch["intro"])}</div>')

    for section in ch.get("sections") or []:
        if not is_arabic_line(section.get("explain") or ""):
            section = dict(section)
            section["explain"] = ""
        parts.append(_section(section))

    if ch.get("points"):
        items = []
        points = _one_of_each_point(
            [p for p in ch["points"] if is_arabic_line(p.get("text"))]
        )
        if not points:
            # every point was English or unreadable: a heading over nothing is a
            # block that failed to fill, which is worse than no block
            ch = {**ch, "points": []}
    if ch.get("points"):
        for i, p in enumerate(points, 1):
            items.append(
                f'<li><span class="mk">{arabic_digits(i)}</span>{_esc(p["text"])} '
                f'<span class="badge">ص {arabic_digits(p["page"])}</span></li>'
            )
        parts.append(f"""
  <div class="block">
    <div class="block-head"><span class="bar"></span><span class="ar">النقاط الأساسية</span><span class="en">KEY POINTS</span><span class="line"></span></div>
    <ul class="points">{''.join(items)}</ul>
  </div>""")

    definitions = [
        d for d in (ch.get("definitions") or [])
        if is_arabic_line(f"{d.get('term') or ''} {d.get('text') or ''}")
    ]
    if definitions:
        boxes = []
        for d in definitions:
            boxes.append(f"""
      <div class="def">
        <div class="term">{_esc(d['term'])}</div>
        <div class="body">{_esc(d['text'])}</div>
        <div class="foot"><span class="small-en">من الكتاب</span><span class="badge">ص {arabic_digits(d['page'])}</span></div>
      </div>""")
        single = " single" if len(definitions) == 1 else ""
        parts.append(f"""
  <div class="block">
    <div class="block-head"><span class="bar"></span><span class="ar">تعريفات</span><span class="en">DEFINITIONS</span><span class="line"></span></div>
    {_column_panes(boxes, 6)}
  </div>""")

    if ch.get("table"):
        t = ch["table"]
        head = "".join(f"<th>{_esc(h)}</th>" for h in t["header"])
        rows = "".join("<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row) + "</tr>" for row in t["rows"])
        parts.append(f"""
  <div class="block">
    <div class="block-head"><span class="bar"></span><span class="ar">مقارنة</span><span class="en">COMPARISON</span><span class="line"></span></div>
    <table class="cmp"><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>
    <div class="cmp-foot"><span>الجدول كما ورد في الكتاب</span><span>ص {arabic_digits(t['page'])}</span></div>
  </div>""")

    if ch.get("questions"):
        items = []
        for i, q in enumerate(ch["questions"], 1):
            options = ""
            if q.get("kind") == "mcq" and q.get("options"):
                cells = []
                for j, opt in enumerate(q["options"]):
                    cls = ' class="right"' if q.get("answer_index") == j else ""
                    cells.append(f'<td{cls}>{arabic_digits(j + 1)}. {_esc(opt)}</td>')
                rows = [cells[i:i + 2] for i in range(0, len(cells), 2)]
                body = "".join("<tr>" + "".join(r) + ("<td></td>" if len(r) == 1 else "") + "</tr>" for r in rows)
                options = f'<table class="mcq2"><tbody>{body}</tbody></table>'
            items.append(f"""
      <div class="item">
        <div class="q"><span class="num">{arabic_digits(i)}.</span> {_esc(q['q'])}</div>
        {options}
        <div class="a">{_esc(q['a'])} <span class="badge">ص {arabic_digits(q['page'])}</span></div>
      </div>""")
        parts.append(f"""
  <div class="block">
    <div class="block-head"><span class="bar"></span><span class="ar">أسئلة</span><span class="en">QUESTIONS</span><span class="line"></span></div>
    <div class="qa qa-flow">{_question_pages(items, per_page=8)}</div>
  </div>""")

    parts.append("</section>")
    return "".join(parts)


def _map_page(model) -> str:
    rows = "".join(
        f"""<tr><td class="mn"><span>{arabic_digits(ch['n'])}</span></td>
<td class="mt">{_esc(ch['title_ar'])}</td>
<td>{arabic_range(ch['page_start'], ch['page_end'])}</td>
<td>{arabic_digits(len(ch.get('points') or []))}</td>
<td>{arabic_digits(len(ch.get('questions') or []))}</td>
<td>{arabic_digits(len(ch.get('definitions') or []))}</td></tr>"""
        for ch in model["chapters"]
    )
    t = model["totals"]
    return f"""
<section class="chapter endpage" style="break-before: page">
  <div class="ch-head">
    <div class="ch-num">{arabic_digits(t['chapters'])}</div>
    <div class="ch-t"><div class="ar">خريطة المذكرة</div><div class="en">THE BOOKLET AT A GLANCE</div></div>
    <div class="ch-range">{arabic_digits(model['source']['pages'])} صفحة في الكتاب</div>
  </div>
  <div class="block">
    <div class="block-head"><span class="bar"></span><span class="ar">أين تجد ماذا</span><span class="en">WHERE TO FIND WHAT</span><span class="line"></span></div>
    <table class="map">
      <thead><tr><th>الفصل</th><th>العنوان</th><th>صفحات الكتاب</th><th>نقاط</th><th>أسئلة</th><th>تعريفات</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
    <div class="src" style="margin-top:6mm">
      <div class="src-h">من أين جاءت المذكرة</div>
      <div class="src-b">الكتاب: «{_esc(model['title_ar'])}» ({arabic_digits(model['source']['pages'])} صفحة، {arabic_digits(t['chapters'])} فصلًا). كل نقطة وكل تعريف وكل جواب مأخوذ بنصّه من الكتاب، ومكتوب جنبه رقم صفحته؛ والجداول منقولة من الكتاب كما هي. المذكرة اختيار وترتيب ومراجعة، مش بديل عن قراءة الفصل.</div>
    </div>
    <div class="map-note">المجموع: {arabic_digits(t['points'])} نقطة، {arabic_digits(t['questions'])} سؤالًا، {arabic_digits(t['definitions'])} تعريفًا، و{arabic_digits(t['tables'])} جداول مقارنة. كلها من الكتاب، وكل واحدة برقم صفحتها: «ص ٣» معناها صفحة ٣ في الكتاب الأصلي.</div>
  </div>
</section>"""


def cover_html(model, *, gap: float = 0.0) -> str:
    """The cover page alone, as its own document.

    The cover is the one page that belongs to the reader: their name, their
    chapter's contents. It was being produced by rendering the whole booklet and
    keeping page one, which meant every request paid for every page - five
    rendered, four thrown away, and the page-balancing loop run over pages nobody
    was going to see. On the instance this ships on that was a minute per reader.

    Same head, same stylesheet, same fonts, one page of markup: the cover is the
    first page of the full document, so it has to be built from the same pieces,
    not from a second copy of them.
    """
    return _document(model, _cover(model), gap=gap)


def html(model, *, gap: float = 0.0, qa_scale: float = 1.0) -> str:
    # The footer belongs to whoever is reading. It used to print one person's name
    # and one subject on every page, which put a stranger's name in every student's
    # booklet and named the wrong subject on the wrong book.
    student = str(model.get("student") or "").strip()
    subject = str(model.get("subject_ar") or model.get("title_ar") or "").strip()
    footer = " · ".join(part for part in (student, subject) if part)
    css = CSS.replace("FONTDIR", FONT_DIR).replace("FOOTER", footer)
    if qa_scale != 1.0:
        # the question cards grow to fill the page they land on, so a sheet of
        # thirteen does not end a third of the way down the paper
        css += (
            f"<style>.qa .q{{font-size:{9 * qa_scale:.2f}pt}}"
            f".qa .a{{font-size:{9 * qa_scale:.2f}pt;line-height:{1.5 * qa_scale:.2f}}}"
            f".qa .item{{margin-bottom:{3.2 * qa_scale:.2f}mm}}</style>"
        )
    # The map page is a book-wide summary; a one-chapter booklet has nothing to
    # summarise and must not look like a book that failed to build.
    tail = _map_page(model) if (model.get("scope") or "book") != "chapter" else ""
    body = _cover(model) + "".join(_chapter(ch) for ch in model["chapters"]) + tail
    return _document(model, body, gap=gap, qa_scale=qa_scale, footer=footer, css=css)


def _document(model, body: str, *, gap: float = 0.0, qa_scale: float = 1.0,
              footer: str | None = None, css: str | None = None) -> str:
    """The head and the stylesheet, so a cover and a booklet cannot drift apart."""
    if css is None:
        student = str(model.get("student") or "").strip()
        subject = str(model.get("subject_ar") or model.get("title_ar") or "").strip()
        footer = " · ".join(part for part in (student, subject) if part)
        css = CSS.replace("FONTDIR", FONT_DIR).replace("FOOTER", footer)
        if qa_scale != 1.0:
            css += (
                f"<style>.qa .q{{font-size:{9 * qa_scale:.2f}pt}}"
                f".qa .a{{font-size:{9 * qa_scale:.2f}pt;line-height:{1.5 * qa_scale:.2f}}}"
                f".qa .item{{margin-bottom:{3.2 * qa_scale:.2f}mm}}</style>"
            )
    return f"""<!doctype html>
<html dir="rtl" lang="ar"><head><meta charset="utf-8">
<style>.block,.section,.pane{{padding-top:{gap}mm}}</style>
<title>{_esc_text(model['title_ar'])}</title>
<style>{css}</style></head>
<body>{body}</body></html>"""


def find_chrome() -> str:
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    raise RuntimeError("no Chrome/Chromium binary found to print the PDF")


def fill_last_page(pdf_path: str) -> float:
    """How far down its last page the text reaches, 0 to 1.

    Measured from the glyph boxes, not guessed: a page whose text stops a third of
    the way down is a page a student reads as unfinished.
    """
    try:
        out = subprocess.run(["pdftotext", "-bbox", pdf_path, "-"],
                             capture_output=True, text=True, timeout=60).stdout
    except Exception:  # noqa: BLE001
        return 1.0
    pages, ys = 0, []
    for line in out.splitlines():
        if "<page " in line:
            pages += 1
            ys = []
        m = re.search(r'yMax="([\d.]+)"', line)
        if m:
            ys.append(float(m.group(1)))
    if not ys:
        return 1.0
    # the footer sits at the bottom of every page; ignore anything past the margin
    body = [y for y in ys if y < 800]
    return min(1.0, (max(body) if body else 0) / 796.0)


def to_pdf_filled(model, out_pdf: str) -> float:
    """Render, measure the last page, and grow the question cards once if it is thin.

    One retry, not a loop: the point is that the sheet fills the paper, not that a
    particular scale is found.
    """
    to_pdf(html(model), out_pdf)
    if fill_last_page(out_pdf) < 0.75:
        to_pdf(html(model, qa_scale=1.25), out_pdf)
    return 0.0


def to_pdf(html_text: str, out_pdf: str, *, timeout: int = 180) -> float:
    """Print the HTML to PDF. Returns the seconds the browser spent on it."""
    import time

    with tempfile.TemporaryDirectory() as tmp:
        page = os.path.join(tmp, "booklet.html")
        with open(page, "w", encoding="utf-8") as fh:
            fh.write(html_text)
        started = time.time()
        proc = subprocess.run(
            [
                find_chrome(),
                "--headless",
                "--disable-gpu",
                "--no-sandbox",
                "--no-pdf-header-footer",
                "--font-render-hinting=none",
                f"--print-to-pdf={out_pdf}",
                f"file://{page}",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        elapsed = time.time() - started
        if proc.returncode != 0 or not os.path.exists(out_pdf):
            raise RuntimeError(f"chrome failed ({proc.returncode}): {proc.stderr[-800:]}")
    return elapsed


def to_pdf_weasy(html_text: str, out_pdf: str) -> float:
    """Print the HTML with WeasyPrint. Returns the seconds it took.

    WeasyPrint is the renderer the deploy can afford: it holds a whole booklet in
    tens of megabytes where a browser holds it in a gigabyte and a half. It is
    imported lazily so an image without it fails at the first booklet, with a
    sentence that says so, instead of failing to start the API.
    """
    import time

    try:
        import weasyprint
    except ImportError as exc:  # pragma: no cover - deployment shape
        raise RuntimeError("weasyprint is not installed in this image") from exc
    started = time.time()
    weasyprint.HTML(string=html_text, base_url=os.path.dirname(os.path.abspath(__file__))).write_pdf(out_pdf)
    return time.time() - started


def engine() -> str:
    """Which renderer to use. Configuration, so a rollback is not a deploy."""
    name = (os.environ.get("FINAL_BOOKLET_ENGINE") or "weasyprint").strip().lower()
    return name if name in ("weasyprint", "chrome") else "weasyprint"


def measure_fill(pdf_path: str) -> list[int]:
    """How much of the text area each page uses, in percent.

    A page that comes back at fifteen percent is a page a student turns over and
    finds nearly empty, which is the judgement that got the first booklet
    rejected. This is the number the balancer works on.
    """
    try:
        import pymupdf as fitz
    except ImportError:  # pragma: no cover
        import fitz  # type: ignore
    doc = fitz.open(pdf_path)
    fills: list[int] = []
    for page in doc:
        height = page.rect.height
        top, bottom = 45.0, height - 52.0
        ys = [b[3] for b in page.get_text("blocks") if top < b[1] < bottom and b[3] < bottom]
        low = max(ys) if ys else top
        fills.append(round(100 * (low - top) / (bottom - top)))
    return fills


# ---- the page bounds gate -------------------------------------------------
# The admission gate in the booklet store checks the chapter: topics taught,
# questions, no fragments. It cannot see the page, and every visual defect found
# by reading a rendered booklet tonight was invisible to it - a definitions card
# clipped off the left margin, a table past the right edge, a heading sitting
# over nothing. Those are the defects that get cached and served to every student
# of a book, so the renderer answers for them itself.

MM = 72.0 / 25.4  # points per millimetre

# The content box, from the stylesheet above: `@page main { margin: 16mm 15mm
# 18mm 15mm }` - top, right, bottom, left. One source, read here so a change to
# the margins cannot leave the gate measuring the old ones.
MARGIN_TOP_MM, MARGIN_RIGHT_MM, MARGIN_BOTTOM_MM, MARGIN_LEFT_MM = 16.0, 15.0, 18.0, 15.0

# A glyph box may hang this far past its line box without being a defect: Arabic
# descenders and kashida tails do, and justified text pushes the last glyph of a
# line a hair into the margin. Measured on a real chapter: 2.4pt of overhang on
# two pages that read perfectly, refused at a 2.0pt tolerance. A gate that cries
# wolf gets switched off, so the tolerance is wide enough for a glyph and narrow
# enough that a card hanging 11pt into the margin is still a defect.
BOUNDS_TOLERANCE_PT = 4.0


def render_verdict(violations: list[dict]) -> dict:
    """The render half of the admission decision, in the shape `admit` reads.

    `{"ok": bool, "problems": [...]}` where each problem names the box and the
    page: at three in the morning the string is what a person reads, so it says
    «صفحة 4: تعريفات خارج الهامش (left)» and not «render failed».
    """
    problems = []
    for v in violations:
        problems.append(
            "صفحة {}: {} خارج الهامش ({}) {}".format(
                v.get("page", "?"), v.get("box", "box"), v.get("side", "?"), v.get("rect", "")
            )
            + (f" — {v['text']}" if v.get("text") else "")
        )
    return {"ok": not violations, "problems": problems}


class LayoutOutOfBounds(RuntimeError):
    """A rendered page has content outside its content box.

    Carries `violations`, each one a dict with the page, the box and which side
    of the margin it broke, so the failure names the page instead of saying the
    booklet "looks wrong".
    """

    def __init__(self, violations: list[dict]):
        self.violations = violations
        self.verdict = render_verdict(violations)
        first = violations[0] if violations else {}
        super().__init__(
            "صفحة {} فيها محتوى خارج الهامش ({})".format(
                first.get("page", "?"), first.get("detail") or first.get("side", "")
            )
        )


def content_box(page_index: int, width: float, height: float) -> tuple[float, float, float, float]:
    """The rectangle content is allowed to occupy on this page, in points.

    The first page of a one-chapter booklet is the cover and the cover page is
    deliberately full-bleed: its navy band reaches the paper edge. So page one is
    the paper, and every page after it is the margin box the stylesheet defines.
    """
    if page_index == 0:
        return (0.0, 0.0, width, height)
    return (
        MARGIN_LEFT_MM * MM,
        MARGIN_TOP_MM * MM,
        width - MARGIN_RIGHT_MM * MM,
        height - MARGIN_BOTTOM_MM * MM,
    )


def _rect_violation(page_no: int, rect: tuple, box: tuple, *, what: str, text: str = "") -> dict | None:
    x0, y0, x1, y1 = rect
    cx0, cy0, cx1, cy1 = box
    tol = BOUNDS_TOLERANCE_PT
    sides = []
    if x0 < cx0 - tol:
        sides.append("left")
    if x1 > cx1 + tol:
        sides.append("right")
    if y0 < cy0 - tol:
        sides.append("top")
    if y1 > cy1 + tol:
        # the running footer lives in the bottom margin by design; a block that
        # starts inside the margin and ends inside it is the footer, not a defect.
        # A block that straddles the boundary is content printed over the footer.
        if y0 < cy1 - tol:
            sides.append("bottom")
    if not sides:
        return None
    return {
        "page": page_no,
        "box": what,
        "side": ",".join(sides),
        "rect": [round(v, 1) for v in rect],
        "content_box": [round(v, 1) for v in box],
        "detail": f"{what} {','.join(sides)} {[round(v, 1) for v in rect]}",
        "text": (text or "").strip()[:60],
    }


def check_bounds(pdf_path: str, *, on_page=None) -> list[dict]:
    """Every box on every page, against the content box. Returns the violations.

    Measured from the finished page, not from the layout tree, because the tree
    belongs to one engine and the product renders with two. What a student sees
    is the page, so the page is what is measured.

    Two exemptions, both deliberate, neither a bug to be "fixed":

    - Page 1 is the cover and is full-bleed by design: its navy band reaches the
      paper edge, so page 1 is the paper and every page after it is the margin
      box. The page after the cover is measured, so the cover is not a hole in
      the gate.
    - The running footer prints inside the bottom margin, where it belongs. A
      block that lies entirely in that band is the footer; a block that straddles
      the boundary is content printed over the footer, which is a defect.
    """
    try:
        import pymupdf as fitz
    except ImportError:  # pragma: no cover
        import fitz  # type: ignore

    doc = fitz.open(pdf_path)
    violations: list[dict] = []
    total = doc.page_count
    for index, page in enumerate(doc):
        if on_page:
            # A heartbeat per page. Three WeasyPrint passes and this walk can sit
            # inside one stage for a long time on a small instance while working
            # perfectly well, and a row that only moves at stage boundaries
            # cannot tell that from a stall.
            on_page(index + 1, total)
        box = content_box(index, page.rect.width, page.rect.height)
        # text and images
        for block in page.get_text("blocks"):
            x0, y0, x1, y1, text = block[0], block[1], block[2], block[3], block[4]
            found = _rect_violation(
                index + 1, (x0, y0, x1, y1), box,
                what="text" if block[6] == 0 else "image", text=text,
            )
            if found:
                violations.append(found)
        # rules, card backgrounds, table borders: anything the page draws
        for drawing in page.get_drawings():
            rect = drawing.get("rect")
            if rect is None:
                continue
            # A drawing whose box does not intersect the paper is a transformed or
            # clipped element, and pymupdf reports its untransformed coordinates:
            # a box at x=1018 on a 595pt page is not outside the margin, it is not
            # on the page. Measuring it against a margin compares two coordinate
            # systems and calls the difference a defect.
            if not rect.intersects(page.rect):
                continue
            found = _rect_violation(
                index + 1, (rect.x0, rect.y0, rect.x1, rect.y1), box, what="drawing",
            )
            if found:
                violations.append(found)
        heading = _heading_with_nothing_under_it(page, box)
        if heading:
            violations.append(heading)
    return violations


def _heading_with_nothing_under_it(page, box: tuple) -> dict | None:
    """A heading printed as the last thing on the page has no chapter under it.

    `break-after: avoid` is honoured by one engine and not the other, and the
    result is a heading sitting over nothing at the foot of a page. Read from the
    spans: the last text block, if it is set larger than the body text and sits
    in the bottom quarter of the content area, is that heading.
    """
    try:
        data = page.get_text("dict")
    except Exception:  # pragma: no cover - a page with no text layer
        return None
    blocks = [b for b in data.get("blocks", []) if b.get("lines")]
    if not blocks:
        return None
    sizes = [s.get("size", 0) for b in blocks for line in b["lines"] for s in line["spans"]]
    if not sizes:
        return None
    sizes.sort()
    body_size = sizes[len(sizes) // 2]
    last = max(blocks, key=lambda b: b["bbox"][3])
    biggest = max((s.get("size", 0) for line in last["lines"] for s in line["spans"]), default=0)
    if biggest < body_size * 1.25:
        return None
    cx0, cy0, cx1, cy1 = box
    foot_line = cy1 - 0.25 * (cy1 - cy0)
    if last["bbox"][3] < foot_line:
        return None
    text = "".join(s.get("text", "") for line in last["lines"] for s in line["spans"])
    return {
        "page": page.number + 1,
        "box": "heading",
        "side": "bottom",
        "rect": [round(v, 1) for v in last["bbox"]],
        "content_box": [round(v, 1) for v in box],
        "detail": f"heading over nothing at the foot of page {page.number + 1}",
        "text": text.strip()[:60],
    }


def to_pdf_balanced(model, out_pdf: str, *, engine_name: str | None = None, tries: int = 3,
                    floor: int = 78, on_progress=None) -> dict:
    """Render, measure the pages, and re-render with the slack spread out.

    The rule this enforces: no page may be mostly empty. When a chapter's content
    ends at fifteen percent of its last page, the fix is not more content invented
    and not a tighter font, it is the same content spread over the pages it
    already occupies, the way a printed booklet is balanced. The slack becomes
    leading between blocks, which is where a reader expects it.
    """
    name = engine_name or engine()
    render = to_pdf_weasy if name == "weasyprint" else to_pdf
    best = {"gap": 0.0, "fills": [], "seconds": 0.0}
    gap = 0.0
    for attempt in range(max(1, tries)):
        if on_progress:
            on_progress("render", 85 + attempt)
        seconds = render(html(model, gap=gap), out_pdf)
        fills = measure_fill(out_pdf)
        if not best["fills"] or min(fills) > min(best["fills"]):
            best = {"gap": gap, "fills": fills, "seconds": seconds}
        if fills and min(fills) >= floor:
            break
        if attempt == tries - 1:
            break
        short = [100 - f for f in fills if f < floor]
        slack_mm = sum(short) / 100 * 230.0 / max(1, len(short) + 1)
        gap = round(min(10.0, gap + max(1.5, slack_mm / 2)), 1)
    if best["gap"] != gap:
        best["seconds"] = render(html(model, gap=best["gap"]), out_pdf)
    # The second half of the admission decision. The store's gate reads the
    # chapter and cannot see the page, so a clipped card, a table past the right
    # edge or a heading over nothing passed every check and shipped. This is the
    # page, measured before the PDF is stored: a booklet is admitted when the
    # chapter passes the gate and the render passes the bounds check.
    violations = check_bounds(
        out_pdf,
        on_page=(lambda n, total: on_progress("rendering", 88)) if on_progress else None,
    )
    if violations:
        raise LayoutOutOfBounds(violations)
    number_pages(out_pdf)
    return {"engine": name, "gap_mm": best["gap"], "fills": measure_fill(out_pdf),
            "bounds": render_verdict([]),
            "seconds": round(best["seconds"], 1)}


def to_pdf_cover(model, out_pdf: str, *, engine_name: str | None = None) -> dict:
    """Print the cover page alone. One page, no balancing, no bounds pass.

    The cover is the reader's own page, so it is the one page whose cost multiplies
    by the number of students who open the book. It used to be produced by
    rendering the whole booklet and keeping page one: five pages rendered, four
    thrown away, the balancer run over pages nobody would see, a minute per reader
    on the instance this ships on.

    No bounds pass here on purpose. The chapter's pages were checked when it was
    admitted; the cover is one page of the same template with the reader's name in
    it, and a page that fails here has no chapter to refuse.
    """
    name = engine_name or engine()
    render = to_pdf_weasy if name == "weasyprint" else to_pdf
    seconds = render(cover_html(model), out_pdf)
    return {"engine": name, "seconds": round(seconds, 2)}


def number_pages(pdf_path: str, *, first: int = 2) -> int:
    """Stamp the page number on every page after the cover, once pagination is done.

    A running CSS counter printed «٠» on the last page of a five-page booklet -
    it lost its place when the questions block added a page - and a page numbered
    zero makes a reader distrust every other number on the sheet. So the number is
    drawn from the finished page list: page index plus one, in Arabic-Indic
    digits, bottom-left, in the same orange the counter used.

    Returns how many pages were stamped.
    """
    import pymupdf

    from .booklet import arabic_digits

    font_path = os.path.join(FONT_DIR, "KufiX.ttf")
    if not os.path.exists(font_path):
        for name in ("Cairo.ttf", "Amiri-Bold.ttf", "Amiri-Regular.ttf"):
            candidate = os.path.join(FONT_DIR, name)
            if os.path.exists(candidate):
                font_path = candidate
                break
    doc = pymupdf.open(pdf_path)
    stamped = 0
    for index in range(first - 1, doc.page_count):
        page = doc[index]
        try:
            page.insert_font(fontname="pgnum", fontfile=font_path)
            page.insert_text(
                (38, page.rect.height - 26),
                arabic_digits(str(index + 1)),
                fontname="pgnum",
                fontsize=11.5,
                color=(0.91, 0.45, 0.05),
            )
        except Exception:
            # a stamp that fails must not cost the booklet: the page is still there
            continue
        stamped += 1
    doc.saveIncr()
    doc.close()
    return stamped


def page_png(pdf_path: str, out_png: str, page: int = 1, dpi: int = 200) -> None:
    """Rasterise one page of the PDF, so page one can be sent as an image."""
    import pymupdf

    doc = pymupdf.open(pdf_path)
    pix = doc[page - 1].get_pixmap(dpi=dpi)
    pix.save(out_png)


def page_count(pdf_path: str) -> int:
    import pymupdf

    return pymupdf.open(pdf_path).page_count
