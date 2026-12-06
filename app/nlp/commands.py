"""Conversation commands in plain words: end the chat, start a new one, or do something with the last answer
("shorter", "explain more simply"). Like a request for a person, these are recognised by pattern, quickly and
the same way every time, before any search.

A command is the WHOLE message (short, nothing asked besides it). "תסכם לי את תנאי הקבלה" asks about a topic:
that is a question for the site, not a command on the last answer.
"""
from __future__ import annotations

import re

_W = r"[\s,.!?;:'\"״׳()\-]*"

END = re.compile(
    r"^(?:"
    r"(?:אפשר\s+)?(?:ל?סיים|סיימ\w*|תסיים|ל?סגור|סגור|תסגור)\s+(?:את\s+)?(?:ה)?(?:שיחה|צ'?אט|צט|צ׳אט)"
    r"|(?:אין\s+לי\s+(?:עוד\s+|יותר\s+)?שאלות)"
    r"|(?:זהו|זה\s+הכל|זה\s+הכול|סיימתי|הכל\s+בסדר|הכול\s+בסדר)(?:\s+(?:תודה|ביי|להתראות|תודה\s+רבה))*"
    r"|(?:תודה\s+(?:רבה\s+)?)?(?:ביי|ביוש|להתראות|יאללה\s+ביי)"
    r"|end\s+(?:the\s+)?(?:chat|conversation)|close\s+(?:the\s+)?(?:chat|conversation)"
    r"|(?:that'?s\s+all|no\s+more\s+questions|i'?m\s+done|bye|goodbye)(?:\s+thanks?(?:\s+you)?)?"
    r")" + _W + r"(?:(?:תודה|רבה|בבקשה|thanks?|you)" + _W + r")*$", re.I)

# "No" / "no thanks" closes only right after "is there anything else?"
NO_MORE = re.compile(r"^(?:לא|לא\s+תודה|לא\s+צריך|no|no\s+thanks?|nope)" + _W + r"(?:תודה|רבה|thanks?)?" + _W + "$",
                     re.I)

NEW = re.compile(
    r"^(?:(?:אפשר\s+|בוא\s+|בואו\s+)?(?:שיחה\s+חדשה|(?:ל|נ|ת)?התחיל\s+מחדש|התחל\s+מחדש|תתחיל\s+מחדש"
    r"|(?:נתחיל|להתחיל)\s+מ(?:ה)?התחלה|(?:ל|ת)?נקה(?:ות)?\s+(?:את\s+)?(?:ה)?(?:שיחה|צ'?אט)|(?:ל|ת)?אפס\s+(?:את\s+)?(?:ה)?(?:שיחה|צ'?אט)"
    r"|new\s+chat|start\s+over|start\s+again|reset(?:\s+(?:the\s+)?chat)?|clear\s+(?:the\s+)?chat))" + _W + r"(?:בבקשה|please)?" + _W + "$",
    re.I)

# what to do with the last answer -> how to rewrite it
_REWORK = [
    ("shorter", r"(?:בקצרה|ב?קיצור|יותר\s+קצר|קצר\s+יותר|(?:ת|ל)?קצר|(?:ת|ל)?סכם|סיכום|תמצת|בשורה\s+אחת"
                r"|shorter|more\s+briefly|briefly|summari[sz]e|tl;?dr|in\s+short)"),
    ("simpler", r"(?:(?:ב)?מילים\s+פשוטות|יותר\s+פשוט|פשוט\s+יותר|בפשטות|(?:ת|ל)?פשט|לא\s+הבנתי"
                r"|simpler|in\s+simple\s+words|plain\s+(?:words|language)|explain\s+(?:it\s+)?simply)"),
    ("longer", r"(?:(?:ת|ל)?רחיב|יותר\s+פרטים|עוד\s+פרטים|(?:ת|ל)?פרט\s+(?:יותר|עוד)|בהרחבה|(?:ת|ל)?סביר\s+(?:יותר|עוד)"
               r"|more\s+details?|in\s+more\s+detail|elaborate|expand|explain\s+more|tell\s+me\s+more)"),
]
# words that can surround a command without asking about anything new
_FILLER = (r"(?:אפשר|תוכל|תוכלי|תוכלו|בבקשה|לי|את|זה|זאת|התשובה|הזאת|הזו|יותר|קצת|עוד|על|רק|תודה|אולי|ו|גם|תסביר|להסביר"
           r"|can|could|you|please|it|that|this|the|answer|a|bit|more|little|just|and|me|explain)")


def is_end(text: str, after_anything_else: bool = False) -> bool:
    t = (text or "").strip()
    if not t or len(t.split()) > 8 or "?" in t:  # "זהו?" asks something
        return False
    return bool(END.match(t)) or (after_anything_else and bool(NO_MORE.match(t)))


def is_new_chat(text: str) -> bool:
    t = (text or "").strip()
    return bool(t) and len(t.split()) <= 6 and bool(NEW.match(t))


def rework(text: str) -> str | None:
    """"shorter" / "simpler" / "longer" when the whole message only asks that of the last answer."""
    t = (text or "").strip().lower()
    if not t or len(t.split()) > 8:
        return None
    kind = next((k for k, pat in _REWORK if re.search(pat, t, re.I)), None)
    if kind is None:
        return None
    rest = t
    for _, pat in _REWORK:  # "תסכם בקצרה": both words are the command
        rest = re.sub(pat, " ", rest, flags=re.I)
    rest = re.sub(r"[^\w\s]", " ", rest)
    leftover = [w for w in rest.split() if not re.fullmatch(_FILLER, w, re.I)]
    return kind if not leftover else None  # anything else asked: a new question, not a command


# ---------------------------------------------------------------- creative writing
# "תכתוב לי שיר על הים", "ספר לי בדיחה", "write a poem": not a question about the organisation. Asked to the
# answering model, it wrote a poem about the organisation and put a date in it that the site never gave.
_CREATE_HE = re.compile(
    r"(?:^|\s)(?:(?:ת|נ|י)?(?:כתוב|כתבי|כתבו|תכתבי|תכתבו|לכתוב|חבר|חברי|תחבר|תחברי|לחבר|המצא|תמציא|תמציאי|להמציא|"
    r"צור|תצור|תיצור|ליצור|ספר|תספר|תספרי|לספר|הלחן|תלחין|עשה|תעשה|תן|תני|תביא|תביאי|אפשר|בא\s+לי|רוצה)\s+"
    r"(?:לי\s+|לנו\s+|לו\s+|לה\s+)?(?:\S+\s+){0,2})"
    r"(?:שיר|שירון|שירה|חרוז|חרוזים|פואמה|בית\s+שיר|סיפור|סיפורון|מעשייה|אגדה|בדיחה|בדיחות|חידה|חיבור|מאמר\s+דעה|"
    r"ראפ|הייקו|לימריק|נאום|מחזה|תסריט|ברכה\s+מחורזת)(?=\s|$|[?.!,])")
_CREATE_EN = re.compile(
    r"\b(?:write|compose|make\s+up|create|tell|give|invent)\s+(?:me\s+|us\s+)?(?:a\s+|an\s+|some\s+)?(?:\w+\s+){0,2}"
    r"(?:poem|poetry|song|lyrics|story|tale|joke|jokes|riddle|essay|rap|haiku|limerick|speech|play|script)\b", re.I)


def is_creative_request(text: str) -> bool:
    """A request to write a poem, story, joke, essay or song (not a question about the site)."""
    t = (text or "").strip()
    return bool(_CREATE_HE.search(t) or _CREATE_EN.search(t))
