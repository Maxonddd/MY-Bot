"""Masks sensitive details that visitors type into the chat by mistake, before the text is saved
or sent to a language model: Israeli ID numbers, payment card numbers and passwords.

Phone numbers and e-mail addresses are not masked: visitors give them on purpose so the
organisation can call back (the hand-over form collects contact details separately).
"""
from __future__ import annotations

import re

ID_RE = re.compile(r"(?<!\d)(\d{9}|\d{8}-\d|\d{3}-\d{3}-\d{3})(?!\d)")
CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
PASSWORD_RE = re.compile(
    r"((?:סיסמה|סיסמא|הסיסמה שלי|הסיסמא שלי|קוד סודי|password|passwd|pwd|pin)\s*(?:היא|is|:|=|-)?\s*)(\S+)",
    re.IGNORECASE,
)

LABELS = {
    "he": {"id": "[מספר ת.ז הוסתר]", "card": "[מספר כרטיס הוסתר]", "password": "[הוסתר]"},
    "en": {"id": "[ID number hidden]", "card": "[card number hidden]", "password": "[hidden]"},
}


def valid_israeli_id(digits: str) -> bool:
    digits = re.sub(r"\D", "", digits).zfill(9)
    if len(digits) != 9 or digits == "000000000":
        return False
    total = 0
    for i, ch in enumerate(digits):
        n = int(ch) * (1 if i % 2 == 0 else 2)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def luhn_ok(digits: str) -> bool:
    digits = re.sub(r"\D", "", digits)
    if not 13 <= len(digits) <= 19:
        return False
    total, alt = 0, False
    for ch in reversed(digits):
        n = int(ch)
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


def mask_pii(text: str, lang: str = "he") -> tuple[str, list[str]]:
    """Returns the masked text and the kinds of details that were hidden ("card", "id", "password")."""
    labels = LABELS.get(lang, LABELS["he"])
    found: list[str] = []

    def card(m: re.Match) -> str:
        if luhn_ok(m.group(0)):
            found.append("card")
            return labels["card"]
        return m.group(0)

    def israeli_id(m: re.Match) -> str:
        if valid_israeli_id(m.group(0)):
            found.append("id")
            return labels["id"]
        return m.group(0)

    def password(m: re.Match) -> str:
        found.append("password")
        return m.group(1) + labels["password"]

    text = CARD_RE.sub(card, text)  # cards first: their digits could contain a 9-digit run
    text = ID_RE.sub(israeli_id, text)
    text = PASSWORD_RE.sub(password, text)
    return text, list(dict.fromkeys(found))


_LABEL_RE = re.compile("|".join(re.escape(v) for table in LABELS.values() for v in table.values()))


def strip_pii_labels(text: str) -> str:
    return re.sub(r"\s{2,}", " ", _LABEL_RE.sub(" ", text)).strip()
