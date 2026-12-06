"""Everyday Hebrew the visitor writes, next to the words websites use.

"איפה אתם יושבים?" is a question about the address, "עד מתי אתם פתוחים?" about opening hours, "איך תופסים
אתכם?" about contact details. The website's words are ADDED to the search (the visitor's words stay), so
both match.
"""
from __future__ import annotations

import re

_W = r"(?<![\w֐-׿])"
_E = r"(?![\w֐-׿])"

RULES: list[tuple[str, str]] = [
    (r"יושבים|יושבת|ממוקמים|ממוקמת|נמצאים|נמצאת|המשרדים|המשרד שלכם|איך מגיעים|להגיע אליכם|מגיעים אליכם|וויז|waze",
     "כתובת מיקום משרדים"),
    (r"פתוחים|פתוחה|פתוח|עובדים עד|עד מתי|מאיזה שעה|מאיזו שעה|באיזה שעות|באילו שעות|שעות|סגורים|ביום שישי|בשישי",
     "שעות פעילות שעות פתיחה ימים"),
    (r"לחייג|להתקשר|טלפון|מספר טלפון|פלאפון|נייד|מספר שלכם|הטלפון שלכם", "טלפון יצירת קשר"),
    (r"מייל|אימייל|דוא\"ל|דואל|email|e-mail", "דואר אלקטרוני מייל יצירת קשר"),
    (r"תופסים אתכם|משיגים אתכם|לתפוס אותכם|להשיג אותכם|להשיג אתכם|לתפוס אתכם|לתפוס מישהו|להשיג מישהו|לדבר עם מישהו|ליצור קשר|יוצר קשר|יוצרים קשר|ליצור איתכם|קשר",
     "יצירת קשר טלפון דואר אלקטרוני"),
    (r"כמה זה עולה|כמה עולה|כמה עולים|כמה זה|מחיר|מחירים|עלות|עולה|תשלום|לשלם", "מחיר עלות תשלום"),
    (r"להירשם|נרשמים|הרשמה|לרשום", "הרשמה הצטרפות"),
    (r"עבודה|משרה|משרות|דרושים|לעבוד אצלכם|קורות חיים", "דרושים משרות קריירה"),
    (r"שירותים|מה אתם עושים|במה אתם|מה אתם נותנים|מה אתם מציעים|מוצרים|פתרונות", "שירותים פתרונות אודות"),
]
_COMPILED = [(re.compile(_W + "(" + pat + ")" + _E, re.I), add) for pat, add in RULES]


def expand(query: str) -> str:
    """The query with the website's usual words for what was asked added at the end."""
    extra: list[str] = []
    have = set(query.split())
    for rx, add in _COMPILED:
        if rx.search(query):
            for w in add.split():
                if w not in have and w not in extra:
                    extra.append(w)
    return f"{query} {' '.join(extra)}" if extra else query


def extra_terms(query: str) -> str:
    """Only the added website words (empty when nothing applies)."""
    full = expand(query)
    return full[len(query):].strip()
