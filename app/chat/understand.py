"""Understanding the message, the way a good service person would, in one AI call.

The AI reads the message once, with the recent conversation and the organisation's name, and writes three
things in plain lines:

    INTENT: site | general | other | person | chat
    QUESTION: the visitor's question as a complete sentence, typos fixed, follow-ups filled in
    SEARCH: a short search phrase in the website's words   (zero to three lines)
    PART: one of several separate questions in the message   (only when there are two to four of them)

A message with several separate questions ("when was X founded, by whom, and what do you study in Y?") is split
into PART lines in the same AI call, so a plain question costs nothing more. A split is used only when the
message itself looks like several questions (`split_questions`, no AI): "when and where do I register" asks two
details of one thing, and stays one question even if the model splits it. When the model finds fewer questions
than the message shows (2 of 3, or none), the message's own pieces are used, so none is swallowed.

Safety does not depend on this step being right:
- the visitor's own words are ALWAYS searched as well, so a wrong rewrite can only add candidates;
- the answer is still written only from the site's passages and checked (fact check, citations);
- when the AI is slow, offline or writes something unreadable, the message is treated as a site question
  and searched as written (the safe default).

Whatever the intent, the bot answers only from the site: a question the site does not answer gets "not found"
(and a person after repeated misses), never an answer from the model's own knowledge.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field

from app.llm.prompts import LANGUAGE_NAMES

log = logging.getLogger(__name__)

INTENTS = ("site", "general", "other", "person", "chat")

UNDERSTAND = (
    "You help the chat assistant of the website \"{site}\" understand what a visitor means. Visitors write "
    "fast: spelling mistakes, missing or swapped letters, short follow-ups (\"and on Friday?\"), slang. "
    "Read the conversation and the new message and reply in exactly this format, nothing else:\n"
    "INTENT: <one word>\n"
    "QUESTION: <the visitor's question as one complete sentence>\n"
    "SEARCH: <a short search phrase>\n"
    "SEARCH: <another short search phrase, optional>\n"
    "PART: <only if the message asks several separate questions: one of them> | <a search phrase for it>\n"
    "PART: <the next one> | <a search phrase for it>\n\n"
    "INTENT is one of:\n"
    "site - asks about {site} or anything whose answer could be specific to it (services, prices, dates, "
    "hours, people, history, contact, location, jobs, how to do something there). When in doubt: site.\n"
    "general - a basic question in {site}'s field that anyone knowledgeable answers the same way everywhere.\n"
    "other - general knowledge unrelated to {site} (history, politics, sports, trivia, homework, recipes), and "
    "any request to write something creative (a poem, a song, a story, a joke, an essay), even about {site}.\n"
    "person - wants to talk to a human representative now. A question ABOUT a job or a role is site.\n"
    "chat - not a question: greetings, thanks, feelings, a joke, a comment.\n\n"
    "QUESTION: write it in {language}, fix typos (the organisation's name is written \"{names}\"), and fill in "
    "what a follow-up refers to from the conversation. Never add a detail the visitor did not ask about, and "
    "never answer the question.\n"
    "SEARCH: up to three short phrases (2-6 words) with the words a website would use for this, in "
    "{language}. Leave them out for chat and person.\n"
    "PART: ONLY when the message asks two to four DIFFERENT questions that each need their own answer (\"when "
    "was it founded, who founded it, and what is studied in computer science?\"): one PART line per question, "
    "in order, each a complete question in {language} with the subject filled in. Several details of the SAME "
    "thing are one question, never split (\"when and where do I register?\", \"what are the hours and the "
    "address of the library?\"). For one question, write no PART line at all. After each PART question write \" | \" "
    "and a short search phrase for it with the words a website would use (\"who manages the department\" -> "
    "\"head of the department\")."
)

# A label anywhere in a line ("1. INTENT: site", "**QUESTION:** ..."); markdown is removed first.
_LINE = re.compile(r"\b(INTENT|QUESTION|SEARCH(?:ES)?|PARTS?)\s*[:：]\s*(.*?)\s*$", re.I | re.M)
MAX_PARTS = 4
_MARKDOWN = re.compile(r"[*_`#>]+")
_SPLIT = re.compile(r"\s*[,;|،]\s*|\s+/\s+")


@dataclass
class Understanding:
    intent: str = "site"
    question: str = ""
    searches: list[str] = field(default_factory=list)
    ok: bool = False  # False: the AI step was skipped or failed, the message is used as written
    parts: list[str] = field(default_factory=list)  # separate questions in one message (2-4), else empty
    # for each part, a search phrase in the website's words the model wrote after it ("" when none)
    part_searches: list[str] = field(default_factory=list)

    def queries(self, original: str) -> list[str]:
        """What is searched: the visitor's own words first (always), then the understood question and the
        AI's phrases. Duplicates removed; at most five searches."""
        out = [original] + ([self.question] if self.question else []) + self.searches
        return list(dict.fromkeys(q.strip() for q in out if q and q.strip()))[:5]


def parse(out: str, original: str) -> Understanding:
    """Reads the three labels wherever the model put them (an opening sentence, bold labels, numbering).
    Search phrases written on one line with commas are separate searches."""
    found: dict[str, list[str]] = {}
    for key, value in _LINE.findall(_MARKDOWN.sub("", out or "")):
        value = value.strip().strip('"\'״').strip()
        key = ("SEARCH" if key.upper().startswith("SEARCH") else "PART" if key.upper().startswith("PART")
               else key.upper())
        if not value:
            continue
        if key == "SEARCH":
            found.setdefault(key, []).extend(p.strip().strip('"\'') for p in _SPLIT.split(value) if len(p.strip()) >= 2)
        else:
            found.setdefault(key, []).append(value)
    intent = (found.get("INTENT") or [""])[0].lower()
    intent = next((w for w in re.findall(r"[a-z]+", intent) if w in INTENTS), "")
    if not intent:
        return Understanding(question=original, parts=choose_parts([], original))
    question = (found.get("QUESTION") or [original])[0][:300]
    searches = list(dict.fromkeys(s[:120] for s in (found.get("SEARCH") or [])))[:3]
    phrase_of: dict[str, str] = {}
    for line in found.get("PART") or []:
        question_part, _, phrase = line.partition("|")
        question_part, phrase = question_part.strip()[:300], phrase.strip(" \"'")[:120]
        if len(question_part) >= 4 and question_part not in phrase_of:
            phrase_of[question_part] = phrase
    parts = list(phrase_of)[:MAX_PARTS]
    chosen = choose_parts(parts if len(parts) >= 2 else [], original)
    return Understanding(intent=intent, question=question, searches=searches, ok=True, parts=chosen,
                         part_searches=[phrase_of.get(p, "") for p in chosen])


# Words that open a question. The weak ones ("is", "can", "האם", "אפשר") open one only right after a question mark, a
# comma or "and"; inside a sentence they are just words.
_QUESTION_OPENERS = {"מה", "מהו", "מהי", "מהם", "מהן", "מי", "איך", "כיצד", "איפה", "היכן", "מתי", "למה", "מדוע", "כמה",
                     "אילו", "איזה", "איזו", "מאיפה", "לאן", "what", "how", "where", "when", "why", "who", "which",
                     "whom", "whose"}
_WEAK_OPENERS = {"האם", "אפשר", "ניתן", "is", "are", "can", "do", "does", "will", "should"}
# Small words that belong to the question word after them ("עד מתי", "על ידי מי", "by whom").
_LEADING = {"עד", "על", "ידי", "של", "עם", "אל", "בין", "by", "until", "from", "to", "for", "of", "with", "at", "in", "on"}
_FILLER = {"ו", "and", "also", "גם", "או", "or", "the", "a", "an", "לדעתך", "בעצם", "please", "בבקשה", "שלום", "היי",
           "הי", "hi", "hello", "hey", "תודה", "thanks"}
def _leading(token: str) -> bool:
    """A small word that belongs to the question word after it, also with "and" in front ("ועם מי", "ועד מתי")."""
    return token in _LEADING or (token.startswith("ו") and token[1:] in _LEADING)


_TOKEN = re.compile(r"[\w\u0590-\u05ff'\"״-]+|[?;؟\n]")


def _opener(token: str, after_break: bool) -> tuple[bool, bool]:
    """(opens a question, came with "and" in front). "ומה", "ובאיזה" open one; "ולכמה" does not (a detail)."""
    for prefix in ("", "ו", "וב", "ב"):
        if prefix and not token.startswith(prefix):
            continue
        word = token[len(prefix):]
        if prefix in ("וב", "ב") and word not in ("איזה", "איזו", "אילו"):
            continue
        joined = prefix.startswith("ו")
        if word in _QUESTION_OPENERS or (word in _WEAK_OPENERS and (after_break or joined)):
            return True, joined
    return False, False


def _content(token: str) -> bool:
    word = token[1:] if token.startswith("ו") and len(token) > 2 else token
    return not (token in _FILLER or word in _FILLER or _leading(token) or len(token) <= 1
                or token in _QUESTION_OPENERS or token in _WEAK_OPENERS)


def split_questions(text: str) -> list[str]:
    """The message cut into its separate questions, without AI. A question word starts a new one (with the small
    words just before it: "עד מתי", "על ידי מי"), and so does a question mark; a piece that asks about nothing
    by itself joins the question before it ("מתי נוסד X, על ידי מי") or, at the start, the one after it ("מתי
    ואיפה נרשמים" is one question). Commas alone never cut: "the hours, the address and the phone" is one."""
    text = text or ""
    tokens = [(m.group(0), m.start(), m.end()) for m in _TOKEN.finditer(text)]
    cuts, after_break = [0], True
    for i, (tok, start, end) in enumerate(tokens):
        low = tok.lower()
        if low in "?;؟\n":
            cuts.append(end)
            after_break = True
            continue
        opens, _ = _opener(low, after_break)
        if opens:
            j = i
            while j > 0 and _leading(tokens[j - 1][0].lower()):
                j -= 1
            cuts.append(tokens[j][1])
        after_break = low in ("ו", "and") or bool(re.search(r",\s*$", text[:start]))
    cuts = sorted(set(c for c in cuts if 0 <= c <= len(text))) + [len(text)]
    pieces = [text[a:b] for a, b in zip(cuts, cuts[1:])]
    merged: list[str] = []
    carry = ""
    for piece in pieces:
        if not piece.strip(" ,;?؟\n"):
            if merged:
                merged[-1] += piece
            continue
        has = any(_content(t.lower()) for t in _TOKEN.findall(piece) if t not in "?;؟\n")
        if not has:
            if merged:
                merged[-1] += piece
            else:
                carry += piece
            continue
        merged.append(carry + piece)
        carry = ""
    if carry and merged:
        merged[-1] += carry

    def tidy(q: str) -> str:
        q = re.sub(r"(?:[\s,]+(?:and|ו))+\s*$", "", q.strip(" ,;\n"), flags=re.I).strip(" ,;\n")
        first = q.split(maxsplit=1)[0] if q.split() else ""
        if first.startswith("ו") and (_opener(first.lower(), True)[0] or first[1:].lower() in _LEADING):
            q = q[1:]  # "ומה מחיר החדר" -> "מה מחיר החדר"
        elif first.lower() == "and":
            q = q[3:].lstrip()
        return q.strip()

    return [tidy(q) for q in merged if tidy(q)]


def separate_questions(text: str) -> int:
    """How many separate questions the message itself looks like (no AI); see split_questions."""
    return len(split_questions(text))


def choose_parts(model_parts: list[str], original: str) -> list[str]:
    """The separate questions to answer. The model's (better worded, subject filled in) when it found at least as
    many as the message shows; when it found fewer (a small model gave 2 of 3, or none), the message's own pieces,
    so no question is swallowed. One question: none."""
    own = split_questions(original)
    if len(own) < 2:
        return []
    if len(model_parts) >= len(own):
        return model_parts[:MAX_PARTS]
    return own[:MAX_PARTS]


_ASK_WORDS = {"מה", "מהו", "מהי", "מהם", "מהן", "מי", "איך", "כיצד", "איפה", "היכן", "מתי", "למה", "מדוע", "כמה", "האם",
              "אילו", "איזה", "איזו", "יש", "אפשר", "ניתן", "צריך", "של", "עם", "על", "את", "זה", "זו", "לי", "לך", "לכם",
              "אתם", "אני", "הוא", "היא", "the", "a", "an", "is", "are", "what", "how", "where", "when", "why", "who",
              "which", "can", "do", "does", "of", "for", "to", "in", "you", "i"}


def invented(question: str, message: str, convo: str, names: str) -> bool:
    """The "question" is not the visitor's: an answer (several sentences, much longer than the message), or mostly
    words the visitor never wrote and the conversation never had. Fixing typos and filling in a follow-up from the
    conversation (or adding the organisation's name) is fine."""
    from app.nlp.text import tokenize

    q = (question or "").strip()
    if not q:
        return False
    if len(re.findall(r"[.!]\s", q + " ")) >= 2 and len(q) > 2 * len(message) + 30:
        return True  # several sentences: an answer, not a question
    known = set(tokenize(f"{message} {convo} {names}", expand=False))
    words = [w for w in tokenize(q, expand=False) if w not in _ASK_WORDS and len(w) > 1]
    if not words:
        return False
    new = [w for w in words if w not in known and not any(k.startswith(w[:4]) for k in known if len(w) >= 4)]
    return len(q) > 3 * len(message) + 40 and len(new) / len(words) > 0.5


def _convo(history: list[dict], last: int = 6, chars: int = 240) -> str:
    return "\n".join(f"{'Visitor' if m['role'] == 'user' else 'Assistant'}: {m['content'][:chars]}"
                     for m in history[-last:])


async def understand(llm, text: str, *, site_name: str, names: str, lang: str, history: list[dict],
                     timeout: float = 25.0) -> Understanding:
    if llm.name.startswith("offline"):
        return Understanding(question=text, parts=choose_parts([], text))
    system = UNDERSTAND.format(site=site_name, names=names or site_name, language=LANGUAGE_NAMES.get(lang, "the visitor's language"))
    convo = _convo(history)
    user = (f"Conversation so far:\n{convo}\n\n" if convo else "") + f"New message: {text}"
    try:
        out = await asyncio.wait_for(llm.complete(system, user), timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        log.info("understanding skipped, the message is used as written: %s", str(exc)[:120])
        return Understanding(question=text, parts=choose_parts([], text))
    u = parse(out, text)
    if u.ok and invented(u.question, text, convo, names or site_name):
        # The model answered (or made up a subject) instead of restating the message: "מאמי הוא כינוי חיבה... האם
        # אתה מחפש מידע על מי יבנה?". The visitor's own words are searched, so a plain word cannot pass as a question.
        log.info("understanding ignored, its question is not the visitor's: %r", u.question[:160])
        u = Understanding(intent=u.intent if u.intent in ("chat", "person", "other") else "site", question=text,
                          searches=[], ok=True, parts=u.parts)
    if u.intent == "person":
        from app.handoff.triggers import about_a_role

        if about_a_role(text):
            # The model read a question ABOUT a role as a request for a person ("מי מנהל מחלקה מדעי מחשב", "מי מנהל
            # אגף חינוך"). Nobody asked to be passed on: the site is searched first, and a person is offered only
            # when it has no answer (or the visitor asks for one).
            log.info("understanding said person, but the message asks about a role: searching the site first")
            u = Understanding(intent="site", question=u.question, searches=u.searches or [], ok=u.ok)
    log.info("understood: intent=%s question=%r searches=%s%s%s", u.intent, u.question, u.searches,
             f" parts={u.parts}" if u.parts else "", "" if u.ok else " (unreadable reply, used as written)")
    return u
