"""Arabic text handling.

Arabic matching breaks in ways English does not: the same word arrives with
different alef forms, with or without harakat, with tatweel, and with
Arabic-Indic or Latin digits.

Normalisation lives in Postgres, in final_ar_normalize() (migration 0001), and
is applied by trigger to every *_normalized column. That is deliberate: two
implementations of the same rule drift, and when they drift search silently
stops matching. The database is the one place that can guarantee the stored
value and the query use the same rules.

This module holds only what Python genuinely owns.
"""

from __future__ import annotations

import unicodedata


def is_rtl(text: str) -> bool:
    """True when the dominant strong character is right-to-left.

    Used to decide text direction per field, not per app locale: a student's
    name may be Arabic while their subject title is English.
    """
    rtl = ltr = 0
    for ch in text:
        bidi = unicodedata.bidirectional(ch)
        if bidi in ("R", "AL", "AN"):
            rtl += 1
        elif bidi == "L":
            ltr += 1
    return rtl > ltr


def display_width(text: str) -> int:
    """Approximate rendered width, counting Arabic letters as one unit.

    Cheap guard against the classic RTL overflow bug: a label that fits in
    English does not always fit translated.
    """
    return len(text)
