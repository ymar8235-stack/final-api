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

import html as html_mod
import os
import shutil
import subprocess
import tempfile

from .booklet import arabic_digits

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
  @bottom-left {
    content: counter(page, arabic-indic);
    font-family: "KufiX"; font-weight: 800; font-size: 11.5pt; color: #e8730c;
    padding-top: 2mm;
  }
}
@page cover { margin: 0 }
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
.small-en { font-family: "KufiX", sans-serif; font-size: 7.4pt; color: #8a93a3; letter-spacing: .2px; }
.badge {
  font-family: "KufiX"; font-size: 6.9pt; font-weight: 600; color: #e8730c;
  border: .4pt solid #e8730c; border-radius: 2mm; padding: .2mm 1.4mm;
  white-space: nowrap; background: #fff;
}

/* ---------- cover + index ---------- */
.cover { page: cover; position: relative; height: 295mm; width: 210mm; display: flex; flex-direction: column; overflow: hidden; }
.cover-band { background: #12233f; color: #fff; padding: 15mm 18mm 10mm; position: relative; }
.cover-band .rule { position: absolute; top: 0; right: 0; left: 0; height: 2.6mm; background: #e8730c; }
.cover-label { font-family: "KufiX"; font-size: 9pt; font-weight: 600; color: #f2a768; letter-spacing: .3px; }
.cover-title { font-family: "KufiX"; font-weight: 900; font-size: 42pt; line-height: 1.1; margin: 3mm 0 1mm; }
.cover-en { font-family: "KufiX"; font-weight: 400; font-size: 13pt; color: #f2b27e; letter-spacing: 3px; }
.cover-chips { display: flex; gap: 3.4mm; margin-top: 6.5mm; }
.chip {
  border: .5pt solid rgba(255,255,255,.35); border-radius: 2mm; padding: 1.6mm 3mm;
  font-family: "KufiX"; font-size: 8pt; color: #dfe5ee;
}
.chip b { color: #fff; font-weight: 700; }
.cover-body { flex: 1; padding: 6.5mm 18mm 0; display: flex; flex-direction: column; }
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
.howto { position: absolute; bottom: 14mm; right: 18mm; left: 18mm; background: #fdf1e6; border-right: 1.4mm solid #e8730c; padding: 3.2mm 4.5mm; }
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
  flex: 1; display: flex; flex-direction: column; justify-content: center;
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
.points li {
  position: relative; padding-right: 7mm; margin-bottom: 2.2mm; font-size: 10pt; line-height: 1.6;
  break-inside: avoid;
}
.points li .mk {
  position: absolute; right: 0; top: .4mm; width: 4.4mm; height: 4.4mm; background: #12233f;
  color: #fff; font-family: "KufiX"; font-weight: 700; font-size: 6.8pt; border-radius: 1mm;
  display: flex; align-items: center; justify-content: center;
}
.points li .badge { margin-right: .8mm; }

table.cols2 { width: 100%; border-collapse: separate; border-spacing: 4mm 0; table-layout: fixed; }
table.cols2 > tbody > tr > td { width: 50%; vertical-align: top; padding: 0; }
.pane { break-inside: avoid; }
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


def _esc(text: str) -> str:
    return html_mod.escape(arabic_digits(text or ""))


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
        under = f'<div class="cover-en">من كتاب: {_esc(model["title_ar"])}</div>'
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
            for i, point in enumerate((ch.get("points") or [])[:8], 1):
                rows.append(
                    f"""<tr><td class="n"><span>{arabic_digits(i)}</span></td>
<td class="t">{_esc((point.get('text') or '')[:70])}</td>
<td class="te"></td>
<td class="p">{arabic_digits(point.get('page', ''))}</td></tr>"""
                )
        chips = [
            f"إعداد: <b>{_esc(model['student'])}</b>",
            f"الفصل: <b>ص {arabic_digits(ch.get('page_start', ''))} – {arabic_digits(ch.get('page_end', ''))}</b>",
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
            f"إعداد: <b>{_esc(model['student'])}</b>",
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
        stats = [
            f"{arabic_digits(len(ch.get('sections') or []))} أقسام",
            f"{arabic_digits(len(ch.get('points') or []))} نقاط",
            f"{arabic_digits(len(ch.get('definitions') or []))} تعريفات",
            f"{arabic_digits(len(ch.get('questions') or []))} أسئلة",
        ]
        context_box = f"""<div class="lead" style="margin-top:5mm">
      <b>الفصل ده عن إيه.</b> {_esc(short)}
      <div class="small-en" style="margin-top:1.6mm">{" · ".join(stats)}</div>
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
    <div class="howto">
      <h3>كيف تستخدم المذكرة</h3>
      <ul>
        <li>{howto_first}</li>
        <li>كل نقطة وكل جواب مأخوذ من الكتاب، وجنبه رقم صفحته، ترجع له لما تحتاج التفصيل.</li>
        <li>ابدأ بالأسئلة قبل القراءة، ثم اقرأ الشرح: اللي وقفت عنده هو اللي ترجعه.</li>
      </ul>
    </div>
  </div>
  <div class="cover-foot"><span>{_esc(model['student'])}</span><span class="o">مذكرة من الكتاب · لا تُقرأ بدل الكتاب</span></div>
</section>
"""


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
        right = "".join(f"<td>{c}</td>" for c in pane[:split])
        left = "".join(f"<td>{c}</td>" for c in pane[split:]) or '<td class="col-empty"></td>'
        out.append(f'<div class="pane"><table class="cols2"><tbody><tr>{right}{left}</tr></tbody></table></div>')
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


def _chapter(ch) -> str:
    en_ch = f'<div class="en">{_esc(ch["title_en"])}</div>' if ch.get("title_en") else ""
    parts = [f"""
<section class="chapter">
  <div class="ch-head">
    <div class="ch-num">{arabic_digits(ch['n'])}</div>
    <div class="ch-t"><div class="ar">{_esc(ch['title_ar'])}</div>{en_ch}</div>
    <div class="ch-range">ص {arabic_digits(ch['page_start'])} – {arabic_digits(ch['page_end'])}</div>
  </div>"""]

    if ch.get("intro"):
        parts.append(f'<div class="lead"><b>الفصل في سطور.</b> {_esc(ch["intro"])}</div>')

    for section in ch.get("sections") or []:
        parts.append(_section(section))

    if ch.get("points"):
        items = []
        for i, p in enumerate(ch["points"], 1):
            items.append(
                f'<li><span class="mk">{arabic_digits(i)}</span>{_esc(p["text"])} '
                f'<span class="badge">ص {arabic_digits(p["page"])}</span></li>'
            )
        parts.append(f"""
  <div class="block">
    <div class="block-head"><span class="bar"></span><span class="ar">النقاط الأساسية</span><span class="en">KEY POINTS</span><span class="line"></span></div>
    <ul class="points">{''.join(items)}</ul>
  </div>""")

    if ch.get("definitions"):
        boxes = []
        for d in ch["definitions"]:
            boxes.append(f"""
      <div class="def">
        <div class="term">{_esc(d['term'])}</div>
        <div class="body">{_esc(d['text'])}</div>
        <div class="foot"><span class="small-en">من الكتاب</span><span class="badge">ص {arabic_digits(d['page'])}</span></div>
      </div>""")
        single = " single" if len(ch.get("definitions") or []) == 1 else ""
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
    <div class="qa">{_column_panes(items, 8)}</div>
  </div>""")

    parts.append("</section>")
    return "".join(parts)


def _map_page(model) -> str:
    rows = "".join(
        f"""<tr><td class="mn"><span>{arabic_digits(ch['n'])}</span></td>
<td class="mt">{_esc(ch['title_ar'])}</td>
<td>{arabic_digits(ch['page_start'])} – {arabic_digits(ch['page_end'])}</td>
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


def html(model, *, gap: float = 0.0) -> str:
    css = CSS.replace("FONTDIR", FONT_DIR)
    # The footer used to name one particular student and one particular subject,
    # hardcoded, so every booklet the service rendered carried his name. It now
    # carries the student the booklet is for and the book it came from.
    footer = " · ".join(
        part for part in (str(model.get("student") or "").strip(), str(model.get("title_ar") or "").strip()) if part
    )
    css = css.replace("FOOTER", footer.replace('"', ""))
    # The map page is a book-wide summary; a one-chapter booklet has nothing to
    # summarise and must not look like a book that failed to build.
    tail = _map_page(model) if (model.get("scope") or "book") != "chapter" else ""
    body = _cover(model) + "".join(_chapter(ch) for ch in model["chapters"]) + tail
    return f"""<!doctype html>
<html dir="rtl" lang="ar"><head><meta charset="utf-8">
<style>.block,.section,.pane{{padding-top:{gap}mm}}</style>
<title>{_esc(model['title_ar'])}</title>
<style>{css}</style></head>
<body>{body}</body></html>"""


def find_chrome() -> str:
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    raise RuntimeError("no Chrome/Chromium binary found to print the PDF")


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


def to_pdf_balanced(model, out_pdf: str, *, engine_name: str | None = None, tries: int = 3,
                    floor: int = 78) -> dict:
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
    return {"engine": name, "gap_mm": best["gap"], "fills": measure_fill(out_pdf),
            "seconds": round(best["seconds"], 1)}


def page_png(pdf_path: str, out_png: str, page: int = 1, dpi: int = 200) -> None:
    """Rasterise one page of the PDF, so page one can be sent as an image."""
    import pymupdf

    doc = pymupdf.open(pdf_path)
    pix = doc[page - 1].get_pixmap(dpi=dpi)
    pix.save(out_png)


def page_count(pdf_path: str) -> int:
    import pymupdf

    return pymupdf.open(pdf_path).page_count
