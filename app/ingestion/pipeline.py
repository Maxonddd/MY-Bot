"""Ingestion pipeline: crawl a site and (re)build its knowledge base incrementally.

Only pages whose content changed (by SHA-256 of the extracted text) are re-chunked and
re-embedded. Pages that disappeared from the site are removed with their chunks.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import logging
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
import numpy as np
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Chunk, IngestionRun, Page
from app.nlp.text import clean_whitespace, garble_score
from app.ingestion.chunker import chunk_document, embedding_text
from app.ingestion import boilerplate
from app.ingestion.browser import coverage, missing_lines
from app.ingestion.crawler import Crawler, FetchedDocument
from app.ingestion.extractor import (ExtractedDocument, extract_about, extract_footer, extract_html, extract_intro,
                                     extract_menu,
                                     extract_pdf)
from app.knowledge.embeddings import Embedder, get_embedder
from app.llm.ratelimit import QuotaExhausted
from app.knowledge.index import index_cache
from app.sites.schemas import SiteConfig

log = logging.getLogger(__name__)
MAX_GARBLE = 0.25  # share of words with RTL extraction artefacts above which a PDF passage is skipped


def _metadata_for(site: SiteConfig, url: str) -> dict:
    """Apply the site's metadata rules; the longest matching prefix wins."""
    path = urlparse(url).path or "/"
    meta: dict = {"topic": None, "audience": None, "valid_until": None}
    for rule in sorted(site.metadata_rules, key=lambda r: len(r.path_prefix)):
        if path.startswith(rule.path_prefix):
            for key in meta:
                val = getattr(rule, key)
                if val:
                    meta[key] = val
    if not meta["topic"]:
        seg = [s for s in path.split("/") if s]
        meta["topic"] = seg[0].replace("-", " ") if seg else None
    return meta


def _extract(doc: FetchedDocument) -> ExtractedDocument:
    return extract_pdf(doc.content, doc.url) if doc.content_type == "pdf" else extract_html(doc.text, doc.url)


MENU_TITLE = "תפריט האתר: יחידות, מחלקות ושירותים"


def _menu_document(site: SiteConfig, doc: FetchedDocument):
    """The site's navigation menu as a separate page (taken from the first page that has one)."""
    if doc.content_type != "html":
        return None, None
    try:
        text = extract_menu(doc.text)
    except Exception as exc:  # noqa: BLE001
        log.debug("menu extraction failed on %s: %s", doc.url, exc)
        return None, None
    if len(text) < 120:
        return None, None
    url = str(site.base_url).split("#")[0].rstrip("/") + "/#site-menu"
    menu_doc = dataclasses.replace(doc, url=url, links=[])
    return menu_doc, ExtractedDocument(title=MENU_TITLE, text=text, language="he")


FOOTER_TITLE = "איפה אנחנו נמצאים: כתובת, טלפון ופרטי קשר"


def _footer_document(site: SiteConfig, doc: FetchedDocument):
    """The footer (address, phone, e-mail, hours) as a separate page, taken from the first page that has one."""
    if doc.content_type != "html":
        return None, None
    try:
        text = extract_footer(doc.text)
    except Exception as exc:  # noqa: BLE001
        log.debug("footer extraction failed on %s: %s", doc.url, exc)
        return None, None
    if not text:
        return None, None
    url = str(site.base_url).split("#")[0].rstrip("/") + "/#site-footer"
    title = FOOTER_TITLE if site.default_language == "he" else "Where we are: address, phone and contact details"
    return dataclasses.replace(doc, url=url, links=[]), ExtractedDocument(
        title=title, text=f"{site.name}\n{text}", language=site.default_language or "he")


def _aware(d):
    from datetime import timezone

    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


def source_site(site: SiteConfig, url: str) -> SiteConfig:
    """The bot's settings, pointed at one of its extra addresses (only what is under that address)."""
    from urllib.parse import urlparse

    path = urlparse(url).path or "/"
    path = path if path.endswith("/") else (path.rsplit("/", 1)[0] + "/")
    crawl = site.crawl.model_copy(update={"start_urls": [url], "include_paths": [path], "extra_urls": []})
    return site.model_copy(update={"base_url": url, "crawl": crawl})


def about_title(site: SiteConfig) -> str:
    return f"אודות {site.name}" if site.default_language == "he" else f"About {site.name}"


def _about_document(site: SiteConfig, doc: FetchedDocument):
    """The home page's own description of the site ("What is X?"), as a separate page."""
    if doc.content_type != "html":
        return None, None
    try:
        info = extract_about(doc.text)
        visible = extract_intro(doc.text)  # banners and headings, which the main-text extractor drops
        main_text = extract_html(doc.text, doc.url).text
        extra = "\n".join(line for line in main_text.splitlines() if line.strip() and line.strip() not in visible)
        body = (visible + "\n" + extra).strip()
    except Exception as exc:  # noqa: BLE001
        log.debug("about extraction failed on %s: %s", doc.url, exc)
        return None, None
    he = site.default_language == "he"
    lines = [f"{'שם' if he else 'Name'}: {site.name}"]
    for key, label in (("site_name", "שם האתר" if he else "Site name"), ("title", "כותרת" if he else "Title"),
                       ("description", "תיאור" if he else "Description"), ("keywords", "נושאים" if he else "Topics")):
        if info[key] and info[key] not in " ".join(lines):
            lines.append(f"{label}: {info[key]}")
    intro = body[:2500].strip()
    if intro:
        lines.append(("מתוך דף הבית:\n" if he else "From the home page:\n") + intro)
    if not info["description"] and len(intro) < 150:
        return None, None
    url = str(site.base_url).split("#")[0].rstrip("/") + "/#about"
    return dataclasses.replace(doc, url=url, links=[]), ExtractedDocument(
        title=about_title(site), text="\n".join(lines), language=site.default_language or "he")


def _prepare(ext: ExtractedDocument) -> list:
    s = get_settings()
    return chunk_document(ext.text, s.chunk_max_chars, s.chunk_overlap_chars)


def _store_page(session: Session, site: SiteConfig, doc: FetchedDocument, ext: ExtractedDocument,
                content_hash: str, page: Page | None, embedder: Embedder, pieces: list, vectors,
                clean_hash: str | None = None) -> Page:
    if page is None:
        page = Page(site_id=site.id, url=doc.url)
        session.add(page)
    else:
        session.execute(delete(Chunk).where(Chunk.page_id == page.id))
    page.title = ext.title
    page.content_type = doc.content_type
    page.content_hash = content_hash
    page.clean_hash = clean_hash
    page.last_modified = ext.last_updated or doc.last_modified
    page.etag = (doc.etag or "")[:200] or None
    page.http_last_modified = doc.last_modified if doc.last_modified and "GMT" in doc.last_modified else None
    page.fetched_at = datetime.now(timezone.utc)
    page.status = "ok"
    session.flush()

    if not pieces:
        return page
    meta = _metadata_for(site, doc.url)
    for p, vec in zip(pieces, vectors):
        session.add(Chunk(
            site_id=site.id, page_id=page.id, position=p.position, text=p.text, heading=p.heading[:500],
            url=doc.url, page_title=ext.title, topic=meta["topic"], audience=meta["audience"],
            valid_until=meta["valid_until"], language=ext.language,
            embedding=np.asarray(vec, dtype=np.float32).tobytes(), embedding_model=embedder.name,
        ))
    return page


async def open_reader(site: SiteConfig, client: httpx.AsyncClient | None) -> tuple[object | None, str]:
    """The hidden browser for this scan, or None. Returns (reader, a note for the scan log)."""
    from app.ingestion import browser
    from app.config import get_settings

    mode = (site.crawl.renderer or "auto").lower()
    if mode == "plain" or (mode == "auto" and client is not None):  # a given client = tests / a custom transport
        return None, ""
    ok, need = browser.available()
    if not ok:
        return None, f"קריאה בדפדפן לא זמינה ({need}), הסריקה השתמשה בהורדה רגילה."
    ua = site.crawl.user_agent or get_settings().crawler_user_agent
    reader = browser.make_reader(mode, ua, site.default_language)
    try:
        await reader.__aenter__()
    except Exception as exc:  # noqa: BLE001  (Chromium not installed yet)
        log.warning("%s: the browser could not start (%s). Run once: python -m playwright install chromium",
                    site.id, str(exc)[:200])
        return None, "הדפדפן לקריאת עמודים לא מותקן (python -m playwright install chromium), הסריקה השתמשה בהורדה רגילה."
    if mode in ("browser", "crawl4ai"):
        return reader, ""
    # auto: compare the start page in a plain download and in the browser
    try:
        own = client is None
        from app.ingestion.identity import browser_headers

        c = client or httpx.AsyncClient(headers=browser_headers(ua, site.default_language), timeout=30,
                                        follow_redirects=True)
        try:
            resp = await c.get(site.base_url, follow_redirects=True)
            plain_html = resp.text if resp.status_code == 200 else ""
        except httpx.HTTPError:
            plain_html = ""
        finally:
            if own:
                await c.aclose()
        rendered = await reader.read(site.base_url)
        if rendered is None or not rendered.html:
            await reader.__aexit__(None, None, None)
            return None, ""
        plain_text = extract_html(plain_html, site.base_url).text if plain_html else ""
        plain_links = len(Crawler.extract_links(plain_html, site.base_url)) if plain_html else 0
        if not plain_html or browser.needs_browser(plain_text, rendered.visible_text + "\n" +
                                                   extract_html(rendered.html, site.base_url).text,
                                                   plain_links, len(rendered.links)):
            log.info("%s: the site shows more in a browser (or refuses plain downloads): reading pages in the browser",
                     site.id)
            return reader, ""
        log.info("%s: plain downloads show the same as the browser: fast reading", site.id)
    except Exception as exc:  # noqa: BLE001
        log.info("%s: browser check failed (%s), fast reading", site.id, str(exc)[:160])
        await reader.__aexit__(None, None, None)
        return None, ""
    from app import features

    if features.on("page_browser"):
        # The start page reads fine without a browser, but inner pages may not (tabs, accordions, lists built
        # by JavaScript). The browser stays ready: a page that looks empty or cut is read again in it.
        STANDBY[site.id] = reader
        return None, ""
    await reader.__aexit__(None, None, None)
    return None, ""


STANDBY: dict[str, object] = {}  # site id -> a browser kept ready for single pages during a fast scan


async def ingest_site(session: Session, site: SiteConfig, *, embedder: Embedder | None = None,
                      client: httpx.AsyncClient | None = None, force: bool = False,
                      quick: bool = False, resume: bool = False) -> IngestionRun:
    """quick=True: an update scan. Pages the bot already has are not downloaded again unless the site says
    they changed (sitemap date or "not modified" answer); new pages are read as usual. Nothing is removed.
    resume=True: when an earlier scan stopped in the middle (paused, update, error), continue it from the
    same place, with the same kind of scan. Otherwise any saved place is dropped and the scan starts over."""
    from app.ingestion import checkpoint

    embedder = embedder or get_embedder()
    saved = checkpoint.load(site.id) if resume else None
    if saved:
        quick, force = bool(saved.get("quick")), bool(saved.get("force"))
    else:
        checkpoint.clear(site.id)
    run = IngestionRun(site_id=site.id)
    session.add(run)
    session.commit()

    from app.ingestion.crawler import CLOUDFLARE_PATH

    junk = session.scalars(select(Page).where(Page.site_id == site.id, Page.url.contains(CLOUDFLARE_PATH))).all()
    if junk:  # Cloudflare's hidden pages (generated nonsense) read by an older version: never the site's own
        for p in junk:
            session.delete(p)
        session.commit()
        log.info("%s: removed %d Cloudflare pages (/cdn-cgi/) that an older version had read", site.id, len(junk))
    old_files = session.scalars(select(Page).where(Page.site_id == site.id, Page.content_type == "pdf")).all()
    if old_files:  # files crawled by an older version: files now come only from uploads
        for p in old_files:
            session.delete(p)
        session.commit()
        log.info("%s: removed %d files that an older version had read from the site", site.id, len(old_files))
    # Hand-written FAQ entries are not crawled pages: never compared with the crawl or pruned.
    existing = {p.url: p for p in session.scalars(select(Page).where(Page.site_id == site.id,
                                                                     Page.content_type.not_in(("faq", "upload"))))}
    try:
        from app.knowledge.faq import refresh_faq_embeddings

        refresh_faq_embeddings(session, site.id, embedder)
    except Exception as exc:  # noqa: BLE001
        log.warning("could not update the embeddings of hand-written answers: %s", exc)
        session.rollback()
    seen: set[str] = set()
    known = {u: (_aware(p.fetched_at), p.http_last_modified or p.last_modified, p.etag) for u, p in existing.items()
             if p.status == "ok" and p.content_type == "html" and "#" not in u} if quick and not force else {}
    crawlers = [Crawler(site, client=client, known=known, quick=bool(known))] + [
        Crawler(source_site(site, u), client=client, known=known, quick=bool(known)) for u in site.crawl.extra_urls]
    crawler = crawlers[0]
    finished_crawlers: set[int] = set(saved.get("finished") or []) if saved else set()
    if saved:
        for i, cr in enumerate(crawlers):
            cr.resume_from = (saved.get("crawlers") or {}).get(str(i))
        seen.update(saved.get("pipeline_seen") or [])
    current = {"i": 0}

    def save_place() -> None:
        try:
            checkpoint.save(site.id, {
                "quick": quick, "force": force, "paused": False, "finished": sorted(finished_crawlers),
                "crawlers": {str(i): cr.snapshot() for i, cr in enumerate(crawlers)
                             if i == current["i"] or str(i) in ((saved or {}).get("crawlers") or {})},
                "pipeline_seen": sorted(seen), "flags": flags})
        except Exception as exc:  # noqa: BLE001  (never stop a scan over this)
            log.debug("could not save the scan's place: %s", exc)

    flags = dict((saved or {}).get("flags") or {})
    known_frame = boilerplate.load(session, site.id)
    if not known_frame:  # first scan with this version: what the pages stored so far repeat
        from app.knowledge.enrich import site_wide_lines

        known_frame = site_wide_lines(session, site.id)
    frame_lines = boilerplate.SiteLines(known_frame)
    read_pages: dict[str, tuple] = {}  # url -> (document, extracted text) of the pages read in this scan
    by_hash = {p.content_hash: u for u, p in existing.items() if p.content_hash and p.status == "ok"}
    thin_pages = 0
    reader, reader_note = await open_reader(site, client)
    standby = STANDBY.pop(site.id, None)
    from app.sites.settings import get_bot_settings

    page_limit = get_bot_settings(session, site.id).max_pages  # the dashboard's setting (0: the default)
    for cr in crawlers:
        if page_limit:
            cr.set_page_limit(page_limit)
        cr.reader = reader
        cr.page_reader = standby
    run.read_mode = reader.kind if reader else "plain"
    coverages: list[float] = []
    browser_pages = 0
    try:
        menu_done, about_done, footer_done = (flags.get("menu", False), flags.get("about", False),
                                              flags.get("footer", False))

        def framed(doc: FetchedDocument) -> bool:
            """An ordinary page of the site (not the menu, footer or about pages made from the home page)."""
            return doc.content_type == "html" and "#" not in doc.url

        def clean_text(doc: FetchedDocument, ext: ExtractedDocument, frame: set[str]) -> str:
            return boilerplate.strip(ext.text, frame, ext.title) if framed(doc) else ext.text

        async def rebuild(doc: FetchedDocument, ext: ExtractedDocument, content_hash: str, page, clean: str):
            """Cuts the page's text (without the site's frame) into passages, embeds and stores them."""
            pieces = _prepare(dataclasses.replace(ext, text=clean)) if len(clean) >= 30 or not framed(doc) else []
            if doc.content_type == "pdf":
                # Passages whose Hebrew came out scrambled (numbers glued to words, mirrored brackets)
                # would produce wrong answers: leave them out of the knowledge base.
                ok = [p for p in pieces if garble_score(p.text) <= MAX_GARBLE]
                if len(ok) < len(pieces):
                    log.warning("%s: skipped %d of %d passages with scrambled text", doc.url,
                                len(pieces) - len(ok), len(pieces))
                pieces = ok
            session.commit()  # release the database before the (slow) embedding step
            vectors = await asyncio.to_thread(
                embedder.embed_documents, [embedding_text(ext.title, p.heading, p.text) for p in pieces]
            ) if pieces else []
            return _store_page(session, site, doc, ext, content_hash, page, embedder, pieces, vectors,
                               boilerplate.text_hash(clean))

        async def process(doc: FetchedDocument, ext: ExtractedDocument, cov: float | None = None) -> None:
            content_hash = hashlib.sha256(ext.text.encode("utf-8")).hexdigest()
            page = existing.get(doc.url)
            twin = by_hash.get(content_hash)
            if page is None and twin and twin != doc.url:
                # The same page under another address ("/index.php/about" and "/about", "?lang=he", a print
                # version): kept once, or the bot finds and cites it twice.
                log.info("%s: same content as %s, not stored twice", doc.url, twin)
                return
            by_hash.setdefault(content_hash, doc.url)
            if framed(doc):
                frame_lines.add(ext.text)
                read_pages[doc.url] = (dataclasses.replace(doc, content=b"", visible_text="", links=[]), ext)
            clean = clean_text(doc, ext, frame_lines.frame())
            stale_model = page is not None and session.scalar(
                select(Chunk.embedding_model).where(Chunk.page_id == page.id).limit(1)
            ) not in (None, embedder.name)
            if (page is not None and page.content_hash == content_hash and not force and not stale_model
                    and page.clean_hash == boilerplate.text_hash(clean)):
                page.status = "ok"  # read again and nothing changed: only remember when and which version
                page.read_mode, page.coverage = doc.read_mode, cov
                page.fetched_at = datetime.now(timezone.utc)
                if doc.etag:
                    page.etag = doc.etag[:200]
                if doc.last_modified and "GMT" in doc.last_modified:
                    page.http_last_modified = doc.last_modified
                # Saved now: left unsaved, the next page's first read opened a write that stayed open through
                # every unchanged page after it (minutes on a re-scan), and the chat and the logins waited for
                # it until "database is locked".
                session.commit()
                return
            page = await rebuild(doc, ext, content_hash, page, clean)
            page.read_mode, page.coverage = doc.read_mode, cov
            existing[doc.url] = page
            run.pages_changed += 1
            session.commit()

        async def all_sources():
            for i, cr in enumerate(crawlers):
                if i in finished_crawlers:
                    continue
                current["i"] = i
                if cr is not crawler:
                    log.info("%s: scanning the extra address %s", site.id, cr.site.base_url)
                async for d in cr.crawl():
                    yield d
                finished_crawlers.add(i)
                save_place()

        async for doc in all_sources():
            if doc.url in seen:
                continue
            seen.add(doc.url)
            run.pages_seen += 1
            if not about_done:  # the first page of the crawl is the site's start (home) page
                about_doc, about_ext = _about_document(site, doc)
                about_done = True
                if about_doc is not None:
                    seen.add(about_doc.url)
                    await process(about_doc, about_ext)
            if not footer_done:
                footer_doc, footer_ext = _footer_document(site, doc)
                if footer_doc is not None:
                    footer_done = True
                    seen.add(footer_doc.url)
                    log.info("site footer (contact details) found on %s, stored as its own page", doc.url)
                    await process(footer_doc, footer_ext)
            if not menu_done:
                menu_doc, menu_ext = _menu_document(site, doc)
                if menu_doc is not None:
                    menu_done = True
                    seen.add(menu_doc.url)
                    log.info("site menu found on %s (%d characters), stored as its own page",
                             doc.url, len(menu_ext.text))
                    await process(menu_doc, menu_ext)
            ext = _extract(doc)
            cov = None
            if doc.visible_text:
                browser_pages += 1
                # Like a printout of the page: what is on screen and the extractor left out is added
                # (not an accessibility widget's or cookie banner's lines, which are on screen on every page).
                shown = boilerplate.widget_lines(doc.visible_text)
                extra = missing_lines(shown, ext.text)
                if extra:
                    ext.text = clean_whitespace(ext.text + "\n\n" + "\n".join(extra))
                cov = coverage(shown, ext.text)
                if cov is not None:
                    coverages.append(cov)
            if len(ext.text) < 30:
                thin_pages += 1
            else:
                await process(doc, ext, cov)
            flags.update(menu=menu_done, about=about_done, footer=footer_done)
            save_place()  # this page is stored: a stop from now on continues after it

        # The site's frame is known only once many pages were read: pages stored before that may still carry
        # some of it. They are cut again (only those whose text without the frame changed).
        frame = frame_lines.frame()
        redone = 0
        for url, (d, e) in read_pages.items():
            page = existing.get(url)
            if page is None or page.status != "ok":
                continue
            clean = clean_text(d, e, frame)
            if page.clean_hash != boilerplate.text_hash(clean):
                await rebuild(d, e, page.content_hash, page, clean)
                session.commit()
                redone += 1
        if frame_lines.pages >= boilerplate.MIN_PAGES:
            boilerplate.save(session, site.id, frame)
            session.commit()
            # The phones, e-mails and hours that are part of the frame (a header phone, a side box with hours)
            # were taken out of every page: they are kept once, on a page of their own.
            common = boilerplate.frame_facts([e.text for _, e in read_pages.values()], frame)
            if common and read_pages:
                any_doc = next(iter(read_pages.values()))[0]
                url = str(site.base_url).split("#")[0].rstrip("/") + "/#site-common"
                title = ("פרטים שמופיעים בכל עמודי האתר: טלפונים, שעות ופרטי קשר" if site.default_language == "he"
                         else "Details shown on every page: phones, hours and contact")
                seen.add(url)
                await process(dataclasses.replace(any_doc, url=url, links=[]),
                              ExtractedDocument(title=title, text=f"{site.name}\n{common}",
                                                language=site.default_language or "he"))
        if frame or redone:
            log.info("%s: %d lines repeat on most pages (menu, footer, widgets) and were left out of the "
                     "passages; %d pages cut again", site.id, len(frame), redone)
        run.pages_browser = browser_pages
        run.coverage = round(sum(coverages) / len(coverages), 3) if coverages else None
        stats = [cr.stats for cr in crawlers]
        if run.pages_seen == 0 and not known:
            st = crawler.stats
            hint = ("the site blocked the crawler (HTTP 401/403/429). Check robots.txt or ask the site owner; "
                    "a different crawl.user_agent can be set in the site YAML") if st.blocked else \
                   "no pages could be fetched. Check base_url and the internet connection"
            raise RuntimeError(f"{hint}. First error: {st.first_error or '-'}")
        notes = [reader_note] if reader_note else []
        if any(st.page_cap for st in stats):
            limit = max(cr.max_pages for cr in crawlers)
            notes.append(f"הסריקה הגיעה לתקרה של {limit:,} עמודים ונעצרה. העמודים שנקראו נשמרו, ושום דבר ממה שהבוט ידע "
                         "לא נמחק. אפשר לשנות את התקרה בהגדרות הבוט.")
        hidden = sum(st.traps.get("cloudflare", 0) for st in stats)
        traps = sum(sum(st.traps.values()) for st in stats) - hidden
        if traps:
            notes.append(f"דילגנו על {traps:,} כתובות שנראות כמו רשימות בלי סוף (לוחות שנה, מספרי עמודים, נתיבים חוזרים).")
        if hidden:
            notes.append(f"דילגנו על {hidden:,} קישורים נסתרים של Cloudflare (/cdn-cgi/), שרק בוטים רואים. הם לא חלק "
                         "מהאתר, וסורק שנכנס אליהם מסומן כבוט.")
        if notes:
            run.error = " ".join(notes)
        if thin_pages > run.pages_seen * 0.6:
            log.warning("%d of %d pages had almost no text: the site may build its pages with JavaScript, "
                        "which this crawler does not run", thin_pages, run.pages_seen)
        # Prune pages that disappeared from the site. Only after a complete crawl: when the crawl stopped
        # at max_pages, unvisited pages may still exist, so they are kept.
        failed = set().union(*(st.failed for st in stats))
        skipped = sum(st.skipped + st.unchanged for st in stats)
        if known:
            run.pages_skipped = skipped
            log.info("%s: quick update: %d known pages not downloaded again (unchanged), %d pages read",
                     site.id, skipped, run.pages_seen)
        if not known and not any(st.truncated for st in stats):
            for url, page in list(existing.items()):
                if url not in seen and url not in failed:  # unreadable now is not "gone"
                    session.delete(page)
                    run.pages_removed += 1
        run.status = "done"
        checkpoint.clear(site.id)
        if any(st.blocked_stop for st in stats):
            run.error = ("האתר חסם את הסורק (HTTP 403/429) והסריקה נעצרה מוקדם. שום דבר ממה שהבוט כבר יודע לא נמחק. "
                         "בדרך כלל החסימה זמנית: נסו שוב בעוד כמה שעות.")
    except asyncio.CancelledError:  # paused, or stopped from the dashboard (reset / delete site)
        session.rollback()
        from app.ingestion import scheduler

        if scheduler.is_pausing(site.id):
            run.status = "paused"
            run.error = "הסריקה הושהתה. היא תמשיך מאותו מקום בלחיצה על \"המשך סריקה\"."
            checkpoint.mark_paused(site.id)
        elif scheduler.is_stopping(site.id):
            run.status = "stopped"
            run.error = (f"הסריקה נעצרה. {run.pages_seen:,} העמודים שנקראו בה נשמרו והבוט עונה מהם, ושום דבר ממה "
                         "שהבוט ידע קודם לא נמחק.")
            checkpoint.clear(site.id)
        else:
            run.status = "stopped"
            checkpoint.clear(site.id)
        raise
    except QuotaExhausted as exc:
        # Pages stored so far are kept (each page is committed), so the next scan continues from here.
        log.error("ingestion of %s stopped: %s", site.id, exc)
        session.rollback()
        run.status = "failed"
        run.error = ("Scan paused: the embedding API hit its limit or is temporarily unavailable. Pages "
                     f"scanned so far are kept; run the scan again later and it will continue. {exc}")[:2000]
    except Exception as exc:  # noqa: BLE001
        log.exception("ingestion of %s failed", site.id)
        session.rollback()
        run.status = "failed"
        run.error = str(exc)[:2000]
    finally:
        for r in (reader, standby):
            if r is not None:
                try:
                    await r.__aexit__(None, None, None)
                except Exception:  # noqa: BLE001
                    pass
        page_stats = [cr.page_browser for cr in crawlers if getattr(cr, "page_browser", None)]
        if page_stats:
            tried, gained = sum(p["tried"] for p in page_stats), sum(p["gained"] for p in page_stats)
            if tried:
                log.info("%s: %d pages looked empty or cut in a plain download; the browser showed more on %d",
                         site.id, tried, gained)
        try:
            run.chunks_total = len(session.scalars(select(Chunk.id).where(Chunk.site_id == site.id)).all())
            run.finished_at = datetime.now(timezone.utc)
            session.add(run)
            session.commit()
        except Exception:  # noqa: BLE001  (never hide the original error behind a bookkeeping one)
            log.exception("could not save the scan record of %s", site.id)
            session.rollback()
        index_cache.invalidate(site.id)
    log.info("ingest %s: %s seen=%d changed=%d removed=%d chunks=%d", site.id, run.status,
             run.pages_seen, run.pages_changed, run.pages_removed, run.chunks_total)
    return run
