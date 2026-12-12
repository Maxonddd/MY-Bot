"""Swear words and slurs. A bot of an organisation never writes them, and a rude message gets the calm
fixed reply instead of an AI reply (a small model may echo the visitor's words back)."""
from __future__ import annotations

import re

_HE = ["בן זונה", "בת זונה", "בנזונה", "זונה", "שרמוטה", "שרמוט", "כוס אמא", "כוסאמא", "כוס אמק", "כוסאמק",
       "מזדיין", "לזיין", "תזדיין", "יזדיין", "מניאק", "מנייאק", "חרא", "חארה",
       "חתיכת חרא", "אמא שלך", "אמא שך", "אמאשך", "אמשך", "דפוק", "דפוקה", "מפגר", "מפגרת", "אידיוט", "אידיוטית",
       "טמבל", "טמבלית", "סתום", "סתמי", "תסתום", "תסתמי", "לך תזדיין", "יא חמור", "יא בהמה", "יא אפס",
       "מטומטם", "מטומטמת", "קוקסינל", "הומו מסריח", "ערס", "פרחה", "שמוק", "שמוקה", "יא זבל",
       "יא כלב", "נבלה", "מנוול", "מנוולת"]
_EN = ["fuck", "fucking", "fucker", "motherfucker", "shit", "bitch", "bastard", "asshole", "dick", "cunt",
       "whore", "slut", "idiot", "stupid", "moron", "retard", "son of a bitch", "your mom", "your mother"]

_HE_RE = re.compile(r"(?<![֐-׿])(?:[והשבלמכ]{0,2})(?:" + "|".join(sorted(map(re.escape, _HE), key=len, reverse=True))
                    + r")(?![֐-׿])")
# no prefix letters: "להזין" (to enter details) is an everyday word
_HE_BARE_RE = re.compile(r"(?<![֐-׿])(?:זין|זיין)(?![֐-׿])")
_EN_RE = re.compile(r"\b(?:" + "|".join(sorted(map(re.escape, _EN), key=len, reverse=True)) + r")\b", re.I)


# Roots: any form of the word ("זדיין", "תזדיינו", "מזדיינת", "שרמוטות")
_ROOTS = re.compile(r"זדיי?נ|זדיי?ן|זיינ|זיין|שרמוט|בנזונ|כוסאמ|כוס\s*אמ|זונו?ת|מניאק|fuck|shit", re.I)


def is_rude(text: str) -> bool:
    t = " ".join((text or "").split())
    return bool(_HE_RE.search(t) or _HE_BARE_RE.search(t) or _EN_RE.search(t) or _ROOTS.search(t))
