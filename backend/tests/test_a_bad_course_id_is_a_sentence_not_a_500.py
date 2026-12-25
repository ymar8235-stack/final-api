"""A catalogue id we do not have is a 422 with a sentence, not a 500.

`course_id` is a foreign key. It used to be checked by nothing: an id that is not
in the catalogue reached the database and came back as an unhandled
IntegrityError, so the one field with a whole-catalogue worth of possible wrong
values was the only one without a refusal. The duplicate check was already a
pre-check; this is the other half.

The refusals a student meets are in Arabic, like every other student string.
"""

from __future__ import annotations

import uuid


def _student(client, email="subjects@example.com"):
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


def test_an_unknown_course_id_is_refused_by_name(client):
    headers = _student(client)

    res = client.post(
        "/v1/me/subjects",
        json={"title_ar": "محاسبة", "course_id": str(uuid.uuid4())},
        headers=headers,
    )

    assert res.status_code == 422, res.text
    assert "الكتالوج" in res.text


def test_the_same_subject_twice_is_refused_in_arabic(client):
    headers = _student(client, email="subjects-dupe@example.com")
    body = {"title_ar": "محاسبة", "credit_hours": 3}

    first = client.post("/v1/me/subjects", json=body, headers=headers)
    second = client.post("/v1/me/subjects", json=body, headers=headers)

    assert first.status_code == 201, first.text
    assert second.status_code == 409, second.text
    assert "موجودة عندك" in second.text
