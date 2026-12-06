"""Text that is on every page of a site and says nothing about any one page.

The navigation menu, the footer, an accessibility widget's keyboard help, a cookie notice: a scan reads them
again on every page. Left in, they fill the passages (a page's only passage can be the widget's help), the
search finds them for every question, and the learning reads them a hundred times.

Two layers:
- widget_lines(): lines that are an accessibility or cookie widget's own vocabulary, dropped on any page
  where several of them appear together (one page is enough to know).
- SiteLines: lines counted across the site's pages during a scan. A line on at least 40% of the pages
  (and at least 5 pages, once 8 pages were read) is the site's frame, and is taken out of every page before
  it is cut into passages. The menu and the footer still have their own pages (#site-menu, #site-footer),
  so nothing the visitor may ask about is lost.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

MIN_PAGES = 8      # below this the site is too small to tell its frame from its content
MIN_REPEATS = 5    # a line must repeat on at least this many pages
SHARE = 0.4        # ...and on at least this share of the pages read

_MARKS = re.compile(r"^[\s>*#+\-•·|]+|[*_`]+")


def key(line: str) -> str:
    """A line without list marks, bold marks and extra spaces: '- **הבא :** x' and '* **הבא :** x' match."""
    return re.sub(r"\s+", " ", _MARKS.sub("", line or "")).strip()


# ---------------------------------------------------------------- widget vocabulary
# Accessibility toolbars (Nagish, EqualWeb, UserWay, Enable, "פרופיל נגישות") and cookie banners.
_A11Y_WORDS = re.compile(
    r"^(הבא|הקודם|לחץ|הקלד|מחק|גלול מטה|גלול מעלה|פתח נגישות|סגור נגישות|עמוד קודם|עמוד הבא|טען מחדש|"
    r"יציאה/סיים)\s*:|"
    r"^(כבה|הפעל) מיקרופון$|^קורא מסך$|^פרופיל (עזר|נגישות)|^הצמד טקסט ל|^מרכז טקסט$|^סמן עכבר|"
    r"^הדגשת (קישורים|כותרות|רחף)|^הדגשה בעת פוקוס|^גופן קריא|^תומך (מיקוד|קריאה)|^הגדלת (טקסט|גופן)|"
    r"^הקטנת (טקסט|גופן)|^ניגודיות (כהה|קלה|גבוהה|הפוכה)|^מונוכרום|^גווני אפור|^רוויה (נמוכה|גבוהה)|"
    r"^עצירת (אנימציות|הבהובים)|^הסתרת תמונות|^השתקת צלילים|^ניווט מקלדת|^מצב קריאה|^איפוס הגדרות|"
    r"^כללי הפעל/כבה רכיבי נגישות|^תפריט נגישות$|^הצהרת נגישות$|^נגישות$|^accessibility (menu|statement)$|"
    r"^(increase|decrease) text|^(high|dark|light) contrast$|^grayscale$|^readable font$|^highlight links$|"
    r"^keyboard navigation$|^reset( settings)?$|^stop animations$|^big cursor$",
    re.I)
_COOKIE = re.compile(r"(עוגיות|קובצי cookie|cookies?\b).{0,80}(אתר|שימוש|מסכים|הסכמה|לחוויית|website|use|consent|"
                     r"accept|experience)|^(אישור|מאשר|אני מסכים|קבל הכל|accept( all)?|i agree|got it)$", re.I)


def widget_lines(text: str, at_least: int = 4) -> str:
    """The text without an accessibility widget's (or cookie banner's) lines, when the widget is there:
    at least `at_least` of its lines on the page. One or two such words in a real sentence are kept."""
    lines = (text or "").splitlines()
    hits = [i for i, l in enumerate(lines) if _A11Y_WORDS.search(key(l))]
    cookie = [i for i, l in enumerate(lines) if len(key(l)) < 260 and _COOKIE.search(key(l))]
    drop = set(hits) if len(hits) >= at_least else set()
    if cookie and (len(cookie) >= 2 or drop):
        drop.update(cookie)
    if not drop:
        return text
    return "\n".join(l for i, l in enumerate(lines) if i not in drop)


# ---------------------------------------------------------------- lines repeated across the site
def counted(text: str) -> set[str]:
    return {k for k in (key(l) for l in (text or "").splitlines()) if len(k) >= 3}


def _title_keys(title: str) -> set[str]:
    """"שעות פעילות - מי יבנה" -> the page's own name, which is also a menu item of the site."""
    parts = re.split(r"\s+[-|–—:]\s+|\s*\|\s*", title or "")
    return {key(p) for p in parts + [title or ""] if len(key(p)) >= 3}


def strip(text: str, frame: set[str], title: str = "") -> str:
    """The page's text without the site's frame lines. A page's own heading stays even when the same words are a
    menu item on every page ("שעות פעילות התאגיד- קבלת קהל" is both the menu link and the title of the page
    with the hours): without it the hours lost the words a visitor searches for."""
    if not frame:
        return text
    own = _title_keys(title)
    out = [l for l in (text or "").splitlines()
           if key(l) not in frame or l.lstrip().startswith("#") or key(l) in own]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def text_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


class SiteLines:
    """Counts lines across the pages read in one scan; starts from what earlier scans found."""

    def __init__(self, known: set[str] | None = None):
        self.known = set(known or ())
        self.pages = 0
        self.counts: Counter = Counter()

    def add(self, text: str) -> None:
        self.pages += 1
        self.counts.update(counted(text))

    def found(self) -> set[str]:
        """Lines this scan saw on enough pages."""
        if self.pages < MIN_PAGES:
            return set()
        need = max(MIN_REPEATS, int(SHARE * self.pages + 0.999))
        return {k for k, c in self.counts.items() if c >= need}

    def frame(self) -> set[str]:
        """What to take out now. Lines an earlier scan found stay out only while this scan is too small to
        say otherwise (a quick update reads a few pages); a full scan decides afresh."""
        mine = self.found()
        if self.pages >= MIN_PAGES:
            # an earlier line that this scan saw on few pages is no longer the frame (the site changed)
            return mine | {k for k in self.known if self.counts.get(k, 0) >= MIN_REPEATS}
        return mine | self.known


# ---------------------------------------------------------------- saved between scans
def load(session: Session, site_id: str) -> set[str]:
    from app.db.models import SiteFrame

    row = session.get(SiteFrame, site_id)
    return set(row.lines or []) if row else set()


def save(session: Session, site_id: str, lines: set[str]) -> None:
    from app.db.models import SiteFrame

    row = session.get(SiteFrame, site_id)
    if row is None:
        row = SiteFrame(site_id=site_id)
        session.add(row)
    row.lines = sorted(lines)[:5000]


# ---------------------------------------------------------------- facts that are part of the frame
# A phone number in the header ("מוקד 1800-50-41-42") or opening hours in a side box are on every page, so they
# are taken out of every page with the rest of the frame. They are kept once, on a page of their own.
_FACT = re.compile(r"\d{2,}[\d\s\-]{5,}\d|[\w.+-]+@[\w-]+\.[\w.]+|\d{1,2}[:.]\d{2}|\*\d{4}\b")
_FACT_WORDS = re.compile(r"טלפון|טל[׳']|פקס|מוקד|כתובת|דוא\"?ל|מייל|שעות|קבלת קהל|פתוח|סגור|phone|fax|e-?mail|address|hours|open",
                         re.I)


def frame_facts(pages_text: list[str], frame: set[str], limit: int = 40) -> str:
    """The frame's lines with contact facts (phones, e-mails, hours), in page order, each with the frame line
    before it when that line names it ("דיווח על תקלה" above "1800-50-41-42")."""
    if not frame:
        return ""
    best = max(pages_text, key=lambda t: sum(1 for l in t.splitlines() if key(l) in frame), default="")
    lines = [l for l in best.splitlines() if key(l) in frame]
    out: list[str] = []
    for i, l in enumerate(lines):
        if _FACT.search(key(l)):
            prev = lines[i - 1] if i else ""
            if prev and prev not in out and not _FACT.search(key(prev)) and (len(key(prev)) <= 60 or _FACT_WORDS.search(prev)):
                out.append(prev)
            if l not in out:
                out.append(l)
        if len(out) >= limit:
            break
    return "\n".join(key(l) for l in out)
