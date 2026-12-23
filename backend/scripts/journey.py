#!/usr/bin/env python3
"""One command, one student's journey, against a real API.

Not a test suite: a walk-through that prints what the student would see at each
step, so a failure reads as "the upload screen sat on 0% for two minutes" rather
than as an assertion number.

    python3 scripts/journey.py                      # production
    python3 scripts/journey.py --base http://localhost:8011 --pdf some.pdf

Standard library only, so it runs anywhere without installing anything.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEFAULT_BASE = "https://final-api-otnu.onrender.com"
PROFILE = {
    "university_slug": "cairo-university",
    "faculty_slug": "engineering",
    "department_slug": "computer-engineering",
    "current_level": 1,
    "current_term_index": 1,
}


def call(base, method, path, *, token=None, body=None, raw=None, content_type=None, timeout=120):
    url = f"{base}{path}"
    data = None
    headers = {"accept": "application/json", "accept-language": "ar"}
    if raw is not None:
        data = raw
        headers["content-type"] = content_type or "application/octet-stream"
    elif body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["content-type"] = "application/json; charset=utf-8"
    if token:
        headers["authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
            kind = response.headers.get("content-type", "")
            if "json" in kind:
                return response.status, json.loads(payload or b"null")
            return response.status, payload
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        return exc.code, detail


def step(name, ok, detail=""):
    print(f"  [{'ok ' if ok else 'FAIL'}] {name}{(': ' + detail) if detail else ''}")
    return ok


def multipart(field, filename, data, mime):
    boundary = f"----final{uuid.uuid4().hex}"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
        f"Content-Type: {mime}\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    return head + data + tail, f"multipart/form-data; boundary={boundary}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=DEFAULT_BASE)
    parser.add_argument("--pdf", default="tests/fixtures/arabic_notes.pdf")
    parser.add_argument("--wait", type=int, default=600)
    args = parser.parse_args()
    base = args.base.rstrip("/")

    print(f"Journey against {base}")
    status, health = call(base, "GET", "/health", timeout=90)
    if not step("the server answers", status == 200, str(health)[:80]):
        return 1

    email = f"journey-{uuid.uuid4().hex[:8]}@example.com"
    status, auth = call(
        base,
        "POST",
        "/v1/auth/signup",
        body={"email": email, "password": "correct-horse-battery", "display_name": "أحمد", "locale": "ar"},
    )
    if not step("sign up", status == 201, f"{email} ({status})"):
        print(json.dumps(auth, ensure_ascii=False)[:400])
        return 1
    token = auth["tokens"]["access_token"]

    status, profile = call(base, "PUT", "/v1/me/academic-profile", token=token, body=PROFILE)
    if not step("set the academic profile", status == 200, str(status)):
        print(json.dumps(profile, ensure_ascii=False)[:400])
        return 1

    pdf = open(args.pdf, "rb").read()
    payload, ctype = multipart("file", args.pdf.split("/")[-1], pdf, mimetypes.guess_type(args.pdf)[0] or "application/pdf")
    status, upload = call(
        base,
        "POST",
        "/v1/library/documents?kind=textbook&title=" + urllib.parse.quote("كتابي"),
        token=token,
        raw=payload,
        content_type=ctype,
    )
    if not step("upload the book", status in (200, 201, 202), f"{len(pdf)//1024}KB, status {status}"):
        print(str(upload)[:400])
        return 1
    document_id = upload["document_id"]

    started = time.time()
    while time.time() - started < args.wait:
        status, doc = call(base, "GET", f"/v1/library/documents/{document_id}", token=token)
        state = doc.get("status") if isinstance(doc, dict) else "?"
        if state == "ready":
            break
        if state == "failed":
            step("ingest", False, doc.get("job", {}).get("error") or "failed")
            return 1
        time.sleep(5)
    elapsed = time.time() - started
    step("the book is read", state == "ready", f"{elapsed:.0f}s, {doc.get('page_count')} pages")

    status, page = call(base, "GET", f"/v1/library/documents/{document_id}/pages/1", token=token)
    if not isinstance(page, dict):
        step("open page 1", False, f"status {status}: {str(page)[:200]}")
        return 1
    step("open page 1", status == 200, f"{len(page.get('raw_text') or '')} chars, {page.get('method')}")

    status, segments = call(base, "GET", f"/v1/library/documents/{document_id}/pages/1/segments", token=token)
    step("the page has segments", status == 200 and bool(segments), f"{len(segments) if isinstance(segments, list) else 0}")

    crop = None
    if isinstance(segments, list):
        for segment in segments:
            if segment.get("crop_bbox"):
                crop = segment["crop_bbox"]
                break
    if crop:
        query = ",".join(str(v) for v in crop)
        status, image = call(
            base, "GET", f"/v1/library/documents/{document_id}/pages/1/image?box={query}", token=token
        )
        step("the citation crop renders", status == 200 and isinstance(image, bytes), f"{len(image) if isinstance(image, bytes) else 0} bytes")

    status, answer = call(
        base,
        "POST",
        "/v1/study/ask",
        token=token,
        body={"question": "إيه تعريف شدة التيار الكهربائي؟", "document_id": document_id},
        timeout=180,
    )
    if status != 200:
        step("ask a question", False, str(answer)[:300])
        return 1
    citations = answer.get("citations") or []
    step("ask a question", True, f"status={answer.get('status')}, {len(citations)} citations")
    print("\n  What the student sees:")
    print("  " + (answer.get("message") or "").replace("\n", "\n  ")[:700])
    for c in citations[:2]:
        print(f"  citation: page {c.get('file_page')} — {(c.get('quote') or '')[:90]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
