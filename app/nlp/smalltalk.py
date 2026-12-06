"""Greetings, thanks and goodbyes get a short friendly reply, without searching the site.

Only messages made entirely of such words are handled here ("אהלן", "תודה רבה!", "bye"); a greeting
followed by a real question ("שלום, מה שעות הספרייה?") goes to the normal answer flow.
"""
from __future__ import annotations

import re

GREETINGS = {
    "שלום", "היי", "הי", "אהלן", "הלו", "הלוו", "שלומות", "מה נשמע", "מה שלומך", "מה המצב", "מה קורה",
    "בוקר טוב", "ערב טוב", "צהריים טובים", "צהרים טובים", "לילה טוב", "שבוע טוב", "שבת שלום", "חג שמח",
    "hello", "hi", "hey", "hiya", "good morning", "good evening", "good afternoon", "how are you",
    "מה איתך", "מה שלומכם", "מה העניינים", "מה הולך", "מה קורה אחי", "מה נשמע אחי", "היי אחי", "אהלן אחי",
    "שלום אחי", "יו", "יוו", "אהלן וסהלן", "ברוך הבא", "מה המצב אחי", "מה הסיפור", "מה קורה איתך",
}
THANKS = {
    "תודה", "תודה רבה", "תודה רבה לך", "תודה לך", "תנקס", "אחלה", "מעולה", "סבבה", "יופי", "מצוין", "אוקיי", "אוקי",
    "בסדר", "הבנתי", "thanks", "thank you", "thanks a lot", "great", "ok", "okay", "cool", "perfect",
    "תודה אחי", "תודה גבר", "תודה נשמה", "תותח", "אלוף", "אלופה", "וואלה", "וואלה תודה", "יאללה תודה", "אחלה גבר",
    "מגניב", "חבל על הזמן", "סחתיין", "כל הכבוד", "יפה", "נהדר", "מושלם", "קיבלתי", "הבנתי תודה", "סגור", "יאללה",
}
BYES = {"ביי", "להתראות", "יום טוב", "יום נעים", "שיהיה יום טוב", "bye", "goodbye", "see you", "have a nice day",
        "לא", "לא תודה", "לא צריך", "זהו", "זה הכל", "זה הכול", "אין", "no", "no thanks", "that's all", "nothing"}
YES = {"כן", "כן בבקשה", "כן יש", "יש לי שאלה", "yes", "yes please", "yeah", "sure"}
CHAT = {"אני רוצה לדבר איתך", "בוא נדבר", "בא לי לדבר", "רוצה לדבר", "תדבר איתי", "בוא נדבר קצת", "משעמם לי",
        "אתה יכול לדבר איתי", "אפשר לדבר איתך", "let's talk", "talk to me", "i'm bored", "can we talk"}
IDENTITY = {"מי אתה", "מי את", "מה אתה", "אתה בוט", "את בוט", "אתה רובוט", "אתה אמיתי", "את אמיתית", "אתה פה",
            "את פה", "אתה שם", "את שם", "יש פה מישהו", "יש מישהו", "who are you", "are you a bot", "are you real",
            "are you there", "anyone there"}
INSULTS = {"טיפש", "טיפשה", "טיפשי", "מטומטם", "מטומטמת", "דביל", "דבילי", "אידיוט", "אידיוטית", "סתום", "סתומה",
           "מפגר", "מפגרת", "חמור", "גרוע", "גרועה", "אפס", "זבל", "חרא", "שתוק", "תשתוק", "יא", "אתה", "את", "בוט",
           "ממש", "כזה", "כזאת", "stupid", "idiot", "dumb", "useless", "you", "are", "so", "suck", "bot"}
INSULT_CORE = INSULTS - {"יא", "אתה", "את", "בוט", "ממש", "כזה", "כזאת", "you", "are", "so", "bot"}
INTRO_LEADS = ("קוראים לי", "שמי", "השם שלי", "my name is", "i am", "i'm", "im")
NOT_A_NAME = {"רוצה", "צריך", "צריכה", "מחפש", "מחפשת", "מעוניין", "מעוניינת", "יכול", "יכולה", "שואל", "שואלת",
              "לא", "סטודנט", "סטודנטית", "מועמד", "מועמדת", "הורה", "רוצים", "מנסה", "looking", "interested", "a"}

REPLIES = {
    "greeting_named": {"he": "שלום{visitor}! במה אפשר לעזור?", "en": "Hello{visitor}! How can I help?"},
    "greeting": {"he": "שלום! במה אפשר לעזור?", "en": "Hi! How can I help?"},
    "thanks": {"he": "בשמחה! אם יש עוד שאלה, אני כאן.", "en": "You're welcome! I'm here if you have another question."},
    "bye": {"he": "להתראות, יום נעים!", "en": "Goodbye, have a nice day!"},
    "yes": {"he": "בשמחה, מה השאלה?", "en": "Sure, what's your question?"},
    "intro": {"he": "נעים מאוד{visitor}! במה אפשר לעזור?", "en": "Nice to meet you{visitor}! How can I help?"},
    "identity": {"he": "אני {name}, עוזר דיגיטלי שעונה מתוך המידע שבאתר. אפשר לשאול אותי שאלה, או לבקש לדבר עם נציג.",
                 "en": "I'm {name}, a digital assistant that answers from the information on this website. Ask me a question, or ask for a person."},
    "chat": {"he": "בשמחה! אני כאן בשביל שאלות על {site}, אז על מה תרצה לדבר?", "en": "Happily! I'm here for questions about {site}, so what would you like to talk about?"},
    "insult": {"he": "מצטער שלא עזרתי כמו שצריך. אפשר לנסח את השאלה אחרת, או לדבר עם נציג.",
               "en": "Sorry I wasn't more helpful. You can rephrase the question, or talk to a person."},
}


def _phrases(text: str) -> list[str]:
    t = re.sub(r"[^\w\s'֐-׿]", " ", text.lower())   # drop punctuation and emoji
    return [p.strip() for p in re.split(r"\s{2,}|,|\n", t) if p.strip()] or [t.strip()]


def classify(text: str) -> str | None:
    """greeting | thanks | bye | yes | identity | intro | insult when the whole message is small talk."""
    t = " ".join(re.sub(r"[^\w\s'֐-׿]", " ", text.lower()).split())
    if not t or len(t.split()) > 6:
        return None
    words = t.split()
    # "אבל מי אתה", "נו אז מה קורה": a leading filler word does not change what the message is
    t = re.sub(r"^(אבל|רגע|אז|נו|ו|טוב|אוקיי|אוקי|יאללה|וואלה|אחי|so|but|ok|well)\s+", "", t)
    words = t.split()
    if t in CHAT:
        return "chat"
    if t in YES:
        return "yes"
    if t in IDENTITY or t.removesuffix(" בכלל") in IDENTITY:
        return "identity"
    if set(words) <= INSULTS and set(words) & INSULT_CORE:
        return "insult"
    for lead in INTRO_LEADS:  # "קוראים לי חדווה", "אני חדווה" (one word after "אני" that is not a verb/role)
        if t.startswith(lead + " ") and 1 <= len(words) - len(lead.split()) <= 2:
            return "intro"
    if len(words) == 2 and words[0] == "אני" and words[1] not in NOT_A_NAME:
        return "intro"
    kinds = []
    i = 0
    tables = (("greeting", GREETINGS), ("thanks", THANKS), ("bye", BYES))
    while i < len(words):  # the message must be fully covered by known phrases (longest match first)
        for size in (4, 3, 2, 1):
            chunk = " ".join(words[i:i + size])
            kind = next((k for k, table in tables if chunk in table), None)
            if kind and i + size <= len(words):
                kinds.append(kind)
                i += size
                break
        else:
            return None
    for k in ("bye", "thanks", "greeting"):  # "תודה, ביי" -> bye
        if k in kinds:
            return k
    return None


def reply(kind: str, lang: str, name: str = "", visitor: str | None = None) -> str:
    if kind == "greeting" and visitor:
        kind = "greeting_named"
    r = REPLIES[kind]
    return (r.get(lang) or r["en"]).format(name=name or ("העוזר הדיגיטלי" if lang == "he" else "the assistant"),
                                           visitor=f", {visitor}" if visitor else "",
                                           site=name or ("האתר" if lang == "he" else "this website"))


# --- Taking a message apart: greeting, name, filler and the actual question -----------------------
_GREETING = r"(שלום|היי|הי|הייי|אהלן|הלו|בוקר טוב|צהריים טובים|ערב טוב|ערב נעים|hello|hi|hey|good morning|good evening)"
_INTRO = r"(קוראים לי|שמי|השם שלי(?: הוא| זה)?|my name is)\s+([\w\u0590-\u05ff'\-]{2,20})"
_FILLER = (r"(אני\s+)?(צריך|צריכה|רוצה|רציתי|הייתי רוצה|אשמח|אפשר|רציתי|מבקש|מבקשת|מעוניין|מעוניינת)\s+"
           r"(לדעת|לשאול|לברר|לבדוק|לקבל מידע(?: על)?|לקבל פרטים(?: על)?|לשמוע)(\s+בבקשה)?|"
           r"(תגיד|תגידי|תגידו|תספר|תספרי)(\s+לי)?|יש לי שאלה|שאלה קטנה|רק שאלה|בבקשה|please|"
           r"(i need|i want|i would like|i'd like) to (know|ask)|can you tell me|tell me")
_NOT_A_NAME = {"צריך", "צריכה", "רוצה", "רציתי", "מחפש", "מחפשת", "מעוניין", "מעוניינת", "לא", "פה", "כאן", "שואל",
               "שואלת", "need", "want", "looking", "not", "here", "a", "the"}


def take_apart(text: str) -> tuple[str, str | None]:
    """("the question without greeting, name and filler", "the visitor's name if they gave it").
    "קוראים לי מקסים אני צריך לדעת איך אני יוצר איתכם קשר" -> ("איך אני יוצר איתכם קשר", "מקסים")."""
    t = " " + re.sub(r"\s+", " ", text).strip() + " "
    name = None
    m = re.search(r"(?<![\w\u0590-\u05ff])" + _INTRO + r"(?![\w\u0590-\u05ff])", t, re.I)
    if m and m.group(2).lower() not in _NOT_A_NAME:
        name = m.group(2)
        t = t[:m.start()] + " " + t[m.end():]
    t = re.sub(r"(?<![\w\u0590-\u05ff])" + _GREETING + r"(?![\w\u0590-\u05ff])[,!.]?", " ", t, flags=re.I)
    t = re.sub(r"(?<![\w\u0590-\u05ff])(" + _FILLER + r")(?![\w\u0590-\u05ff])[,:]?", " ", t, flags=re.I)
    core = re.sub(r"\s+", " ", t).strip(" ,.-:")
    if name:
        core = re.sub(r"^(ו|ו?אני)\s+", "", core)
    return (core if len(core) >= 2 else text.strip()), name


# ---------------------------------------------------------------- a greeting with a friendly address
# "שלום מאמי", "אהלן יזלמה", "היי אחי", "בוקר טוב נשמה": a greeting and only a way of calling the other person.
# Searched as a question, "מאמי" matched "מי יבנה" and the bot wrote a whole page about accessibility.
ADDRESS = {
    "מאמי", "מאמיי", "אחי", "אחיי", "אחשלי", "אח", "אחותי", "גבר", "גברת", "נשמה", "נשמות", "חבר", "חברה", "חברים", "חבר'ה",
    "חברה'", "יקירי", "יקירה", "יקיריי", "יזלמה", "זלמה", "יזלמה'", "חביבי", "חביבתי", "חביבה", "עלמי", "עלאק", "מותק", "כפרה",
    "כפרע", "בוס", "אלוף", "אלופה", "מלך", "מלכה", "צדיק", "חמוד", "חמודה", "יפה", "יפיוף", "דודה", "דוד", "שותף", "אחלה",
    "גיבור", "ילדה", "ילד", "אחים", "ברו", "בוטי", "בוט", "רובוט", "לכולם", "וכולם", "שוב", "עוד", "פעם",
    "bro", "buddy", "dude", "man", "guys", "friend", "mate", "there", "bot", "again", "all", "everyone",
}
_ASK = {"מה", "מהו", "מהי", "מי", "איך", "כיצד", "איפה", "היכן", "מתי", "למה", "מדוע", "כמה", "האם", "אילו", "איזה", "איזו",
        "יש", "אפשר", "צריך", "רוצה", "what", "how", "where", "when", "why", "who", "which", "is", "are", "can", "do", "does"}


def greeting_only(text: str, known_words=None) -> bool:
    """A greeting and nothing to look up: a greeting word, and after it only ways of calling someone (or one or two
    words that are not a question and not a word the site uses). "שלום, מה שעות הפתיחה?" is a question."""
    raw = (text or "").strip()
    if not raw or "?" in raw or len(raw.split()) > 6:
        return False
    t = " " + " ".join(re.sub(r"[^\w\s'\u0590-\u05ff]", " ", raw.lower()).split()) + " "
    if not re.search(r"(?<![\w\u0590-\u05ff])" + _GREETING + r"(?![\w\u0590-\u05ff])", t, re.I):
        return False
    rest = re.sub(r"(?<![\w\u0590-\u05ff])" + _GREETING + r"(?![\w\u0590-\u05ff])", " ", t, flags=re.I).split()
    rest = [w for w in rest if w not in ADDRESS and w.rstrip("'") not in ADDRESS
            and not (w.startswith("ו") and w[1:] in ADDRESS)]  # "ושלום חבר'ה", "אחי ויקירי"
    if not rest:
        return True
    if len(rest) > 2 or any(w in _ASK for w in rest):
        return False
    if known_words is not None:
        from app.nlp.text import tokenize

        if any(tok in known_words for w in rest for tok in tokenize(w)):
            return False  # "שלום ספרייה": a word the site uses, maybe a question
    return True
