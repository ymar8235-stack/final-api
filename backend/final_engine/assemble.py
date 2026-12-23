"""Turn line-level segments into paragraph-sized evidence units.

The ingest lane emits lines on purpose: a line is what a crop can point at. But a
citation a student can check is a paragraph, and the gates that decide whether we
may answer at all need a unit that can carry a question. So the assembly happens
here, on the consumer side.

Two ways in, in order of preference:
  1. `block_id` from the extractor, when it reports one (PDF text block,
     Tesseract paragraph). That is the producer's own idea of a paragraph, so we
     take it as given. Null is not "one paragraph per line" - those runs fall
     back to geometry.
  2. geometry: consecutive segments on the same page, in reading order, merged
     until they reach a paragraph size.

Rules in both: a unit never crosses a page boundary (a citation is one page), and
table rows and table containers stay atomic - a row is already the thing a
code-lookup question wants to quote, and merging rows would destroy it.
"""
from collections import Counter, OrderedDict

TABLE_KINDS = {"table", "table_row"}
NON_EVIDENCE_KINDS = {"figure", "figure_caption", "table", "table_container"}
NON_EVIDENCE_FLAGS = {"table_container", "table_unparsed", "not_read", "low_confidence"}


def drop_reversed(segments):
    """Remove visual-order Arabic before assembly.

    Detected on the document's own vocabulary: a word whose mirror is far more
    frequent than the word itself is a mirrored word. Dropping those segments
    first keeps one bad line from making a whole paragraph unquotable.
    """
    cnt = Counter()
    for s in segments:
        cnt.update(t for t in (s.get("text") or "").split() if len(t) >= 3)

    kept, dropped = [], 0
    for s in segments:
        toks = [t for t in (s.get("text") or "").split() if len(t) >= 3]
        if len(toks) >= 3:
            mirrored = sum(1 for t in toks
                           if cnt.get(t[::-1], 0) >= 3
                           and cnt.get(t[::-1], 0) >= 2 * max(1, cnt.get(t, 0)))
            if mirrored / len(toks) >= 0.25:
                dropped += 1
                continue
        kept.append(s)
    return kept, dropped


def has_blocks(segments):
    return any(s.get("block_id") for s in segments)


def _unit(buf, index):
    text = " ".join(b["text"] for b in buf).strip()
    heading = ""
    for b in buf:
        if b.get("heading"):
            heading = b["heading"]
    section = ""
    for b in buf:
        if b.get("section_title"):
            section = b["section_title"]
    confs = [b.get("confidence") for b in buf if b.get("confidence") is not None]
    base = dict(buf[0])
    if confs:
        base["confidence"] = min(confs)          # conservative: the weakest line decides
    base.update({
        "id": f"{buf[0]['id']}~u{index}",
        "text": text,
        "n_words": len(text.split()),
        "heading": heading,
        "section_title": section or None,
        "kind": "paragraph" if len(buf) > 1 else buf[0].get("kind", "paragraph"),
        "source_ids": [b["id"] for b in buf],
    })
    return base


def _pages(segments):
    by_page = OrderedDict()
    for s in segments:
        by_page.setdefault(s["page"], []).append(s)
    for page in by_page:
        by_page[page] = sorted(by_page[page], key=lambda s: (s.get("reading_order", s.get("seg", 0)),))
    return by_page


def assemble(segments, target_words=80, max_words=140, min_words=5):
    """Geometry assembly: group by page and reading order."""
    units = []
    for page, items in _pages(segments).items():
        page_units, buf, words = [], [], 0

        def flush():
            nonlocal buf, words
            if buf:
                page_units.append(_unit(buf, len(units) + len(page_units)))
            buf, words = [], 0

        for s in items:
            if s.get("kind", "paragraph") in TABLE_KINDS:
                flush()
                unit = dict(s)
                unit["source_ids"] = [s["id"]]
                page_units.append(unit)
                continue
            if words and words + s.get("n_words", 0) > max_words:
                flush()
            buf.append(s)
            words += s.get("n_words", 0)
            if words >= target_words:
                flush()
        flush()
        units.extend(_merge_tiny(page_units, min_words))
    return units


def assemble_by_block(segments, target_words=80, max_words=140, min_words=5):
    """Use the extractor's own blocks where it reports them, geometry where it does not."""
    units = []
    for page, items in _pages(segments).items():
        page_units, buf, key, words = [], [], None, 0

        def flush():
            nonlocal buf, key, words
            if buf:
                page_units.append(_unit(buf, len(units) + len(page_units)))
            buf, key, words = [], None, 0

        for s in items:
            if s.get("kind", "paragraph") in TABLE_KINDS:
                flush()
                unit = dict(s)
                unit["source_ids"] = [s["id"]]
                page_units.append(unit)
                continue
            bid = s.get("block_id")
            if bid:
                if key is not None and bid != key:
                    flush()
                key = bid
                buf.append(s)
                words += s.get("n_words", 0)
                if words >= max_words:      # a block longer than a paragraph
                    flush()
            else:
                if key is not None:         # leaving a block run
                    flush()
                if words and words + s.get("n_words", 0) > max_words:
                    flush()
                buf.append(s)
                words += s.get("n_words", 0)
                if words >= target_words:
                    flush()
        flush()
        units.extend(_merge_tiny(page_units, min_words))
    return units


def merge_blocks(units, target_words=80, max_words=140):
    """Blocks are atoms, not the final unit: a 15-word block is still a fragment.

    Merge consecutive paragraph units on the same page until they reach a size
    that can carry a question. Table units are never merged.
    """
    out = []
    buf, words = [], 0

    def flush():
        nonlocal buf, words
        if buf:
            if len(buf) == 1:
                out.append(buf[0])
            else:
                base = dict(buf[0])
                text = " ".join(b["text"] for b in buf).strip()
                base.update({"text": text, "n_words": len(text.split()),
                             "id": f"{buf[0]['id']}~m{len(out)}",
                             "source_ids": [i for b in buf for i in b.get("source_ids", [b["id"]])]})
                out.append(base)
        buf, words = [], 0

    for u in units:
        if u.get("kind") in TABLE_KINDS:
            flush()
            out.append(u)
            continue
        if buf and (u["page"] != buf[0]["page"] or words + u.get("n_words", 0) > max_words):
            flush()
        buf.append(u)
        words += u.get("n_words", 0)
        if words >= target_words:
            flush()
    flush()
    return out


def _merge_tiny(page_units, min_words):
    """A two-word block cannot carry a question: fold it into its neighbour."""
    merged = []
    for u in page_units:
        if (merged and u.get("n_words", 0) < min_words
                and merged[-1].get("kind") not in TABLE_KINDS):
            prev = merged[-1]
            prev["text"] = (prev["text"] + " " + u["text"]).strip()
            prev["n_words"] = len(prev["text"].split())
            prev["source_ids"] = prev.get("source_ids", []) + u.get("source_ids", [])
        else:
            merged.append(u)
    return merged


def build(segments, target_words=80, max_words=140):
    """Pick the best available strategy for this document.

    Figures and table containers are dropped first: a figure is a region the
    extractor did not read, and a container is a table's frame rather than a row
    of it. Neither can be quoted as evidence, whatever their confidence says.
    """
    segments = [s for s in segments
                if s.get("kind") not in NON_EVIDENCE_KINDS
                and not (set(s.get("flags") or []) & NON_EVIDENCE_FLAGS)]
    if has_blocks(segments):
        blocks = assemble_by_block(segments, target_words=target_words, max_words=max_words)
        return merge_blocks(blocks, target_words=target_words, max_words=max_words)
    return assemble(segments, target_words=target_words, max_words=max_words)
