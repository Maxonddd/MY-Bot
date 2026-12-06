"""The site's knowledge card, written by the AI and checked against the site.

The AI reads the pages that describe the organisation (the "about" page made from the home page's title
and description, the footer with the contact details, the menu, the home page and pages such as
"contact us" or "about") and writes down: what the organisation does, its services, address, phones,
e-mails and opening hours. Every item is checked against the text it came from, and an item that is
not written there (a phone number that does not appear, an address with words that are not on the site)
is dropped. What is left is stored as question + answer entries of the knowledge base, so the bot answers
"where are you?" or "what do you do?" from them, written neatly, with the site as the source.

Nothing here changes the AI model: it is the site's content, read once and organised.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import delete, or_, select

from app.chat.guardrails import PLACEHOLDER, faithfulness, facts, split_sentences, unsupported_facts
from app.db.models import Chunk, Page, new_id
from app.ingestion.chunker import embedding_text
from app.knowledge.index import index_cache
from app.nlp.text import tokenize

log = logging.getLogger(__name__)

MAX_SOURCE_CHARS = 12000  # about 4,000 tokens: fits the 8,192-token window with the rules
PAGE_CHARS = 5000  # a long "about" page (with its timeline) is read whole, not cut at its start
PROFILE_MARK = "#profile-"
CONTACT_HINTS = ("contact", "about", "צור-קשר", "צרו-קשר", "אודות", "%D7%90%D7%95%D7%93%D7%95%D7%AA",
                 "%D7%A6%D7%95%D7%A8", "%D7%A6%D7%A8%D7%95", "who-we-are", "company")
TITLE_HINTS = ("צור קשר", "צרו קשר", "אודות", "מי אנחנו", "יצירת קשר", "שעות פעילות", "שעות קבלה", "קבלת קהל",
               "שעות פתיחה", "contact", "about", "opening hours")

SYSTEM = (
    "You read the pages of one website and write its knowledge card. Reply with JSON only, in the language "
    "of the website:\n"
    '{"name": "", "what_we_do": "", "services": [], "address": "", "phones": [], "emails": [], "hours": "", "history": ""}\n'
    "- what_we_do: two or three sentences, in your own words, on what the organisation does and for whom.\n"
    "- services: up to 10 short names of services or products.\n"
    "- address: the postal address exactly as written (street, number, city), or \"\".\n"
    "- phones, emails, hours: exactly as written on the site.\n"
    "- history: one or two sentences on when it was founded and by whom, and how long it has been active, "
    "ONLY if the pages say so (with the year exactly as written), else \"\".\n"
    "Use ONLY what is written in the pages. Leave a field empty rather than guess. Never invent numbers, "
    "addresses, names or hours."
)


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)*\.[a-zA-Z]{2,}")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[\"'׳״`’]", "", text or "")).strip().lower()


def _coverage(value: str, source_tokens: set[str]) -> float:
    toks = [t for t in tokenize(value, expand=False) if len(t) > 1]
    return sum(1 for t in toks if t in source_tokens) / len(toks) if toks else 0.0


def _supported(text: str, source: str, meaning_ok=None) -> bool:
    """Like the chat's check: every fact (number, year, phone, e-mail) must be written in the pages, and the
    wording must be the site's words or (in other words) the same meaning. "נוסדה ב-1983" is kept when the
    site says "1983: מילגם החלה את דרכה"."""
    if unsupported_facts(text, source):
        return False
    if faithfulness(text, source) >= 0.5:
        return True
    return bool(meaning_ok and meaning_ok(text))


def _items(value) -> list[str]:
    """A list field as a list. The model sometimes writes one string ("+972 8-854-8111", "a, b"): it is one
    item per comma or line, never one item per character. Placeholders ("[לא צוין]") are left out."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        value = re.split(r"\s*[,;\n]\s*", value)
    elif not isinstance(value, (list, tuple)):
        value = [value]
    return [str(v).strip() for v in value if str(v).strip() and not PLACEHOLDER.search(str(v))]


def verify(card: dict, source: str, meaning_ok=None) -> dict:
    """Keeps only what is written in the source text."""
    card = {k: v for k, v in (card or {}).items()
            if not (isinstance(v, str) and PLACEHOLDER.search(v))}  # "[שנה לא מצוינת]" is not a fact
    src = _norm(source)
    src_tokens = set(tokenize(source, expand=False))
    digits = re.sub(r"\D", "", source)
    out: dict = {"name": "", "what_we_do": "", "services": [], "address": "", "phones": [], "emails": [], "hours": "",
                 "history": ""}
    name = str(card.get("name") or "").strip()
    if name and _norm(name) in src:
        out["name"] = name
    what = str(card.get("what_we_do") or "").strip()
    if what and _supported(what, source, meaning_ok):
        out["what_we_do"] = what
    for s in _items(card.get("services")):
        s = str(s).strip()
        if 2 <= len(s) <= 120 and _coverage(s, src_tokens) >= 0.6 and s not in out["services"]:
            out["services"].append(s)
    address = str(card.get("address") or "").strip()
    if address and _coverage(address, src_tokens) >= 0.8:
        out["address"] = address
    for p in _items(card.get("phones")):
        d = re.sub(r"\D", "", str(p))
        if 7 <= len(d) <= 15 and d in digits and str(p).strip() not in out["phones"]:
            out["phones"].append(str(p).strip())
    for e in _items(card.get("emails")):
        e = str(e).strip().strip("<>.,;:()[]\"'")
        # a real address (name@domain.tld) that is written in the pages; "@" alone or "info@" is not
        if EMAIL_RE.fullmatch(e) and e.lower() in source.lower() and e not in out["emails"]:
            out["emails"].append(e)
    hours = str(card.get("hours") or "").strip()
    if hours and _coverage(hours, src_tokens) >= 0.7:
        out["hours"] = hours
    history = str(card.get("history") or "").strip()
    # every year must be written in the pages, and the sentence must be supported by them
    if history and _supported(history, source, meaning_ok) and not recent_date(history):
        out["history"] = history
    return out


def recent_date(text: str, days: int = 120) -> bool:
    """A founding story with a date of the last months or a future year ("פעילה מאז 02/11/2026"): the model took
    the date of a notice on the home page (a water cut) for the founding date. No organisation's story starts
    there; better no history than a wrong one."""
    now = datetime.now(timezone.utc)
    for d, m, y in re.findall(r"\b(\d{1,2})[./](\d{1,2})[./](\d{2,4})\b", text or ""):
        y = int(y) + (2000 if len(y) == 2 else 0)
        try:
            when = datetime(y, int(m), int(d), tzinfo=timezone.utc)
        except ValueError:
            continue
        if when > now or (now - when).days <= days:
            return True
    return any(int(y) > now.year for y in re.findall(r"\b(20\d\d|19\d\d)\b", text or ""))


def entries(card: dict, site_name: str, lang: str) -> list[tuple[str, str, str]]:
    """(key, question, answer) for each part of the card that has content."""
    he = lang == "he"
    name = card.get("name") or site_name
    rows = []
    if card["what_we_do"] or card["services"]:
        body = card["what_we_do"]
        if card["services"]:
            body += ("\n" if body else "") + ("השירותים:" if he else "Services:") + "\n" + \
                "\n".join(f"- {s}" for s in card["services"])
        q = f"מה זה {name}? במה {name} עוסקת ומה השירותים?" if he else f"What is {name}, what does it do, what services?"
        rows.append(("about", q, body))
    if card["address"]:
        q = f"מה הכתובת של {name}? איפה אתם נמצאים?" if he else f"What is the address of {name}? Where are you?"
        rows.append(("address", q, card["address"]))
    contact = [(("טלפון" if he else "Phone") + ": " + p) for p in card["phones"]] + \
              [(("דוא\"ל" if he else "E-mail") + ": " + e) for e in card["emails"]]
    if contact:
        q = f"איך יוצרים קשר עם {name}? מה הטלפון והמייל?" if he else f"How do I contact {name}? Phone and e-mail?"
        rows.append(("contact", q, "\n".join(contact)))
    if card["hours"]:
        q = f"מה שעות הפעילות של {name}? מתי אתם פתוחים?" if he else f"What are the opening hours of {name}?"
        rows.append(("hours", q, card["hours"]))
    if card.get("history"):
        q = f"מתי נוסדה {name}? מי הקים אותה וכמה שנים היא פועלת?" if he else f"When was {name} founded and by whom?"
        rows.append(("history", q, card["history"]))
    return rows


def _sources(session, site) -> str:
    base = site.base_url.split("#")[0].rstrip("/")
    pages = session.scalars(select(Page).where(Page.site_id == site.id, Page.content_type == "html", or_(
        Page.url.like("%#about"), Page.url.like("%#site-footer"), Page.url.like("%#site-common"), Page.url.like("%#site-menu"),
        Page.url == base, Page.url == base + "/",
        *[Page.url.ilike(f"%{h}%") for h in CONTACT_HINTS], *[Page.title.ilike(f"%{h}%") for h in TITLE_HINTS],
    ))).all()
    order = {"#about": 0, "#site-common": 1, "#site-footer": 1}
    pages.sort(key=lambda p: next((v for k, v in order.items() if p.url.endswith(k)), 2 if "#site-menu" not in p.url else 9))
    parts, total = [], 0
    for p in pages[:8]:
        text = "\n".join(c.text for c in sorted(p.chunks, key=lambda c: c.position) if c.origin != "ai")[:PAGE_CHARS]
        if not text:
            continue
        parts.append(f"## {p.title}\n{text}")
        total += len(text)
        if total >= MAX_SOURCE_CHARS:
            break
    # The founding story is often on a page of its own (a timeline, "our story"): passages anywhere on the site
    # that speak about the beginning are added, so the card can say when it was founded.
    joined = "\n\n".join(parts)
    story = session.scalars(select(Chunk).where(
        Chunk.site_id == site.id, Chunk.origin != "ai", or_(*[Chunk.text.like(f"%{w}%") for w in HISTORY_WORDS]))
        .limit(12)).all()
    extra = [c.text[:600] for c in story if c.text[:80] not in joined]
    if extra:
        joined += "\n\n## היסטוריה / History\n" + "\n".join(extra)[:2500]
    return joined[:MAX_SOURCE_CHARS + 2500]


HISTORY_WORDS = ("נוסד", "הוקם", "הוקמה", "החלה את דרכ", "החל את דרכ", "מאז שנת", "ייסוד", "הקמת", "founded", "established",
                 "since 19", "since 20", "our story", "הסיפור שלנו")


def list_profile(session, site_id: str) -> list[dict]:
    rows = session.scalars(select(Page).where(Page.site_id == site_id, Page.url.like(f"%{PROFILE_MARK}%"))).all()
    out = []
    for p in rows:
        text = p.chunks[0].text if p.chunks else ""
        q, _, a = text.partition("\n")  # "Question: ...\nAnswer: <may span lines>"
        out.append({"id": p.id, "key": p.url.rsplit("-", 1)[-1], "question": q.split(":", 1)[-1].strip(),
                    "answer": a.split(":", 1)[-1].strip()})
    return out


def _meaning_check(source: str, embedder):
    """text -> True when every sentence of it means the same as a sentence of the pages (embeddings)."""
    if embedder is None or (embedder.name or "").startswith("hashing"):
        return None
    sents = [x for x in split_sentences(source) if len(tokenize(x)) >= 3][:400]
    if not sents:
        return None
    try:
        mat = np.asarray(embedder.embed_documents(sents), dtype=np.float32)
    except Exception:  # noqa: BLE001
        return None

    def ok(text: str) -> bool:
        parts = [x for x in split_sentences(text) if len(tokenize(x)) >= 3] or [text]
        try:
            vecs = np.asarray(embedder.embed_documents(parts), dtype=np.float32)
        except Exception:  # noqa: BLE001
            return False
        from app.knowledge.embeddings import to_unit_relevance

        sims = to_unit_relevance(vecs @ mat.T, embedder)
        return bool(np.all(sims.max(axis=1) >= 0.5))

    return ok


def _still_on_site(session, site_id: str, answer: str, source: str) -> bool:
    """Every fact of an earlier card part is still written somewhere on the site."""
    found = facts(answer)
    if not found:
        return False  # nothing to check against: the new card decides
    for raw in found.values():
        if raw in source:
            continue
        hit = session.scalars(select(Chunk.id).where(Chunk.site_id == site_id, Chunk.topic != "profile",
                                                     Chunk.text.like(f"%{raw}%")).limit(1)).first()
        if hit is None:
            return False
    return True


async def build(session, site, llm, embedder) -> dict:
    """Reads the site's describing pages, writes the card, checks it and stores it. Returns the card."""
    source = _sources(session, site)
    if len(source) < 80:
        return {"ok": False, "error": "לא נמצאו עמודים שמתארים את האתר (אודות, יצירת קשר, תחתית). הריצו סריקה קודם."}
    reply = await llm.complete(SYSTEM, f"Website: {site.name}\n\n{source}")
    m = re.search(r"\{.*\}", reply or "", re.S)
    try:
        raw = json.loads(m.group(0)) if m else {}
    except ValueError:
        raw = {}
    card = verify(raw, source, _meaning_check(source, embedder))
    dropped = {k: raw.get(k) for k in ("name", "what_we_do", "address", "hours", "history") if raw.get(k) and not card[k]}
    for k in ("phones", "emails", "services"):
        lost = [x for x in _items(raw.get(k)) if str(x).strip() not in card[k]]
        if lost:
            dropped[k] = lost
    if dropped:  # exactly what was not confirmed by the pages, to see whether the check was right
        log.info("%s: knowledge card: not confirmed by the pages: %s", site.id,
                 "; ".join(f"{k}={str(v)[:160]}" for k, v in dropped.items()))
    lang = site.default_language or "he"
    rows = entries(card, site.name, lang)
    # A part the new card lacks but the old card had (e.g. the founding year) is kept when its facts are still
    # written on the site: learning again must never make the bot know less.
    new_keys = {k for k, _, _ in rows}
    for item in list_profile(session, site.id):
        if item["key"] == "history" and recent_date(item["answer"]):
            continue  # an earlier card's wrong founding date (a notice's date) is not kept
        if item["key"] not in new_keys and item["answer"] and _still_on_site(session, site.id, item["answer"], source):
            rows.append((item["key"], item["question"], item["answer"]))
            log.info("%s: knowledge card: kept the earlier %r (still on the site)", site.id, item["key"])
    old = session.scalars(select(Page.id).where(Page.site_id == site.id, Page.url.like(f"%{PROFILE_MARK}%"))).all()
    if old:
        session.execute(delete(Chunk).where(Chunk.page_id.in_(old)))
        session.execute(delete(Page).where(Page.id.in_(old)))
    title = "כרטיס הידע של האתר" if lang == "he" else "Site knowledge card"
    texts = [(f"{'שאלה' if lang == 'he' else 'Question'}: {q}\n{'תשובה' if lang == 'he' else 'Answer'}: {a}") for _, q, a in rows]
    vecs = embedder.embed_documents([embedding_text(title, q, t) for (_, q, _), t in zip(rows, texts)]) if rows else []
    base = site.base_url.split("#")[0].rstrip("/")
    for (key, q, _a), text, vec in zip(rows, texts, vecs):
        page = Page(id=new_id(), site_id=site.id, url=f"{base}/{PROFILE_MARK}{key}", title=title, content_type="faq",
                    content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(), fetched_at=datetime.now(timezone.utc))
        session.add(page)
        session.flush()
        session.add(Chunk(site_id=site.id, page_id=page.id, position=0, text=text, heading=q[:500], url=page.url,
                          page_title=title, topic="profile", language=lang,
                          embedding=np.asarray(vec, dtype=np.float32).tobytes(), embedding_model=embedder.name))
    session.commit()
    index_cache.invalidate(site.id)
    log.info("%s: knowledge card written (%d entries, %d parts not confirmed)", site.id, len(rows), len(dropped))
    return {"ok": True, "card": card, "entries": len(rows), "dropped": sum(len(v) if isinstance(v, list) else 1
                                                                          for v in dropped.values()),
            "not_confirmed": dropped}
