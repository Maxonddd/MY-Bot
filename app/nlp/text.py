"""Text normalisation, tokenisation and language detection for Hebrew and English.

Hebrew attaches prefixes to words (ו, ה, ב, ל, מ, ש, כ), e.g. "והספרייה" = "and the library".
For keyword search we index each word together with its prefix-stripped variants, so that
"ספרייה" matches "בספרייה" and "והספרייה".
"""
from __future__ import annotations

import re
import unicodedata

HEB_LETTERS = re.compile(r"[א-ת]")
LATIN_LETTERS = re.compile(r"[A-Za-z]")
NIQQUD = re.compile(r"[֑-ׇ]")
TOKEN_RE = re.compile(r"[א-תA-Za-z0-9]+(?:['\"״׳][א-ת]+)?")
SENT_SPLIT = re.compile(r"(?<=[.!?׃])\s+|\n+")

HEB_PREFIXES = ("וכש", "וש", "וה", "וב", "ול", "ומ", "שה", "שב", "של", "כש", "מה", "לה", "בה", "ו", "ה", "ב", "ל", "מ", "ש", "כ")
FINAL_FORMS = str.maketrans({"ך": "כ", "ם": "מ", "ן": "נ", "ף": "פ", "ץ": "צ"})

STOPWORDS = {
    # English
    "a", "an", "the", "is", "are", "was", "were", "be", "to", "of", "and", "or", "in", "on", "at", "for",
    "with", "what", "how", "do", "does", "i", "you", "it", "this", "that", "can", "my", "me", "your",
    # Hebrew
    "של", "את", "על", "עם", "זה", "זו", "זאת", "הוא", "היא", "הם", "הן", "אני", "אתה", "את", "אנחנו",
    "יש", "אין", "מה", "איך", "מי", "אם", "כי", "גם", "או", "לא", "כן", "רק", "כל", "אל", "עד", "אחרי",
    "לפני", "שלי", "שלך", "אפשר", "צריך", "האם", "כמה", "מתי", "איפה", "למה", "עושים", "לעשות",
    "רוצה", "רוצים", "יכול", "יכולה", "יכולים", "ניתן", "בבקשה", "תודה", "שלום", "היי", "please",
    "thanks", "thank", "hi", "hello", "there", "any", "which", "when", "where", "who", "why",
}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = NIQQUD.sub("", text)
    text = text.replace("\u200f", "").replace("\u200e", "")
    return text


def detect_language(text: str, default: str = "he") -> str:
    """Return 'he' or 'en' by script majority."""
    heb = len(HEB_LETTERS.findall(text))
    lat = len(LATIN_LETTERS.findall(text))
    if heb == 0 and lat == 0:
        return default
    # A message with no Hebrew and only a stray Latin letter or two ("1983x1758", "5 km", "ok?")
    # is not a switch to English: keep the conversation's language.
    if heb == 0 and len(re.findall(r"[A-Za-z]{2,}", text)) <= 1 and lat <= 3:
        return default
    return "he" if heb >= lat else "en"


def _variants(token: str) -> list[str]:
    out = [token]
    if HEB_LETTERS.match(token):
        for p in HEB_PREFIXES:
            if token.startswith(p) and len(token) - len(p) >= 2:
                out.append(token[len(p):])
        out = [t.translate(FINAL_FORMS) for t in out]
    return out


def tokenize(text: str, expand: bool = True, drop_stopwords: bool = True) -> list[str]:
    tokens: list[str] = []
    for m in TOKEN_RE.finditer(normalize(text).lower()):
        tok = m.group(0)
        if drop_stopwords and tok in STOPWORDS:
            continue
        if expand:
            for v in _variants(tok):
                if not (drop_stopwords and v in STOPWORDS):
                    tokens.append(v)
        else:
            tokens.append(tok)
    return tokens


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in SENT_SPLIT.split(text) if s and s.strip()]


GARBLE_PATTERNS = [
    re.compile(r"[\u05d0-\u05ea]\d"),          # Hebrew letter glued to a number:  נק"ז200
    re.compile(r"\d[\u05d0-\u05ea]"),          # number glued to a Hebrew letter
    re.compile(r"(^|\s)[.,:;)]\S"),             # punctuation at the start of a word: .)B
    re.compile(r"[A-Za-z.]\((\s|$)"),           # "B.Sc(" : a mirrored parenthesis
]


def garble_score(text: str) -> float:
    """Rough share of RTL extraction artefacts (common in Hebrew PDFs). 0 = clean."""
    if not text:
        return 0.0
    hits = sum(len(p.findall(text)) for p in GARBLE_PATTERNS)
    words = max(1, len(text.split()))
    return hits / words


def short_units(text: str, max_chars: int = 320) -> list[str]:
    """Sentences, further split at line breaks and capped in length (for extractive answers)."""
    out = []
    for sent in split_sentences(text):
        for part in re.split(r"\s*[\n;]\s*|\s+[-•]\s+", sent):
            part = part.strip(" -*#•")
            while len(part) > max_chars:
                cut = part.rfind(" ", 0, max_chars)
                cut = cut if cut > max_chars // 2 else max_chars
                out.append(part[:cut].strip())
                part = part[cut:].strip()
            if part:
                out.append(part)
    return out


def clean_whitespace(text: str) -> str:
    text = text.replace("\ufffd", "")  # bytes that could not be read (a broken encoding): not text
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
