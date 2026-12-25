"""An assessment the app creates must come back, or the plan cannot use a real date.

The plan screen needs the student's own exam date. It could write one and never
read it, so it had to ask for a date it already had. These routes close that, with
the same scoping as the POSTs beside them: a subject that is not the caller's is a
404, because "no exam scheduled" and "not your subject" are different answers.
"""

from __future__ import annotations

import uuid


def _student(client, email):
    from tests.conftest import signup

    res = signup(client, email=email)
    assert res.status_code == 201, res.text
    headers = {"Authorization": f"Bearer {res.json()['tokens']['access_token']}"}
    client.put(
        "/v1/me/academic-profile",
        json={
            "university_slug": "cairo-university",
            "faculty_slug": "engineering",
            "department_slug": "computer-engineering",
            "current_level": 1,
            "current_term_index": 1,
        },
        headers=headers,
    )
    return headers


def _subject(client, headers, title="محاسبة"):
    res = client.post("/v1/me/subjects", json={"title_ar": title, "credit_hours": 3}, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def test_an_assessment_comes_back_soonest_first(client):
    headers = _student(client, "assess-read@example.com")
    subject_id = _subject(client, headers)
    for kind, due in (("final", "2027-01-20T09:00:00Z"), ("midterm", "2026-12-30T09:00:00Z")):
        created = client.post(
            f"/v1/me/subjects/{subject_id}/assessments",
            json={"kind": kind, "title": kind, "due_at": due, "weight_pct": 40},
            headers=headers,
        )
        assert created.status_code == 201, created.text

    res = client.get(f"/v1/me/subjects/{subject_id}/assessments", headers=headers)

    assert res.status_code == 200, res.text
    rows = res.json()
    assert [r["kind"] for r in rows] == ["midterm", "final"]
    assert rows[0]["weight_pct"] == 40
    assert rows[0]["due_at"].startswith("2026-12-30")
    assert set(rows[0]) >= {"id", "kind", "due_at", "weight_pct"}


def test_sessions_come_back_in_the_order_a_week_runs(client):
    headers = _student(client, "sessions-read@example.com")
    subject_id = _subject(client, headers, title="إحصاء")
    for weekday, start in ((3, "11:00"), (1, "09:00")):
        created = client.post(
            f"/v1/me/subjects/{subject_id}/sessions",
            json={"weekday": weekday, "starts_at": start, "ends_at": "12:00"},
            headers=headers,
        )
        assert created.status_code == 201, created.text

    res = client.get(f"/v1/me/subjects/{subject_id}/sessions", headers=headers)

    assert res.status_code == 200, res.text
    assert [s["weekday"] for s in res.json()] == [1, 3]


def test_another_students_subject_is_a_404_not_an_empty_list(client):
    owner = _student(client, "assess-owner@example.com")
    subject_id = _subject(client, owner)
    other = _student(client, "assess-other@example.com")

    for path in ("assessments", "sessions"):
        res = client.get(f"/v1/me/subjects/{subject_id}/{path}", headers=other)
        assert res.status_code == 404, f"{path}: {res.status_code} {res.text}"
