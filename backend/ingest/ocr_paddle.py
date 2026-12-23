"""PaddleOCR engine for Arabic scans.

Measured better than Tesseract on printed Arabic: it reads words that Tesseract
mangles (الفولتميتر, الكهرومغناطيسية). Its weakness is structural, not lexical:
it returns numbers as separate boxes, so the line builder has to put them back
into the line by position. That is what `_lines` does here.
"""
from __future__ import annotations

import os
import re
import statistics
import tempfile

import numpy as np
import pymupdf
from PIL import Image, ImageOps
from scipy import ndimage

from . import arabic as ar
from .model import PageOut, RawLine, Seg

HEADING_WORDS = re.compile(
    r"^(ال)?(فصل|باب|وحدة|درس|مبحث|ملحق|قسم|تمرين|تمارين|مثال|أمثلة|نشاط|تعريف|ملاحظة|"
    r"قانون|قاعدة|خلاصة|ملخص|مراجعة|أسئلة|مقدمة|خاتمة|فهرس)\b"
)
CAPTION_RE = re.compile(r"^(شكل|جدول|صورة|مخطط|رسم|معادلة)\s*[\(\)\-–:]*\s*[0-9\u0660-\u0669]")
LIST_RE = re.compile(r"^\s*(?:[-•*–—]|[0-9\u0660-\u0669]{1,2}\s*[\).\-]|[أ-ي]\s*[\).])\s+")


class PaddleEngine:
    name = "paddleocr"

    def __init__(self, lang: str = "ar", dpi: int = 300, max_width: int = 1240,
                 det_model: str = "PP-OCRv5_mobile_det",
                 rec_model: str = "arabic_PP-OCRv5_mobile_rec",
                 fill_numeric_holes: bool = False, detect_dropped_numbers: bool = True,
                 number_mode: str = "margin_gap", read_numbers_with_paddle: bool = True,
                 number_read_mode: str = "crop", number_filter: str = "unit_or_decimal",
                 strip_mode: bool = False, max_number_crops: int = 30):
        from paddleocr import PaddleOCR  # imported lazily: heavy

        self.dpi = dpi
        self.max_width = max_width
        self.lang = lang
        self.fill_numeric_holes = fill_numeric_holes
        self.detect_dropped_numbers = detect_dropped_numbers
        self.number_mode = number_mode
        self.read_numbers_with_paddle = read_numbers_with_paddle
        self.strip_mode = strip_mode
        self.number_read_mode = number_read_mode
        self.number_filter = number_filter
        self.max_number_crops = max_number_crops
        self.holes_filled: list[str] = []
        self.numbers_dropped: list[str] = []
        self.ocr = PaddleOCR(lang=lang, enable_mkldnn=False,
                             text_detection_model_name=det_model,
                             text_recognition_model_name=rec_model,
                             use_doc_orientation_classify=False,
                             use_doc_unwarping=False,
                             use_textline_orientation=False)
        self.version = f"paddleocr ({det_model} + {rec_model})"

    def _items_strips(self, img: Image.Image, strips: int = 3, overlap: float = 0.06) -> list[dict]:
        """OCR full-resolution horizontal strips and merge the boxes.

        Downscaling the whole page to 1240 px is what made PaddleOCR drop inline
        numbers: at that size the detector merges a number into the Arabic line
        and the Arabic recogniser discards it. At native resolution, on strips,
        the numbers come back as their own boxes.
        """
        import tempfile, os
        W, H = img.size
        step = H // strips
        pad = int(step * overlap)
        items: list[dict] = []
        for i in range(strips):
            top = max(0, i * step - pad)
            bottom = min(H, (i + 1) * step + pad)
            if bottom - top < 40:
                continue
            crop = img.crop((0, top, W, bottom))
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
                crop.save(fh.name); tmp = fh.name
            try:
                res = self.ocr.predict(tmp)
            finally:
                os.unlink(tmp)
            r = res[0]
            for t, sc, poly in zip(r.get("rec_texts", []), r.get("rec_scores", []), r.get("rec_polys", [])):
                if not t.strip():
                    continue
                xs = [q[0] for q in poly]; ys = [q[1] + top for q in poly]
                bbox = (min(xs), min(ys), max(xs), max(ys))
                dup = any(self._overlap(bbox, it["bbox"]) > 0.6 for it in items)
                if dup:
                    continue
                items.append({"text": t.strip(), "conf": float(sc), "bbox": bbox})
        return items

    # ---------- helpers ----------
    def render(self, page: pymupdf.Page) -> tuple[Image.Image, float]:
        pix = page.get_pixmap(dpi=self.dpi)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        if self.strip_mode and img.width > 1600:
            return img, 1.0                    # native pixels, no resize
        scale = 1.0
        if img.width > self.max_width:
            scale = self.max_width / img.width
            img = img.resize((self.max_width, int(img.height * scale)), Image.LANCZOS)
        return img, scale

    @staticmethod
    def _columns(items: list[dict], width: float) -> list[list[dict]]:
        """Split boxes into columns by x-projection gutters (RTL: rightmost first)."""
        if len(items) < 4:
            return [items]
        step = max(1.0, width / 120.0)
        buckets = int(width / step) + 1
        cover = [0] * buckets
        for it in items:
            a = int(it["bbox"][0] / step)
            b = min(buckets - 1, int(it["bbox"][2] / step))
            for i in range(max(0, a), b + 1):
                cover[i] += 1
        gutters, i = [], 0
        while i < buckets:
            if cover[i] == 0:
                j = i
                while j < buckets and cover[j] == 0:
                    j += 1
                if i > 3 and j < buckets - 3 and (j - i) * step > width * 0.04:
                    gutters.append((i * step, j * step))
                i = j
            else:
                i += 1
        if not gutters:
            return [items]
        edges = [0.0] + [(a + b) / 2 for a, b in gutters] + [width + 1]
        cols: list[list[dict]] = [[] for _ in range(len(edges) - 1)]
        for it in items:
            cx = (it["bbox"][0] + it["bbox"][2]) / 2
            for k in range(len(edges) - 1):
                if edges[k] <= cx < edges[k + 1]:
                    cols[k].append(it)
                    break
        return [c for c in cols if c]

    @staticmethod
    def _lines(items: list[dict]) -> list[RawLine]:
        """Cluster boxes into visual lines, then order each line RTL by x."""
        if not items:
            return []
        heights = [i["bbox"][3] - i["bbox"][1] for i in items]
        med_h = statistics.median(heights) or 1.0
        items = sorted(items, key=lambda i: (i["bbox"][1] + i["bbox"][3]) / 2)
        lines: list[list[dict]] = []
        for it in items:
            cy = (it["bbox"][1] + it["bbox"][3]) / 2
            placed = False
            for line in lines:
                lcy = statistics.mean((x["bbox"][1] + x["bbox"][3]) / 2 for x in line)
                if abs(cy - lcy) < med_h * 0.6:
                    line.append(it)
                    placed = True
                    break
            if not placed:
                lines.append([it])
        out: list[RawLine] = []
        for line in lines:
            line.sort(key=lambda i: -i["bbox"][0])  # RTL: rightmost first
            text = " ".join(i["text"] for i in line).strip()
            if not text:
                continue
            bbox = (min(i["bbox"][0] for i in line), min(i["bbox"][1] for i in line),
                    max(i["bbox"][2] for i in line), max(i["bbox"][3] for i in line))
            confs = [i["conf"] for i in line]
            out.append(RawLine(text=ar.normalize(text), bbox=bbox,
                               size=float(bbox[3] - bbox[1]),
                               conf=round(sum(confs) / len(confs), 3),
                               words=[(i["text"], i["conf"], i["bbox"]) for i in line]))
        return out

    @staticmethod
    def _margin_target(num: dict, lines: list[RawLine]):
        """Margin test: attach a number only to a line it is clearly closest to.

        A number in a sidebar has another line nearer to it, or sits outside the
        line's word extent, so it is refused instead of being pasted into a
        sentence it does not belong to.
        """
        nx0, ny0, nx1, ny1 = num["bbox"]
        ncx, ncy = (nx0 + nx1) / 2, (ny0 + ny1) / 2
        cands = []
        for line in lines:
            if not (line.bbox[1] - 4 <= ncy <= line.bbox[3] + 4):
                continue
            dist = abs(ncy - (line.bbox[1] + line.bbox[3]) / 2)
            cands.append((dist, line))
        if not cands:
            return None
        cands.sort(key=lambda t: t[0])
        best_d, best = cands[0]
        if len(cands) > 1 and cands[1][0] < 2.0 * best_d + 6:
            return None
        wx = [w[2][0] for w in best.words] + [w[2][2] for w in best.words]
        if not wx or not (min(wx) - 10 <= ncx <= max(wx) + 10):
            return None
        return best

    @staticmethod
    def _sits_in_word_gap(num: dict, line: RawLine) -> bool:
        """Accept a number only if it sits in whitespace, not inside a word.

        A real inline number occupies a gap between two words; a fragment that
        Tesseract cut out of a word overlaps that word heavily. Measuring the
        overlap is more robust than measuring the gap, because Arabic word boxes
        are wide and often include the following space.
        """
        nx0, ny0, nx1, ny1 = num["bbox"]
        nw = max(1.0, nx1 - nx0)
        covered = 0.0
        for w in line.words:
            wx0, wy0, wx1, wy1 = w[2]
            if wy1 < ny0 or wy0 > ny1:
                continue
            ov = min(nx1, wx1) - max(nx0, wx0)
            if ov > 0:
                covered += ov
        return (covered / nw) <= 0.45

    @staticmethod
    def _gap_target(num: dict, lines: list[RawLine]):
        """Attach a number only where it sits in a word gap of a line.

        A number in a sidebar has no such gap, so it is refused instead of being
        pasted into a sentence it does not belong to.
        """
        nx0, ny0, nx1, ny1 = num["bbox"]
        ncx = (nx0 + nx1) / 2
        ncy = (ny0 + ny1) / 2
        best = None
        for line in lines:
            if not (line.bbox[1] - 2 <= ncy <= line.bbox[3] + 2):
                continue
            ws = sorted(line.words, key=lambda w: -w[2][0])
            for w1, w2 in zip(ws, ws[1:]):
                gap_l, gap_r = w2[2][2], w1[2][0]
                if gap_l - 4 <= ncx <= gap_r + 4 and (gap_r - gap_l) >= (nx1 - nx0) * 0.6:
                    dist = abs(ncy - (line.bbox[1] + line.bbox[3]) / 2)
                    if best is None or dist < best[0]:
                        best = (dist, line, 0)
        return (best[1], best[2]) if best else None

    def _column_of(self, bbox, items, width) -> int:
        cx = (bbox[0] + bbox[2]) / 2
        cols = self._columns(items, width)
        acc = 0
        for ci, col in enumerate(cols):
            xs = [i["bbox"][0] for i in col] + [i["bbox"][2] for i in col]
            if min(xs) - width * 0.02 <= cx <= max(xs) + width * 0.02:
                return ci
        return -1

    # ---------- numbers: located by Tesseract, read by PaddleOCR itself ----------
    def _read_numbers_paddle(self, img, tokens: list[dict], scale: float) -> dict[int, str]:
        """Stack the number crops into one image and read them in a single pass.

        PaddleOCR's Arabic recogniser reads isolated numbers and units well (it
        returns "(15V)" and "(13.5V)" at 1.00 confidence elsewhere on the page);
        what it cannot do is keep an inline number inside an Arabic line. So we
        give it the crops on their own, one batch per page.
        """
        import tempfile, os
        crops, offsets, y = [], [], 0
        for i, tok in enumerate(tokens):
            x0, y0, x1, y1 = [v * scale for v in tok["bbox"]]
            pad_x = int((x1 - x0) * 0.35) + 8
            pad_y = int((y1 - y0) * 0.35) + 6
            left = max(0, int(x0 - pad_x)); right = min(img.width, int(x1 + pad_x))
            top = max(0, int(y0 - pad_y)); bottom = min(img.height, int(y1 + pad_y))
            if right - left < 8 or bottom - top < 6:
                continue
            crop = img.crop((left, top, right, bottom)).convert("RGB")
            crops.append(crop)
            offsets.append((i, y, y + crop.height))
            y += crop.height + 14
        if not crops:
            return {}
        width = max(c.width for c in crops)
        canvas = Image.new("RGB", (width, y), "white")
        for crop, (_, a, b) in zip(crops, offsets):
            canvas.paste(crop, (0, a))
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
            canvas.save(fh.name); tmp = fh.name
        try:
            res = self.ocr.predict(tmp)
        finally:
            os.unlink(tmp)
        out: dict[int, str] = {}
        r = res[0]
        for t, poly in zip(r.get("rec_texts", []), r.get("rec_polys", [])):
            cy = sum(p[1] for p in poly) / 4
            for idx, a, b in offsets:
                if a - 6 <= cy <= b + 6:
                    cand = t.strip()
                    if re.match(r"^[\d\u0660-\u0669]", cand) and re.search(r"[\d\u0660-\u0669]", cand):
                        out.setdefault(idx, cand)
                    break
        return out

    # ---------- numbers: located by Tesseract, re-read in Latin ----------
    def _numeric_tokens(self, img, scale: float = 1.0) -> list[dict]:
        """Tesseract keeps inline numbers in place (its words have boxes); its
        Arabic model then corrupts the unit (15V -> 151). So: take the box from
        Tesseract, re-read that crop with the Latin model, keep a strict
        number+unit shape. The Arabic words still come from PaddleOCR."""
        import pytesseract
        d = pytesseract.image_to_data(img.convert("L"), lang="ara", config="--psm 3",
                                      output_type=pytesseract.Output.DICT)
        out = []
        for i, t in enumerate(d["text"]):
            t = (t or "").strip()
            if not t or not re.search(r"\d", t):
                continue
            if not re.match(r"^[\(\[]?[\d\u0660-\u0669][\d\u0660-\u0669.,:/%\-]*[\)\]]?[A-Za-zΩμ°0-9]*$", t):
                continue
            px_bbox = (d["left"][i], d["top"][i], d["left"][i] + d["width"][i], d["top"][i] + d["height"][i])
            bbox = tuple(v / scale for v in px_bbox)   # native pixels
            cand = None
            raw_digits = re.sub(r"[^0-9]", "", ar.to_western_digits(t))
            text = t
            if cand:
                cand_digits = re.sub(r"[^0-9]", "", cand)
                if cand_digits and (raw_digits.startswith(cand_digits) or cand_digits.startswith(raw_digits)):
                    text = cand
            out.append({"text": text, "conf": 0.55, "bbox": bbox, "numeric": True})
        if out and self.read_numbers_with_paddle:
            reads = self._read_numbers_paddle(img, out, scale)
            for i, val in reads.items():
                out[i]["text"] = val
        # keep only clean number+unit tokens: strip Arabic glue, reject fragments
        clean = []
        for n in out:
            t = n["text"].strip()
            t = re.sub(r"^[\u0600-\u06FF\s]+", "", t)
            t = re.sub(r"[\u0600-\u06FF\s]+$", "", t)
            if not re.match(r"^[\(\[]?\d[\d.,]*[\)\]]?\s?[A-Za-zΩμ°]{0,3}$", t):
                continue
            n["text"] = t
            clean.append(n)
        return clean

    def _latin_reread(self, img, bbox) -> str | None:
        import pytesseract
        x0, y0, x1, y1 = [int(v) for v in bbox]
        pad_x = int((x1 - x0) * 0.30) + 6
        pad_y = int((y1 - y0) * 0.30) + 4
        left = max(0, min(img.width - 2, x0 - pad_x))
        right = max(left + 2, min(img.width, x1 + pad_x))
        top = max(0, min(img.height - 2, y0 - pad_y))
        bottom = max(top + 2, min(img.height, y1 + pad_y))
        crop = img.crop((left, top, right, bottom)).convert("L")
        crop = crop.resize((crop.width * 2, crop.height * 2), Image.LANCZOS)
        best = None
        for psm in (13, 7):
            try:
                t = pytesseract.image_to_string(crop, lang="eng", config=f"--psm {psm}").strip()
            except pytesseract.TesseractError:
                continue
            m = re.search(r"\d[\d.,]*\s?[A-Za-zΩμ°]{0,3}", t.replace("\n", " "))
            if not m:
                continue
            cand = m.group(0).strip()
            if not re.match(r"^\d+(?:[.,]\d+)?\s?(?:[A-Za-zΩμ°]{1,3})?$", cand):
                continue
            score = 2 * len(re.findall(r"[A-Za-zΩμ°]", cand)) + len(re.findall(r"\d", cand))
            if best is None or score > best[0]:
                best = (score, cand)
        return best[1] if best else None

    # ---------- numeric holes ----------
    @staticmethod
    def _overlap(a, b) -> float:
        x0, y0 = max(a[0], b[0]), max(a[1], b[1])
        x1, y1 = min(a[2], b[2]), min(a[3], b[3])
        if x1 <= x0 or y1 <= y0:
            return 0.0
        return (x1 - x0) * (y1 - y0) / max(1.0, (b[2] - b[0]) * (b[3] - b[1]))

    @staticmethod
    def _merge(intervals):
        out = []
        for a, b in sorted(intervals):
            if out and a <= out[-1][1] + 2:
                out[-1] = (out[-1][0], max(out[-1][1], b))
            else:
                out.append((a, b))
        return out

    def _holes(self, line_items, line_bbox, img_width):
        """x-ranges inside a line that no PaddleOCR box covers: where inline
        numbers live, because the Arabic recogniser drops them."""
        cov = self._merge([(i["bbox"][0], i["bbox"][2]) for i in line_items])
        holes = []
        cursor = line_bbox[0]
        for a, b in cov:
            if a - cursor > img_width * 0.010:
                holes.append((cursor, a))
            cursor = max(cursor, b)
        if line_bbox[2] - cursor > img_width * 0.010:
            holes.append((cursor, line_bbox[2]))
        return holes

    def _read_hole(self, img, box) -> str | None:
        import pytesseract
        x0, y0, x1, y1 = [int(v) for v in box]
        if x1 <= x0 + 2 or y1 <= y0 + 2:
            return None
        pad = 4
        left = max(0, min(img.width - 2, x0 - pad))
        right = max(left + 2, min(img.width, x1 + pad))
        top = max(0, min(img.height - 2, y0 - pad))
        bottom = max(top + 2, min(img.height, y1 + pad))
        crop = img.crop((left, top, right, bottom))
        if crop.width < 10 or crop.height < 8:
            return None
        crop = crop.convert("L").resize((crop.width * 2, crop.height * 2), Image.LANCZOS)
        out = []
        for psm in (7, 6):
            try:
                t = pytesseract.image_to_string(crop, lang="eng", config=f"--psm {psm}").strip()
            except pytesseract.TesseractError:
                continue
            t = t.replace("\n", " ").strip()
            m = re.search(r"[0-9][0-9\s.,x×+\-=/()]*[A-Za-zΩμ°]{0,4}", t)
            if m:
                cand = m.group(0).strip()
                if re.search(r"[0-9]", cand) and len(cand) <= 24:
                    out.append(cand)
        return max(out, key=len) if out else None

    # ---------- main ----------
    def page(self, page: pymupdf.Page) -> PageOut:
        img, scale = self.render(page)
        if self.strip_mode and img.width > 1600:
            raw = self._items_strips(img)
            items = [{"text": i["text"], "conf": i["conf"],
                      "bbox": tuple(v / scale for v in i["bbox"])} for i in raw]
        else:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
                img.save(fh.name)
                tmp = fh.name
            try:
                res = self.ocr.predict(tmp)
            finally:
                os.unlink(tmp)
            r = res[0]
            items = []
            for t, sc, p in zip(r.get("rec_texts", []), r.get("rec_scores", []), r.get("rec_polys", [])):
                xs = [pt[0] for pt in p]; ys = [pt[1] for pt in p]
                items.append({"text": t.strip(), "conf": float(sc),
                              "bbox": (min(xs) / scale, min(ys) / scale, max(xs) / scale, max(ys) / scale)})
        items = [i for i in items if i["text"]]

        # numbers: located by Tesseract, read by the Latin model, merged only into a
        # real word gap of a line; every number that is not placed is counted.
        lines: list[RawLine] = []
        for ci, col in enumerate(self._columns(items, page.rect.width)):
            for ln in self._lines(col):
                ln.col = ci
                lines.append(ln)

        numbers = self._numeric_tokens(img, scale) if (self.fill_numeric_holes or self.detect_dropped_numbers) else []
        dropped: list[str] = []
        for n in numbers:
            if any(self._overlap(n["bbox"], it["bbox"]) > 0.5 and re.search(r"\d", it["text"]) for it in items):
                continue  # already carried by a PaddleOCR box
            if not self.fill_numeric_holes:
                dropped.append({"text": n["text"], "bbox": n["bbox"]})
                continue
            if self.number_mode == "margin_gap":
                target = self._margin_target(n, lines)
                if target is not None and not self._sits_in_word_gap(n, target):
                    target = None
                if target is not None and self.number_filter == "unit_or_decimal":
                    # a bare integer cut out of a line is usually a fragment; a number
                    # with a unit or a decimal point is usually a real measurement
                    if not re.search(r"[A-Za-zΩμ°]|[.,]\d", n["text"]):
                        target = None
            elif self.number_mode == "margin":
                target = self._margin_target(n, lines)
                if target is not None and self.number_filter == "unit_or_decimal":
                    if not re.search(r"[A-Za-zΩμ°]|[.,]\d", n["text"]):
                        target = None
            else:
                target = self._gap_target(n, lines)
            if target is None:
                dropped.append({"text": n["text"], "bbox": n["bbox"]})
                continue
            line = target
            line.words.append((n["text"], n["conf"], n["bbox"]))
            line.words.sort(key=lambda w: -w[2][0])
            line.text = ar.normalize(" ".join(w[0] for w in line.words))
            line.confidence = round(sum(w[1] for w in line.words) / len(line.words), 3)
        self.numbers_dropped = dropped

        page_h = page.rect.height * self.dpi / 72.0   # native pixels
        heights = [l.height for l in lines]
        body_h = statistics.median(heights) if heights else 20.0
        segs: list[Seg] = []
        for l in lines:
            t = l.text
            top_band = l.bbox[1] < page_h * 0.075
            bottom_band = l.bbox[3] > page_h * 0.93
            label = ar.parse_page_label(t) if (top_band or bottom_band) else None
            if label:
                segs.append(Seg("page_number", t, l.bbox, l.conf, meta={"page_label": label}))
                continue
            if top_band or bottom_band:
                segs.append(Seg("header" if top_band else "footer", t, l.bbox, l.conf))
                continue
            if CAPTION_RE.match(t):
                segs.append(Seg("figure_caption", t, l.bbox, l.conf))
                continue
            if ar.math_ratio(t) > 0.5 and ar.arabic_ratio(t) < 0.45 and len(t) > 2:
                segs.append(Seg("equation", t, l.bbox, l.conf))
                continue
            level = None
            if len(t) <= 110:
                if l.height >= body_h * 1.45:
                    level = 1
                elif l.height >= body_h * 1.2 and not LIST_RE.match(t):
                    level = 2
            if level is None and HEADING_WORDS.match(t) and len(t) < 70:
                level = 3
            if level:
                segs.append(Seg("heading", t, l.bbox, l.conf, level=level))
                continue
            if LIST_RE.match(t):
                segs.append(Seg("list_item", LIST_RE.sub("", t), l.bbox, l.conf))
                continue
            kind = "unreadable" if (l.conf < 0.35 and len(t) < 40) else "paragraph"
            segs.append(Seg(kind, t, l.bbox, l.conf, meta={"line_height": round(l.height, 1)}))

        px_per_pt = self.dpi / 72.0
        for seg in segs:
            if seg.bbox:
                seg.bbox = tuple(round(v / px_per_pt, 1) for v in seg.bbox)
        segs.sort(key=lambda s: (round(s.bbox[1], 1), -s.bbox[0]))
        gaps = []
        if self.numbers_dropped:
            gaps.append({
                "type": "numbers_dropped",
                "count": len(self.numbers_dropped),
                "note": "numbers detected on this page but not placed in any segment: "
                        + ", ".join(d["text"] for d in self.numbers_dropped[:10]),
                "numbers": [d["text"] for d in self.numbers_dropped[:20]],
                "items": self.numbers_dropped[:20],
            })
        return PageOut(page=page.number + 1, method="ocr", width=page.rect.width,
                       height=page.rect.height, segs=segs, gaps=gaps,
                       page_label=None, width_px=img.width, height_px=img.height,
                       meta={"engine": self.version, "lang": self.lang, "dpi": self.dpi,
                             "render_width_px": img.width, "boxes": len(items),
                             "numbers_detected": len(numbers), "numbers_dropped": len(self.numbers_dropped)})


def extract_pdf(path: str, engine: PaddleEngine, pages: list[int] | None = None) -> list[PageOut]:
    doc = pymupdf.open(path)
    todo = pages or range(1, doc.page_count + 1)
    return [engine.page(doc[p - 1]) for p in todo]
