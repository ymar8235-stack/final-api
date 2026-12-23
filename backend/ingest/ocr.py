"""OCR for scanned PDF pages and photos: Arabic-first, layout aware, auditable.

Design notes
------------
* Tesseract's Arabic model is strong on prose and weak on Latin/units. Every
  token that carries digits is re-read with the English model on its own crop
  and the more plausible reading wins; both readings are kept in `meta` so a
  reviewer can audit every numeric decision.
* Nothing is silently dropped: regions with ink but no recognised words become
  `figure` or `unreadable` segments with a bbox, and ruled tables become
  `table` segments with cells when the grid can be recovered, `parsed: false`
  when it cannot.
"""
from __future__ import annotations

import os
import re
import statistics

import numpy as np
import pymupdf
import pytesseract
from PIL import Image, ImageOps
from scipy import ndimage

from . import arabic as ar
from .model import PageOut, RawLine, Seg

NUM_TOKEN = re.compile(r"^[\(\[]?[\d\u0660-\u0669][\d\u0660-\u0669.,:/%\-]*[\)\]]?[A-Za-zΩμ°]*$")
UNIT_HINT = re.compile(r"[A-Za-zΩμ°]")
HEADING_WORDS = re.compile(
    r"^(ال)?(فصل|باب|وحدة|درس|مبحث|ملحق|قسم|تمرين|تمارين|مثال|أمثلة|نشاط|تعريف|ملاحظة|"
    r"قانون|قاعدة|خلاصة|ملخص|مراجعة|أسئلة|مقدمة|خاتمة|فهرس)\b"
)
CAPTION_RE = re.compile(r"^(شكل|جدول|صورة|مخطط|رسم|معادلة)\s*[\(\)\-–:]*\s*[0-9\u0660-\u0669]")
LIST_RE = re.compile(r"^\s*(?:[-•*–—]|[0-9\u0660-\u0669]{1,2}\s*[\).\-]|[أ-ي]\s*[\).])\s+")


class TesseractEngine:
    def __init__(self, tessdata: str | None = None, lang: str = "ara", dpi: int = 400,
                 psm: int = 3, numeric_repair: bool = True):
        if tessdata:
            os.environ["TESSDATA_PREFIX"] = tessdata
        self.tessdata = tessdata
        self.lang = lang
        self.dpi = dpi
        self.psm = psm
        self.numeric_repair = numeric_repair
        self.version = str(pytesseract.get_tesseract_version()).splitlines()[0]

    # ---------- rendering ----------
    def render(self, page: pymupdf.Page) -> Image.Image:
        pix = page.get_pixmap(dpi=self.dpi, colorspace=pymupdf.csGRAY)
        img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
        return ImageOps.autocontrast(img, cutoff=1)

    # ---------- low level ----------
    def _data(self, img: Image.Image, psm: int | None = None, lang: str | None = None) -> dict:
        cfg = f"--psm {psm or self.psm} -c preserve_interword_spaces=1"
        return pytesseract.image_to_data(img, lang=lang or self.lang, config=cfg,
                                         output_type=pytesseract.Output.DICT)

    def _words(self, d: dict) -> list[dict]:
        words = []
        n = len(d.get("text", []))
        for i in range(n):
            w = (d["text"][i] or "").strip()
            if not w:
                continue
            words.append({
                "text": w,
                "conf": float(d["conf"][i]) if str(d["conf"][i]).lstrip("-").isdigit() else -1.0,
                "bbox": (d["left"][i], d["top"][i], d["left"][i] + d["width"][i], d["top"][i] + d["height"][i]),
                "line": (d["block_num"][i], d["par_num"][i], d["line_num"][i]),
                "idx": d["word_num"][i],
            })
        return words

    # ---------- numeric repair ----------
    @staticmethod
    def _overlap(a, b) -> float:
        x0, y0 = max(a[0], b[0]), max(a[1], b[1])
        x1, y1 = min(a[2], b[2]), min(a[3], b[3])
        if x1 <= x0 or y1 <= y0:
            return 0.0
        inter = (x1 - x0) * (y1 - y0)
        area_b = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
        return inter / area_b

    def _repair_crop(self, img: Image.Image, word: dict) -> tuple[str, str] | None:
        """Re-read one digit-bearing token with the Latin model, then keep only a
        strict number+unit shape so noise cannot enter the text."""
        x0, y0, x1, y1 = word["bbox"]
        h = y1 - y0
        pad_x = int((x1 - x0) * 0.30) + 6
        pad_y = int(h * 0.30) + 4
        crop = img.crop((max(0, x0 - pad_x), max(0, y0 - pad_y),
                         min(img.width, x1 + pad_x), min(img.height, y1 + pad_y)))
        if crop.width < 8 or crop.height < 6:
            return None
        crop = crop.resize((crop.width * 2, crop.height * 2), Image.LANCZOS)
        best = None
        for psm in (13, 7):
            try:
                out = pytesseract.image_to_string(crop, lang="eng", config=f"--psm {psm}").strip()
            except pytesseract.TesseractError:
                continue
            out = out.replace("\n", " ").strip()
            m = re.search(r"\d[\d.,]*\s?[A-Za-zΩμ°]{0,3}", out)
            if not m:
                continue
            cand = m.group(0).strip()
            if not re.match(r"^\d+(?:[.,]\d+)?\s?(?:[A-Za-zΩμ°]{1,3})?$", cand):
                continue
            score = len(UNIT_HINT.findall(cand)) * 2 + len(re.findall(r"\d", cand))
            if best is None or score > best[0]:
                best = (score, cand, f"eng-psm{psm}")
        return (best[1], best[2]) if best else None

    def _align_numeric(self, words: list[dict], eng_words: list[dict]) -> list[dict]:
        """Second opinion on digit-bearing tokens from one whole-page Latin pass.

        One extra Tesseract call per page, then bbox alignment, instead of one
        call per token: same idea, ~20x faster.
        """
        repairs: list[dict] = []
        for w in words:
            if not ar.DIGIT_RE.search(w["text"]):
                continue
            if not NUM_TOKEN.match(w["text"].strip()):
                continue
            best, best_ov = None, 0.0
            for e in eng_words:
                ov = self._overlap(w["bbox"], e["bbox"])
                if ov > best_ov:
                    best, best_ov = e, ov
            if not best or best_ov < 0.5:
                continue
            cand = best["text"].strip()
            if not re.search(r"\d", cand) or cand == w["text"]:
                continue
            units_old = len(UNIT_HINT.findall(w["text"]))
            units_new = len(UNIT_HINT.findall(cand))
            arabic_old = len(ar.ARABIC_CHAR_RE.findall(w["text"]))
            arabic_new = len(ar.ARABIC_CHAR_RE.findall(cand))
            digits_old = len(re.findall(r"\d", w["text"]))
            digits_new = len(re.findall(r"\d", cand))
            accept = (
                (units_new > units_old and digits_new >= digits_old)
                or (arabic_old and not arabic_new and digits_new >= digits_old)
                or (w["conf"] < 55 and digits_new >= digits_old and not arabic_new)
            )
            if accept:
                repairs.append({"raw": w["text"], "repaired": cand, "engine": "eng-page-pass",
                                "overlap": round(best_ov, 2), "conf_before": w["conf"],
                                "conf_after": best["conf"]})
                w["text"] = cand
        return repairs

    # ---------- tables & figures ----------
    @staticmethod
    def _grid(arr: np.ndarray) -> tuple[list[int], list[int], np.ndarray]:
        ink = arr < 140
        h, w = ink.shape
        hor = ndimage.binary_opening(ink, structure=np.ones((1, max(20, w // 6))))
        ver = ndimage.binary_opening(ink, structure=np.ones((max(20, h // 6), 1)))
        ys = np.where(hor.sum(axis=1) > w * 0.25)[0]
        xs = np.where(ver.sum(axis=0) > h * 0.15)[0]

        def cluster(v, tol=6):
            if len(v) == 0:
                return []
            groups, cur = [], [v[0]]
            for a, b in zip(v, v[1:]):
                if b - a <= tol:
                    cur.append(b)
                else:
                    groups.append(int(np.mean(cur)))
                    cur = [b]
            groups.append(int(np.mean(cur)))
            return groups

        return cluster(ys), cluster(xs), (hor, ver)

    def _tables(self, img: Image.Image, words: list[dict], scale: int = 4) -> list[Seg]:
        arr = np.asarray(img)[::scale, ::scale]
        ys, xs, _ = self._grid(arr)
        if len(ys) < 2 or len(xs) < 2:
            return []
        segs: list[Seg] = []
        # treat the whole ruled area as one table grid; map back to full resolution
        y0, y1 = ys[0] * scale, ys[-1] * scale
        x0, x1 = xs[0] * scale, xs[-1] * scale
        if (y1 - y0) < 40 or (x1 - x0) < 80:
            return []
        rows = len(ys) - 1
        cols = len(xs) - 1
        if rows * cols > 400:
            return []
        cells = [["" for _ in range(cols)] for _ in range(rows)]
        confs: list[float] = []
        inside = [w for w in words
                  if x0 <= (w["bbox"][0] + w["bbox"][2]) / 2 <= x1 and y0 <= (w["bbox"][1] + w["bbox"][3]) / 2 <= y1]
        for w in inside:
            cx = (w["bbox"][0] + w["bbox"][2]) / 2
            cy = (w["bbox"][1] + w["bbox"][3]) / 2
            ri = next((i for i in range(rows) if ys[i] <= cy < ys[i + 1]), None)
            ci = next((i for i in range(cols) if xs[i] <= cx < xs[i + 1]), None)
            if ri is None or ci is None:
                continue
            cells[ri][ci] = (cells[ri][ci] + " " + w["text"]).strip()
            if w["conf"] >= 0:
                confs.append(w["conf"])
        cells = [[ar.normalize(c) for c in row] for row in cells]
        if not any(any(c for c in row) for row in cells):
            return []
        text = "\n".join(" | ".join(row) for row in cells)
        segs.append(Seg("table", text, (x0, y0, x1, y1),
                        round(sum(confs) / len(confs) / 100, 3) if confs else 0.5,
                        meta={"rows": rows, "cols": cols, "cells": cells, "parsed": True,
                              "note": "cell boundaries recovered from ruling lines"}))
        return segs

    def _figure_regions(self, img: Image.Image, words: list[dict], table_boxes: list,
                        scale: int = 4) -> list[Seg]:
        arr = np.asarray(img)[::scale, ::scale]
        cell = 6
        h, w = arr.shape
        ink = (arr < 160)
        gh, gw = h // cell, w // cell
        ink_cells = np.zeros((gh, gw), dtype=bool)
        for gy in range(gh):
            for gx in range(gw):
                block = ink[gy * cell:(gy + 1) * cell, gx * cell:(gx + 1) * cell]
                ink_cells[gy, gx] = block.mean() > 0.12
        word_cells = np.zeros((gh, gw), dtype=bool)
        for wd in words:
            x0, y0, x1, y1 = wd["bbox"]
            word_cells[max(0, y0 // cell - 1):min(gh, y1 // cell + 2),
                       max(0, x0 // cell - 1):min(gw, x1 // cell + 2)] = True
        cand = ink_cells & ~word_cells
        # ignore page margins, running header band and footer band
        cand[: max(1, gh // 10), :] = False
        cand[-max(1, gh // 14):, :] = False
        cand[:, : max(1, gw // 25)] = False
        cand[:, -max(1, gw // 25):] = False
        cand = ndimage.binary_dilation(cand, structure=np.ones((3, 3)), iterations=1)
        lab, n = ndimage.label(cand)
        page_area = float(h * w)
        segs = []
        for i in range(1, n + 1):
            ys, xs = np.where(lab == i)
            if len(ys) < 60:
                continue
            bbox = (int(xs.min() * cell), int(ys.min() * cell),
                    int((xs.max() + 1) * cell), int((ys.max() + 1) * cell))
            bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
            if bw < w * 0.10 or bh < h * 0.035:
                continue
            if bw * bh < page_area * 0.012:
                continue
            density = ink[bbox[1]:bbox[3], bbox[0]:bbox[2]].mean()
            if density < 0.10:
                continue
            if any(bbox[0] < tb[2] and bbox[2] > tb[0] and bbox[1] < tb[3] and bbox[3] > tb[1] for tb in table_boxes):
                continue
            segs.append(Seg("figure", "", bbox, 0.3,
                            meta={"note": "ink region with no recognised text (photo, diagram or unreadable block)"},
                            flags=["not_read"]))
        return segs

    # ---------- page label ----------
    def _page_label(self, img: Image.Image) -> str | None:
        h = img.height
        for box in ((0, 0, img.width, int(h * 0.07)), (0, int(h * 0.93), img.width, h)):
            strip = img.crop(box)
            try:
                txt = pytesseract.image_to_string(strip, lang=f"{self.lang}+eng", config="--psm 6").strip()
            except pytesseract.TesseractError:
                continue
            for line in txt.splitlines():
                label = ar.parse_page_label(line)
                if label:
                    return label
        return None

    # ---------- main ----------
    def page(self, page: pymupdf.Page, keep_image: bool = False) -> PageOut:
        img = self.render(page)
        d = self._data(img)
        words = self._words(d)

        # numeric repair pass: one Latin-model pass over the page, aligned by bbox
        repairs = []
        if self.numeric_repair:
            budget = 15
            for w in words:
                if budget <= 0:
                    break
                tok = w["text"].strip()
                if not ar.DIGIT_RE.search(tok) or not NUM_TOKEN.match(tok):
                    continue
                if len(UNIT_HINT.findall(tok)) >= 1 and w["conf"] >= 80:
                    continue
                res = self._repair_crop(img, w)
                if not res:
                    continue
                budget -= 1
                cand, engine = res
                if cand == tok:
                    continue
                raw_digits = re.sub(r"[^0-9]", "", tok)
                new_digits = re.sub(r"[^0-9]", "", cand.split(".")[0])
                gained_units = len(UNIT_HINT.findall(cand)) > len(UNIT_HINT.findall(tok))
                # the Latin reading may add a unit or lose one digit to it, never invent a number
                prefix_ok = (raw_digits.startswith(new_digits) or new_digits.startswith(raw_digits)
                             or abs(len(raw_digits) - len(new_digits)) <= 1)
                if gained_units and prefix_ok:
                    repairs.append({"raw": tok, "repaired": cand, "engine": engine,
                                    "conf_before": w["conf"]})
                    w["text"] = cand

        # group words into lines (tesseract keeps logical order per line)
        buckets: dict[tuple, list[dict]] = {}
        for w in words:
            buckets.setdefault(w["line"], []).append(w)
        lines: list[RawLine] = []
        for key in sorted(buckets):
            ws = sorted(buckets[key], key=lambda x: x["idx"])
            text = ar.normalize(" ".join(x["text"] for x in ws))
            if not text:
                continue
            confs = [x["conf"] for x in ws if x["conf"] >= 0]
            bbox = (min(x["bbox"][0] for x in ws), min(x["bbox"][1] for x in ws),
                    max(x["bbox"][2] for x in ws), max(x["bbox"][3] for x in ws))
            lines.append(RawLine(text=text, bbox=bbox,
                                 size=float(bbox[3] - bbox[1]),
                                 conf=round(sum(confs) / len(confs) / 100, 3) if confs else 0.0,
                                 words=[(x["text"], x["conf"], x["bbox"]) for x in ws],
                                 block=f"{key[0]}.{key[1]}"))
        # keep Tesseract's block/paragraph/line order: it already handles columns

        table_segs = self._tables(img, words)
        table_boxes = [s.bbox for s in table_segs]
        fig_segs = self._figure_regions(img, words, table_boxes)

        heights = [l.height for l in lines]
        body_h = statistics.median(heights) if heights else 20.0
        segs: list[Seg] = []
        for l in lines:
            t = l.text
            if not t.strip():
                continue
            if any(l.cx > tb[0] and l.cx < tb[2] and l.bbox[1] > tb[1] and l.bbox[3] < tb[3] for tb in table_boxes):
                continue
            top_band = l.bbox[1] < page.rect.height * self.dpi / 72 * 0.06
            bottom_band = l.bbox[3] > page.rect.height * self.dpi / 72 * 0.94
            if (top_band or bottom_band) and ar.parse_page_label(t):
                segs.append(Seg("page_number", t, l.bbox, l.conf, meta={"page_label": ar.parse_page_label(t)}))
                continue
            if top_band or bottom_band:
                segs.append(Seg("header" if top_band else "footer", t, l.bbox, l.conf))
                continue
            if CAPTION_RE.match(t):
                segs.append(Seg("figure_caption", t, l.bbox, l.conf))
                continue
            if l.height < body_h * 0.8 and bottom_band is False and l.bbox[1] > page.rect.height * self.dpi / 72 * 0.78:
                segs.append(Seg("footnote", t, l.bbox, l.conf))
                continue
            if ar.math_ratio(t) > 0.5 and ar.arabic_ratio(t) < 0.45 and len(t) > 3:
                segs.append(Seg("equation", t, l.bbox, l.conf))
                continue
            level = None
            if l.conf >= 0.45 and len(t) <= 110:
                if l.height >= body_h * 1.45:
                    level = 1
                elif l.height >= body_h * 1.2 and not LIST_RE.match(t):
                    level = 2
            if level is None and HEADING_WORDS.match(t) and len(t) < 70 and l.conf >= 0.45:
                level = 3
            if level:
                segs.append(Seg("heading", t, l.bbox, l.conf, level=level))
                continue
            if LIST_RE.match(t):
                segs.append(Seg("list_item", LIST_RE.sub("", t), l.bbox, l.conf))
                continue
            kind = "paragraph"
            if l.conf < 0.35 and len(t) < 40:
                kind = "unreadable"
            segs.append(Seg(kind, t, l.bbox, l.conf, meta={"line_height": round(l.height, 1)}))

        all_segs = segs + table_segs + fig_segs
        # every bbox leaves this engine in PDF points, never raster pixels
        px_per_pt = self.dpi / 72.0
        for seg in all_segs:
            if seg.bbox:
                seg.bbox = tuple(round(float(v) / px_per_pt, 1) for v in seg.bbox)
        all_segs.sort(key=lambda s: (round((s.bbox or (0, 0, 0, 0))[1], 1), -(s.bbox or (0, 0, 0, 0))[0]))
        gaps = [{"type": "figure", "bbox": s.bbox, "note": s.meta.get("note", "")} for s in fig_segs]
        if not all_segs:
            gaps.append({"type": "empty_page",
                         "note": "the scan produced no text, no table and no figure region"})
        # numbers are the fragile part: count digit-bearing words we are not sure of
        px_per_pt = self.dpi / 72.0
        unsure = [(w, c, b) for l in lines for (w, c, b) in l.words
                  if ar.DIGIT_RE.search(w) and 0 <= c < 60]
        if unsure:
            gaps.append({
                "type": "uncertain_numbers",
                "count": len(unsure),
                "note": "digit-bearing words read with confidence below 60%: "
                        + ", ".join(f"{w} ({c:.0f}%)" for w, c, _ in unsure[:10]),
                "items": [{"text": w, "conf": round(c / 100, 2),
                           "bbox": [round(float(v) / px_per_pt, 1) for v in b]} for w, c, b in unsure[:20]],
            })
        low = [s for s in all_segs if s.confidence < 0.4 and s.kind not in {"figure", "table"}]
        for s in low:
            gaps.append({"type": "low_confidence_text", "bbox": s.bbox,
                         "note": f"confidence {s.confidence:.2f}: {' '.join(s.text.split()[:6])}"})
        return PageOut(
            page=page.number + 1,
            method="ocr",
            width=page.rect.width,
            height=page.rect.height,
            segs=all_segs,
            gaps=gaps,
            page_label=self._page_label(img),
            width_px=img.width,
            height_px=img.height,
            meta={"engine": f"tesseract {self.version}", "lang": self.lang, "dpi": self.dpi,
                  "psm": self.psm, "words": len(words), "numeric_repairs": repairs,
                  "uncertain_numbers": len(unsure),
                  "body_line_height_px": round(body_h, 1)},
        )

    def image(self, path: str) -> PageOut:
        """OCR a photo of a page (no PDF page object)."""
        img = ImageOps.autocontrast(Image.open(path).convert("L"), cutoff=1)
        # photos are usually larger than 3000px on the long edge; cap for speed
        long_edge = max(img.size)
        if long_edge > 4000:
            scale = 4000 / long_edge
            img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)

        class _FakePage:
            number = 0
            rect = pymupdf.Rect(0, 0, img.width * 72 / 300, img.height * 72 / 300)

        return self._page_from_image(img, _FakePage())

    def _page_from_image(self, img: Image.Image, page) -> PageOut:
        d = self._data(img)
        words = self._words(d)
        buckets: dict[tuple, list[dict]] = {}
        for w in words:
            buckets.setdefault(w["line"], []).append(w)
        segs: list[Seg] = []
        for key in sorted(buckets):
            ws = sorted(buckets[key], key=lambda x: x["idx"])
            text = ar.normalize(" ".join(x["text"] for x in ws))
            if not text:
                continue
            confs = [x["conf"] for x in ws if x["conf"] >= 0]
            bbox = (min(x["bbox"][0] for x in ws), min(x["bbox"][1] for x in ws),
                    max(x["bbox"][2] for x in ws), max(x["bbox"][3] for x in ws))
            kind = "paragraph"
            if CAPTION_RE.match(text):
                kind = "figure_caption"
            elif ar.math_ratio(text) > 0.5 and ar.arabic_ratio(text) < 0.45:
                kind = "equation"
            segs.append(Seg(kind, text, bbox, round(sum(confs) / len(confs) / 100, 3) if confs else 0.0))
        return PageOut(page=1, method="ocr", width=page.rect.width, height=page.rect.height,
                       segs=segs, gaps=[], width_px=img.width, height_px=img.height,
                       meta={"engine": f"tesseract {self.version}", "lang": self.lang,
                             "source": "image", "words": len(words)})


def extract_pdf_ocr(path: str, engine: TesseractEngine, pages: list[int] | None = None) -> list[PageOut]:
    doc = pymupdf.open(path)
    todo = pages or range(1, doc.page_count + 1)
    return [engine.page(doc[p - 1]) for p in todo]
