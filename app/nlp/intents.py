"""What kind of message is this? A fast router before the website search.

Two layers, after the idea of Semantic Router (https://github.com/aurelio-labs/semantic-router):
1. patterns: exact, instant, for the common wordings ("מה השעה?", "מה תפקידך?", "כמה זה 15% מ-200?").
2. meaning: the message is compared with example sentences of each kind, using the same embedding model
   as the search (bge-m3). "מה אתה בעצם?" or "תגיד, איזה יום יוצא היום" are caught without listing every
   wording. Example sentences of real website questions ("מה שעות הפתיחה?") compete too, so a question
   about the site is never mistaken for "what time is it".

Kinds: time, date, hebrew_date, weekday, identity, capabilities, math.  None = search the website.
"""
from __future__ import annotations

import logging
import re

import numpy as np

log = logging.getLogger(__name__)

_END = r"\s*(?:עכשיו|כרגע|בבקשה|אחי|נשמה|בישראל|please|now)?\s*[?!.]*\s*$"
PATTERNS: list[tuple[str, re.Pattern]] = [
    ("hebrew_date", re.compile(r"(תאריך עברי|התאריך העברי|איזה תאריך עברי|מה התאריך בלוח העברי|hebrew date)", re.I)),
    ("time", re.compile(r"^(?:.{0,20}\s)?(?:מה|כמה|יודע מה|אתה יודע מה|את יודעת מה)\s*השעה" + _END + r"|^what(?:'s| is)? the time" + _END
                        + r"|^what time is it" + _END + r"|^השעה\s*\?\s*$", re.I)),
    ("date", re.compile(r"^(?:.{0,20}\s)?(?:מה|איזה)\s*(?:ה)?תאריך(?:\s*היום)?" + _END + r"|^what(?:'s| is)? (?:the )?date(?: today)?" + _END
                        + r"|^(?:what(?:'s| is)? )?today'?s date" + _END, re.I)),
    ("weekday", re.compile(r"^(?:.{0,20}\s)?(?:איזה|מה)\s*יום(?:\s*(?:יש|יוצא))?\s*היום" + _END + r"|^what day is (?:it|today)" + _END, re.I)),
    ("identity", re.compile(r"(מה|מהו|מה זה)\s*(?:ה)?תפקיד(?:ך|ך שלך|\s*שלך)|מה התפקיד שלך|^\s*מי (?:אתה|את|אתם)\b|"
                            r"^\s*מה (?:אתה|את)(?: בעצם)?\s*[?!.]*\s*$|למה (?:אתה|את) (?:פה|כאן)|"
                            r"^\s*who are you|^\s*what are you|what(?:'s| is) your (?:role|job|purpose)", re.I)),
    ("capabilities", re.compile(r"מה (?:אתה|את) (?:יודע|יודעת|יכול|יכולה) (?:לעשות|לעזור)(?: לי)?\s*(?:בכלל|פה|כאן)?\s*[?!.]*\s*$|"
                                r"(?:במה|איך) (?:אתה|את) (?:יכול|יכולה) לעזור(?: לי)?\s*(?:בכלל|פה|כאן)?\s*[?!.]*\s*$|"
                                r"^(?:איך|במה|מה)\s+(?:אתה|את)\s+(?:תורם|תורמת|עוזר|עוזרת|מועיל|מועילה)\s*(?:לי\s*)?(?:כאן|פה|בכלל)?\s*(?:כ\S{0,4}ו?ט|בתור בוט)?\s*[?!.]*\s*$|"
                                r"^בשביל מה (?:אתה|את) (?:פה|כאן)\s*[?!.]*\s*$|"
                                r"(?:איזה|איזו|אילו|מה)\s+(?:סוג\s+)?(?:מידע|שאלות|דברים|נושאים)\b.{0,30}(?:אתה|את|אפשר|ניתן)\s*(?:יכול|יכולה|יודע|יודעת)?\s*(?:לתת|לשאול|לענות|לספר|לעזור)|"
                                r"על מה (?:אפשר|אני יכול|אני יכולה|ניתן) לשאול|מה אפשר לשאול|"
                                r"(?:תן|תני|אפשר)\s*(?:לי\s*)?(?:דוגמה|דוגמא|דוגמאות)\s*(?:ל)?(?:שאל|מידע|דברים)|"
                                r"מה (?:אתה|את) יודע(?:ת)?\s*(?:בכלל|על)?\s*[?!.]*\s*$|"
                                r"what can you do|how can you help|what (?:can|could) i ask|what do you know", re.I)),
]
_MATH_LEAD = re.compile(r"^\s*(?:כמה זה|כמה יוצא|כמה יוצאים|כמה עושה|תחשב|תחשבי|חשב|calculate|what(?:'s| is))\b", re.I)

EXAMPLES: dict[str, list[str]] = {
    "time": ["מה השעה?", "כמה השעה עכשיו?", "אתה יודע מה השעה?", "תגיד לי מה השעה", "השעה בבקשה", "What time is it?"],
    "date": ["מה התאריך היום?", "איזה תאריך היום?", "תגיד מה התאריך", "מה התאריך עכשיו", "What's the date today?"],
    "hebrew_date": ["מה התאריך העברי היום?", "איזה תאריך עברי היום?", "מה התאריך בלוח העברי?"],
    "weekday": ["איזה יום היום?", "איזה יום יוצא היום?", "מה היום בשבוע?", "היום זה רביעי?", "What day is it today?"],
    "identity": ["מה תפקידך?", "מי אתה?", "מה אתה בעצם?", "אתה בוט?", "אתה בן אדם או מחשב?", "למה אתה פה?",
                 "מה התפקיד שלך פה?", "מי עונה לי עכשיו?", "Who are you?", "What is your role?"],
    "capabilities": ["מה אתה יודע לעשות?", "במה אתה יכול לעזור לי?", "על מה אפשר לשאול אותך?", "מה אפשר לעשות פה?",
                     "איזה מידע אתה יכול לתת לי?", "תן לי דוגמה לשאלה", "איך אתה תורם כאן?", "מה התפקיד שלך פה בתור בוט?",
                     "במה אתה עוזר פה?", "בשביל מה אתה פה?", "איזה שאלות אפשר לשאול?", "מה אתה יודע בכלל?",
                     "What can you do?"],
    # real website questions compete with the ones above, so they are never mistaken for them
    "site": ["מה שעות הפתיחה?", "מתי אתם פתוחים?", "מה שעות הקבלה של המזכירות?", "מתי מתחילה ההרשמה?",
             "מה התאריך האחרון להגשת מועמדות?", "באיזה יום יש קבלת קהל?", "איך יוצרים קשר?", "כמה עולה?",
             "מה הכתובת?", "איזה תארים יש?", "מה התפקיד של המזכירות?", "מי אחראי על המלגות?",
             "מה תפקידו של היועץ?", "באיזה תאריך מתחיל הסמסטר?"],
}

EXAMPLES["site"] += ["איפה אתם נמצאים?", "מה הכתובת שלכם?", "יש חניה?", "באיזה שפות יש את התוכניות?",
                     "מי המנהל של המחלקה?", "איך מגישים בקשה?", "כמה זמן לוקח הטיפול?"]


def _merge_human_examples() -> None:
    from app.chat.human import EXAMPLES as HUMAN

    for kind, sents in HUMAN.items():
        EXAMPLES.setdefault(kind, [])
        EXAMPLES[kind] += [x for x in sents if x not in EXAMPLES[kind]]


_merge_human_examples()

THRESHOLD = 0.74  # cosine similarity to an example of the kind (bge-m3: paraphrases with typos sit around 0.75-0.85)
MARGIN = 0.04  # and clearly closer to it than to any website question
_cache: dict[str, tuple[list[str], np.ndarray]] = {}


# "מי אתם?", "מה אתם עושים?": plural "you" is the organisation, not the bot. Those go to the site.
_PLURAL_YOU = re.compile(r"(?<![\u0590-\u05ff])(?:ו|ה)?(?:אתם|אתן|אתכם|שלכם|עליכם|לכם|אצלכם|מכם)(?![\u0590-\u05ff])")
_ABOUT_BOT_KINDS = {"identity", "capabilities", "creator", "age", "where", "name", "feelings"}


def by_pattern(text: str) -> str | None:
    kind = _by_pattern(text)
    if kind in _ABOUT_BOT_KINDS and _PLURAL_YOU.search(text or ""):
        return None
    return kind


def _by_pattern(text: str) -> str | None:
    t = re.sub(r"\s+", " ", (text or "").strip())
    if not t or len(t) > 160:
        return None
    for kind, rx in PATTERNS:
        if rx.search(t):
            return kind
    from app.chat.human import COMPILED

    for kind, rx in COMPILED.items():
        if rx.search(t):
            return kind
    from app.chat.tools import calculate

    if (_MATH_LEAD.search(t) or re.fullmatch(r"[\d\s.+\-*/×÷^()%=?xX]+", t)) and calculate(t) is not None:
        return "math"
    return None


def _examples(embedder) -> tuple[list[str], np.ndarray]:
    key = embedder.name
    if key not in _cache:
        labels, texts = [], []
        for kind, sents in EXAMPLES.items():
            labels += [kind] * len(sents)
            texts += sents
        vecs = np.asarray(embedder.embed_documents(texts), dtype=np.float32)
        vecs /= np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9
        _cache[key] = (labels, vecs)
    return _cache[key]


def by_meaning(text: str, embedder) -> tuple[str | None, float]:
    """The closest kind by meaning, or None. Only for short messages, and not with the test embedder."""
    if embedder is None or embedder.name.startswith("hashing") or len((text or "").split()) > 9:
        return None, 0.0
    try:
        labels, vecs = _examples(embedder)
        q = np.asarray(embedder.embed_query(text), dtype=np.float32).reshape(-1)
    except Exception as exc:  # noqa: BLE001  (the embedding server is down: just search)
        log.info("intent check skipped: %s", str(exc)[:120])
        return None, 0.0
    q /= np.linalg.norm(q) + 1e-9
    sims = vecs @ q
    best: dict[str, float] = {}
    for kind, s in zip(labels, sims):
        best[kind] = max(best.get(kind, -1.0), float(s))
    site = best.pop("site", 0.0)
    kind, score = max(best.items(), key=lambda kv: kv[1])
    if score >= THRESHOLD and score >= site + MARGIN:
        return kind, score
    return None, score


def detect(text: str, embedder=None) -> str | None:
    kind = by_pattern(text)
    if kind:
        return kind
    kind, _ = by_meaning(text, embedder)
    if kind in _ABOUT_BOT_KINDS and _PLURAL_YOU.search(text or ""):
        return None
    return kind
