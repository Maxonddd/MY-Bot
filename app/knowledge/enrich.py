"""Organising the scanned content with the AI ("doc2query").

For every page, the AI writes a one-line summary and the questions a visitor might ask that the page
answers. These are stored as an extra search passage of the page (Chunk.origin == "ai"). Visitors ask
questions, and pages are written as statements, so matching a question to questions finds the right page
much more often. A hit on these questions is replaced by the page's own text before answering
(see Retriever._page_text_for_ai_hits): the AI's words are never shown or used as a source.

The job runs in the background after a scan (when switched on in the bot settings) or from the dashboard,
handles only pages that do not have AI questions yet, and can be stopped and resumed at any time.
"""
from __future__ import annotations

import asyncio

from app import activity
import json
import logging
import re
import time
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import exists, func, select

from app.db.models import Chunk, Page
from app.db.session import get_session
from app.ingestion.chunker import embedding_text
from app.knowledge.embeddings import get_embedder
from app.knowledge.index import index_cache
from app.llm.providers import get_llm

log = logging.getLogger(__name__)

MAX_INPUT_CHARS = 3500
MAX_QUESTIONS = 8

SYSTEM = (
    "You organise the content of a website so that a search engine can find the right page for a "
    "visitor's question. You are given one page. Reply in the language of the page, in exactly this form "
    "(plain lines, no JSON, no numbering):\n"
    "SUMMARY: <one sentence: what this page is about>\n"
    "Q: <a short question a visitor might ask that THIS page answers>\n"
    "Q: <another question>\n"
    f"Write up to {MAX_QUESTIONS} questions, only ones the page really answers, in the words a visitor "
    "would use (e.g. \"how much does the degree cost?\"). Never write a question whose answer (a number, "
    "a date, a name, a price) is not written on the page: for example, do not ask how many employees there "
    "are unless the page says how many. Never ask about the page or the website itself: no questions about "
    "menus, navigation, buttons, links, the home page, \"the article\" or \"this page\"; ask about the "
    "subject the page talks about. Each question must make sense on its own, read by someone who has not "
    "seen the page: name the exact subject in the question (the tender's number or name, the service, the "
    "event, the form), never \"the tender\", \"this method\", \"the event\" or \"here\". Write the questions "
    "in the language of the page (a Hebrew page gets Hebrew questions), as plain text without bold or other "
    "formatting. Fewer good questions are better than many. If the page has no useful "
    "information (a menu, a login page, an error), reply only: SUMMARY:"
)

# Hebrew abbreviations are written with a quote mark inside the word (מנכ"ל, בע"מ, ת"ז). Inside JSON that quote
# ends the string and the whole reply failed to parse, so the page silently got no questions. Replies are
# now plain lines; JSON is still read (older models, other prompts), with those quote marks repaired first.
_HEB_QUOTE = re.compile(r'(?<=[\u05d0-\u05ea])"(?=[\u05d0-\u05ea])')


def _json_object(reply: str) -> dict | None:
    m = re.search(r"\{.*\}", reply or "", re.S)
    if not m:
        return None
    raw = m.group(0)
    for candidate in (raw, _HEB_QUOTE.sub("\u05f4", raw)):
        try:
            data = json.loads(candidate)
            return data if isinstance(data, dict) else None
        except ValueError:
            continue
    return None


# site id -> {"state": running|done|stopped|error, "done": int, "total": int, "added": int, ...}
STATUS: dict[str, dict] = {}
_TASKS: dict[str, asyncio.Task] = {}


# Questions about the page instead of its subject ("האם יש תפריט ניווט באתר?", "מהו נושא המאמר?"): no visitor
# asks them, and they must never be offered under "maybe this interests you".
_ABOUT_THE_PAGE = re.compile(
    r"תפריט|ניווט|כפתור|לחצן|קישור(?:ים)?\b|נושא המאמר|\bהמאמר\b|\bבמאמר\b|דף הבית|עמוד הבית|העמוד הזה|בעמוד זה|"
    r"בעמוד הזה|מבנה האתר|עיצוב האתר|האתר מציג|מה מוצג|מה מופיע ב(?:עמוד|דף)|"
    r"\bmenu\b|navigation|\bbutton|this page|the article|home ?page|the website(?:'s)? (?:layout|design|structure)", re.I)


def about_the_page(question: str) -> bool:
    return bool(_ABOUT_THE_PAGE.search(question or ""))


# Questions that only make sense next to their page ("מהי השיטה המתוארת?", "מהו מספר המכרז?" on a site with
# dozens of tenders): a visitor cannot ask them, and the search cannot tell which page they mean.
_POINTS_AT_PAGE = re.compile(
    r"(?:\b(?:ה)?(?:זה|זו|זאת|הזה|הזו|הזאת)|הנ\"?ל|המתואר(?:ת|ים|ות)?|המוצג(?:ת|ים|ות)?|המופיע(?:ה|ים|ות)?|"
    r"המוזכר(?:ת|ים|ות)?|שלעיל|להלן)\s*[?.!]?$|"
    r"\b(?:this|these)\s+(?:page|tender|bid|method|document|article|event|form|section|service|program|"
    r"project|process|notice|policy|report)\b|\b(?:described|mentioned|listed|shown)\s+(?:above|below|here)\b|"
    r"\b(?:above|the following)\s*\??$", re.I)
# "מהו מספר המכרז?", "מה נושא ההודעה?": a short question that ends with "the tender" without saying which one
_BARE_THE = re.compile(r"^(?:\S+\s+){0,3}(?:ה(?:מכרז|שיטה|אירוע|טופס|תוכנית|תכנית|פרויקט|הודעה|מסמך|דוח|דו\"ח|נוהל|"
                       r"ספק|חוזה|הליך|פנייה|כתבה|פרסום|הזמנה))\s*\??$")
_MD = re.compile(r"[*_`#]+")


def clean_question(q: str) -> str:
    """A question as plain text: no bold marks, list marks or quotes around it."""
    q = _MD.sub("", q or "")
    q = re.sub(r"\s+", " ", q).strip().lstrip("-•").strip().strip('"\'“”')
    return q


def stands_alone(question: str, language: str | None = None) -> bool:
    """A question a visitor could ask without the page in front of them, in the site's language."""
    q = question or ""
    if _POINTS_AT_PAGE.search(q) or _BARE_THE.search(q) or about_the_page(q):
        return False
    if language == "he" and not re.search(r"[\u05d0-\u05ea]", q):
        return False
    if language == "en" and re.search(r"[\u05d0-\u05ea]", q):
        return False
    return True


def parse(reply: str, language: str | None = None) -> tuple[str, list[str]]:
    """SUMMARY: / Q: lines (or JSON from older replies) -> (summary, questions)."""
    summary, found = "", []
    data = _json_object(reply) if "{" in (reply or "") and "Q:" not in (reply or "") else None
    if data is not None:
        summary = str(data.get("summary") or "")
        found = [str(q) for q in (data.get("questions") or [])]
    else:
        for line in (reply or "").splitlines():
            line = line.strip().lstrip("-*•").strip()
            m = re.match(r"(?i)^(summary|סיכום)\s*[:：]\s*(.*)$", line)
            if m:
                summary = m.group(2)
                continue
            m = re.match(r"(?i)^(?:q|שאלה)\s*\d*\s*[:：.)]\s*(.+)$", line)
            if m:
                found.append(m.group(1))
    summary = summary.strip().strip('"')[:300]
    questions = []
    for q in found:
        q = clean_question(q)
        if 5 <= len(q) <= 160 and q not in questions and stands_alone(q, language):
            questions.append(q)
    return summary, questions[:MAX_QUESTIONS]


_ASK_WORDS = {"מה", "מהו", "מהי", "מהם", "מהן", "מי", "איך", "כיצד", "איפה", "היכן", "מתי", "למה", "מדוע", "כמה", "האם",
              "אילו", "איזה", "איזו", "יש", "אפשר", "ניתן", "צריך", "של", "עם", "על", "את", "זה", "זו", "לי", "לכם",
              "what", "how", "where", "when", "why", "who", "which", "is", "are", "can", "do", "does", "the", "a", "an"}


def page_covers(question: str, page_text: str, need: float = 0.6) -> bool:
    """The page has (most of) the content words of the question."""
    from app.nlp.text import tokenize

    have = set(tokenize(page_text))
    words = [w for w in tokenize(question, expand=False) if w not in _ASK_WORDS and len(w) > 1]
    if not words:
        return True
    hit = sum(1 for w in words if any(v in have for v in tokenize(w)))
    return hit / len(words) >= need


CTX_MAX_PER_PAGE = 24  # passages of one page that get a context sentence (two calls); the rest stay plain
LONG_PAGE = CTX_MAX_PER_PAGE  # passages: a page longer than this is learned after the shorter ones
# Address parts of archives: council protocols, minutes, old news. Learned last, and offered for skipping.
ARCHIVE_HINT = re.compile(r"prot|archiv|minutes|protocol|ארכיון|פרוטוקול|פרוטוקולים|ישיבות|old[-_]?news", re.I)


def _excluded(url: str, exclude: list[str]) -> bool:
    from urllib.parse import urlparse

    from app.ingestion.crawler import path_under

    return bool(exclude) and any(path_under(urlparse(url).path, p) for p in exclude)


def _learn_exclude(session, site_id: str) -> list[str]:
    from app.sites.settings import get_bot_settings

    return list(get_bot_settings(session, site_id).learn_exclude)


def _todo_rows(session, site_id: str):
    """(id, url, passages, last modified) of the pages that still have something to learn."""
    has_ai = exists().where(Chunk.page_id == Page.id, Chunk.origin == "ai")
    needs_ctx = exists().where(Chunk.page_id == Page.id, Chunk.origin.is_(None), Chunk.context.is_(None))
    tried = Page.ai_skipped_hash.is_not(None) & (Page.ai_skipped_hash == Page.content_hash)
    passages = (select(func.count(Chunk.id)).where(Chunk.page_id == Page.id, Chunk.origin.is_(None))
                .correlate(Page).scalar_subquery())
    return session.execute(select(Page.id, Page.url, passages, Page.last_modified).where(
        Page.site_id == site_id, Page.content_type.in_(("html", "upload")), Page.status == "ok",
        ((~has_ai) & ~tried) | needs_ctx)).all()


def learning_order(rows) -> list:
    """The pages in the order they are learned: the ones visitors ask about first, so a learning stopped after
    a few hours has already done them. Not archives before archives, short and medium pages before very long
    ones, pages close to the home page before deep ones, recently changed ones first among equals."""
    from urllib.parse import unquote, urlparse

    def key(row):
        _, url, passages, modified = row
        path = unquote(urlparse(url).path or "/")
        depth = len([p for p in path.split("/") if p])
        day = re.match(r"(\d{4})-(\d{2})-(\d{2})", modified or "")
        newest_first = -int("".join(day.groups())) if day else 0
        return (bool(ARCHIVE_HINT.search(path)), (passages or 0) > LONG_PAGE, depth, newest_first, url)

    return sorted(rows, key=key)


def pages_to_do(session, site_id: str, exclude: list[str] | None = None) -> list[str]:
    """Pages without AI questions yet (and not already tried in this version), or with passages that have no
    context sentence yet, in the order they are learned (learning_order). Pages under the bot's "do not learn"
    paths are left out."""
    exclude = _learn_exclude(session, site_id) if exclude is None else exclude
    rows = [r for r in _todo_rows(session, site_id) if not _excluded(r[1], exclude)]
    return [r[0] for r in learning_order(rows)]


def excluded_count(session, site_id: str) -> int:
    """Pages under the "do not learn" paths (only searched, never learned)."""
    exclude = _learn_exclude(session, site_id)
    if not exclude:
        return 0
    urls = session.scalars(select(Page.url).where(Page.site_id == site_id, Page.content_type.in_(("html", "upload")),
                                                  Page.status == "ok")).all()
    return sum(1 for u in urls if _excluded(u, exclude))


def suggested_excludes(session, site_id: str, min_pages: int = 5) -> list[dict]:
    """Areas of the site that look like archives (protocols, minutes) or are made of very long pages, among the
    pages still to learn: offered in the dashboard for skipping, never skipped without the admin's click."""
    from urllib.parse import unquote, urlparse

    exclude = _learn_exclude(session, site_id)
    areas: dict[str, dict] = {}
    for _, url, passages, _ in _todo_rows(session, site_id):
        if _excluded(url, exclude):
            continue
        parts = [p for p in unquote(urlparse(url).path or "/").split("/") if p]
        if len(parts) < 2:
            continue  # a page of its own (/about), not an area
        area = "/" + parts[0] + "/"
        a = areas.setdefault(area, {"path": area, "pages": 0, "passages": 0})
        a["pages"] += 1
        a["passages"] += passages or 0
    out = []
    for a in areas.values():
        if a["pages"] < min_pages:
            continue
        avg = a["passages"] / a["pages"]
        why = "archive" if ARCHIVE_HINT.search(a["path"]) else "long" if avg > LONG_PAGE else ""
        if why:
            out.append({"path": a["path"], "pages": a["pages"], "avg_passages": round(avg, 1), "why": why})
    return sorted(out, key=lambda a: -a["pages"])[:6]


def concurrency() -> int:
    """How many pages are learned at the same time (LEARNING_CONCURRENCY; 0 = automatic)."""
    from app.config import get_settings

    st = get_settings()
    if st.learning_concurrency > 0:
        return min(st.learning_concurrency, 16)
    base = (st.openai_base_url or "").lower() if st.llm_provider == "openai" else ""
    local = st.llm_provider == "openai" and any(h in base for h in ("localhost", "127.0.0.1", ":11434", "0.0.0.0"))
    return 1 if local else 4


def site_wide_lines(session, site_id: str, share: float = 0.4) -> set[str]:
    """Lines that repeat on many pages of the site: the menu, the footer, an accessibility widget's help,
    a cookie notice. They say nothing about any one page, so the learning does not read them.
    (A scan already takes them out of the pages; this covers pages stored by an older version.)"""
    from collections import Counter

    from app.ingestion import boilerplate

    pages = Counter()
    rows = session.execute(select(Chunk.page_id, Chunk.text).join(Page, Page.id == Chunk.page_id).where(
        Chunk.site_id == site_id, Chunk.origin.is_(None), Page.content_type == "html", Page.status == "ok",
        Page.url.not_like("%#%"))).all()
    per_page: dict[str, set[str]] = {}
    for pid, text in rows:
        per_page.setdefault(pid, set()).update(boilerplate.counted(text))
    for lines in per_page.values():
        pages.update(lines)
    need = max(5, int(share * len(per_page)))
    found = {l for l, c in pages.items() if c >= need} if len(per_page) >= 8 else set()
    return found | boilerplate.load(session, site_id)


# ---------------------------------------------------------------- contextual retrieval
CTX_SYSTEM = (
    "You help a search engine find passages of a website. You get one web page and numbered passages from it. "
    "For each passage write ONE short sentence (at most 25 words), in the language of the page, that says what "
    "the passage is about and where it sits: name the organisation, the page's subject and the topic of the "
    "passage, so the passage can be understood out of the page. Do not add any fact, number, date or name that "
    "is not written in the page. Reply with one line per passage, in this form (no JSON):\n"
    "[1] <the sentence for passage 1>\n[2] <the sentence for passage 2>"
)
CTX_BATCH = 12
_NUM = re.compile(r"\d[\d.,:/-]*")


def parse_contexts(reply: str, page_text: str) -> dict[int, str]:
    """"[1] sentence" lines (or JSON from older replies) -> {passage number: sentence}."""
    data: dict = {}
    for line in (reply or "").splitlines():
        m = re.match(r"^\s*\[?(\d{1,2})[\].):]\s*(.+)$", line)
        if m:
            data[m.group(1)] = m.group(2)
    if not data:
        data = _json_object(reply) or {}
    out = {}
    for k, v in data.items():
        try:
            n = int(str(k).strip("[] "))
        except ValueError:
            continue
        v = re.sub(r"\s+", " ", str(v or "")).strip()
        if not (8 <= len(v) <= 300):
            continue
        if any(num not in page_text for num in _NUM.findall(v)):
            continue  # a number the page does not have: invented
        out[n] = v
    return out


def _status_of(site_id: str) -> dict | None:
    return STATUS.get(site_id) if STATUS.get(site_id, {}).get("state") == "running" else None


async def contextualize_page(session, page: Page, llm, embedder) -> int:
    """Writes the placing sentence of each passage of the page that has none, and its search embedding."""
    own = [c for c in sorted(page.chunks, key=lambda c: c.position) if c.origin != "ai"]
    todo = [c for c in own if c.context is None]
    if not todo:
        return 0
    # A very long page (a council protocol of 60 passages) took a call for every 12 passages: only its first
    # passages get a sentence, the rest are marked as tried and searched as written.
    have = sum(1 for c in own if c.context)
    room = max(0, CTX_MAX_PER_PAGE - have)
    for c in todo[room:]:
        c.context = ""
    todo = todo[:room]
    if not todo:
        return 0
    page_text = "\n".join(c.text for c in own)
    done = 0
    for start in range(0, len(todo), CTX_BATCH):
        # Save before every call to the model: a write kept open while the model works (30 seconds and more)
        # locked the database for the chat and the scans ("database is locked").
        session.commit()
        await activity.wait_for_turn(_status_of(page.site_id))  # visitors and scans first
        batch = todo[start:start + CTX_BATCH]
        user = (f"Page title: {page.title}\nAddress: {page.url}\n\nThe page:\n{page_text[:5000]}\n\nPassages:\n" +
                "\n\n".join(f"[{i}] {c.text[:500]}" for i, c in enumerate(batch, 1)))
        contexts = parse_contexts(await llm.complete(CTX_SYSTEM, user), page_text)
        texts, targets = [], []
        for i, c in enumerate(batch, 1):
            ctx = contexts.get(i)
            if ctx:
                texts.append(embedding_text(page.title, c.heading, f"{ctx}\n{c.text}"))
                targets.append((c, ctx))
            else:
                c.context = ""  # tried: no usable sentence, the plain passage is used
        if texts:
            vecs = await asyncio.to_thread(embedder.embed_documents, texts)
            for (c, ctx), v in zip(targets, vecs):
                c.context = ctx
                c.ctx_embedding = np.asarray(v, dtype=np.float32).tobytes()
                done += 1
    return done


def is_thin(text: str) -> bool:
    """Too little real text to write questions about: under 25 words, or a list of short lines (photo
    captions, links, a category page) rather than sentences. Such a page stays searchable; it only gets no
    AI questions, so it is neither offered to visitors nor used as a test question."""
    lines = [l for l in (text or "").splitlines() if l.strip()]
    words = [len(l.split()) for l in lines]
    if sum(words) < 25:
        return True
    words.sort()
    return len(lines) >= 8 and words[len(words) // 2] <= 3


async def enrich_page(session, page: Page, llm, embedder, skip_lines: set[str] | None = None) -> bool:
    own = [c for c in sorted(page.chunks, key=lambda c: c.position) if c.origin != "ai"]
    lines = [l for c in own for l in c.text.splitlines()]
    if skip_lines:  # the site's menu, footer and widgets are not this page's content
        from app.ingestion.boilerplate import key

        lines = [l for l in lines if l.strip() not in skip_lines and key(l) not in skip_lines]
    text = "\n".join(lines)[:MAX_INPUT_CHARS]
    if is_thin(text):  # a gallery, a category list, a page of links: nothing a visitor would ask about it
        return False
    session.commit()  # nothing open while the model works (see contextualize_page)
    await activity.wait_for_turn(_status_of(page.site_id))  # visitors and scans first
    reply = await llm.complete(SYSTEM, f"Page title: {page.title}\nAddress: {page.url}\n\n{text}")
    summary, questions = parse(reply, own[0].language if own and own[0].language in ("he", "en") else None)
    # a question about something the page never mentions ("what is the hourly wage?" on a page without
    # wages) would bring visitors to a page that cannot answer them: only questions the page covers stay
    from app import features

    if features.on("page_covers_filter"):  # off by default: it also drops good questions with synonyms
        questions = [q for q in questions if page_covers(q, text)]
    if not questions:
        return False
    body = (summary + "\n" if summary else "") + "\n".join(f"- {q}" for q in questions)
    vec = (await asyncio.to_thread(embedder.embed_documents, [embedding_text(page.title, "", body)]))[0]
    first = own[0] if own else None
    session.add(Chunk(site_id=page.site_id, page_id=page.id, position=-1, text=body, heading="",
                      url=page.url, page_title=page.title, language=first.language if first else "he",
                      embedding=np.asarray(vec, dtype=np.float32).tobytes(), embedding_model=embedder.name, origin="ai"))
    return True


async def run(site_id: str) -> dict:
    st = STATUS[site_id] = {"state": "running", "done": 0, "total": 0, "added": 0, "step": "card", "card": None,
                            "card_error": "", "started_at": datetime.now(timezone.utc).isoformat(), "error": ""}
    llm, embedder = get_llm(), get_embedder()
    if llm.name.startswith("offline"):
        st.update(state="error", error="Organising with AI needs an AI model (LLM_PROVIDER in .env).")
        return st
    try:
        from app.knowledge import profile
        from app.sites.registry import get_registry

        st["step"] = "card"
        site = get_registry().get(site_id)
        if site is not None:
            with get_session() as s:
                try:
                    card = await profile.build(s, site, llm, embedder)
                    st["card"] = card.get("entries", 0)
                    st["card_error"] = card.get("error", "")
                except Exception as exc:  # noqa: BLE001  (the pages are still organised)
                    s.rollback()
                    st["card_error"] = str(exc)[:200]
                    log.warning("knowledge card failed for %s: %s", site_id, exc)
        st["step"], st["step_started"] = "pages", time.time()
        with get_session() as s:
            todo = pages_to_do(s, site_id)
            boiler = site_wide_lines(s, site_id)
        if boiler:
            log.info("%s: %d lines repeat on most pages (menu, footer, widgets): not read by the learning",
                     site_id, len(boiler))
        workers = concurrency()
        st["total"], st["skipped"], st["workers"] = len(todo), 0, workers
        log.info("%s: organising %d pages with the AI, %d at a time (most asked-about pages first)",
                 site_id, len(todo), workers)
        queue: asyncio.Queue = asyncio.Queue()
        for page_id in todo:
            queue.put_nowait(page_id)
        finished: list[float] = []  # when each page was done: the time left comes from the recent pace

        async def learn_one(page_id: str) -> None:
            with get_session() as s:
                page = s.get(Page, page_id)
                if page is None:
                    return
                try:
                    has_q = any(c.origin == "ai" for c in page.chunks)
                    if not has_q:
                        if await enrich_page(s, page, llm, embedder, None if "#" in page.url else boiler):
                            s.commit()
                            st["added"] += 1
                        else:  # tried: nothing to ask about this version of the page
                            page.ai_skipped_hash = page.content_hash
                            st["skipped"] += 1
                    if await contextualize_page(s, page, llm, embedder):
                        st["contexts"] = st.get("contexts", 0) + 1
                    s.commit()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001  (one bad page must not stop the job)
                    s.rollback()
                    log.warning("AI organising skipped %s: %s", page.url if page else page_id, exc)

        async def worker() -> None:
            while True:
                try:
                    page_id = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                await learn_one(page_id)
                st["done"] += 1
                finished.append(time.time())
                st["eta"] = time_left(finished, st["total"] - st["done"])
                if st["done"] % 50 == 0:
                    index_cache.invalidate(site_id)  # the new questions start helping right away

        async with asyncio.TaskGroup() as group:  # stopping the learning stops every worker
            for _ in range(min(workers, max(1, len(todo)))):
                group.create_task(worker())
        st.pop("eta", None)
        index_cache.invalidate(site_id)
        log.info("%s: AI organising finished, %d pages now have questions, %d had nothing to ask about",
                 site_id, st["added"], st["skipped"])
        if site is not None:
            st["step"] = "report"
            await _report(site, llm)
        st["state"] = "done"
        from app.quality import checks

        checks.start(site_id, "learning")  # what worked before learning must still work after it
    except asyncio.CancelledError:
        st["state"] = "stopped"
        raise
    except Exception as exc:  # noqa: BLE001
        st.update(state="error", error=str(exc)[:300])
        log.exception("AI organising failed for %s", site_id)
    finally:
        index_cache.invalidate(site_id)
        st["finished_at"] = datetime.now(timezone.utc).isoformat()
    return st


RECENT = 20  # pages the pace is measured on


def time_left(finished: list[float], left: int) -> int | None:
    """Seconds left at the pace of the last RECENT pages (not the average since the start: the first pages
    are often slower, while the model loads, or faster, before the long ones). None until there is a pace."""
    recent = finished[-RECENT:]
    if left <= 0:
        return 0
    if len(recent) < 3:
        return None
    per_page = (recent[-1] - recent[0]) / (len(recent) - 1)
    return int(per_page * left)


async def _report(site, llm) -> None:
    from app.knowledge import report
    from app.retrieval.retriever import Retriever

    try:
        await report.run_report(site, llm, lambda s: Retriever(s), progress=STATUS.get(site.id))
    except Exception:  # noqa: BLE001  (the learning itself is done; only the measurement failed)
        log.exception("learning report failed for %s", site.id)


async def run_report_only(site_id: str) -> dict:
    from app.sites.registry import get_registry

    st = STATUS[site_id] = {"state": "running", "step": "report", "done": 0, "total": 0, "added": 0, "error": ""}
    try:
        site, llm = get_registry().get(site_id), get_llm()
        if llm.name.startswith("offline"):
            st.update(state="error", error="The test needs an AI model (LLM_PROVIDER in .env).")
            return st
        await _report(site, llm)
        st["state"] = "done"
    finally:
        st["finished_at"] = datetime.now(timezone.utc).isoformat()
    return st


def start_report(site_id: str) -> dict:
    task = _TASKS.get(site_id)
    if task and not task.done():
        return STATUS[site_id]
    _TASKS[site_id] = asyncio.get_running_loop().create_task(run_report_only(site_id))
    STATUS[site_id] = {"state": "running", "step": "report", "done": 0, "total": 0, "added": 0, "error": ""}
    return STATUS[site_id]


def start(site_id: str) -> dict:
    task = _TASKS.get(site_id)
    if task and not task.done():
        return STATUS[site_id]
    _TASKS[site_id] = asyncio.get_running_loop().create_task(run(site_id))
    STATUS[site_id] = {"state": "running", "done": 0, "total": 0, "added": 0, "error": "", "step": "card"}
    return STATUS[site_id]


def stop(site_id: str) -> bool:
    task = _TASKS.get(site_id)
    if task and not task.done():
        task.cancel()
        return True
    return False


def status(site_id: str) -> dict:
    return STATUS.get(site_id) or {"state": "idle", "done": 0, "total": 0, "added": 0, "error": ""}
