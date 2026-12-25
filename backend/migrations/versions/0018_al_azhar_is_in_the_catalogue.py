"""Al-Azhar is a university in this country and it was not in the catalogue.

Six universities were seeded and Al-Azhar was not one of them, so a student at
Al-Azhar signed up, reached the wizard, and found no university to pick. The
catalogue is the first screen after signup; a missing university reads as "this
app does not know my university exists".

Names are the official Arabic ones, taken from the university's published faculty
list, and the departments are the five scientific departments the Faculty of
Commerce (boys) lists on its own site: المحاسبة، إدارة الأعمال، الاقتصاد، الإحصاء،
التأمين. **Nothing here is invented**, and no department is added for a faculty
whose departments were not checked - the wizard can save a profile without one.

Idempotent: every insert is ON CONFLICT DO NOTHING on the natural keys, so this
runs safely against a database that already has some of it.
"""

from __future__ import annotations

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

UNIVERSITY = ("al-azhar-university", "جامعة الأزهر", "Al-Azhar University", "public", "القاهرة")

# (slug, arabic name) - Cairo faculties, from the university's published list.
FACULTIES = [
    ("commerce-boys", "كلية التجارة (بنين)"),
    ("sharia-and-law", "كلية الشريعة والقانون"),
    ("usul-al-din", "كلية أصول الدين"),
    ("arabic-language", "كلية اللغة العربية"),
    ("engineering", "كلية الهندسة"),
    ("pharmacy", "كلية الصيدلة"),
    ("dentistry", "كلية طب الأسنان"),
    ("science", "كلية العلوم"),
    ("agriculture", "كلية الزراعة"),
    ("education", "كلية التربية"),
    ("media", "كلية الإعلام"),
    ("languages-and-translation", "كلية اللغات والترجمة"),
    ("islamic-and-arabic-studies", "كلية الدراسات الإسلامية والعربية"),
    ("islamic-call", "كلية الدعوة الإسلامية"),
    ("nursing", "كلية التمريض"),
    ("human-studies", "كلية الدراسات الإنسانية"),
]

# The Faculty of Commerce (boys) lists exactly these five scientific departments.
COMMERCE_DEPARTMENTS = [
    ("accounting", "قسم المحاسبة"),
    ("business-administration", "قسم إدارة الأعمال"),
    ("economics", "قسم الاقتصاد"),
    ("statistics", "قسم الإحصاء"),
    ("insurance", "قسم التأمين"),
]


def upgrade() -> None:
    slug, name_ar, name_en, kind, city = UNIVERSITY
    # The catalogue's countries are seeded by `scripts/seed_catalog.py`, which runs
    # after migrations on a fresh database. The row is created here if it is not
    # there yet, so this migration does not silently do nothing on a clean install.
    op.execute(
        """
        INSERT INTO countries (iso2, iso3, name_ar, name_en, default_locale, timezone)
        VALUES ('EG', 'EGY', 'مصر', 'Egypt', 'ar', 'Africa/Cairo')
        ON CONFLICT (iso2) DO NOTHING
        """
    )
    op.execute(
        f"""
        INSERT INTO universities (country_id, slug, name_ar, name_en, kind, city)
        SELECT id, '{slug}', '{name_ar}', '{name_en}', '{kind}', '{city}'
        FROM countries WHERE iso2 = 'EG'
        ON CONFLICT (country_id, slug) DO NOTHING
        """
    )
    for faculty_slug, faculty_name in FACULTIES:
        op.execute(
            f"""
            INSERT INTO faculties (university_id, slug, name_ar)
            SELECT id, '{faculty_slug}', '{faculty_name}'
            FROM universities WHERE slug = '{slug}'
            ON CONFLICT (university_id, slug) DO NOTHING
            """
        )
    for dept_slug, dept_name in COMMERCE_DEPARTMENTS:
        op.execute(
            f"""
            INSERT INTO departments (faculty_id, slug, name_ar)
            SELECT f.id, '{dept_slug}', '{dept_name}'
            FROM faculties f
            JOIN universities u ON u.id = f.university_id
            WHERE u.slug = '{slug}' AND f.slug = 'commerce-boys'
            ON CONFLICT (faculty_id, slug) DO NOTHING
            """
        )


def downgrade() -> None:
    op.execute("DELETE FROM universities WHERE slug = 'al-azhar-university'")
