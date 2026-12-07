"""Guardrails applied around generation.

* Relevance gate: no passage relevant enough -> the bot abstains instead of guessing.
* Faithfulness check: share of answer sentences whose content words appear in the retrieved
  context (a lightweight, offline approximation of RAGAS faithfulness).
* Citation clean-up: keep only citation numbers that exist.
"""
from __future__ import annotations

import re

from app.nlp.text import split_sentences, tokenize

CITE_RE = re.compile(r"\[(\d+)\]")
# The model also writes combined citations: [1,2], [1, 3, 4], [2-4], [1،2]. A citation is always inside square
# brackets, a real number ("11,500") never is, so the brackets are what tells them apart.
ANY_CITE_RE = re.compile(r"\[\s*(\d+(?:\s*[,،;\-–]\s*\d+)*)\s*\]")


def _cite_numbers(inner: str) -> list[int]:
    nums: list[int] = []
    for part in re.split(r"\s*[,،;]\s*", inner.strip()):
        if re.fullmatch(r"\d+\s*[\-–]\s*\d+", part):
            a, b = (int(x) for x in re.split(r"\s*[\-–]\s*", part))
            if 0 < b - a < 20:
                nums.extend(range(a, b + 1))
                continue
        if part.isdigit():
            nums.append(int(part))
    return nums


def normalize_citations(text: str) -> str:
    """[1,2] -> [1][2], so every part of the system (sources, widget, checks) sees one form."""
    return ANY_CITE_RE.sub(lambda m: "".join(f"[{n}]" for n in _cite_numbers(m.group(1))), text or "")


def strip_citations(text: str) -> str:
    return ANY_CITE_RE.sub("", text or "").strip()


def cited_numbers(text: str) -> list[int]:
    return sorted({n for inner in ANY_CITE_RE.findall(text or "") for n in _cite_numbers(inner)})


def faithfulness(answer: str, context: str, sentence_threshold: float = 0.5) -> float:
    ctx = set(tokenize(context))
    sentences = [s for s in split_sentences(strip_citations(answer)) if len(tokenize(s)) >= 3]
    if not sentences:
        return 1.0
    supported = 0
    for s in sentences:
        toks = set(tokenize(s, expand=False))
        if not toks:
            supported += 1
            continue
        hit = sum(1 for t in toks if any(v in ctx for v in tokenize(t)))
        if hit / len(toks) >= sentence_threshold:
            supported += 1
    return supported / len(sentences)


FOREIGN_SCRIPT = re.compile(r"[\u0400-\u04ff\u0600-\u06ff\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def has_foreign_script(text: str) -> bool:
    """Small local models sometimes drift into another language mid-answer (Cyrillic, Chinese...).
    Answers are only given in Hebrew or English, so such letters mean a broken answer."""
    return bool(FOREIGN_SCRIPT.search(text))


def wrong_language(answer: str, language: str) -> bool:
    """The answer is written in the other language than the conversation's (Hebrew passages pulled a small model
    into Hebrew under an English question, or the other way round). Names and terms in the other script inside a
    sentence do not count: the majority of the letters decides."""
    from app.nlp.text import detect_language

    if language not in ("he", "en") or not answer or "[[NO_ANSWER]]" in answer:
        return False
    text = re.sub(r"\[\d+\]|\*\*|https?://\S+", " ", answer)
    return detect_language(text, language) != language


# The model sometimes wraps its citations in its own label: "(מקור: [1])", "(מקורות: [1], [2])", "(Source: [1])",
# or "... 1995 מקור: [1]". The widget hides the numbers and lists the sources under the answer, so the label
# would stay behind as an empty "(מקור:)". Only the bare numbers are kept. A label with real words inside
# ("(מקור: אתר המשרד)") is not touched.
_LABEL_WORDS = r"(?:מקור(?:ות)?|ה?מקור(?:ות)?|sources?|references?|ref\.?)"
_CITES = r"(?:\[\s*\d+(?:\s*[,،;\-–]\s*\d+)*\s*\]\s*(?:[,،;]|ו-?|and)?\s*)*"
_SOURCE_LABEL_PAREN = re.compile(r"[ \t]*[(（]\s*" + _LABEL_WORDS + r"\s*[:：]?\s*(" + _CITES + r")[)）]", re.I)
_SOURCE_LABEL_INLINE = re.compile(r"(?<=\S)[ \t]+[-–,]?[ \t]*" + _LABEL_WORDS + r"[ \t]*[:：][ \t]*(?=\[\s*\d)", re.I)


def drop_source_labels(text: str) -> str:
    """"1995 (מקור: [1])." -> "1995 [1]." and an empty "(מקור:)" goes."""
    def keep_numbers(m: re.Match) -> str:
        nums = "".join(ANY_CITE_RE.findall(m.group(1)) and
                       [f"[{n}]" for inner in ANY_CITE_RE.findall(m.group(1)) for n in _cite_numbers(inner)])
        return " " + nums if nums else ""
    text = _SOURCE_LABEL_PAREN.sub(keep_numbers, text or "")
    text = _SOURCE_LABEL_INLINE.sub(" ", text)
    return re.sub(r"[ \t]+([.,;:!?])", r"\1", text)


_BOLD = re.compile(r"\*\*([^*\n]+?)\*\*")


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"\s+", ANY_CITE_RE.sub(" ", text).replace("*", " ")) if re.search(r"\w", w)]


def trim_bold(text: str) -> str:
    """Bold is for the few key facts ("SCE נוסדה בשנת **1995**"). A small model often bolds the whole sentence
    ("**SCE נוסדה בשנת 1995.**"), and then nothing stands out. In a line where most words are bold and the bold
    is a sentence (4 words or more, or a shorter one that ends with a full stop), the bold is removed. Kept: a
    short fact on its own ("- **8:00 עד 20:00** [1]") and a short title or question ("**מתי נוסדה SCE?**",
    "**שעות פתיחה:**")."""
    out = []
    for line in (text or "").splitlines():
        spans = _BOLD.findall(line)
        if not spans:
            out.append(line)
            continue
        rest = _BOLD.sub(" ", re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line))
        bold_words = sum(len(_words(b)) for b in spans)
        all_words = bold_words + len(_words(rest))
        heading = len(spans) == 1 and spans[0].rstrip().endswith((":", "?", "：")) and bold_words <= 8
        sentence = bold_words >= 4 or any(b.rstrip().endswith((".", "!")) for b in spans)
        if all_words and bold_words / all_words >= 0.6 and sentence and not heading:
            line = _BOLD.sub(lambda m: m.group(1), line)
        out.append(line)
    return "\n".join(out)


def remove_invalid_citations(answer: str, max_n: int) -> str:
    """Combined citations are split ([1,2] -> [1][2]) and numbers with no passage are dropped. A label the
    model put around them ("(מקור: [1])") is removed, the numbers stay."""
    answer = normalize_citations(drop_source_labels(answer))
    return CITE_RE.sub(lambda m: m.group(0) if 1 <= int(m.group(1)) <= max_n else "", answer)


# ---------------------------------------------------------------- facts: numbers, times, dates, phones, emails
# The wording of an answer may differ from the site (Hebrew inflections, synonyms) and is checked by
# meaning. FACTS may not: "open until 18:00" and "open until 20:00" mean almost the same to an embedding
# model, and only one is true. Every fact in the answer must appear in the passages, as written there.
_EMAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_URL = re.compile(r"https?://\S+|www\.\S+")
# Israeli phone numbers, and the short "star" numbers (*2700). A star right after another star or a letter is
# Markdown emphasis (**1983**), not a star number.
_PHONE = re.compile(r"(?<![\d])(?:\+?972[-\s]?|0)\d{1,2}[-\s]?\d{3}[-\s]?\d{3,4}(?![\d])|(?<![\w*])\*\d{4}(?![\d*])")
_MD_EMPHASIS = re.compile(r"\*\*|__|(?<![\w*])\*(?=[^\s*])([^*\n]*?)(?<=[^\s*])\*(?![\w*])")


def _strip_markdown(text: str) -> str:
    """**1983** -> 1983, *word* -> word: emphasis is not part of a fact."""
    return _MD_EMPHASIS.sub(lambda m: m.group(1) or "", text)
_NUMBER = re.compile(r"(?<![\w])\d+(?:[.,:/]\d+)*")
_LIST_MARK = re.compile(r"^\s*\d{1,2}[.)]\s", re.M)


def _phone_key(p: str) -> str:
    d = re.sub(r"\D", "", p)
    return "0" + d[3:] if d.startswith("972") else d


def _number_key(n: str) -> str | None:
    """A number as a comparable key: 11,500 = 11500; 08:00 = 8:00; 03/12/2026 = 3.12.2026."""
    if re.fullmatch(r"\d{1,2}:\d{2}", n):
        h, m = n.split(":")
        return f"t{int(h)}:{m}"
    if re.fullmatch(r"\d{1,2}[./]\d{1,2}[./]\d{2,4}", n):
        parts = [str(int(x)) for x in re.split(r"[./]", n)]
        return "d" + ".".join(parts)
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", n):
        n = n.replace(",", "")
    n = n.rstrip(".,:/")
    return "n" + n if n else None


def facts(text: str) -> dict[str, str]:
    """key -> the fact as written, for every email, phone, time, date and number of 2+ digits."""
    out: dict[str, str] = {}
    text = _URL.sub(" ", _strip_markdown(strip_citations(text or "")))
    for m in _EMAIL.finditer(text):
        out["e" + m.group(0).lower().rstrip(".")] = m.group(0)
    text = _EMAIL.sub(" ", text)
    for m in _PHONE.finditer(text):
        out["p" + _phone_key(m.group(0))] = m.group(0)
    text = _PHONE.sub(" ", text)
    text = _LIST_MARK.sub(" ", text)  # "1. ", "2) " are list numbers, not facts
    for m in _NUMBER.finditer(text):
        raw = m.group(0)
        key = _number_key(raw)
        if key is None:
            continue
        digits = re.sub(r"\D", "", raw)
        if key.startswith("n") and len(digits) < 2:
            continue  # a single digit ("2 options") is usually counting, not a fact from the site
        out[key] = raw
    return out


# "כ-35 אלף צרכנים" on the site, "35,000 צרכנים" in the answer: the same number in other words.
_SCALED = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:-?\s*)(אלף|אלפים|אלפי|K\b|thousand|מיליון|מליון|million|M\b|מיליארד|billion)", re.I)
_SCALE = {"אלף": 1_000, "אלפים": 1_000, "אלפי": 1_000, "k": 1_000, "thousand": 1_000, "מיליון": 1_000_000,
          "מליון": 1_000_000, "million": 1_000_000, "m": 1_000_000, "מיליארד": 1_000_000_000, "billion": 1_000_000_000}


def _scaled_numbers(text: str) -> set[str]:
    """Number keys for "35 אלף" (= 35000), "1.5 מיליון" (= 1500000), the way an answer may write them."""
    out = set()
    for num, word in _SCALED.findall(text or ""):
        try:
            value = float(num.replace(",", ".")) * _SCALE[word.lower()]
        except (ValueError, KeyError):
            continue
        if value == int(value):
            out.add("n" + str(int(value)))
    return out


def unsupported_facts(answer: str, context: str, question: str = "") -> list[str]:
    """Facts of the answer that the passages (or the visitor's own question) do not contain."""
    have = facts(context) | facts(question)
    have = {**have, **{k: k for k in _scaled_numbers(context) | _scaled_numbers(question)}}
    # a number may also sit inside a longer one of the site ("2026" in "1.1.2026", "500" in "₪500"), or in a
    # range ("1983" and "2003" in "1983-2003" or "1983–2003")
    ctx_digits = set(re.findall(r"\d+", context or ""))
    missing = []
    for key, raw in facts(answer).items():
        if key in have:
            continue
        if key.startswith("n") and key[1:].replace(".", "").isdigit() and key[1:] in ctx_digits:
            continue
        if key.startswith("p") and len(key) == 5 and key[1:] in ctx_digits:
            continue  # a star number (*2700) the site writes without the star
        missing.append(raw)
    return missing


def drop_unsupported_fact_lines(answer: str, context: str, question: str = "") -> str | None:
    """The answer without the lines whose facts the passages do not contain, when a real answer is left."""
    lines = answer.splitlines()
    kept = [l for l in lines if not unsupported_facts(l, context, question)]
    if len(kept) == len(lines):
        return answer
    body = [l for l in kept if len(tokenize(strip_citations(l), expand=False)) >= 3 and not l.strip().endswith(":")
            and not _OWN_SOURCES.match(l)]
    return "\n".join(kept).strip() if body else None



# "מקורות:", "**Sources:** [1] [2]", "### מקורות" — the model's own sources section (the widget shows the sources)
_OWN_SOURCES = re.compile(r"^\s*[#*_>\-\s(]*(?:מקורות|מקור|sources?|references?)\s*[*_]*\s*(?:[:：].*)?$", re.I)
# "תשובה:" / "Answer:" at the very start: a form label, not how a person talks
_LABEL = re.compile(r"^\s*[*_]*\s*(?:תשובה|התשובה|answer)\s*[*_]*\s*[:：]\s*[*_]*\s*", re.I)
# "[שנה לא מצוינת]", "[לא צוין]", "[N/A]": a template's gap the model filled with a placeholder
PLACEHOLDER = re.compile(r"\[[^\]\d]*(?:לא\s*צוינ|לא\s*מצוינ|לא\s*ידוע|חסר|unknown|not\s+(?:specified|given|stated|available)"
                         r"|n/?a\b|tbd)[^\]]*\]", re.I)


# "**שאלות:**", "שאלות נוספות:", "אולי יעניין אותך:" with questions under it: the model's own suggestions. The widget
# shows the real ones (questions the bot can answer) under the answer, so these go, with their list.
_OWN_QUESTIONS = re.compile(
    r"^\s*[#*_>\-\s(]*(?:שאלות(?:\s+(?:נוספות|המשך|קשורות|שאולי\s+יעניינו\s+אותך|שאפשר\s+לשאול))?|"
    r"אולי\s+(?:יעניין\s+אות(?:ך|כם)|תרצ(?:ה|י|ו)\s+לשאול)|אפשר\s+גם\s+לשאול|"
    r"(?:related|follow[- ]?up|more|other)\s+questions|you\s+(?:might|may)\s+also\s+(?:ask|like))\s*[*_]*\s*[:：]?\s*[*_]*\s*$",
    re.I)
_LIST_LINE = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])\s+|^\s*[*_]*[^\n]{3,200}\?\s*[*_]*\s*$")


def drop_own_questions(answer: str) -> str:
    lines = (answer or "").splitlines()
    out, skipping = [], False
    for line in lines:
        if _OWN_QUESTIONS.match(line):
            skipping = True
            continue
        if skipping:
            if not line.strip() or _LIST_LINE.match(line):
                continue  # the suggested questions under the heading
            skipping = False
        out.append(line)
    return "\n".join(out).rstrip()


def visible_answer(answer: str) -> str:
    """The answer as the visitor will read it. The model sometimes writes its own "מקורות:" line (the widget
    shows the sources itself): it is removed, and so is everything after it. What is left without citation
    marks and Markdown signs must be real text, or the answer is empty."""
    lines = (answer or "").splitlines()
    for i, line in enumerate(lines):
        if _OWN_SOURCES.match(line):
            lines = lines[:i]
            break
    text = _LABEL.sub("", drop_own_questions("\n".join(lines)).strip(), count=1)
    # a line holding a placeholder instead of a fact says nothing true: it goes
    text = "\n".join(line for line in text.splitlines() if not PLACEHOLDER.search(line)).strip()
    readable = re.sub(r"[\s*_#>\-:•|.,]+", "", strip_citations(text))
    return text if len(readable) >= 2 else ""
