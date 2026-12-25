"""Seed the catalogue with a real starting slice of Egyptian academia.

Idempotent: safe to run repeatedly. It seeds enough to prove the shape,
including BOTH level systems (year based and credit hour based), because that
is the case the data model exists to handle.

Run:  python -m scripts.seed_catalog
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.catalog.models import (
    Country,
    Course,
    Curriculum,
    CurriculumTerm,
    Department,
    Faculty,
    Programme,
    University,
)

EGYPT = {
    "iso2": "EG",
    "iso3": "EGY",
    "name_ar": "مصر",
    "name_en": "Egypt",
    "default_locale": "ar",
    "timezone": "Africa/Cairo",
}

UNIVERSITIES = [
    {
        "slug": "cairo-university",
        "name_ar": "جامعة القاهرة",
        "name_en": "Cairo University",
        "kind": "public",
        "city": "الجيزة",
    },
    {
        "slug": "ain-shams-university",
        "name_ar": "جامعة عين شمس",
        "name_en": "Ain Shams University",
        "kind": "public",
        "city": "القاهرة",
    },
    {
        "slug": "alexandria-university",
        "name_ar": "جامعة الإسكندرية",
        "name_en": "Alexandria University",
        "kind": "public",
        "city": "الإسكندرية",
    },
    {
        "slug": "mansoura-university",
        "name_ar": "جامعة المنصورة",
        "name_en": "Mansoura University",
        "kind": "public",
        "city": "المنصورة",
    },
    {
        "slug": "assiut-university",
        "name_ar": "جامعة أسيوط",
        "name_en": "Assiut University",
        "kind": "public",
        "city": "أسيوط",
    },
    {
        "slug": "al-azhar-university",
        "name_ar": "جامعة الأزهر",
        "name_en": "Al-Azhar University",
        "kind": "public",
        "city": "القاهرة",
    },
    {
        "slug": "helwan-university",
        "name_ar": "جامعة حلوان",
        "name_en": "Helwan University",
        "kind": "public",
        "city": "القاهرة",
    },
]

# university slug -> faculties -> departments -> programmes
STRUCTURE = {
    "cairo-university": {
        "engineering": {
            "name_ar": "كلية الهندسة",
            "name_en": "Faculty of Engineering",
            "departments": {
                "computer-engineering": {
                    "name_ar": "قسم هندسة الحاسبات",
                    "name_en": "Computer Engineering",
                    "programmes": [
                        {
                            "slug": "computer-engineering",
                            "name_ar": "هندسة الحاسبات",
                            "name_en": "Computer Engineering",
                            "level_kind": "year",
                            "duration_levels": 4,
                            "terms_per_level": 2,
                            "total_credit_hours": 168,
                        },
                    ],
                },
                "electrical-power": {
                    "name_ar": "قسم القوى والآلات الكهربائية",
                    "name_en": "Electrical Power and Machines",
                    "programmes": [
                        {
                            "slug": "electrical-power",
                            "name_ar": "القوى والآلات الكهربائية",
                            "name_en": "Electrical Power",
                            "level_kind": "year",
                            "duration_levels": 4,
                            "terms_per_level": 2,
                            "total_credit_hours": 168,
                        },
                    ],
                },
            },
        },
        "computers-information": {
            "name_ar": "كلية الحاسبات والذكاء الاصطناعي",
            "name_en": "Faculty of Computers and Artificial Intelligence",
            "departments": {
                "computer-science": {
                    "name_ar": "قسم علوم الحاسب",
                    "name_en": "Computer Science",
                    "programmes": [
                        # Credit-hour programme: 8 levels, one term each.
                        {
                            "slug": "computer-science-credit",
                            "name_ar": "علوم الحاسب - نظام الساعات المعتمدة",
                            "name_en": "Computer Science (Credit Hours)",
                            "level_kind": "semester_credit",
                            "duration_levels": 8,
                            "terms_per_level": 1,
                            "total_credit_hours": 132,
                        },
                    ],
                },
                "information-systems": {
                    "name_ar": "قسم نظم المعلومات",
                    "name_en": "Information Systems",
                    "programmes": [
                        {
                            "slug": "information-systems-credit",
                            "name_ar": "نظم المعلومات - نظام الساعات المعتمدة",
                            "name_en": "Information Systems (Credit Hours)",
                            "level_kind": "semester_credit",
                            "duration_levels": 8,
                            "terms_per_level": 1,
                            "total_credit_hours": 132,
                        },
                    ],
                },
            },
        },
        "medicine": {
            "name_ar": "كلية الطب",
            "name_en": "Faculty of Medicine",
            "departments": {
                "general": {
                    "name_ar": "البرنامج العام",
                    "name_en": "General Programme",
                    "programmes": [
                        {
                            "slug": "mbbch",
                            "name_ar": "البكالوريوس في الطب والجراحة",
                            "name_en": "MBBCh",
                            "level_kind": "year",
                            "duration_levels": 5,
                            "terms_per_level": 2,
                            "total_credit_hours": None,
                        },
                    ],
                },
            },
        },
    },
    # Al-Azhar: the Cairo faculties, with the official Arabic names. Only the
    # Faculty of Commerce (boys) has its departments here, because those five are
    # the ones published on the faculty's own site; a faculty without a department
    # list still works - the wizard saves a profile without one.
    "al-azhar-university": {
        "commerce-boys": {
            "name_ar": "كلية التجارة (بنين)",
            "name_en": "Faculty of Commerce (Boys)",
            "departments": {
                "accounting": {"name_ar": "قسم المحاسبة", "name_en": "Accounting", "programmes": []},
                "business-administration": {
                    "name_ar": "قسم إدارة الأعمال",
                    "name_en": "Business Administration",
                    "programmes": [],
                },
                "economics": {"name_ar": "قسم الاقتصاد", "name_en": "Economics", "programmes": []},
                "statistics": {"name_ar": "قسم الإحصاء", "name_en": "Statistics", "programmes": []},
                "insurance": {"name_ar": "قسم التأمين", "name_en": "Insurance", "programmes": []},
            },
        },
        "sharia-and-law": {"name_ar": "كلية الشريعة والقانون", "name_en": "Sharia and Law", "departments": {}},
        "usul-al-din": {"name_ar": "كلية أصول الدين", "name_en": "Usul al-Din", "departments": {}},
        "arabic-language": {"name_ar": "كلية اللغة العربية", "name_en": "Arabic Language", "departments": {}},
        "engineering": {"name_ar": "كلية الهندسة", "name_en": "Engineering", "departments": {}},
        "pharmacy": {"name_ar": "كلية الصيدلة", "name_en": "Pharmacy", "departments": {}},
        "dentistry": {"name_ar": "كلية طب الأسنان", "name_en": "Dentistry", "departments": {}},
        "science": {"name_ar": "كلية العلوم", "name_en": "Science", "departments": {}},
        "agriculture": {"name_ar": "كلية الزراعة", "name_en": "Agriculture", "departments": {}},
        "education": {"name_ar": "كلية التربية", "name_en": "Education", "departments": {}},
        "media": {"name_ar": "كلية الإعلام", "name_en": "Media", "departments": {}},
        "languages-and-translation": {
            "name_ar": "كلية اللغات والترجمة",
            "name_en": "Languages and Translation",
            "departments": {},
        },
        "islamic-and-arabic-studies": {
            "name_ar": "كلية الدراسات الإسلامية والعربية",
            "name_en": "Islamic and Arabic Studies",
            "departments": {},
        },
        "islamic-call": {"name_ar": "كلية الدعوة الإسلامية", "name_en": "Islamic Call", "departments": {}},
        "nursing": {"name_ar": "كلية التمريض", "name_en": "Nursing", "departments": {}},
        "human-studies": {"name_ar": "كلية الدراسات الإنسانية", "name_en": "Human Studies", "departments": {}},
    },
    "ain-shams-university": {
        "engineering": {
            "name_ar": "كلية الهندسة",
            "name_en": "Faculty of Engineering",
            "departments": {
                "computer-engineering": {
                    "name_ar": "قسم هندسة الحاسبات والنظم",
                    "name_en": "Computer and Systems Engineering",
                    "programmes": [
                        {
                            "slug": "computer-engineering",
                            "name_ar": "هندسة الحاسبات والنظم",
                            "name_en": "Computer and Systems Engineering",
                            "level_kind": "year",
                            "duration_levels": 4,
                            "terms_per_level": 2,
                            "total_credit_hours": 170,
                        },
                    ],
                },
            },
        },
    },
}

COURSES = [
    ("MATH101", "رياضيات 1", "Mathematics 1", 3.0),
    ("MATH102", "رياضيات 2", "Mathematics 2", 3.0),
    ("PHY101", "فيزياء 1", "Physics 1", 3.0),
    ("CS101", "مقدمة في الحاسبات", "Introduction to Computers", 3.0),
    ("CS102", "البرمجة", "Programming", 3.0),
    ("MATH201", "تحليل عددي", "Numerical Analysis", 3.0),
    ("CS201", "هياكل البيانات", "Data Structures", 3.0),
    ("CS202", "قواعد البيانات", "Databases", 3.0),
    ("CS301", "نظم التشغيل", "Operating Systems", 3.0),
    ("CS302", "الشبكات", "Computer Networks", 3.0),
]


def _get_or_create_country(db: Session) -> Country:
    country = db.scalar(select(Country).where(Country.iso2 == EGYPT["iso2"]))
    if country is None:
        country = Country(**EGYPT)
        db.add(country)
        db.flush()
    return country


def seed(db: Session) -> dict[str, int]:
    counts = {
        "universities": 0,
        "faculties": 0,
        "departments": 0,
        "programmes": 0,
        "curricula": 0,
        "terms": 0,
        "courses": 0,
        "curriculum_courses": 0,
    }

    country = _get_or_create_country(db)

    universities: dict[str, University] = {}
    for row in UNIVERSITIES:
        uni = db.scalar(
            select(University).where(University.country_id == country.id, University.slug == row["slug"])
        )
        if uni is None:
            uni = University(country_id=country.id, is_verified=True, **row)
            db.add(uni)
            db.flush()
            counts["universities"] += 1
        universities[row["slug"]] = uni

    for uni_slug, faculties in STRUCTURE.items():
        uni = universities[uni_slug]
        for fac_slug, fac in faculties.items():
            faculty = db.scalar(
                select(Faculty).where(Faculty.university_id == uni.id, Faculty.slug == fac_slug)
            )
            if faculty is None:
                faculty = Faculty(
                    university_id=uni.id,
                    slug=fac_slug,
                    name_ar=fac["name_ar"],
                    name_en=fac["name_en"],
                )
                db.add(faculty)
                db.flush()
                counts["faculties"] += 1

            for dep_slug, dep in fac["departments"].items():
                department = db.scalar(
                    select(Department).where(Department.faculty_id == faculty.id, Department.slug == dep_slug)
                )
                if department is None:
                    department = Department(
                        faculty_id=faculty.id,
                        slug=dep_slug,
                        name_ar=dep["name_ar"],
                        name_en=dep["name_en"],
                    )
                    db.add(department)
                    db.flush()
                    counts["departments"] += 1

                for prog in dep["programmes"]:
                    programme = db.scalar(
                        select(Programme).where(
                            Programme.department_id == department.id,
                            Programme.slug == prog["slug"],
                        )
                    )
                    if programme is None:
                        programme = Programme(department_id=department.id, **prog)
                        db.add(programme)
                        db.flush()
                        counts["programmes"] += 1

                    counts["curricula"] += _seed_curriculum(db, programme)

    counts["courses"] += _seed_courses(db, universities)
    db.commit()
    return counts


def _seed_curriculum(db: Session, programme: Programme) -> int:
    curriculum = db.scalar(
        select(Curriculum).where(Curriculum.programme_id == programme.id, Curriculum.version == "2023")
    )
    created = 0
    if curriculum is None:
        curriculum = Curriculum(
            programme_id=programme.id,
            version="2023",
            effective_from=date(2023, 9, 1),
            is_current=True,
            notes="Seeded baseline. Replace with the faculty's published plan.",
        )
        db.add(curriculum)
        db.flush()
        created = 1

    for level in range(1, programme.duration_levels + 1):
        for term in range(1, programme.terms_per_level + 1):
            exists = db.scalar(
                select(CurriculumTerm).where(
                    CurriculumTerm.curriculum_id == curriculum.id,
                    CurriculumTerm.level == level,
                    CurriculumTerm.term_index == term,
                )
            )
            if exists is None:
                db.add(
                    CurriculumTerm(
                        curriculum_id=curriculum.id,
                        level=level,
                        term_index=term,
                        name_ar=f"المستوى {level} - الترم {term}",
                        name_en=f"Level {level} - Term {term}",
                    )
                )
    db.flush()
    return created


def _seed_courses(db: Session, universities: dict[str, University]) -> int:
    uni = universities["cairo-university"]
    created = 0
    for code, name_ar, name_en, hours in COURSES:
        course = db.scalar(select(Course).where(Course.university_id == uni.id, Course.code == code))
        if course is None:
            db.add(
                Course(
                    university_id=uni.id,
                    code=code,
                    name_ar=name_ar,
                    name_en=name_en,
                    credit_hours=hours,
                )
            )
            created += 1
    db.flush()
    return created


if __name__ == "__main__":
    from app.core.db import _session_factory

    session = _session_factory()()
    try:
        result = seed(session)
        print("seeded:", result)
    finally:
        session.close()
