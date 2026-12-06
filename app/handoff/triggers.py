"""Hand-over triggers (spec): explicit request for a human, and frustration (negative sentiment).

The third trigger, "no answer in the knowledge base", is decided by the chat service from the
retrieval relevance and the number of abstentions in the conversation.
"""
from __future__ import annotations

import re

from app.nlp.text import normalize

# A request for a person, not just a mention of the word: "מה תנאי הקבלה לנציג שירות?" is a question about
# a job, "אני רוצה נציג" is a request. So the words must come with asking for one, or stand alone.
_PERSON = r"(?:נציג|נציגה|נציגים|בן[\s-]?אדם|בת[\s-]?אדם|בנאדם|אדם|מישהו|מישהי|מוקדן|מוקדנית|פקיד|פקידה|הצוות|צוות|המשרד|מזכירות|אנושי)"
EXPLICIT_PATTERNS = [
    # Hebrew
    r"^\s*(?:נציג|נציגה|נציג אנושי|בן[\s-]?אדם|בנאדם|אנושי|אדם אמיתי)\s*(?:בבקשה|עכשיו|דחוף)?\s*[!?.]*\s*$",
    r"(?:נציג|נציגה)\s+(?:אנושי|אנושית|אמיתי|אמיתית|חי|בבקשה|עכשיו)", r"אדם אמיתי", r"מישהו אמיתי", r"מישהו (?:אנושי|חי|מהצוות)",
    r"(?:לדבר|לשוחח|להתכתב|לצ'?טט|לדבר איתי)\s+(?:עם|אל)\s+" + _PERSON,
    r"(?:עזרה|לעזור|תמיכה|מענה|לקבל עזרה)\s+(?:מ|של |עם |מאת )?" + _PERSON,
    r"(?:תעביר|תעבירי|העבר|העבירו|להעביר|תחבר|תחברי|לחבר)\s+(?:אותי\s+)?(?:ל|אל\s+)" + _PERSON,
    r"(?:רוצה|רוצים|צריך|צריכה|אפשר|אפשרי|יש|תן|תני|תביא|תביאי)\s+(?:לי\s+)?(?:לקבל\s+|לדבר עם\s+)?(?:נציג|נציגה|בן[\s-]?אדם|בנאדם|מישהו אמיתי)(?:\s+(?:אנושי|אמיתי|בבקשה|עכשיו))?\s*[!?.]*\s*$",
    r"שיחזרו אלי", r"תחזרו אלי", r"שמישהו יחזור אלי", r"שמישהו יתקשר",
    # English
    r"\bhuman\b", r"(live|human|real) agent", r"^\s*(?:an? )?(?:agent|representative)\s*(?:please|now)?[!?.]*\s*$",
    r"(?:talk|speak|chat) (?:to|with) (?:a |an )?(?:person|someone|agent|representative|human)", r"real person",
    r"call me back", r"(?:want|need|get me) (?:a |an )?(?:agent|representative|person|human)",
]
EXPLICIT_RE = re.compile("|".join(EXPLICIT_PATTERNS), re.I)

NEGATIVE_WORDS = {
    # Hebrew (strong signals of frustration)
    "מעצבן", "מתסכל", "מתוסכל", "מתוסכלת", "זוועה", "חסר תועלת", "לא עוזר", "לא עזרת",
    "לא עוזרת", "לא הבנת", "כבר שאלתי", "די כבר", "נמאס", "מגוחך", "בזבוז זמן", "לא עונה לי",
    "תשובה לא נכונה", "לא מה ששאלתי",
    # English
    "useless", "not helpful", "doesn't help", "does not help", "frustrated", "frustrating", "annoying",
    "terrible", "awful", "ridiculous", "waste of time", "wrong answer", "you don't understand",
    "already asked", "stupid",
}


def is_explicit_request(text: str) -> bool:
    return bool(EXPLICIT_RE.search(normalize(text)))


# Asking to reach someone, in any words: to talk, to be connected or called back. "מי מנהל אגף חינוך?" and
# "מי אחראית על המלגות" ask WHO holds a role (information on the site); "אני רוצה לדבר עם מנהל האגף" asks for a person.
_REACH = re.compile(
    r"(?:לדבר|לשוחח|להתכתב|להיפגש|לקבוע פגישה|לתאם פגישה)\s+(?:עם|אל|מול)\s+"
    r"|(?:תחבר|תחברי|תחברו|תעביר|תעבירי|תעבירו|העבר|העבירו|תקשר|תקשרי|תקשרו|לחבר|להעביר|לקשר)\s+(?:אותי|אותנו)"
    r"|(?:שיחזרו|שיחזור|שתחזור|שיתקשרו|שיתקשר|שתתקשר|תחזרו|תתקשרו)\s+(?:אלי|אליי|אלינו)"
    r"|(?:להשאיר|אשאיר)\s+(?:פנייה|פניה|הודעה|פרטים)"
    r"|\b(?:talk|speak|chat)\s+(?:to|with)\b|\bconnect me\b|\btransfer me\b|\bcall me\b|\bget back to me\b",
    re.I)


_ROLE_WORDS = (r"(?:מנהל|מנהלת|מנכ\"?ל|מנכ\"?לית|ראש|יו\"?ר|יושב ראש|יושבת ראש|אחראי|אחראית|רכז|רכזת|מזכיר|מזכירה|דיקן|דיקנית|"
               r"סגן|סגנית|מפקח|מפקחת|יועץ|יועצת|ממונה|רמ\"?ט|מהנדס העיר|גזבר|גזברית|דובר|דוברת|"
               r"head|director|manager|dean|chair|chairman|coordinator|secretary|principal|mayor|ceo)")
_WHO = re.compile(r"^\s*(?:מי|מיהו|מיהי|מיהם|למי|של מי|עם מי|who|whom|whose)(?:\s|$|[?,])", re.I)
_DETAILS_OF = re.compile(r"(?:מה|מהו|מהי|איך|איפה)\s+(?:ה|את\s+ה)?(?:טלפון|מספר|נייד|מייל|דוא\"?ל|אימייל|שם|כתובת|שעות|תפקיד|פרטי)"
                         r"[^?]*\s(?:של|ל)\s*" + _ROLE_WORDS + r"|איך קוראים ל|"
                         r"\b(?:what|which) is (?:the )?(?:phone|number|email|name|address) of\b", re.I)
_ROLE_ONLY = re.compile(r"^\s*(?:ה)?" + _ROLE_WORDS + r"\b[^?!.]{0,40}[?]?\s*$", re.I)
_VERBS = re.compile(r"\b(?:רוצה|רוצים|צריך|צריכה|אפשר|תן|תני|תביא|לדבר|לשוחח|תחבר|תעביר|please|want|need|can i|could i)\b", re.I)


def about_a_role(text: str) -> bool:
    """A question ABOUT who holds a role, not a request to reach one: "מי מנהל אגף חינוך", "מי מנהל מחלקה מדעי
    מחשב", "מה הטלפון של מנהל האגף", "who is the dean", or just the role's name ("מנהל אגף חינוך"). The answer is on
    the site; a person is offered only when the site has none."""
    t = normalize(text)
    if asks_for_a_person(t):
        return False
    if _WHO.search(t) or _DETAILS_OF.search(t):
        return True
    return bool(_ROLE_ONLY.search(t)) and len(t.split()) <= 6 and not _VERBS.search(t)


def asks_for_a_person(text: str) -> bool:
    """The visitor asks to reach a person (not about one): an explicit request for a representative, or asking to
    talk to / be connected with / be called back by someone. Used to check the AI's "person" reading."""
    t = normalize(text)
    return is_explicit_request(t) or bool(_REACH.search(t))


def sentiment_score(text: str) -> float:
    """Return a frustration score in 0..1 (lexicon + punctuation heuristics)."""
    t = normalize(text).lower()
    hits = sum(1 for w in NEGATIVE_WORDS if w in t)
    score = min(1.0, 0.5 * hits)
    if re.search(r"[!?]{3,}", t):
        score += 0.3
    letters = [c for c in text if c.isalpha() and c.isascii()]
    if len(letters) >= 8 and sum(c.isupper() for c in letters) / len(letters) > 0.7:
        score += 0.3  # SHOUTING
    return min(1.0, score)


def is_frustrated(text: str, repeats: int = 0, threshold: float = 0.5, unanswered: int = 0) -> bool:
    """Frustration = negative wording, or the same question asked again after a failed answer. With a
    sentiment model (optional), a clearly negative message after an unanswered or repeated question too."""
    if sentiment_score(text) >= threshold or repeats >= 2:
        return True
    if repeats or unanswered:
        from app.nlp.sentiment import negative_score

        neg = negative_score(text)
        return neg is not None and neg >= 0.9
    return False
