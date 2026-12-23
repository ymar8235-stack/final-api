"""The assistant brain: one path for text and voice, memory across turns,
cited answers, guidance instead of paragraphs, and an honest refusal.

Every reply is built from retrieved passages. The only sentences the assistant
writes itself are conversational glue, and they are marked as such.
"""
import re


from . import arabic, compose, quality, quiz, summary

# Section gate: OFF until the extractor emits `section_title` per segment (asked
# for on Dec 23; the field lands with section_level, from typography). When it is
# on, a quote whose section shares no content word with the question is out of
# scope and the question refuses. When a quote has no section title above it the
# section is unknown and the gate does not fire: unknown structure is not
# evidence against. Measured on the accounting book with the current headings
# (labels like «مثال:» rather than titles) it costs 71-89% of correct answers, so
# it stays off until the titles are real. See tests/experiment_heading_gate.py.
SECTION_GATE = False


def section_allows(section_title, qterms):
    """True when the section above the quote is unknown or shares a content word."""
    if not section_title:
        return True
    st = set(arabic.index_terms(section_title))
    if not st:
        return True
    return bool(st & set(qterms))

FOLLOWUP_CUES = ("وده", "ودي", "وده ليه", "وليه", "ليه", "طب", "يعني", "وبعدين", "بعد كده",
                 "أكمل", "كمل", "وضح", "مش فاهم", "مثال", "تاني", "أكتر", "اكتر", "ده", "دي")
CAUSAL_CUES = ("ليه", "لماذا", "السبب", "اسباب", "أسباب", "بسبب", "عشان", "علشان")
HOWTO_CUES = ("ازاي", "إزاي", "كيف", "خطوات", "خطوة", "أعمل", "اعمل", "أسجل", "اسجل", "أحسب", "احسب", "طريقة")
COMPARE_CUES = ("الفرق", "يفرق", "فرق بين", "مقارنة")
DEFINE_CUES = ("يعني ايه", "يعني إيه", "ايه هو", "إيه هو", "تعريف", "اشرح", "عرف", "معنى")
SUMMARY_CUES = ("لخص", "ملخص", "تلخيص", "ملخصلي")
QUIZ_CUES = ("اختبار", "كويز", "امتحن", "سؤال", "أسئلة", "اسئلة")
NEXTSTEP_CUES = ("وبعدين", "بعد كده", "بعد كدا", "الخطوة اللي بعدها", "وبعدها", "وبعدين؟", "ثم إيه")
PLAN_CUES = ("من فين أبدأ", "منين أبدأ", "ذاكرلي", "خطة", "أبدأ إزاي", "ابدأ ازاي")


class Session:
    """Everything a follow-up needs, in a JSON-serialisable form."""

    FIELDS = ("turns", "topic_terms", "topic_text", "last_page", "last_heading",
              "last_quote", "entity")

    def __init__(self):
        self.turns = []
        self.topic_terms = []
        self.topic_text = ""
        self.last_page = None
        self.last_heading = ""
        self.last_quote = ""
        # what the conversation is currently about: the entity «ده» points to
        self.entity = None          # {"term": index term, "label": Arabic label,
                                    #  "page": int, "page_label": str|None}

    def to_dict(self):
        return {f: getattr(self, f) for f in self.FIELDS}

    @classmethod
    def from_dict(cls, data):
        s = cls()
        if not data:
            return s
        for f in cls.FIELDS:
            if f in data and data[f] is not None:
                setattr(s, f, data[f])
        return s


def is_code_lookup(text):
    """A question about a number, an account code or a ledger reference.

    Kept deliberately narrow: a table row names the code, prose rarely does, so
    only these questions get the table prior. Everything else is unaffected.
    """
    raw = arabic.clean(text)
    if re.search(r"ح\s*/?\s*\d{2,4}", raw):
        return True
    for w in ("رقم الحساب", "رقم حساب", "رمز الحساب", "كود الحساب", "كود"):
        if w in raw:
            return True
    for m in re.finditer(r"\d{2,4}", raw):
        n = int(m.group())
        if not 1900 <= n <= 2100:      # a year is not an account code
            return True
    return False


class Assistant:
    def __init__(self, idx, doc_name="الكتاب"):
        self.idx = idx
        self.doc_name = doc_name
        self.sessions = {}

    # --- helpers ---------------------------------------------------------
    def session(self, sid):
        return self.sessions.setdefault(sid, Session())

    @staticmethod
    def intent(text):
        t = arabic.normalize(text)
        raw = arabic.clean(text)
        if any(c in raw for c in NEXTSTEP_CUES):
            return "nextstep"
        if any(c in raw or c in t for c in PLAN_CUES):
            return "plan"
        if any(c in raw for c in QUIZ_CUES):
            return "quiz"
        if any(c in raw for c in SUMMARY_CUES):
            return "summary"
        if any(c in raw for c in COMPARE_CUES):
            return "compare"
        if any(c in raw for c in HOWTO_CUES):
            return "howto"
        if any(c in raw for c in CAUSAL_CUES):
            return "causal"
        if any(c in raw for c in DEFINE_CUES):
            return "define"
        return "question"

    @staticmethod
    def is_followup(text, qterms, sess):
        if not sess.turns:
            return False
        raw = arabic.clean(text)
        if any(raw.strip().startswith(c) for c in FOLLOWUP_CUES):
            return True
        return len([t for t in qterms if len(t) >= 3]) <= 1

    def _cite(self, page, heading, label=None):
        """One short locator: the printed number when we have it, the file page when not."""
        if label and str(label) == str(page):
            where = f"ص. {page}"
        elif label:
            where = f"ص. {label} من الكتاب (صفحة الملف {page})"
        else:
            where = f"ص. {page} من ملف الكتاب"
        h = heading.strip(" :") if heading else ""
        return f"{where} ({h})" if h else where

    def _cite_short(self, page, label=None):
        return f"ص. {label} من الكتاب" if label else f"ص. {page} من ملف الكتاب"

    @staticmethod
    def _label_from_quote(quote):
        """The quoted line usually names its subject before a colon."""
        q = quote.strip("«» \u200f")
        if ":" not in q[:80]:
            return ""
        parts = q.split(":")
        head = parts[0]
        if head.strip() in ("أولا", "ثانيا", "ثالثا", "رابعا", "خامسا", "سادسا", "سابعا", "ثامنا") and len(parts) > 1:
            head = parts[1]
        head = re.sub(r"^[\-\u2013\u2014\u2212\u2022\s0-9\u0660-\u0669]+", "", head)
        head = re.sub(r"\([^)]*\)", "", head).strip()
        ordinal = ("أولا", "ثانيا", "ثالثا", "رابعا", "خامسا", "سادسا", "سابعا", "ثامنا", "تاسعا", "عاشرا")
        for w in ordinal:
            if head.startswith(w) and len(head.split()) > 1:
                head = head[len(w):].strip(" :-")
                break
        head = re.sub(r"\s*(تعريف|تعريفه|تعريفها)$", "", head).strip()
        if 1 <= len(head.split()) <= 6:
            return head
        return ""

    def _bind_entity(self, sess):
        """Name the thing «ده» points to, so the follow-up is not a cold search."""
        e = sess.entity
        if not e or not e.get("term"):
            return ""
        where = self._cite_short(e["page"], e.get("page_label"))
        label = e.get("label") or e["term"]
        return f"بخصوص «{label}» اللي كنا بنتكلم عنه ({where}):"

    def _next_step(self, page, heading):
        """The book's own next page after this one - the step, not a lecture."""
        later = [s for s in self.idx.segments if s["page"] > page and s["heading"] and s["heading"] != heading]
        if not later:
            return None
        close = [s for s in later if s["page"] - page <= 4]
        nxt = close[0] if close else later[0]
        return {"page": nxt["page"], "heading": nxt["heading"]}

    # --- main entry ------------------------------------------------------
    def ask(self, text, session_id="default", source="text", sess=None):
        sess = sess if sess is not None else self.session(session_id)
        intent = self.intent(text)
        qt = self.idx.query_terms(text)
        qterms = [t for t in qt["terms"] if len(t) >= 2]
        unresolved, soft = qt["unresolved"], qt["soft"]
        followup = self.is_followup(text, qterms, sess)
        used_terms = list(qterms)
        page_window = None
        search_text = text
        if followup and sess.topic_terms:
            fresh = [t for t in qterms if len(t) >= 3 and t not in arabic.CUE_STOP]
            used_terms = fresh + [t for t in sess.topic_terms if t not in fresh]
            search_text = sess.topic_text + " " + " ".join(fresh)
            if intent in ("causal", "howto", "question", "define"):
                page_window = sess.last_page

        sess.turns.append({"role": "student", "text": text, "source": source, "intent": intent})

        prefer_table = is_code_lookup(text)
        if intent == "nextstep":
            out = self._nextstep(sess)
        elif intent == "summary":
            out = self._summary(text, sess)
        elif intent == "quiz":
            out = self._quiz(text, sess)
        elif intent == "plan":
            out = self._plan(text, sess)
        else:
            if intent == "compare":
                out = self._compare(text, sess)
            else:
                out = self._answer(search_text, used_terms, unresolved, soft, intent,
                                   page_window, sess, followup, prefer_table)

        # remember what the conversation is about
        if out.get("citations"):
            c0 = out["citations"][0]
            sess.last_page = c0["page"]
            sess.last_heading = c0.get("heading", "")
            sess.last_quote = c0.get("quote", "")
            if not followup:
                sess.entity = {
                    "term": out.get("_entity_term") or (used_terms[0] if used_terms else None),
                    "label": out.get("_entity_label") or self._label_from_quote(c0.get("quote", "")),
                    "page": c0["page"],
                    "page_label": c0.get("page_label"),
                }
        if not followup:
            new_topic = [t for t in qterms if len(t) >= 3]
            if new_topic:
                sess.topic_terms = new_topic
                sess.topic_text = text
        sess.turns.append({"role": "assistant", "text": out["reply"], "intent": out.get("intent", intent)})
        out["followup"] = followup
        out["session_terms"] = sess.topic_terms
        return out

    # --- public surface ---------------------------------------------------
    def answer_question(self, question, session_state=None):
        """One question in, one answer object out. The caller owns the state."""
        sess = Session.from_dict(session_state)

        # The whole book may be unreadable: say that, never "not found".
        if quality.document_is_unreadable(getattr(self.idx, "doc_quality", {}) or {}):
            conf = self.idx.doc_quality["mean_confidence"]
            return self._unreadable_document(conf, sess)

        out = self.ask(question, sess=sess)
        debug = out.get("debug") or {}
        refused = out.get("intent") == "refused"
        citations = [
            {"page": c["page"], "page_label": c.get("page_label"),
             "heading": c.get("heading") or "", "quote": c.get("quote") or "",
             "section_title": c.get("section_title")}
            for c in out.get("citations", [])
        ]
        # By construction, not by hope: an answered result must carry at least one
        # citation with a real page and a non-empty quote. Anything else is a
        # contract breach, and we would rather refuse than serve a bare claim.
        if not refused and not all(isinstance(c["page"], int) and c["page"] >= 1
                                   and c["quote"].strip() for c in citations):
            refused = True
            out["refusal"] = {"reason": "no_citation", "unknown": [], "nearest": []}
            out["reply"] = ("مش معايا نص من الكتاب أثبت بيه الإجابة دي، فمش هألفها. "
                            "جرب تسأل بصيغة تانية أو ابعتلي رقم الصفحة.")
            citations = []
        # Section gate (off by default): the section above a quote must share a
        # content word with the question, or the quote is out of scope.
        if SECTION_GATE and not refused:
            qt = arabic.index_terms(question)
            off = [c for c in citations if not section_allows(c.get("section_title"), qt)]
            if off:
                refused = True
                out["refusal"] = {"reason": "section_mismatch", "unknown": [],
                                  "nearest": [{"page": c["page"], "page_label": c.get("page_label"),
                                               "heading": c.get("section_title") or "",
                                               "snippet": ""} for c in off]}
                out["reply"] = ("الحتة اللي في الكتاب دي بتتكلم في موضوع تاني، "
                                "فمش هأجاوب من غير ما ألاقي نص في نفس الموضوع.")
                citations = []

        # A page we could not read is not a page that does not say it.
        if not refused:
            q = (getattr(self.idx, "page_quality", {}) or {}).get(citations[0]["page"]) if citations else None
            if quality.page_is_unreadable(q):
                return self._unreadable_page(q, citations, sess)
        elif not out.get("citations"):
            near = (out.get("refusal") or {}).get("nearest") or []
            bad = [n for n in near
                   if quality.page_is_unreadable((getattr(self.idx, "page_quality", {}) or {}).get(n.get("page")))]
            if bad:
                return self._unreadable_page(
                    (getattr(self.idx, "page_quality", {}) or {}).get(bad[0]["page"]),
                    [{"page": n["page"], "page_label": n.get("page_label"),
                      "heading": n.get("heading", ""), "quote": ""} for n in near], sess)

        entity = sess.entity
        binding = None
        if out.get("followup") and entity:
            binding = {"label": entity.get("label") or entity.get("term"),
                       "page": entity.get("page"), "page_label": entity.get("page_label")}
        return {
            "status": "refused" if refused else "answered",
            "text": out["reply"],
            "citations": citations,
            "binding": binding,
            "intent": out.get("intent"),
            "followup": bool(out.get("followup")),
            "unreadable": out.get("unreadable"),
            "refusal": None if not refused else {
                "reason": (out.get("refusal") or {}).get("reason", debug.get("reason", "no_evidence")),
                "unknown": (out.get("refusal") or {}).get("unknown", debug.get("unknown", [])),
                "nearest": (out.get("refusal") or {}).get("nearest", debug.get("near", [])),
            },
            "session_state": sess.to_dict(),
        }

    # --- the third state --------------------------------------------------
    def _unreadable_payload(self, scope, page=None, confidence=None, unreadable=0, nearest=None):
        return {"status": "unreadable", "citations": [], "refusal": None,
                "unreadable": {"scope": scope, "page": page,
                               "page_label": (nearest[0].get("page_label") if nearest else None),
                               "confidence": confidence,
                               "unreadable_segments": unreadable,
                               "nearest": nearest or []}}

    def _unreadable_document(self, conf, sess):
        text = ("النسخة اللي رفعتها من الكتاب مش واضحة كفاية عندي، ومش هجاوب منها. "
                "الإجابة من كتاب مش مقروء بتبقى تخمين، وأنا مش هخمن في مادتك. "
                "لو فيه نسخة أوضح أو صور للصفحات، ارفعها وأنا أقراها من جديد.")
        out = self._unreadable_payload("document", confidence=conf)
        out.update({"text": text, "intent": "unreadable", "followup": False,
                    "binding": None, "session_state": sess.to_dict()})
        return out

    def _unreadable_page(self, rec, citations, sess):
        page = (rec or {}).get("page") or (citations[0]["page"] if citations else None)
        label = (rec or {}).get("page_label") or (citations[0].get("page_label") if citations else None)
        conf = (rec or {}).get("mean_confidence")
        bad = (rec or {}).get("unreadable_segments") or 0
        where = f"ص. {label}" if label else f"ص. {page}"
        text = (f"{where} هي اللي فيها الإجابة، بس مش واضحة كفاية عندي، فمش هقتبس منها. "
                "مش هقول إن الكتاب مش فيه الإجابة، لأن المشكلة في القراءة مش في الكتاب. "
                "لو تقدر ترفع نسخة أوضح أو تصور الصفحة دي، هقراها وأجاوبك عليها.")
        out = self._unreadable_payload("page", page=page, confidence=conf, unreadable=bad,
                                       nearest=[{"page": page, "page_label": label,
                                                 "heading": (rec or {}).get("heading", ""),
                                                 "snippet": ""}])
        out.update({"text": text, "intent": "unreadable", "followup": False,
                    "binding": None, "session_state": sess.to_dict()})
        return out

    # --- handlers --------------------------------------------------------
    def _answer(self, text, qterms, unresolved, soft, intent, page_window, sess, followup,
                prefer_table=False):
        res = compose.answer(self.idx, text, qterms, unresolved=unresolved, soft=soft,
                             page_window=page_window, intent=intent, prefer_table=prefer_table)
        if res["status"] == "refused":
            near = res["near"]
            near_txt = " / ".join(f"ص. {n['page']}: {n['snippet'][:60]}" for n in near)
            if res.get("reason") == "core_term_missing":
                w = res["unknown"][0]
                reply = (
                    f"أقرب صفحة لقيتها مش بتتكلم عن «{w}» تحديدًا، فمش هجاوب من دماغي.\n"
                    f"أقرب حاجة: {near_txt}\n"
                    "لو السؤال في فصل تاني، ابعتلي اسمه أو رقم الصفحة."
                )
            elif res.get("reason") == "code_lookup_without_row":
                reply = (
                    "الرقم أو الكود ده موجود في جدول في الكتاب، والجدول ده مش مقروء عندي "
                    "بشكل يخليني أنقل منه سطر كامل، فمش هأديك رقم من غير ما أوريك مكانه.\n"
                    f"أقرب حاجة لقيتها: {near_txt}\n"
                    "لو تقدر ترفع نسخة أوضح من الصفحة، هقرا الجدول وأجاوب."
                )
            elif res.get("reason") == "term_not_in_book":
                words = "، ".join(f"«{w}»" for w in res["unknown"][:2])
                reply = (
                    f"كلمة {words} مش موجودة في الكتاب اللي مرفوع عندي، فمش هجاوب من دماغي.\n"
                    f"أقرب حاجة لقيتها: {near_txt}\n"
                    "لو الموضوع في فصل تاني، ابعتلي اسمه أو رقم الصفحة."
                )
            else:
                reply = (
                    "مفيش نص في المادة بيجاوب على السؤال ده، فمش هجاوب من دماغي.\n"
                    f"أقرب حاجة لقيتها: {near_txt}\n"
                    "لو السؤال في فصل تاني، ابعتلي اسمه أو رقم الصفحة."
                )
            return {"reply": reply, "intent": "refused", "citations": [], "debug": res}

        p = res["primary"]
        if res.get("mode") == "two_sides" and res.get("supporting"):
            s2 = res["supporting"]
            lines = ["فيه مكانين في الكتاب بيتكلموا عن السؤال ده:"]
            lines.append(f"• {self._cite(p['page'], p['heading'], p.get('page_label'))}: «{p['quote']}»")
            lines.append(f"• {self._cite(s2['page'], s2['heading'], s2.get('page_label'))}: «{s2['quote']}»")
            citations = [
                {"page": p["page"], "page_label": p.get("page_label"), "heading": p["heading"],
                 "quote": p["quote"], "section_title": p.get("section_title")},
                {"page": s2["page"], "page_label": s2.get("page_label"), "heading": s2["heading"],
                 "quote": s2["quote"], "section_title": s2.get("section_title")},
            ]
            if followup:
                bind = self._bind_entity(sess)
                if bind:
                    lines.insert(0, bind)
            return {"reply": "\n".join(lines), "intent": intent, "citations": citations, "debug": res}
        lines = [f"{self._cite(p['page'], p['heading'], p.get('page_label'))}: «{p['quote']}»"]
        citations = [{"page": p["page"], "page_label": p.get("page_label"),
                      "heading": p["heading"], "quote": p["quote"],
                      "section_title": p.get("section_title")}]
        if res.get("supporting"):
            s = res["supporting"]
            lines.append(f"وكمان {self._cite(s['page'], s['heading'], s.get('page_label'))}: «{s['quote']}»")
            citations.append({"page": s["page"], "page_label": s.get("page_label"),
                              "heading": s["heading"], "quote": s["quote"],
                              "section_title": s.get("section_title")})

        if intent == "howto":
            nxt = self._next_step(p["page"], p["heading"])
            if nxt:
                lines.append(f"الخطوة اللي بعدها في الكتاب: {nxt['heading']} — ص. {nxt['page']}.")
        if followup:
            bind = self._bind_entity(sess)
            if bind:
                lines.insert(0, bind)
        return {"reply": "\n".join(lines), "intent": intent, "citations": citations, "debug": res}

    def _nextstep(self, sess):
        """«وبعدين؟» -> the book's own next section after the entity we were on."""
        e = sess.entity
        if not e:
            return {"reply": "لسه ما اتكلمناش عن حاجة معينة، فمش عارف أكمل على إيه. "
                             "اسألني عن مصطلح أو صفحة وأنا أكمل معاك من الكتاب.",
                    "intent": "refused", "citations": [],
                    "refusal": {"reason": "no_candidates", "unknown": [], "nearest": []}}
        nxt = self._next_step(e["page"], e.get("label") or "")
        head = self._bind_entity(sess)
        seg = next((x for x in self.idx.segments if x["page"] == nxt["page"]), None) if nxt else None
        quote = compose.trim(seg["text"], 220)[0] if seg else ""
        if not nxt or not quote:
            label = e.get("label") or e.get("term") or "الموضوع ده"
            reply = (head + f"\nوصلنا لآخر حاجة في الكتاب عن «{label}»: مفيش قسم بعده "
                            f"يغطي الموضوع ده. لو تحب، اسألني عن مصطلح تاني أو ابعتلي رقم صفحة.")
            return {"reply": reply, "intent": "refused", "citations": [],
                    "refusal": {"reason": "end_of_material", "unknown": [],
                                "nearest": [{"page": e["page"], "page_label": e.get("page_label"),
                                             "heading": sess.last_heading or "",
                                             "snippet": compose.trim(sess.last_quote or "", 120)[0]}]}}
        reply = (head + f"\nالخطوة اللي بعدها في الكتاب: {nxt['heading']} — "
                 f"{self._cite_short(nxt['page'], seg.get('page_label'))}:\n«{quote}»")
        return {"reply": reply, "intent": "nextstep",
                "citations": [{"page": nxt["page"], "page_label": seg.get("page_label"),
                               "heading": nxt["heading"], "quote": quote}]}

    def _compare(self, text, sess):
        """Two sides, each quoted from its own evidence, labelled.

        Same rendering as the two-evidence answer: the student sees what the book
        says about each side, with a locator for each, and no sentence invented to
        join them.
        """
        raw = arabic.clean(text)
        m = re.search(r"بين\s+(.+?)\s+(?:و|وال|و\s*ال)(.+)", raw)
        sides = [m.group(1).strip(" ؟?"), m.group(2).strip(" ؟?")] if m else []
        if len(sides) < 2:
            qt = self.idx.query_terms(text)
            return self._answer(text, qt["terms"], qt["unresolved"], qt["soft"],
                                "compare", None, sess, False)

        found, missing = [], []
        for side in sides:
            qt = self.idx.query_terms(side)
            res = compose.answer(self.idx, side, qt["terms"], unresolved=qt["unresolved"],
                                 soft=qt["soft"], intent="compare")
            if res["status"] == "answered":
                p = res["primary"]
                found.append({"side": side, "page": p["page"], "page_label": p.get("page_label"),
                              "heading": p["heading"], "quote": p["quote"]})
            else:
                missing.append(side)

        # the same quote twice is not a comparison
        if len(found) == 2 and found[0]["quote"] == found[1]["quote"]:
            alt = None
            head = [t for t in self.idx.query_terms(found[1]["side"])["terms"]]
            for unit in self.idx.segments:
                if unit["page"] != found[1]["page"] or unit["text"] == found[0]["quote"]:
                    continue
                for sent in compose.sentences(unit["text"]):
                    terms = set(arabic.index_terms(sent))
                    if not (any(arabic.present(t, terms) for t in head) and len(sent.split()) >= 5):
                        continue
                    candidate = compose.trim(compose.focus(sent, head))[0]
                    if ("|" in candidate and len(candidate.split()) < 12) or compose.looks_tabular(candidate):
                        continue
                    alt = {"side": found[1]["side"], "page": unit["page"],
                           "page_label": unit.get("page_label"), "heading": unit["heading"],
                           "quote": candidate}
                    break
                if alt:
                    break
            if alt and alt["quote"] != found[0]["quote"]:
                found[1] = alt
            else:
                missing.append(found[1]["side"])
                found = found[:1]

        if not found:
            return {"reply": "مش لاقي نص واضح في الكتاب عن أي من الناحيتين، فمش هقارن من دماغي.\n"
                             "لو فيه فصل معين، ابعتلي اسمه.",
                    "intent": "refused", "citations": [],
                    "refusal": {"reason": "low_coverage", "unknown": [], "nearest": []}}

        lines = ["الكتاب بيقول إيه عن كل ناحية:"]
        cites = []
        for f in found:
            lines.append(f"• «{f['side']}» — {self._cite(f['page'], f['heading'], f.get('page_label'))}: «{f['quote']}»")
            cites.append({"page": f["page"], "page_label": f.get("page_label"),
                          "heading": f["heading"], "quote": f["quote"]})
        for side in missing:
            lines.append(f"• «{side}»: مش لاقي له نص واضح في الكتاب.")
        return {"reply": "\n".join(lines), "intent": "compare", "citations": cites}

    def _summary(self, text, sess):
        hint = text
        if not any(k in text for k in ("الفصل", "المحور", "الباب")) and sess.last_heading:
            hint = sess.last_heading
        s = summary.summarize(self.idx, hint)
        if s["status"] != "ok" or not s.get("points"):
            return {"reply": "مش لاقي الفصل ده في الكتاب، ومش هألف ملخص من عندي. "
                             "قولي اسمه زي ما هو مكتوب في الفهرس.",
                    "intent": "refused", "citations": [],
                    "refusal": {"reason": "no_candidates", "unknown": [], "nearest": []}}
        lines = [f"ملخص {s['chapter']} (ص. {s['pages']}) — كل نقطة مقتبسة من الكتاب بصفحتها:"]
        cites = []
        for i, pt in enumerate(s["points"], 1):
            lines.append(f"{i}. ص. {pt['page']}: «{pt['text']}»")
            cites.append({"page": pt["page"], "heading": s["chapter"], "quote": pt["text"]})
        return {"reply": "\n".join(lines), "intent": "summary", "citations": cites, "debug": s}

    def _quiz(self, text, sess):
        hint = text if ("الفصل" in text or "المحور" in text) else (sess.last_heading or text)
        q = quiz.make_quiz(self.idx, hint)
        if q["status"] != "ok" or not q.get("source_sentence"):
            return {"reply": "مش لاقي تعريفات كفاية في الفصل ده أعمل منها سؤال، "
                             "فمش هألف سؤال من برا الكتاب.",
                    "intent": "refused", "citations": [],
                    "refusal": {"reason": "no_candidates", "unknown": [], "nearest": []}}
        opts = "\n".join(f"{chr(1571+i)}. {o}" for i, o in enumerate(q["options"]))
        reply = (
            f"سؤال من {q['chapter']}:\n{q['question']}\n{opts}\n"
            f"(الإجابة من ص. {q['page']} — قولي اختيارك وأنا أقولك صح ولا لأ.)"
        )
        return {
            "reply": reply,
            "intent": "quiz",
            "citations": [{"page": q["page"], "heading": q["chapter"], "quote": q["source_sentence"]}],
            "quiz": q,
        }

    def _plan(self, text, sess):
        heading, segs = summary.chapter_segments(self.idx, text or sess.last_heading)
        if not segs:
            return {"reply": "مش لاقي الفصل ده في الكتاب، فمش هألف خطة من عندي. "
                             "ابعتلي اسم الفصل زي ما هو مكتوب في الفهرس.",
                    "intent": "refused", "citations": [],
                    "refusal": {"reason": "no_candidates", "unknown": [], "nearest": []}}
        seen, steps = set(), []
        for s in segs:
            if s["heading"] and s["heading"] not in seen:
                seen.add(s["heading"])
                steps.append(s)
        steps = steps[:8]
        if not steps:
            return {"reply": "الفصل موجود بس مش لاقي فيه عناوين أقسام أعمل منها خطة.",
                    "intent": "refused", "citations": [],
                    "refusal": {"reason": "no_candidates", "unknown": [], "nearest": []}}
        lines = [f"خطة {heading} من الكتاب نفسه:"]
        for i, sg in enumerate(steps, 1):
            lines.append(f"{i}. {self._cite_short(sg['page'], sg.get('page_label'))}: {sg['heading']}")
        return {
            "reply": "\n".join(lines),
            "intent": "plan",
            "citations": [{"page": sg["page"], "page_label": sg.get("page_label"),
                           "heading": sg["heading"],
                           "quote": compose.trim(sg["text"], 160)[0]} for sg in steps[:2]],
        }
