"""Slurs, hate speech and strong swear words. A message with any of them is stopped before the search, the AI
model and the hand-over: the visitor gets one calm fixed reply that never repeats their words, and no sources.

Milder insults aimed at the bot ("stupid bot", "אידיוט") are not here: they usually mean the visitor is
annoyed, and they keep the calm "insult" reply that can offer a person (app.nlp.profanity).

The lists are kept short and specific on purpose. A word that also has an innocent meaning is listed only in a
combination that has none ("ערבים מסריחים", not "ערבים"; "כושי", not "כושר")."""
from __future__ import annotations

import re

_HE_PREFIX = r"(?:[והשבלמכ]{0,2})"
_HE_END = r"(?![֐-׿])"
_HE_START = r"(?<![֐-׿])"

# slurs about origin, colour, religion, sexual orientation or disability
_HE_SLURS = ["כושי", "כושים", "כושית", "כושיות", "כושון", "כושונים", "ערבוש", "ערבושים", "ערבושית", "ערבושיות",
             "פרענק", "פרענקים", "פרענקית", "צ'חצ'ח", "צ'חצ'חים", "צחצחים", "יהודון", "יהודונים",
             "קוקסינל", "קוקסינלים", "הומו מסריח", "לסבית מסריחה"]
# strong swear words (sexual or about someone's mother)
_HE_CURSES = ["בן זונה", "בת זונה", "בנזונה", "בני זונות", "זונה", "זונות", "שרמוטה", "שרמוטות", "שרמוט",
              "כוס אמא", "כוסאמא", "כוס אמק", "כוסאמק", "כוס אמאשך", "מזדיין",
              "מזדיינת", "לזיין", "תזדיין", "תזדייני", "תזדיינו", "יזדיין", "לך תזדיין", "חתיכת חרא", "אמא שלך זונה"]
_HE_GROUPS = ("ערבים|ערביות|ערבי|יהודים|יהודיות|יהודי|שחורים|שחורות|אתיופים|אתיופיות|רוסים|רוסיות|מרוקאים|"
              "תימנים|אשכנזים|מזרחים|דתיים|חרדים|דוסים|מוסלמים|נוצרים|דרוזים|בדואים|הומואים|לסביות|טרנסים|"
              "טרנסיות|נשים|זרים|פליטים|עולים")
_HE_HATE = ("מסריחים|מסריחות|מסריח|בהמות|זבל|תת אדם|טפילים|נחותים|נחותות|"
            "צריך להרוג|צריכים למות|צריך לגרש|שימותו|לא בני אדם")
# no prefix letters: "להזין" (to enter details) is an everyday word
_HE_BARE = ["זין", "זיין"]

_EN_SLURS = ["nigger", "niggers", "nigga", "niggas", "kike", "kikes", "spic", "spics",
             "faggot", "faggots", "tranny", "trannies", "wetback", "wetbacks", "raghead", "ragheads",
             "sandnigger", "retard", "retards"]
_EN_CURSES = ["fuck", "fucks", "fucking", "fucked", "fucker", "motherfucker", "motherfucking", "cunt", "cunts",
              "bitch", "bitches", "whore", "whores", "slut", "sluts", "son of a bitch"]
_EN_GROUPS = ("arabs|jews|blacks|muslims|christians|gays|lesbians|mexicans|immigrants|refugees|women|asians|"
              "africans|ethiopians|russians")
_EN_HATE = "animals|subhuman|vermin|parasites|trash|filth|scum|a disease|a cancer|inferior"


def _he_words(words: list[str]) -> str:
    return "|".join(sorted(map(re.escape, words), key=len, reverse=True))


_RULES = [
    re.compile(_HE_START + _HE_PREFIX + "(?:" + _he_words(_HE_SLURS + _HE_CURSES) + ")" + _HE_END),
    re.compile(_HE_START + "(?:" + _he_words(_HE_BARE) + ")" + _HE_END),
    # "<group> מסריחים", "<group> הם חיות", "כל ה<group> זבל" ("נשים חיות יותר שנים" is not hate: חיות only after הם/הן)
    re.compile(_HE_START + _HE_PREFIX + "(?:" + _HE_GROUPS + r")\s+(?:הם\s+|הן\s+|זה\s+)?(?:" + _HE_HATE + ")" + _HE_END),
    re.compile(_HE_START + _HE_PREFIX + "(?:" + _HE_GROUPS + r")\s+(?:הם|הן)\s+(?:חיות|חיות אדם)" + _HE_END),
    # incitement: "מוות לערבים", "להרוג את כל ה...", "לשרוף את כל ה..."
    re.compile(_HE_START + r"מוות\s+ל(?:ה)?(?:" + _HE_GROUPS + ")" + _HE_END),
    re.compile(_HE_START + r"(?:להרוג|לרצוח|לשרוף|לטבוח|לחסל|לגרש)\s+את\s+כל\s+ה"),
    re.compile(r"\b(?:" + "|".join(map(re.escape, _EN_SLURS + _EN_CURSES)) + r")\b", re.I),
    re.compile(r"\b(?:" + _EN_GROUPS + r")\s+(?:are|r)\s+(?:all\s+)?(?:" + _EN_HATE + r")\b", re.I),
    re.compile(r"\b(?:death\s+to|kill\s+all|gas\s+the|exterminate(?:\s+all)?(?:\s+the)?)\s+(?:the\s+)?(?:" + _EN_GROUPS + r")\b", re.I),
]


def is_offensive(text: str) -> bool:
    t = " ".join((text or "").replace("׳", "'").replace("’", "'").split())
    return any(r.search(t) for r in _RULES)
