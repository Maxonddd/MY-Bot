"""Admin and agent API (Bearer ADMIN_TOKEN): sites, ingestion, tickets, conversations, KPIs."""
from __future__ import annotations

import asyncio
import logging

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import update, delete, func, select

from app.analytics.kpis import compute_kpis
from app.api.schemas import (AgentHeartbeat, DocumentUpload, FaqCreate, IngestRequest, LiveSend, ProbeRequest,
                             QuickSiteRequest, TicketDelete, TicketUpdate)
from app.api.security import AdminDep
from app.db.models import Chunk, Conversation, IngestionRun, Page, Ticket
from app.db.session import get_session
from app.ingestion import checkpoint
from app.ingestion.scheduler import is_running, pause_ingestion, run_ingestion, stop_ingestion
from app.knowledge.index import index_cache
from app.sites.registry import get_registry
from app.config import get_settings
from app.sites.autoconfig import make_site_config
from app.sites.schemas import SiteConfig, localize

router = APIRouter(prefix="/api/v1/admin", tags=["admin"], dependencies=[AdminDep])
_tasks: set[asyncio.Task] = set()
log = logging.getLogger(__name__)


def _site(site_id: str) -> SiteConfig:
    site = get_registry().get(site_id)
    if site is None:
        raise HTTPException(404, "unknown site")
    return site


@router.get("/sites")
def list_sites(request: Request):
    from app.api.auth import current

    who = current(request)
    with get_session() as s:
        out = []
        for site in get_registry().all():
            if not who.can_see(site.id):
                continue
            pages = s.scalar(select(func.count()).select_from(Page).where(Page.site_id == site.id)) or 0
            chunks = s.scalar(select(func.count()).select_from(Chunk).where(Chunk.site_id == site.id)) or 0
            last = s.scalars(select(IngestionRun).where(IngestionRun.site_id == site.id)
                             .order_by(IngestionRun.started_at.desc()).limit(1)).first()
            out.append({"id": site.id, "name": site.name, "base_url": site.base_url, "public_key": site.public_key,
                        "pages": pages, "chunks": chunks, "ingesting": is_running(site.id),
                        "scan_place": None if is_running(site.id) else checkpoint.info(site.id),
                        "last_status": last.status if last else None, "last_error": last.error if last else ""})
        return out


@router.post("/sites")
def register_site(site: SiteConfig):
    reg = get_registry()
    if reg.get(site.id) or reg.by_public_key(site.public_key):
        raise HTTPException(409, "site id or public key already exists")
    reg.add(site)
    return {"ok": True, "id": site.id}


@router.post("/sites/quick")
async def quick_add_site(body: QuickSiteRequest):
    """Connect a website from its URL only; optionally start crawling right away."""
    site, info = await asyncio.to_thread(make_site_config, body.url, name=body.name, max_pages=body.max_pages,
                                         language=body.language)
    reg = get_registry()
    if reg.get(site.id):
        raise HTTPException(409, f"האתר כבר מחובר ({site.id}). אפשר ללחוץ 'סריקה ועדכון' ברשימה, "
                                 "או 'מחיקה' ואז לחבר אותו מחדש.")
    reg.add(site)
    if body.ingest:
        task = asyncio.create_task(run_ingestion(site.id))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    base = get_settings().public_base_url.rstrip("/")
    return {"ok": True, "id": site.id, "name": site.name, "public_key": site.public_key, "base_url": site.base_url,
            "probe_error": info["error"], "try_url": f"{base}/demo/try.html?key={site.public_key}",
            "embed": f'<script src="{base}/widget.js" data-site-key="{site.public_key}" async></script>'}


@router.post("/sites/reload")
def reload_sites():
    get_registry().reload()
    return {"ok": True, "sites": [s.id for s in get_registry().all()]}


@router.post("/sites/{site_id}/ingest")
async def ingest(site_id: str, body: IngestRequest | None = None):
    _site(site_id)
    if is_running(site_id):
        return {"ok": True, "status": "already running"}
    task = asyncio.create_task(run_ingestion(site_id, force=bool(body and body.force),
                                             quick=not (body and (body.full or body.force)), resume=False))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return {"ok": True, "status": "started"}


@router.post("/sites/{site_id}/pause")
async def pause_scan(site_id: str):
    """Pauses the running scan. It remembers where it stopped."""
    _site(site_id)
    return {"ok": True, "paused": await pause_ingestion(site_id), "place": checkpoint.info(site_id)}


@router.post("/sites/{site_id}/stop")
async def stop_scan(site_id: str):
    """Stops the running (or paused) scan for good; the pages read so far are kept."""
    from app.ingestion.scheduler import finish_ingestion

    _site(site_id)
    return {"ok": True, "stopped": await finish_ingestion(site_id)}


@router.post("/sites/{site_id}/resume")
async def resume_scan(site_id: str):
    """Continues a paused (or cut) scan from the same place."""
    _site(site_id)
    if is_running(site_id):
        return {"ok": True, "status": "already running"}
    if checkpoint.load(site_id) is None:
        raise HTTPException(404, "אין סריקה שנעצרה באמצע")
    checkpoint.mark_paused(site_id, False)
    task = asyncio.create_task(run_ingestion(site_id, resume=True))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return {"ok": True, "status": "resumed"}


def _delete_site_data(site_id: str, keep_faq: bool = True) -> dict:
    """Removes everything scanned for a site: pages, knowledge chunks and the scan history.
    Hand-written answers (FAQ) are kept unless the whole site is deleted."""
    with get_session() as s:
        pages_q = select(Page.id).where(Page.site_id == site_id)
        if keep_faq:  # the knowledge base (hand-written answers, uploaded files) is not a scan
            pages_q = pages_q.where(Page.content_type.not_in(("faq", "upload")))
        ids = list(s.scalars(pages_q))
        chunks = s.execute(delete(Chunk).where(Chunk.page_id.in_(ids))).rowcount if ids else 0
        pages = s.execute(delete(Page).where(Page.id.in_(ids))).rowcount if ids else 0
        runs = s.execute(delete(IngestionRun).where(IngestionRun.site_id == site_id)).rowcount
        from app.db.models import SiteFrame

        s.execute(delete(SiteFrame).where(SiteFrame.site_id == site_id))  # learned again by the next scan
        s.commit()
    index_cache.invalidate(site_id)
    return {"pages": pages, "chunks": chunks, "runs": runs}


@router.post("/sites/{site_id}/reset")
async def reset_site(site_id: str):
    """Deletes the site's scans and scans it again from zero (e.g. after changing models)."""
    _site(site_id)
    await stop_ingestion(site_id)
    checkpoint.clear(site_id)
    deleted = _delete_site_data(site_id)
    task = asyncio.create_task(run_ingestion(site_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return {"ok": True, "deleted": deleted, "status": "started"}


@router.delete("/sites/{site_id}")
async def delete_site(site_id: str):
    """A customer leaves: EVERYTHING of the bot is deleted (app/privacy.py): scans and knowledge base,
    conversations and tickets, gaps and check questions, the ID list, settings, report files and its
    configuration file. Dashboard users who had only this bot are switched off. It cannot be undone."""
    _site(site_id)
    from app.privacy import delete_bot_completely

    deleted = await delete_bot_completely(site_id)
    return {"ok": True, "deleted": deleted}


@router.get("/sites/{site_id}/settings")
def site_settings(site_id: str):
    """Bot persona, topic menu and knowledge mode, plus the choices the dashboard needs."""
    site = _site(site_id)
    from app.sites.settings import KNOWLEDGE_MODES, get_bot_settings

    with get_session() as s:
        settings = get_bot_settings(s, site_id)
        kb = s.scalar(select(func.count()).select_from(Page).where(Page.site_id == site_id,
                                                                   Page.content_type.in_(("faq", "upload"))))
    return {
        "settings": settings.model_dump(),
        "defaults": {"title": localize(site.widget.title, site.default_language),
                     "welcome": localize(site.widget.welcome, site.default_language),
                     "primary_color": site.widget.primary_color, "position": site.widget.position},
        "departments": [{"id": d.id, "name": localize(d.name, site.default_language)} for d in site.departments],
        "knowledge_modes": KNOWLEDGE_MODES,
        "knowledge_items": kb,
        "default_max_pages": site.crawl.max_pages or get_settings().crawler_max_pages,
        "allowed_ids": _allowed_count(site_id),
    }


def _allowed_count(site_id: str) -> int:
    from app import access

    with get_session() as s:
        return access.allowed_count(s, site_id)


@router.put("/sites/{site_id}/allowed-ids")
def replace_allowed_ids(site_id: str, body: dict):
    """The organisation's list of who may use the bot (access "employees"): replaces the whole list. Only keyed
    hashes are stored; the numbers themselves are not kept anywhere."""
    _site(site_id)
    from app import access

    text = str(body.get("text") or "")
    if len(text) > 2_000_000:
        raise HTTPException(413, "the list is too long")
    with get_session() as s:
        return access.set_allowed(s, site_id, text)


@router.delete("/sites/{site_id}/allowed-ids")
def clear_allowed_ids(site_id: str):
    _site(site_id)
    from app import access

    with get_session() as s:
        access.clear_allowed(s, site_id)
    return {"count": 0}


@router.put("/sites/{site_id}/settings")
def update_site_settings(site_id: str, body: dict):
    site = _site(site_id)
    from app.sites.settings import BotSettings, save_bot_settings

    from app.sites.settings import get_bot_settings

    try:
        with get_session() as s:
            current = get_bot_settings(s, site_id).model_dump()
        # merged with what is saved: a field the form does not send (e.g. one saved by its own switch) is kept
        settings = BotSettings.model_validate({**current, **body})
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(422, f"invalid settings: {exc}") from exc
    from app.nlp.profanity import is_rude

    p = settings.persona
    texts = {"הודעת הפתיחה": p.welcome, "שם הבוט": p.bot_name, "שורה מתחת לשם": p.subtitle,
             "שאלת התפריט": settings.menu_prompt, **{f"כפתור \"{m.label}\"": f"{m.label} {m.question}" for m in settings.menu}}
    rude = [name for name, text in texts.items() if text and is_rude(text)]
    if rude:  # what visitors read in the bot's name must never be a swear word, even as a joke
        raise HTTPException(422, "יש מילים גסות ב: " + ", ".join(rude) + ". הבוט מדבר בשם הארגון, אז אי אפשר לשמור את זה.")
    known = {d.id for d in site.departments}
    for m in settings.menu:
        if m.action in ("handoff", "form") and m.department and m.department not in known:
            raise HTTPException(422, f"unknown department '{m.department}' in menu item '{m.label}'")
    with get_session() as s:
        save_bot_settings(s, site_id, settings)
    return {"ok": True, "settings": settings.model_dump()}


@router.get("/sites/{site_id}/gaps")
def site_gaps(site_id: str, days: int = 30):
    """Unanswered questions grouped by topic, and answers that visitors marked as not helpful."""
    _site(site_id)
    from app.analytics.gaps import knowledge_gaps

    with get_session() as s:
        return knowledge_gaps(s, site_id, days)


@router.get("/sites/{site_id}/documents")
def site_documents(site_id: str):
    _site(site_id)
    from app.knowledge.documents import list_documents

    with get_session() as s:
        return list_documents(s, site_id)


@router.post("/sites/{site_id}/documents")
def upload_document(site_id: str, body: DocumentUpload):
    """Adds a file to the site's knowledge base (PDF, Word, Excel, CSV, text, HTML)."""
    import base64
    import binascii

    site = _site(site_id)
    from app.knowledge.documents import DocumentError, add_document

    try:
        data = base64.b64decode(body.content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(422, "the file content is not valid base64") from exc
    with get_session() as s:
        try:
            return {"ok": True, **add_document(s, site, body.filename, data)}
        except DocumentError as exc:
            raise HTTPException(422, str(exc)) from exc


@router.delete("/sites/{site_id}/documents/{doc_id}")
def delete_document_route(site_id: str, doc_id: str):
    _site(site_id)
    from app.knowledge.documents import delete_document

    with get_session() as s:
        if not delete_document(s, site_id, doc_id):
            raise HTTPException(404, "document not found")
        return {"ok": True}


@router.get("/sites/{site_id}/faq")
def site_faq(site_id: str):
    _site(site_id)
    from app.knowledge.faq import list_faq

    with get_session() as s:
        return list_faq(s, site_id)


@router.post("/sites/{site_id}/faq")
def add_site_faq(site_id: str, body: FaqCreate):
    site = _site(site_id)
    from app.knowledge.faq import add_faq

    with get_session() as s:
        page = add_faq(s, site, body.question, body.answer)
        from app.quality import checks

        checks.add(s, site_id, body.question, body.answer, "manual")  # a written answer must keep working
        s.commit()
        return {"ok": True, "id": page.id}


@router.get("/sites/{site_id}/agent-answers")
def site_agent_answers(site_id: str, days: int = 60):
    """Answers that people gave in live chat, ready to become answers of the bot."""
    _site(site_id)
    from app.analytics.gaps import agent_answers

    with get_session() as s:
        return agent_answers(s, site_id, days)


# ---------------------------------------------------------------- the end-to-end report (the bot's score)
@router.post("/sites/{site_id}/e2e-report")
async def start_e2e_report(site_id: str, fresh: bool = False):
    """Asks the saved questions through the whole chat (throw-away conversations) and scores the answers."""
    from app.quality import e2e

    _site(site_id)
    if e2e.STATUS.get(site_id, {}).get("state") == "running":
        return {"ok": True, "status": "already running"}
    e2e.STATUS[site_id] = {"state": "running", "done": 0, "total": 0}

    async def go():
        try:
            await e2e.run(site_id, fresh=fresh)
        except asyncio.CancelledError:  # stopped from the dashboard: the earlier runs stay as they were
            e2e.STATUS[site_id] = {"state": "stopped"}
        except Exception as exc:  # noqa: BLE001
            log.exception("end-to-end report failed")
            e2e.STATUS[site_id] = {"state": "failed", "error": str(exc)[:300]}
        finally:
            e2e.TASKS.pop(site_id, None)

    task = asyncio.create_task(go())
    e2e.TASKS[site_id] = task
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return {"ok": True, "status": "started"}


@router.delete("/sites/{site_id}/e2e-report")
async def stop_e2e_report(site_id: str):
    """Stops a running end-to-end check. Nothing is saved from the stopped run."""
    from app.quality import e2e

    _site(site_id)
    task = e2e.TASKS.get(site_id)
    if task is None or task.done():
        if e2e.STATUS.get(site_id, {}).get("state") == "running":
            e2e.STATUS[site_id] = {"state": "stopped"}
        return {"ok": True, "status": "not running"}
    task.cancel()
    return {"ok": True, "status": "stopping"}


@router.get("/sites/{site_id}/e2e-report")
def get_e2e_report(site_id: str):
    from app.quality import e2e

    _site(site_id)
    return {"status": e2e.STATUS.get(site_id, {"state": "idle"}), **e2e.latest(site_id), "groups": e2e.GROUPS}


# ---------------------------------------------------------------- check questions (the bot's test suite)
class CheckAdd(BaseModel):
    question: str
    good_answer: str = ""


@router.get("/sites/{site_id}/checks")
def site_checks(site_id: str):
    _site(site_id)
    from app.quality import checks

    with get_session() as s:
        return checks.summary(s, site_id)


@router.post("/sites/{site_id}/checks")
def add_check(site_id: str, body: CheckAdd):
    _site(site_id)
    from app.quality import checks

    with get_session() as s:
        cq = checks.add(s, site_id, body.question, body.good_answer, "manual")
        if cq is None:
            raise HTTPException(400, "השאלה קצרה מדי, או שיש כבר 200 שאלות")
        s.commit()
        return {"ok": True, "id": cq.id}


@router.post("/sites/{site_id}/checks/run")
async def run_checks(site_id: str):
    _site(site_id)
    from app.quality import checks

    return {"ok": True, "started": checks.start(site_id, "manual")}


@router.post("/sites/{site_id}/checks/{check_id}/approve")
def approve_check(site_id: str, check_id: str):
    """The new answer is right (it only changed wording or got better): it becomes the approved one."""
    _site(site_id)
    from app.db.models import CheckQuestion

    with get_session() as s:
        cq = s.get(CheckQuestion, check_id)
        if cq is None or cq.site_id != site_id or not cq.last_answer:
            raise HTTPException(404, "not found")
        cq.good_answer, cq.last_result = cq.last_answer, "ok"
        s.commit()
        return {"ok": True}


@router.delete("/sites/{site_id}/checks/{check_id}")
def delete_check(site_id: str, check_id: str):
    _site(site_id)
    from app.db.models import CheckQuestion

    with get_session() as s:
        cq = s.get(CheckQuestion, check_id)
        if cq is None or cq.site_id != site_id:
            raise HTTPException(404, "not found")
        s.delete(cq)
        s.commit()
        return {"ok": True}


@router.delete("/sites/{site_id}/faq/{faq_id}")
def delete_site_faq(site_id: str, faq_id: str):
    _site(site_id)
    from app.knowledge.faq import delete_faq

    with get_session() as s:
        if not delete_faq(s, site_id, faq_id):
            raise HTTPException(404, "entry not found")
        return {"ok": True}


# ---------------------------------------------------------------- what was scanned
KIND_NAMES = {"html": "page", "upload": "file", "faq": "answer"}


@router.get("/sites/{site_id}/pages")
def scanned_pages(site_id: str, q: str = "", kind: str = "all", offset: int = 0, limit: int = 50):
    """The pages the bot knows, with how many passages each has and whether the AI organised it."""
    _site(site_id)
    limit = max(1, min(limit, 200))
    with get_session() as s:
        n_text = (select(func.count(Chunk.id)).where(Chunk.page_id == Page.id, Chunk.origin.is_(None))
                  .correlate(Page).scalar_subquery())
        n_ai = (select(func.count(Chunk.id)).where(Chunk.page_id == Page.id, Chunk.origin == "ai")
                .correlate(Page).scalar_subquery())
        base = select(Page).where(Page.site_id == site_id, Page.content_type != "pdf")
        if kind in KIND_NAMES:
            base = base.where(Page.content_type == kind)
        if q.strip():
            like = f"%{q.strip()}%"
            in_text = select(Chunk.id).where(Chunk.page_id == Page.id, Chunk.text.ilike(like)).correlate(Page).exists()
            base = base.where(Page.title.ilike(like) | Page.url.ilike(like) | in_text)
        total = s.scalar(select(func.count()).select_from(base.subquery()))
        rows = s.execute(base.add_columns(n_text, n_ai).order_by(Page.url).offset(max(0, offset)).limit(limit)).all()
        all_pages = s.scalar(select(func.count(Page.id)).where(Page.site_id == site_id, Page.content_type != "pdf"))
        organised = s.scalar(select(func.count(func.distinct(Chunk.page_id))).where(
            Chunk.site_id == site_id, Chunk.origin == "ai"))
        passages = s.scalar(select(func.count(Chunk.id)).where(Chunk.site_id == site_id, Chunk.origin.is_(None)))
        return {"total": total, "pages": all_pages, "organised": organised, "passages": passages,
                "items": [{"id": p.id, "url": p.url, "title": p.title, "kind": p.content_type,
                           "passages": nt, "ai": bool(na), "read_mode": p.read_mode, "coverage": p.coverage,
                           "fetched_at": p.fetched_at.isoformat() if p.fetched_at else None}
                          for p, nt, na in rows]}


@router.get("/pages/{page_id}")
def scanned_page(page_id: str):
    with get_session() as s:
        p = s.get(Page, page_id)
        if p is None:
            raise HTTPException(404, "page not found")
        own = sorted((c for c in p.chunks if c.origin != "ai"), key=lambda c: c.position)
        ai = next((c.text for c in p.chunks if c.origin == "ai"), "")
        return {"id": p.id, "url": p.url, "title": p.title, "kind": p.content_type, "site_id": p.site_id,
                "fetched_at": p.fetched_at.isoformat() if p.fetched_at else None, "ai_questions": ai,
                "passages": [{"heading": c.heading, "text": c.text} for c in own]}


@router.post("/sites/{site_id}/probe")
def probe(site_id: str, body: ProbeRequest):
    """What would the bot do with this question? The passages it finds and its decision, without the AI."""
    from app.llm.providers import get_llm
    from app.nlp import smalltalk
    from app.retrieval.retriever import Retriever, readable_title
    from app.sites.settings import get_bot_settings

    _site(site_id)
    q = body.question.strip()
    kind = smalltalk.classify(q)
    with get_session() as s:
        bot = get_bot_settings(s, site_id)
        query = smalltalk.take_apart(q)[0] or q
        found = Retriever(s).search(site_id, query, knowledge=bot.knowledge_mode, k=8)
    offline = get_llm().name.startswith("offline")
    results, top = found.results, found.confidence
    verdict = "answer" if found.answers(offline) else "not_found"
    s_ = get_settings()
    # Diagnosis: is what was asked written anywhere in what the bot read? (word by word)
    from app.nlp.slang import extra_terms
    from app.nlp.text import tokenize

    words = []
    for w in tokenize(query, expand=False) + extra_terms(query).split():
        if len(w) >= 3 and w not in words:
            words.append(w)
    hits = []
    with get_session() as s:
        for w in words[:8]:
            rows = s.execute(select(Chunk.url).where(Chunk.site_id == site_id, Chunk.origin.is_(None),
                                                     Chunk.text.like(f"%{w}%")).limit(200)).all()
            urls = sorted({r[0] for r in rows})
            hits.append({"word": w, "pages": len(urls), "example": urls[0] if urls else ""})
    return {"verdict": "smalltalk" if kind else verdict, "smalltalk": kind, "relevance": round(top, 3),
            "searched_for": query if query != q else "", "word_hits": hits,
            "thresholds": {"answer": found.gate(offline), "meaning": s_.min_dense_relevance,
                           "judge": "reranker" if found.judged else "hybrid"},
            "passages": [{"url": r.chunk.url, "title": readable_title(r.chunk.page_title, r.chunk.url, r.chunk.heading, "he"),
                          "text": r.chunk.text[:700], "relevance": round(r.relevance, 3), "meaning": round(r.dense, 3),
                          "words": round(r.sparse, 3), "knowledge_base": r.chunk.source == "kb"} for r in results]}


@router.get("/sites/{site_id}/enrich")
def enrich_status(site_id: str):
    from app.knowledge import enrich

    _site(site_id)
    with get_session() as s:
        left = len(enrich.pages_to_do(s, site_id))
    with get_session() as s:  # pages learned, but with nothing to ask (galleries, lists, widget text only)
        empty = s.scalar(select(func.count(Page.id)).where(Page.site_id == site_id, Page.ai_skipped_hash.is_not(None),
                                                         Page.ai_skipped_hash == Page.content_hash)) or 0
    with get_session() as s:  # pages under the "do not learn" paths, and areas that look like archives
        excluded = enrich.excluded_count(s, site_id)
        suggest = enrich.suggested_excludes(s, site_id)
    return {**enrich.status(site_id), "left": left, "nothing_to_learn": empty, "excluded": excluded,
            "suggest": suggest, "workers": enrich.status(site_id).get("workers") or enrich.concurrency()}


@router.post("/sites/{site_id}/enrich")
async def enrich_start(site_id: str, fresh: bool = False):
    """Start learning. fresh=true forgets what was learned from the pages and learns every page again."""
    from app.knowledge import enrich

    _site(site_id)
    if is_running(site_id):
        raise HTTPException(409, "יש סריקה פעילה. הלימוד יתחיל אוטומטית בסופה, או אפשר להפעיל אותו אחריה")
    if fresh:
        enrich.stop(site_id)
        with get_session() as s:
            s.execute(delete(Chunk).where(Chunk.site_id == site_id, Chunk.origin == "ai"))
            s.execute(update(Chunk).where(Chunk.site_id == site_id).values(context=None, ctx_embedding=None))
            s.execute(update(Page).where(Page.site_id == site_id).values(ai_skipped_hash=None))
            s.commit()
        index_cache.invalidate(site_id)
    return enrich.start(site_id)


@router.get("/sites/{site_id}/profile")
def site_profile(site_id: str):
    from app.knowledge import profile

    _site(site_id)
    with get_session() as s:
        return profile.list_profile(s, site_id)


@router.get("/sites/{site_id}/report")
def learning_report(site_id: str):
    from app.knowledge import report

    _site(site_id)
    with get_session() as s:
        return {"report": report.latest(s, site_id)}


@router.post("/sites/{site_id}/report")
async def learning_report_run(site_id: str):
    from app.knowledge import enrich

    _site(site_id)
    return enrich.start_report(site_id)


@router.get("/sites/{site_id}/sources")
def site_sources(site_id: str):
    site = _site(site_id)
    from app.ingestion import browser

    from app.sites.autoconfig import DEFAULT_EXCLUDES

    return {"main": site.base_url, "extra": list(site.crawl.extra_urls), "renderer": site.crawl.renderer or "auto",
            "exclude": [p for p in site.crawl.exclude_paths if p not in DEFAULT_EXCLUDES],
            "crawl4ai": browser.has_crawl4ai(), "browser": browser.available()[0]}


@router.put("/sites/{site_id}/sources")
def update_site_sources(site_id: str, body: dict):
    """More website addresses, how pages are read, and paths not to scan ("exclude"). Saved in the bot's settings
    file; the next scan uses them. Each field is changed only when it is sent. Pages already read under a newly
    excluded path are removed now (with their passages), so the bot stops answering from them at once."""
    from urllib.parse import urlparse

    from app.ingestion.crawler import clean_exclude, path_under
    from app.sites.autoconfig import DEFAULT_EXCLUDES

    site = _site(site_id)
    crawl_update: dict = {}
    removed = 0
    if "exclude" in body:
        try:
            mine = clean_exclude(body.get("exclude") if isinstance(body.get("exclude"), list) else [])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        builtin = [p for p in site.crawl.exclude_paths if p in DEFAULT_EXCLUDES]  # always kept (logins, carts...)
        crawl_update["exclude_paths"] = builtin + [p for p in mine if p not in builtin]
        new = [p for p in mine if p not in site.crawl.exclude_paths]
        if new:
            with get_session() as s:
                rows = s.execute(select(Page.id, Page.url).where(Page.site_id == site_id,
                                                                 Page.content_type.not_in(("faq", "upload")))).all()
                gone = [pid for pid, url in rows if any(path_under(urlparse(url).path, p) for p in new)]
                for i in range(0, len(gone), 400):
                    part = gone[i:i + 400]
                    s.execute(delete(Chunk).where(Chunk.page_id.in_(part)))
                    removed += s.execute(delete(Page).where(Page.id.in_(part))).rowcount or 0
                s.commit()
            if removed:
                index_cache.invalidate(site_id)
    urls = []
    for u in body.get("extra") or []:
        u = str(u).strip()
        if not u:
            continue
        if not u.startswith(("http://", "https://")):
            u = "https://" + u
        p = urlparse(u)
        if not p.netloc or "." not in p.netloc:
            raise HTTPException(422, f"כתובת לא תקינה: {u}")
        if u.rstrip("/") != site.base_url.rstrip("/") and u not in urls:
            urls.append(u)
    if "extra" in body:
        crawl_update["extra_urls"] = urls[:20]
    if body.get("renderer") in ("auto", "crawl4ai", "browser", "plain"):
        crawl_update["renderer"] = body["renderer"]
    updated = site.model_copy(update={"crawl": site.crawl.model_copy(update=crawl_update)})
    get_registry().add(updated)
    return {"main": updated.base_url, "extra": list(updated.crawl.extra_urls), "renderer": updated.crawl.renderer,
            "exclude": [p for p in updated.crawl.exclude_paths if p not in DEFAULT_EXCLUDES], "pages_removed": removed}


@router.post("/sites/{site_id}/read-test")
async def read_test(site_id: str, body: dict):
    """Reads one page in every way (plain download, our browser, Crawl4AI) and scores each by coverage of
    the text shown on screen. Nothing is stored."""
    from app.ingestion.compare import METHOD_NAMES, compare_one

    site = _site(site_id)
    url = str(body.get("url") or site.base_url).strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    res = await compare_one(url, site.crawl.user_agent or get_settings().crawler_user_agent)
    for m, r in res["methods"].items():
        r["name"] = METHOD_NAMES.get(m, m)
        r["text"] = r["text"][:8000]
    return res


@router.delete("/sites/{site_id}/enrich")
def enrich_stop(site_id: str):
    from app.knowledge import enrich

    return {"stopped": enrich.stop(site_id)}


@router.get("/sites/{site_id}/status")
def site_status(site_id: str):
    _site(site_id)
    with get_session() as s:
        runs = s.scalars(select(IngestionRun).where(IngestionRun.site_id == site_id)
                         .order_by(IngestionRun.started_at.desc()).limit(5)).all()
        pages = s.scalars(select(Page).where(Page.site_id == site_id).order_by(Page.url)).all()
        return {
            "ingesting": is_running(site_id),
            "scan_place": None if is_running(site_id) else checkpoint.info(site_id),
            "runs": [{"started_at": r.started_at, "finished_at": r.finished_at, "status": r.status,
                      "pages_seen": r.pages_seen, "pages_changed": r.pages_changed,
                      "pages_removed": r.pages_removed, "pages_skipped": r.pages_skipped,
                      "read_mode": r.read_mode, "pages_browser": r.pages_browser, "coverage": r.coverage,
                      "chunks_total": r.chunks_total, "error": r.error} for r in runs],
            "pages": [{"url": p.url, "title": p.title, "type": p.content_type, "chunks": len(p.chunks),
                       "fetched_at": p.fetched_at} for p in pages],
        }


@router.get("/sites/{site_id}/kpis")
def kpis(site_id: str, days: int = 30):
    _site(site_id)
    with get_session() as s:
        return compute_kpis(s, site_id, days)


def _ticket_dict(t: Ticket, with_transcript: bool = False) -> dict:
    d = {"id": t.id, "site_id": t.site_id, "conversation_id": t.conversation_id, "created_at": t.created_at,
         "department_id": t.department_id, "reason": t.reason, "contact": t.contact, "summary": t.summary,
         "actions_taken": t.actions_taken, "status": t.status, "agent_note": t.agent_note, "notified": t.notified}
    if with_transcript:
        d["transcript"] = [{"role": m.role, "kind": m.kind, "text": m.text, "created_at": m.created_at,
                            "sources": m.sources} for m in t.conversation.messages]
    return d


@router.get("/tickets")
def list_tickets(request: Request, site_id: str | None = None, status: str | None = None, limit: int = 100):
    from app.api.auth import current

    who = current(request)
    with get_session() as s:
        q = select(Ticket).order_by(Ticket.created_at.desc()).limit(min(limit, 500))
        if who.role != "admin" and who.bots:
            q = q.where(Ticket.site_id.in_(who.bots))
        if site_id:
            q = q.where(Ticket.site_id == site_id)
        if status:
            q = q.where(Ticket.status == status)
        return [_ticket_dict(t) for t in s.scalars(q)]


@router.get("/tickets/{ticket_id}")
def get_ticket(ticket_id: str):
    with get_session() as s:
        t = s.get(Ticket, ticket_id)
        if t is None:
            raise HTTPException(404, "ticket not found")
        return _ticket_dict(t, with_transcript=True)


@router.patch("/tickets/{ticket_id}")
def update_ticket(ticket_id: str, body: TicketUpdate):
    with get_session() as s:
        t = s.get(Ticket, ticket_id)
        if t is None:
            raise HTTPException(404, "ticket not found")
        if body.status:
            t.status = body.status
        if body.agent_note is not None:
            t.agent_note = body.agent_note
        s.commit()
        if body.status:
            from app.config import get_settings
            from app.handoff.notifier import send_to_connectors
            from app.handoff.tickets import ticket_payload

            site = get_registry().get(t.site_id)
            link = f"{get_settings().public_base_url.rstrip('/')}/admin/#ticket/{t.id}"
            send_to_connectors("ticket.updated", ticket_payload(t, site.name if site else t.site_id, link))
        return _ticket_dict(t)


@router.delete("/tickets/{ticket_id}")
def delete_ticket(ticket_id: str):
    """Deletes a ticket with the contact details in it. The conversation stays for the statistics."""
    with get_session() as s:
        t = s.get(Ticket, ticket_id)
        if t is None:
            raise HTTPException(404, "ticket not found")
        s.delete(t)
        s.commit()
        return {"deleted": 1}


@router.post("/tickets/delete")
def delete_tickets(body: TicketDelete):
    with get_session() as s:
        rows = s.scalars(select(Ticket).where(Ticket.id.in_(body.ids))).all()
        for t in rows:
            s.delete(t)
        s.commit()
        return {"deleted": len(rows)}


@router.get("/logs")
def server_logs(after: int = 0, limit: int = 500):
    """The latest server console lines (newer than `after`), for the dashboard's server log page."""
    from app.logbuffer import buffer

    return {"lines": buffer.since(after, min(max(limit, 1), 2000))}


@router.get("/logs/files")
def log_files():
    """The saved console logs (one text file per server start), newest first."""
    from app import logfile

    return {"folder": str(logfile.LOG_DIR), "files": logfile.files()}


@router.get("/logs/files/{name}")
def log_file(name: str):
    from fastapi.responses import FileResponse

    from app import logfile

    p = logfile.path_of(name)
    if p is None:
        raise HTTPException(404, "not found")
    return FileResponse(p, media_type="text/plain; charset=utf-8", filename=p.name)


@router.get("/share")
def share_status():
    from app import share

    return share.status()


@router.post("/share")
async def share_switch(body: dict):
    """Turns the partner link on or off, now and for every next start (SHARE_LINK in .env)."""
    from app import share

    on = bool(body.get("enabled"))
    ok, why = share.available()
    if on and not ok:
        raise HTTPException(409, why)
    share.set_env_value("SHARE_LINK", "1" if on else "0")
    return share.start() if on else await share.stop()


@router.get("/restart")
def restart_status():
    from app import restart

    return restart.status()


@router.post("/restart")
async def restart_request(mode: str = "idle"):
    """idle: restart for the new version once scans and AI learning are done. now: restart at once and continue them."""
    from app import restart

    return restart.request(mode)


@router.delete("/restart")
def restart_cancel():
    from app import restart

    return restart.cancel()


@router.get("/config-problems")
def config_problems():
    from app.config_check import LAST

    return {"problems": list(LAST) + [b["warning"] for b in _open_bots()]}


def _open_bots() -> list[dict]:
    """Bots whose key works from any website: an empty allowed_origins list (meant for development only)."""
    out = []
    for site in get_registry().all():
        if not site.allowed_origins:
            out.append({"id": site.id, "name": site.name,
                        "warning": f"הבוט \"{site.name}\" פתוח להטמעה מכל אתר: רשימת האתרים המורשים ריקה. הוסיפו את "
                                   f"כתובת האתר תחת allowed_origins בקובץ config/sites/{site.id}.yaml"})
    return out


# ---------------------------------------------------------------- security: block list, limits, recent events
class BlockIn(BaseModel):
    ip: str = Field(min_length=2, max_length=64)
    note: str = Field(default="", max_length=200)


def _blocked_rows(s) -> list[dict]:
    from app.db.models import BlockedIP

    return [{"id": b.id, "ip": b.ip, "note": b.note, "created_by": b.created_by,
             "created_at": b.created_at.isoformat() if b.created_at else None}
            for b in s.scalars(select(BlockedIP).order_by(BlockedIP.created_at.desc())).all()]


@router.get("/security")
def security_overview(request: Request):
    from app.api import limits
    from app.api.security import client_ip

    s_ = get_settings()
    with get_session() as s:
        blocked = _blocked_rows(s)
    return {"blocked": blocked, "events": list(reversed(limits.EVENTS))[:200], "queue": limits.queue_state(),
            "open_bots": [{"id": b["id"], "name": b["name"]} for b in _open_bots()], "you": client_ip(request),
            "limits": {"per_minute": s_.rate_limit_per_minute, "per_hour": s_.rate_limit_per_hour,
                       "per_conversation": s_.rate_limit_per_conversation, "daily_per_bot": s_.daily_messages_per_bot,
                       "concurrent_answers": s_.max_concurrent_answers, "queue_max": s_.answer_queue_max,
                       "queue_wait_seconds": s_.answer_queue_wait_seconds, "request_mb": s_.max_request_mb,
                       "upload_mb": s_.max_upload_mb}}


@router.post("/security/blocked")
def block_ip(body: BlockIn, request: Request):
    """Blocks an address or a range from the whole server (the server's own computer is never blocked)."""
    import ipaddress

    from app.api import limits
    from app.api.auth import current
    from app.api.security import client_ip
    from app.db.models import BlockedIP

    try:
        net = limits.parse_network(body.ip)
    except ValueError:
        raise HTTPException(422, "זו לא כתובת IP תקינה (למשל 203.0.113.7 או טווח 203.0.113.0/24)") from None
    if net.is_loopback or net.prefixlen < (8 if net.version == 4 else 32):
        raise HTTPException(422, "אי אפשר לחסום את המחשב של השרת או טווח רחב כל כך")
    try:
        if ipaddress.ip_address(client_ip(request)) in net:
            raise HTTPException(422, "זו הכתובת שלך. חסימה שלה תנעל אותך מחוץ ללוח הבקרה")
    except ValueError:
        pass
    value = str(net) if net.num_addresses > 1 else str(net.network_address)
    with get_session() as s:
        if s.scalars(select(BlockedIP).where(BlockedIP.ip == value)).first():
            raise HTTPException(409, "הכתובת הזו כבר חסומה")
        s.add(BlockedIP(ip=value, note=body.note.strip(), created_by=current(request).username))
        s.commit()
        rows = _blocked_rows(s)
    limits.reload_blocked()
    log.warning("address %s blocked by %s (%s)", value, current(request).username, body.note.strip() or "no note")
    from app.api.audit import record

    record("ip_blocked", request, target=value, detail=body.note.strip())
    return {"ok": True, "blocked": rows}


@router.delete("/security/blocked/{block_id}")
def unblock_ip(block_id: str, request: Request):
    from app.api import limits
    from app.api.auth import current
    from app.db.models import BlockedIP

    with get_session() as s:
        b = s.get(BlockedIP, block_id)
        if b is None:
            raise HTTPException(404, "not found")
        ip = b.ip
        s.delete(b)
        s.commit()
        rows = _blocked_rows(s)
    limits.reload_blocked()
    log.warning("address %s unblocked by %s", ip, current(request).username)
    from app.api.audit import record

    record("ip_unblocked", request, target=ip)
    return {"ok": True, "blocked": rows}


# ---------------------------------------------------------------- the audit log (admins)
def _audit_query(actor: str, action: str, since: str, until: str, q: str):
    from sqlalchemy import or_

    from app.db.models import AuditEvent

    query = select(AuditEvent)
    if actor:
        query = query.where(AuditEvent.actor == actor)
    if action:
        query = query.where(AuditEvent.action == action)
    if since:
        query = query.where(AuditEvent.at >= _day(since))
    if until:
        query = query.where(AuditEvent.at < _day(until) + timedelta(days=1))
    if q.strip():
        like = f"%{q.strip()}%"
        query = query.where(or_(AuditEvent.target.ilike(like), AuditEvent.detail.ilike(like), AuditEvent.ip.ilike(like),
                                AuditEvent.actor.ilike(like)))
    return query


def _day(value: str):
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        raise HTTPException(422, "תאריך בצורה YYYY-MM-DD") from None


def _audit_row(e) -> dict:
    from app.api.audit import ACTIONS

    return {"id": e.id, "at": e.at.isoformat() if e.at else None, "action": e.action, "label": ACTIONS.get(e.action, e.action),
            "actor": e.actor, "target": e.target, "detail": e.detail, "ip": e.ip, "device": e.device, "ok": e.ok}


@router.get("/audit")
def audit_log(actor: str = "", action: str = "", since: str = "", until: str = "", q: str = "",
              limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    """Newest first, with the filters; `actors` and `actions` fill the dashboard's lists."""
    from sqlalchemy import func

    from app.api.audit import ACTIONS
    from app.db.models import AuditEvent

    query = _audit_query(actor, action, since, until, q)
    with get_session() as s:
        total = s.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = s.scalars(query.order_by(AuditEvent.at.desc()).offset(offset).limit(limit)).all()
        actors = sorted(a for a in s.scalars(select(AuditEvent.actor).distinct()).all() if a)
        return {"total": total, "rows": [_audit_row(e) for e in rows], "actors": actors,
                "actions": [{"id": k, "label": v} for k, v in ACTIONS.items()]}


@router.get("/audit/export")
def audit_export(actor: str = "", action: str = "", since: str = "", until: str = "", q: str = ""):
    """The filtered log as CSV (UTF-8 with BOM, opens in Excel with Hebrew)."""
    import csv
    import io

    from fastapi.responses import Response

    from app.db.models import AuditEvent

    with get_session() as s:
        rows = [_audit_row(e) for e in s.scalars(_audit_query(actor, action, since, until, q)
                                                  .order_by(AuditEvent.at.desc()).limit(100_000)).all()]
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["זמן (UTC)", "פעולה", "קוד פעולה", "משתמש", "על מי / על מה", "פרטים", "כתובת IP", "מכשיר", "הצליח"])
    for r in rows:
        w.writerow([r["at"], r["label"], r["action"], r["actor"], r["target"], r["detail"], r["ip"], r["device"],
                    "כן" if r["ok"] else "לא"])
    name = f"audit-log-{datetime.now(timezone.utc):%Y-%m-%d}.csv"
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---------------------------------------------------------------- agents: profile and performance
class AgentProfileIn(BaseModel):
    name: str = ""  # the name visitors see in the chat (also the key of the agent's live chats and ratings)
    title: str | None = None
    avatar: str | None = None  # a data: URL (the dashboard shrinks the picture first); "" removes it, None keeps it
    user_id: str | None = None  # admins editing someone else's profile


MAX_AVATAR = 300_000  # characters of the data: URL (the dashboard sends about 20-40 KB)


def _profile_dict(p) -> dict:
    return {"id": p.id, "name": p.name, "title": p.title or "", "avatar": p.avatar, "user_id": p.user_id}


def _save_profile(s, user_id: str | None, name: str, title: str | None, avatar: str | None):
    """Creates or updates the profile of one account (or of a name, for the built-in admin sign-in). A profile
    made earlier under the same name without an account (before accounts were linked) is taken over."""
    import re as _re

    from app.db.models import AgentProfile

    name = (name or "").strip()[:128]
    if avatar and (len(avatar) > MAX_AVATAR or not _re.match(r"data:image/(png|jpeg|webp);base64,", avatar)):
        raise HTTPException(400, "התמונה גדולה מדי או בפורמט לא נתמך (PNG, JPG או WEBP)")
    p = s.scalars(select(AgentProfile).where(AgentProfile.user_id == user_id)).first() if user_id else None
    same_name = s.scalars(select(AgentProfile).where(AgentProfile.name == name)).first() if name else None
    if p is None:
        if same_name is not None and same_name.user_id not in (None, user_id):
            raise HTTPException(409, f"השם \"{name}\" כבר שייך לנציג/ה אחר/ת. בחרו שם אחר לצ'אט.")
        p = same_name
    elif same_name is not None and same_name.id != p.id:
        if same_name.user_id not in (None, user_id):
            raise HTTPException(409, f"השם \"{name}\" כבר שייך לנציג/ה אחר/ת. בחרו שם אחר לצ'אט.")
        if not p.avatar and same_name.avatar:  # keep the picture of the older profile
            p.avatar = same_name.avatar
        s.delete(same_name)
        s.flush()
    if p is None:
        if not name:
            raise HTTPException(400, "חסר שם")
        p = AgentProfile(name=name)
        s.add(p)
    if user_id:
        p.user_id = user_id
    if name:
        p.name = name
    if title is not None:
        p.title = title.strip()[:120] or None
    if avatar is not None:
        p.avatar = avatar or None
    s.commit()
    return p


@router.get("/agents/me")
def my_agent_profile(request: Request, name: str = ""):
    """The signed-in person's own picture and title (the built-in admin sign-in: by the chat name)."""
    from app.api.auth import current
    from app.db.models import AgentProfile

    who = current(request)
    with get_session() as s:
        if who.id:
            p = s.scalars(select(AgentProfile).where(AgentProfile.user_id == who.id)).first()
        else:
            p = s.scalars(select(AgentProfile).where(AgentProfile.name == name.strip())).first() if name.strip() else None
        return {"profile": _profile_dict(p) if p else None, "role": who.role, "default_name": who.name if who.id else ""}


@router.put("/agents/me")
def save_my_agent_profile(body: AgentProfileIn, request: Request):
    from app.api.auth import current

    who = current(request)
    with get_session() as s:
        p = _save_profile(s, who.id or None, body.name or (who.name if who.id else ""), body.title, body.avatar)
        return {"ok": True, "profile": _profile_dict(p)}


@router.put("/agents/profile")
def save_agent_profile(body: AgentProfileIn):
    """System admins: the picture and title of any account (by user_id) or chat name."""
    from app.db.models import User

    with get_session() as s:
        name = body.name
        if body.user_id:
            u = s.get(User, body.user_id)
            if u is None:
                raise HTTPException(404, "המשתמש לא נמצא")
            from app.db.models import AgentProfile

            have = s.scalars(select(AgentProfile).where(AgentProfile.user_id == u.id)).first()
            name = name or (have.name if have else "") or u.display_name or u.username
        p = _save_profile(s, body.user_id, name, body.title, body.avatar)
        return {"ok": True, "id": p.id, "profile": _profile_dict(p)}


@router.get("/agents")
def list_agents(site_id: str | None = None):
    """System admins only (see auth.ADMIN_ONLY): every person who answered live chats or has a profile, with
    how visitors rated them."""
    from app.db.models import AgentProfile, Message, User

    with get_session() as s:
        profiles = {p.name: p for p in s.scalars(select(AgentProfile))}
        users = {u.id: u for u in s.scalars(select(User))}
        handled_q = select(Message.author, func.count(func.distinct(Message.conversation_id))).join(
            Conversation, Conversation.id == Message.conversation_id).where(Message.author.is_not(None))
        from app.db.models import AgentRating

        # the stars visitors gave the person (asked when the person ended the chat), never the bot's stars
        rated_q = select(AgentRating.agent, func.avg(AgentRating.rating), func.count(AgentRating.id))
        if site_id:
            handled_q, rated_q = handled_q.where(Conversation.site_id == site_id), rated_q.where(AgentRating.site_id == site_id)
        handled = dict(s.execute(handled_q.group_by(Message.author)).all())
        rated = {n: (avg, cnt) for n, avg, cnt in s.execute(rated_q.group_by(AgentRating.agent)).all()}
        out = []
        for name in sorted(set(profiles) | set(handled) | set(rated)):
            p = profiles.get(name)
            u = users.get(p.user_id) if p and p.user_id else None
            avg, cnt = rated.get(name, (None, 0))
            out.append({"name": name, "title": p.title if p else "", "avatar": p.avatar if p and p.avatar else None,
                        "user": u.username if u else None, "role_name": None if u is None else
                        {"admin": "מנהל/ת מערכת", "manager": "מנהל/ת", "agent": "נציג/ה"}.get(u.role, u.role),
                        "conversations": int(handled.get(name, 0)), "ratings": int(cnt or 0),
                        "rating": round(float(avg), 2) if avg is not None else None})
        out.sort(key=lambda a: (-(a["conversations"]), a["name"]))
        return {"agents": out}


@router.get("/users/{user_id}/agent-profile")
def user_agent_profile(user_id: str):
    """System admins (the users screen): one account's picture and title."""
    from app.db.models import AgentProfile

    with get_session() as s:
        p = s.scalars(select(AgentProfile).where(AgentProfile.user_id == user_id)).first()
        return {"profile": _profile_dict(p) if p else None}


# ---------------------------------------------------------------- live chat (agent side)
@router.post("/agents/heartbeat")
def agent_heartbeat(body: AgentHeartbeat):
    from app.chat import live

    live.heartbeat(body.name, body.available)
    with get_session() as s:
        waiting = s.scalar(select(func.count()).select_from(Conversation).where(Conversation.live_state == "waiting"))
    return {"online": live.agents_online(), "waiting": waiting}


class ChangelogSeen(BaseModel):
    version: str = Field(max_length=32)


@router.get("/changelog")
def changelog_list(request: Request):
    """"What's new": the entries for the user's role, newest first, and which of them the pop-up shows. `seen`
    is null for the ADMIN_TOKEN sign-in (no account): the dashboard keeps it in the browser then."""
    from app import __version__, changelog
    from app.api.auth import current
    from app.db.models import User

    who = current(request)
    seen = None
    if who.id:
        with get_session() as s:
            u = s.get(User, who.id)
            seen = u.seen_changelog if u else None
    rows = changelog.for_role(who.role)
    return {"version": changelog.latest_version() or __version__, "core_version": __version__,
            "edition": changelog.edition(), "seen": seen,
            "account": bool(who.id), "entries": rows,
            "unseen": [e["version"] for e in changelog.newer_than(rows, seen)]}


@router.post("/changelog/seen")
def changelog_seen(body: ChangelogSeen, request: Request):
    """The user closed the pop-up (any way): it does not open again until a newer version."""
    from app import changelog
    from app.api.auth import current
    from app.db.models import User

    who = current(request)
    if not who.id:
        return {"ok": True, "stored": "browser"}
    with get_session() as s:
        u = s.get(User, who.id)
        if u is not None and changelog.version_key(body.version) > changelog.version_key(u.seen_changelog):
            u.seen_changelog = body.version
            s.commit()
    return {"ok": True, "stored": "account"}


@router.get("/live")
def live_conversations(request: Request, minutes: int = 60, view: str = "open", site: str = ""):
    """view=open: conversations active in the last `minutes` that are not closed, waiting / live first.
    view=closed: closed conversations, newest first. site=<bot id>: that bot only (the dashboard's open bot);
    empty: every bot the user may see."""
    from datetime import datetime, timedelta, timezone

    only = site  # ("site" is reused for each row's bot below)

    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    order = {"waiting": 0, "live": 1}
    with get_session() as s:
        if view == "closed":
            convs = s.scalars(select(Conversation).where(Conversation.closed_at.is_not(None), Conversation.internal.isnot(True))
                              .order_by(Conversation.closed_at.desc()).limit(300)).all()
        else:
            convs = s.scalars(select(Conversation).where(Conversation.closed_at.is_(None), Conversation.internal.isnot(True), (
                (Conversation.last_activity_at >= since) | Conversation.live_state.in_(("waiting", "live"))))).all()
        rows = []
        for c in convs:
            last = c.messages[-1] if c.messages else None
            first_q = next((m.text for m in c.messages if m.role == "user"), "")
            site = get_registry().get(c.site_id)
            rows.append({"id": c.id, "site_id": c.site_id, "site_name": site.name if site else c.site_id,
                         "state": c.live_state or "none", "agent": c.live_agent,
                         "requested_at": c.live_requested_at.isoformat() if c.live_requested_at else None,
                         "last_activity_at": c.last_activity_at.isoformat() if c.last_activity_at else None,
                         "first_question": first_q[:200], "last_message": (last.text[:200] if last else ""),
                         "last_role": last.role if last else "", "messages": len(c.messages),
                         "closed_at": c.closed_at.isoformat() if c.closed_at else None, "closed_by": c.closed_by})
    from app.api.auth import current

    who = current(request)
    rows = [r for r in rows if who.can_see(r.get("site_id")) and (not only or r.get("site_id") == only)]
    if view == "closed":
        return rows
    rows.sort(key=lambda r: r["last_activity_at"] or "", reverse=True)  # newest first...
    rows.sort(key=lambda r: order.get(r["state"], 2))                    # ...waiting, then live, then the rest
    return rows


@router.get("/live/waiting")
def live_waiting(request: Request):
    """Visitors waiting for a person, per bot (only bots the user may see): the dashboard shows the other
    bots' waiting visitors even when it lists one bot."""
    from app.api.auth import current

    who = current(request)
    with get_session() as s:
        site_ids = s.scalars(select(Conversation.site_id).where(
            Conversation.closed_at.is_(None), Conversation.internal.isnot(True),
            Conversation.live_state == "waiting")).all()
    counts: dict[str, int] = {}
    for sid in site_ids:
        if who.can_see(sid):
            counts[sid] = counts.get(sid, 0) + 1
    names = {sid: (get_registry().get(sid).name if get_registry().get(sid) else sid) for sid in counts}
    return {"waiting": counts, "names": names}


def _owned(s, request: Request, conversation_id: str) -> Conversation:
    """A conversation the signed-in user may see. Another bot's conversation answers exactly like a missing
    one (404): its id says nothing to someone without access to that bot."""
    from app.api.auth import current

    c = s.get(Conversation, conversation_id)
    if c is None or not current(request).can_see(c.site_id):
        raise HTTPException(404, "conversation not found")
    return c


@router.get("/live/{conversation_id}")
def live_conversation(conversation_id: str, request: Request, after: str = ""):
    from app.chat import live

    with get_session() as s:
        c = _owned(s, request, conversation_id)
        msgs = live.newer_than(c.messages, after)  # with an overlap: the dashboard drops repeats by id
        site = get_registry().get(c.site_id)
        return {"id": c.id, "site_id": c.site_id, "site_name": site.name if site else c.site_id,
                "state": c.live_state or "none", "agent": c.live_agent, "page_url": c.page_url,
                "closed_at": c.closed_at.isoformat() if c.closed_at else None, "closed_by": c.closed_by,
                "messages": [{**live.message_dict(m), "sources": m.sources or []} for m in msgs]}


def _live_conv(s, conversation_id: str, request: Request) -> Conversation:
    c = _owned(s, request, conversation_id)
    if c.closed_at is not None:
        raise HTTPException(409, "השיחה נסגרה. כשהגולש/ת יכתוב/תכתוב שוב, תיפתח שיחה חדשה")
    return c


@router.post("/live/{conversation_id}/join")
def live_join(conversation_id: str, body: LiveSend, request: Request):
    from app.chat import live

    with get_session() as s:
        c = _live_conv(s, conversation_id, request)
        if c.live_state == "live" and c.live_agent and c.live_agent != body.name:
            raise HTTPException(409, f"{c.live_agent} already handles this conversation")
        live.join(s, c, body.name)
        return {"ok": True, "state": c.live_state}


@router.post("/live/{conversation_id}/send")
def live_send(conversation_id: str, body: LiveSend, request: Request):
    from app.chat import live

    if not body.text.strip():
        raise HTTPException(422, "empty message")
    with get_session() as s:
        c = _live_conv(s, conversation_id, request)
        if c.live_state == "live" and c.live_agent and c.live_agent != body.name:
            raise HTTPException(409, f"{c.live_agent} already handles this conversation")
        if c.live_state == "ended":
            raise HTTPException(409, "השיחה הסתיימה. כדי לכתוב שוב לגולש/ת, לחצו 'הצטרפות לשיחה'")
        m = live.agent_message(s, c, body.name, body.text)
        return {"ok": True, "message": live.message_dict(m)}


@router.post("/live/{conversation_id}/release")
def live_release(conversation_id: str, request: Request):
    from app.chat import live

    with get_session() as s:
        c = _live_conv(s, conversation_id, request)
        live.end(s, c)
        return {"ok": True, "state": c.live_state}


@router.post("/live/{conversation_id}/close")
def live_close(conversation_id: str, body: LiveSend, request: Request):
    from app.chat import live

    with get_session() as s:
        c = _live_conv(s, conversation_id, request)
        live.close(s, c, "agent", agent=body.name)
        return {"ok": True, "closed_at": c.closed_at.isoformat()}


def _delete_conversations(s, convs) -> dict:
    from app.db.models import Ticket

    n = t = 0
    for c in convs:
        for ticket in s.scalars(select(Ticket).where(Ticket.conversation_id == c.id)).all():
            s.delete(ticket)
            t += 1
        s.delete(c)
        n += 1
    s.commit()
    return {"deleted": n, "tickets_deleted": t}


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, request: Request):
    """Deletes a conversation with its messages (and the tickets opened from it)."""
    with get_session() as s:
        c = _owned(s, request, conversation_id)
        return _delete_conversations(s, [c])


@router.delete("/conversations")
def delete_closed_conversations(request: Request, scope: str = "closed", site: str = ""):
    """The closed conversations of one bot (site=<bot id>, the dashboard's open bot), or with no site of every
    bot the user may see. Never another bot's conversations: they were deleted from every bot before."""
    from app.api.auth import current

    if scope != "closed":
        raise HTTPException(422, "only scope=closed is supported")
    who = current(request)
    if site and not who.can_see(site):
        raise HTTPException(403, "אין לך הרשאה לבוט הזה")
    with get_session() as s:
        q = select(Conversation).where(Conversation.closed_at.is_not(None))
        if site:
            q = q.where(Conversation.site_id == site)
        return _delete_conversations(s, [c for c in s.scalars(q).all() if who.can_see(c.site_id)])


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str, request: Request):
    with get_session() as s:
        c = _owned(s, request, conversation_id)
        return {"id": c.id, "site_id": c.site_id, "started_at": c.started_at, "language": c.language,
                "handoff_state": c.handoff_state, "csat": c.csat,
                "messages": [{"role": m.role, "kind": m.kind, "text": m.text, "sources": m.sources,
                              "relevance": m.relevance, "faithfulness": m.faithfulness} for m in c.messages]}
