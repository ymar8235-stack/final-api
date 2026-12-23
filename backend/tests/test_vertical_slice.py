"""The slice that must work end to end: sign up, build the profile, add a subject.

Every assertion here is a claim the founder can check by running the suite.
"""

from __future__ import annotations

from tests.conftest import signup


def test_health(client):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_signup_returns_user_and_tokens(client):
    res = signup(client)
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["user"]["email"] == "ahmed@example.com"
    # Arabic display name survives round trip, unmangled.
    assert body["user"]["display_name"] == "أحمد عمار"
    assert body["tokens"]["access_token"]
    assert body["tokens"]["refresh_token"]
    assert body["tokens"]["expires_in"] == 3600


def test_signup_rejects_duplicate_email_case_insensitively(client):
    assert signup(client, email="Ahmed@Example.com").status_code == 201
    res = signup(client, email="ahmed@example.com")
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "conflict"


def test_signup_rejects_short_password(client):
    res = client.post(
        "/v1/auth/signup",
        json={"email": "x@example.com", "password": "short", "display_name": "اختبار"},
    )
    assert res.status_code == 422


def test_login_rejects_wrong_password(client):
    signup(client)
    res = client.post("/v1/auth/login", json={"email": "ahmed@example.com", "password": "wrong-password"})
    assert res.status_code == 401
    # Same message for unknown email: we do not leak which accounts exist.
    res2 = client.post("/v1/auth/login", json={"email": "nobody@example.com", "password": "wrong-password"})
    assert res2.json()["error"]["message"] == res.json()["error"]["message"]


def test_refresh_rotates_token(client):
    tokens = signup(client).json()["tokens"]
    first = client.post("/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert first.status_code == 200
    # The old refresh token is dead after rotation.
    again = client.post("/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert again.status_code == 401


def test_profile_endpoints_require_auth(client):
    assert client.get("/v1/me/academic-profile").status_code == 401
    assert client.get("/v1/me/subjects").status_code == 401


def test_catalog_is_queryable(client):
    res = client.get("/v1/catalog/universities", params={"country": "EG"})
    assert res.status_code == 200
    names = [u["name_ar"] for u in res.json()]
    assert "جامعة القاهرة" in names


def test_full_slice_signup_profile_subject(client, auth_headers):
    # 1. Walk the catalogue the way the app does: university -> faculty -> department.
    unis = client.get("/v1/catalog/universities", params={"country": "EG"}).json()
    cairo = next(u for u in unis if u["slug"] == "cairo-university")

    faculties = client.get(f"/v1/catalog/universities/{cairo['id']}/faculties").json()
    engineering = next(f for f in faculties if f["slug"] == "engineering")

    departments = client.get(f"/v1/catalog/faculties/{engineering['id']}/departments").json()
    cs_dept = next(d for d in departments if d["slug"] == "computer-engineering")

    programmes = client.get(f"/v1/catalog/departments/{cs_dept['id']}/programmes").json()
    programme = programmes[0]
    assert programme["level_kind"] == "year"
    assert programme["duration_levels"] == 4

    # 2. Create the academic profile from catalogue slugs.
    profile_payload = {
        "country_code": "EG",
        "university_slug": "cairo-university",
        "faculty_slug": "engineering",
        "department_slug": "computer-engineering",
        "programme_slug": programme["slug"],
        "current_level": 2,
        "current_term_index": 1,
        "academic_year": "2026/2027",
        "credit_hours_completed": 34,
        "goal_kind": "gpa_target",
        "goal": "أرفع المعدل التراكمي فوق 3.5",
        "target_gpa": 3.5,
    }
    res = client.put("/v1/me/academic-profile", json=profile_payload, headers=auth_headers)
    assert res.status_code == 200, res.text
    profile = res.json()
    assert profile["university_id"] == cairo["id"]
    assert profile["programme_id"] == programme["id"]
    # Curriculum resolved automatically as the programme's current version.
    assert profile["curriculum_id"] is not None
    assert profile["needs_catalog_review"] is False
    # Total credit hours inherited from the programme, not typed by the student.
    assert profile["credit_hours_required"] == 168
    assert profile["goal"] == "أرفع المعدل التراكمي فوق 3.5"

    # 3. Add a subject.
    subject_payload = {
        "title_ar": "هياكل البيانات",
        "title_en": "Data Structures",
        "code": "CS201",
        "credit_hours": 3,
        "instructor": "د. منى حسن",
        "color_hex": "#2F6FED",
    }
    res = client.post("/v1/me/subjects", json=subject_payload, headers=auth_headers)
    assert res.status_code == 201, res.text
    subject = res.json()
    assert subject["title_ar"] == "هياكل البيانات"
    # Level and term inherited from the profile, not required from the client.
    assert subject["level"] == 2
    assert subject["term_index"] == 1
    assert subject["academic_year"] == "2026/2027"

    # 4. Read it back.
    listed = client.get("/v1/me/subjects", headers=auth_headers).json()
    assert len(listed) == 1
    assert listed[0]["id"] == subject["id"]

    # 5. Add a lecture time and an exam.
    session_res = client.post(
        f"/v1/me/subjects/{subject['id']}/sessions",
        json={
            "kind": "lecture",
            "weekday": 6,
            "starts_at": "09:00:00",
            "ends_at": "10:30:00",
            "location": "مبنى الحاسبات - قاعة 3",
        },
        headers=auth_headers,
    )
    assert session_res.status_code == 201, session_res.text
    assert session_res.json()["weekday"] == 6

    assessment_res = client.post(
        f"/v1/me/subjects/{subject['id']}/assessments",
        json={"kind": "midterm", "due_at": "2026-11-15T09:00:00+02:00", "weight_pct": 30},
        headers=auth_headers,
    )
    assert assessment_res.status_code == 201, assessment_res.text

    detail = client.get("/v1/me/subjects", headers=auth_headers).json()[0]
    assert len(detail["sessions"]) == 1
    assert len(detail["assessments"]) == 1


def test_subject_title_is_normalised_by_the_database(client, auth_headers, db):
    """The trigger, not the application, fills title_ar_normalized."""
    from sqlalchemy import text

    client.put(
        "/v1/me/academic-profile",
        json={
            "university_slug": "cairo-university",
            "faculty_slug": "engineering",
            "department_slug": "computer-engineering",
            "current_level": 1,
            "current_term_index": 1,
        },
        headers=auth_headers,
    )
    client.post(
        "/v1/me/subjects",
        json={"title_ar": "مُقَدِّمَة في الرياضِيَّات", "credit_hours": 3},
        headers=auth_headers,
    )
    row = db.execute(text("SELECT title_ar, title_ar_normalized FROM subjects")).one()
    assert row[0] == "مُقَدِّمَة في الرياضِيَّات"  # display text untouched
    assert row[1] == "مقدمه في الرياضيات"  # harakat stripped, alef and teh marbuta folded


def test_profile_requires_some_university(client, auth_headers):
    res = client.put(
        "/v1/me/academic-profile",
        json={"current_level": 1, "current_term_index": 1},
        headers=auth_headers,
    )
    assert res.status_code == 422


def test_unlisted_university_still_works(client, auth_headers):
    """Launch cannot have every Egyptian university seeded. Signup must not block."""
    res = client.put(
        "/v1/me/academic-profile",
        json={
            "university_name_raw": "جامعة النيل الأزرق التكنولوجية",
            "current_level": 1,
            "current_term_index": 1,
        },
        headers=auth_headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["university_id"] is None
    assert body["university_name_raw"] == "جامعة النيل الأزرق التكنولوجية"
    # Flagged so ops can add it to the catalogue later.
    assert body["needs_catalog_review"] is True


def test_unknown_catalog_slug_is_a_clear_error(client, auth_headers):
    res = client.put(
        "/v1/me/academic-profile",
        json={"university_slug": "not-a-real-university", "current_level": 1, "current_term_index": 1},
        headers=auth_headers,
    )
    assert res.status_code == 422
    assert res.json()["error"]["details"]["field"] == "university_slug"


def test_profile_is_upserted_not_duplicated(client, auth_headers):
    payload = {
        "university_slug": "cairo-university",
        "faculty_slug": "engineering",
        "department_slug": "computer-engineering",
        "current_level": 1,
        "current_term_index": 1,
    }
    first = client.put("/v1/me/academic-profile", json=payload, headers=auth_headers).json()
    second = client.put(
        "/v1/me/academic-profile", json={**payload, "current_level": 3}, headers=auth_headers
    ).json()
    assert first["id"] == second["id"]
    assert second["current_level"] == 3


def test_duplicate_subject_in_same_term_is_rejected(client, auth_headers):
    client.put(
        "/v1/me/academic-profile",
        json={
            "university_slug": "cairo-university",
            "faculty_slug": "engineering",
            "department_slug": "computer-engineering",
            "current_level": 1,
            "current_term_index": 1,
        },
        headers=auth_headers,
    )
    payload = {"title_ar": "الفيزياء", "credit_hours": 3}
    assert client.post("/v1/me/subjects", json=payload, headers=auth_headers).status_code == 201
    dup = client.post("/v1/me/subjects", json=payload, headers=auth_headers)
    assert dup.status_code == 409


def test_subjects_need_a_profile_first(client, auth_headers):
    res = client.post("/v1/me/subjects", json={"title_ar": "الرياضيات"}, headers=auth_headers)
    assert res.status_code == 404


def test_one_student_cannot_touch_another_students_subject(client):
    tokens_a = signup(client, email="a@example.com").json()["tokens"]["access_token"]
    headers_a = {"Authorization": f"Bearer {tokens_a}"}
    tokens_b = signup(client, email="b@example.com").json()["tokens"]["access_token"]
    headers_b = {"Authorization": f"Bearer {tokens_b}"}

    for headers in (headers_a, headers_b):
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
    subject = client.post("/v1/me/subjects", json={"title_ar": "الكيمياء"}, headers=headers_a).json()

    # B cannot see it, and cannot attach a session to it.
    assert client.get("/v1/me/subjects", headers=headers_b).json() == []
    res = client.post(
        f"/v1/me/subjects/{subject['id']}/sessions",
        json={"weekday": 1, "starts_at": "08:00:00", "ends_at": "09:00:00"},
        headers=headers_b,
    )
    assert res.status_code == 404


def test_library_documents_starts_empty(client, auth_headers):
    client.put(
        "/v1/me/academic-profile",
        json={
            "university_slug": "cairo-university",
            "faculty_slug": "engineering",
            "department_slug": "computer-engineering",
            "current_level": 1,
            "current_term_index": 1,
        },
        headers=auth_headers,
    )
    res = client.get("/v1/library/documents", headers=auth_headers)
    assert res.status_code == 200
    assert res.json() == []
