#!/usr/bin/env python3
"""One chapter, end to end, against a real model.

This is the first thing to run when a key exists. It does not build a booklet; it
answers the questions a booklet cannot answer until one chapter has been read by
a person:

    - does the model follow the JSON contract at all
    - how long does one chapter take, and how many tokens does it cost
    - does the writing read like a مذكرة or like a summary
    - what does the verifier catch on the model's own output

    python3 scripts/booklet_smoke.py --segments out/amgs.json --chapter 1 \
        --student "أحمد عمار" --out /tmp/one-chapter.pdf

There is a second mode, and it is the one that matters first: the deployed API.
The key never leaves the server, so the first real chapter is an HTTP call and
not a local process.

    python3 scripts/booklet_smoke.py --base-url https://final-api.onrender.com \
        --token "$STUDENT_TOKEN" --document-id <uuid> --out /tmp/one-chapter.pdf

It posts the booklet request, polls the job the way the app does, prints every
stage as it changes, and downloads the PDF when the job is done. On a failure it
prints the job's own Arabic error, which is what the student sees.

With no key it prints exactly what is missing and exits 2, so a CI step that runs
it before a key exists fails loudly instead of silently skipping.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from final_engine import booklet, booklet_agent, booklet_render, booklet_spec, llm  # noqa: E402


def _remote(args) -> int:
    """The deployed path: ask over HTTP, poll the job, download the PDF."""
    import urllib.error
    import urllib.request

    if not args.token or not args.document_id:
        print("remote mode needs --token and --document-id")
        return 2

    base = args.base_url.rstrip("/")
    if not base.endswith("/v1"):
        base = base + "/v1"
    url = f"{base}/library/documents/{args.document_id}/booklet"
    headers = {"authorization": f"Bearer {args.token}", "content-type": "application/json"}

    def call(method: str, target: str):
        data = b"{}" if method == "POST" else None
        request = urllib.request.Request(target, method=method, headers=headers, data=data)
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    # Refuse to ask for a chapter until the document itself says it is ready.
    # An ingest job reporting 100% is not the same thing: a smoke test that
    # trusts a progress bar it cannot verify is a smoke test that lies.
    doc_status, doc_body = call("GET", f"{base}/library/documents/{args.document_id}")
    if doc_status >= 400:
        print("document", doc_status, doc_body[:300].decode("utf-8", "replace"))
        return 1
    document = json.loads(doc_body)
    if document.get("status") != "ready":
        print(f"document is {document.get('status')!r}, not ready: not asking for a chapter")
        print(json.dumps(document, ensure_ascii=False)[:400])
        return 2
    print(f"document ready: {document.get('page_count')} pages, "
          f"chapters_ready={document.get('chapters_ready')}, has_booklet={document.get('has_booklet')}")

    status, body = call("POST", url)
    print("POST", status, body[:400].decode("utf-8", "replace"))
    if status >= 400:
        return 1

    started = time.time()
    last = None
    while True:
        status, body = call("GET", url)
        if status >= 400:
            print("GET", status, body[:400].decode("utf-8", "replace"))
            return 1
        job = json.loads(body)
        stage = (job.get("status"), job.get("stage"), job.get("progress_pct"))
        if stage != last:
            print(f"  {str(job.get('status')):8} {str(job.get('stage') or '-'):10} "
                  f"{job.get('progress_pct') or 0:3}%  {time.time() - started:.0f}s")
            last = stage
        if job.get("status") == "done":
            print("done:", json.dumps(job, ensure_ascii=False)[:600])
            # The model is the single most important fact about a generated
            # chapter: it says whether the strong model was reachable or whether
            # the chain fell through to a lite one.
            chapter_status, chapter_body = call("GET", f"{url}/chapter")
            if chapter_status == 200:
                chapter = json.loads(chapter_body)
                print("model:", chapter.get("model") or "(not recorded)")
                print("sections:", len(chapter.get("sections") or []),
                      "definitions:", len(chapter.get("definitions") or []),
                      "questions:", len(chapter.get("questions") or []))
                if args.out:
                    with open(args.out.replace(".pdf", ".json"), "w", encoding="utf-8") as fh:
                        json.dump(chapter, fh, ensure_ascii=False, indent=2)
            else:
                print("chapter route:", chapter_status, chapter_body[:200].decode("utf-8", "replace"))
            break
        if job.get("status") == "failed":
            print("failed:", job.get("error") or "(no message)")
            return 1
        time.sleep(args.poll_seconds)

    if args.out:
        status, pdf = call("GET", f"{url}/pdf")
        if status != 200:
            print("download", status, pdf[:200].decode("utf-8", "replace"))
            return 1
        with open(args.out, "wb") as fh:
            fh.write(pdf)
        print(f"wrote {args.out} ({len(pdf)} bytes)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--segments", default="", help="ingest contract JSON (local mode)")
    ap.add_argument("--base-url", default="", help="deployed API, e.g. https://x.onrender.com")
    ap.add_argument("--token", default="", help="student bearer token for the remote API")
    ap.add_argument("--document-id", default="", help="document to build a booklet for")
    ap.add_argument("--poll-seconds", type=int, default=4)
    ap.add_argument("--chapter", type=int, default=1)
    ap.add_argument("--student", default="أحمد عمار")
    ap.add_argument("--brief", default="{}", help="JSON brief, e.g. '{\"pages\": 40}'")
    ap.add_argument("--repairs", type=int, default=1)
    ap.add_argument("--out", default="", help="write the one-chapter PDF here")
    args = ap.parse_args()

    if args.base_url:
        return _remote(args)

    if not args.segments:
        print("nothing to do: pass --segments for a local run or --base-url for the API")
        return 2

    if not llm.configured():
        print("no model configured: set FINAL_LLM_PROVIDER and FINAL_LLM_API_KEY")
        print("provider:", llm.provider_label())
        return 2

    raw = json.load(open(args.segments, encoding="utf-8"))
    segments = raw["segments"] if isinstance(raw, dict) else raw
    pages = (raw.get("document") or {}).get("page_count") or max(s["page"] for s in segments)
    brief = booklet_spec.normalize(json.loads(args.brief))

    spans = booklet.chapter_spans(segments)
    span = next((s for s in spans if s["n"] == args.chapter), None)
    if span is None:
        print(f"no chapter {args.chapter} in this book; it has {len(spans)} chapters")
        return 1

    pages_text = booklet_agent.pages_from_segments(segments)
    text = booklet_agent.chapter_text(pages_text, span["page"], span["page_end"])
    print(f"chapter {span['n']}: {span['title_ar']} (pp {span['page']}-{span['page_end']}), "
          f"{len(text)} chars, provider {llm.provider_label()}")

    started = time.time()
    chapter, report = booklet_agent.write_chapter(
        n=span["n"],
        title_ar=span["title_ar"],
        page_start=span["page"],
        page_end=span["page_end"],
        text=text,
        brief=brief,
        book_title=raw.get("document", {}).get("source_file", "الكتاب") if isinstance(raw, dict) else "الكتاب",
        max_repairs=args.repairs,
    )
    elapsed = time.time() - started

    print(json.dumps(
        {
            "seconds": round(elapsed, 1),
            "verdict": "shipped" if chapter else "dropped",
            "repairs": report.get("repairs"),
            "failures": report.get("failures"),
            "sections": len((chapter or {}).get("sections") or []),
            "questions": len((chapter or {}).get("questions") or []),
        },
        ensure_ascii=False,
        indent=1,
    ))
    if not chapter:
        return 1

    if args.out:
        model = {
            "title_ar": "المحاسبة المالية",
            "title_en": "",
            "student": args.student,
            "source": {"pages": pages},
            "brief": brief,
            "chapters": [chapter],
            "totals": booklet_spec.totals({"chapters": [chapter]}),
        }
        booklet_render.to_pdf(booklet_render.html(model), args.out)
        print("pdf:", args.out, booklet_render.page_count(args.out), "pages")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
