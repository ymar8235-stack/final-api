"""A date a student mistyped must be correctable, and a double tap is not two finals.

There was no way to change or remove an assessment: the app could create one and
that was the end of it, so a mistyped exam date was permanent and a retry after a
timeout left two finals on the same day. These are the three routes that fix it,
and the duplicate rule that stops the second row existing at all.
"""

from __future__ import annotations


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


def _assessment(client, headers, subject_id, due="2026-12-30T09:00:00Z"):
    res = client.post(
        f"/v1/me/subjects/{subject_id}/assessments",
        json={"kind": "final", "title": "الفاينل", "due_at": due, "weight_pct": 50},
        headers=headers,
    )
    return res


def test_the_same_assessment_twice_is_one_row_and_two_status_codes(client):
    headers = _student(client, "assess-dupe@example.com")
    subject_id = _subject(client, headers)

    first = _assessment(client, headers, subject_id)
    second = _assessment(client, headers, subject_id)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    listed = client.get(f"/v1/me/subjects/{subject_id}/assessments", headers=headers).json()
    assert len(listed) == 1


def test_a_mistyped_date_can_be_corrected(client):
    headers = _student(client, "assess-patch@example.com")
    subject_id = _subject(client, headers)
    created = _assessment(client, headers, subject_id).json()

    res = client.patch(
        f"/v1/me/subjects/{subject_id}/assessments/{created['id']}",
        json={"due_at": "2027-01-04T08:00:00Z"},
        headers=headers,
    )

    assert res.status_code == 200, res.text
    assert res.json()["due_at"].startswith("2027-01-04")
    # the fields the patch did not name are untouched
    assert res.json()["kind"] == "final"
    assert res.json()["weight_pct"] == 50


def test_a_wrong_exam_can_be_removed(client):
    headers = _student(client, "assess-delete@example.com")
    subject_id = _subject(client, headers)
    created = _assessment(client, headers, subject_id).json()

    res = client.delete(
        f"/v1/me/subjects/{subject_id}/assessments/{created['id']}", headers=headers
    )

    assert res.status_code == 204
    assert client.get(f"/v1/me/subjects/{subject_id}/assessments", headers=headers).json() == []


def test_another_students_exam_is_a_404_for_patch_and_delete(client):
    owner = _student(client, "assess-own@example.com")
    subject_id = _subject(client, owner)
    created = _assessment(client, owner, subject_id).json()
    other = _student(client, "assess-stranger@example.com")

    patched = client.patch(
        f"/v1/me/subjects/{subject_id}/assessments/{created['id']}",
        json={"due_at": "2027-02-01T08:00:00Z"},
        headers=other,
    )
    deleted = client.delete(
        f"/v1/me/subjects/{subject_id}/assessments/{created['id']}", headers=other
    )

    assert patched.status_code == 404
    assert deleted.status_code == 404
    # and the row is still the owner's, unchanged
    still = client.get(f"/v1/me/subjects/{subject_id}/assessments", headers=owner).json()
    assert still[0]["due_at"].startswith("2026-12-30")
