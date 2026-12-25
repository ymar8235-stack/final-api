"""Al-Azhar is a university in this country, and the wizard has to offer it.

Six universities were seeded and Al-Azhar was not one of them, so a student there
signed up, reached the wizard, and found no university to pick. The names are the
official Arabic ones and the departments are the five the Faculty of Commerce
(boys) lists on its own site - nothing here is invented.
"""

from __future__ import annotations


def test_al_azhar_is_offered_with_its_commerce_faculty(client):
    universities = client.get("/v1/catalog/universities").json()
    azhar = next((u for u in universities if u["slug"] == "al-azhar-university"), None)

    assert azhar is not None, "Al-Azhar must be in the catalogue"
    assert azhar["name_ar"] == "جامعة الأزهر"

    faculties = client.get(f"/v1/catalog/universities/{azhar['id']}/faculties").json()
    commerce = next((f for f in faculties if f["slug"] == "commerce-boys"), None)
    assert commerce is not None
    assert commerce["name_ar"] == "كلية التجارة (بنين)"

    departments = client.get(f"/v1/catalog/faculties/{commerce['id']}/departments").json()
    names = {d["name_ar"] for d in departments}
    assert names == {
        "قسم المحاسبة",
        "قسم إدارة الأعمال",
        "قسم الاقتصاد",
        "قسم الإحصاء",
        "قسم التأمين",
    }


def test_a_student_can_finish_the_wizard_on_al_azhar(client):
    from tests.conftest import signup

    res = signup(client, email="azhar-student@example.com")
    assert res.status_code == 201, res.text
    headers = {"Authorization": f"Bearer {res.json()['tokens']['access_token']}"}

    profile = client.put(
        "/v1/me/academic-profile",
        json={
            "university_slug": "al-azhar-university",
            "faculty_slug": "commerce-boys",
            "department_slug": "accounting",
            "current_level": 1,
            "current_term_index": 1,
        },
        headers=headers,
    )

    assert profile.status_code == 200, profile.text
    assert profile.json()["university_name_raw"] == "جامعة الأزهر"
    assert client.get("/v1/me/stats", headers=headers).status_code == 200
