"""Knowledge added by hand in the dashboard (question + answer pairs).

Used for information that is not on the public website, or to fill a "knowledge gap" found in
the unanswered questions. Each entry is stored as a page of type "faq" with one passage, so the
bot retrieves and cites it like any other content. Scans never delete these entries, and a
"reset scan" keeps them; deleting the whole site removes them.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db.models import Chunk, Page, new_id
from app.ingestion.chunker import embedding_text
from app.knowledge.embeddings import Embedder, get_embedder
from app.knowledge.index import index_cache
from app.nlp.text import detect_language
from app.sites.schemas import SiteConfig

FAQ = "faq"
TITLE = {"he": "שאלות ותשובות", "en": "Questions and answers"}


def _text(question: str, answer: str, lang: str) -> str:
    q, a = ("שאלה", "תשובה") if lang == "he" else ("Question", "Answer")
    return f"{q}: {question}\n{a}: {answer}"


def list_faq(session: Session, site_id: str) -> list[dict]:
    rows = session.scalars(select(Page).where(Page.site_id == site_id, Page.content_type == FAQ,
                                              ~Page.url.like("%#profile-%"))  # the AI's card is listed on its own
                           .order_by(Page.fetched_at.desc())).all()
    out = []
    for p in rows:
        chunk = p.chunks[0] if p.chunks else None
        q, _, a = (chunk.text if chunk else "").partition("\n")
        out.append({"id": p.id, "question": q.split(":", 1)[-1].strip(), "answer": a.split(":", 1)[-1].strip(),
                    "created_at": p.fetched_at.isoformat() if p.fetched_at else None})
    return out


def add_faq(session: Session, site: SiteConfig, question: str, answer: str,
            embedder: Embedder | None = None) -> Page:
    embedder = embedder or get_embedder()
    question, answer = question.strip(), answer.strip()
    lang = detect_language(question + " " + answer, site.default_language)
    title = TITLE.get(lang, TITLE["en"])
    text = _text(question, answer, lang)
    page_id = new_id()
    # A unique, clickable address: the site's home page (FAQ entries have no page of their own).
    page = Page(id=page_id, site_id=site.id, url=f"{site.base_url.rstrip('/')}/#faq-{page_id[:8]}", title=title,
                content_type=FAQ, content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                fetched_at=datetime.now(timezone.utc))
    session.add(page)
    session.flush()
    vec = embedder.embed_documents([embedding_text(title, question, text)])[0]
    session.add(Chunk(site_id=site.id, page_id=page.id, position=0, text=text, heading=question[:500],
                      url=page.url, page_title=title, topic="faq", language=lang,
                      embedding=np.asarray(vec, dtype=np.float32).tobytes(), embedding_model=embedder.name))
    session.commit()
    index_cache.invalidate(site.id)
    return page


def delete_faq(session: Session, site_id: str, page_id: str) -> bool:
    page = session.get(Page, page_id)
    if page is None or page.site_id != site_id or page.content_type != FAQ:
        return False
    session.execute(delete(Chunk).where(Chunk.page_id == page.id))
    session.delete(page)
    session.commit()
    index_cache.invalidate(site_id)
    return True


def refresh_faq_embeddings(session: Session, site_id: str, embedder: Embedder) -> int:
    """After switching the embedding model, re-embed the knowledge base (hand-written answers and
    uploaded files; a scan only re-embeds crawled pages). Returns how many passages were updated."""
    chunks = session.scalars(select(Chunk).join(Page, Chunk.page_id == Page.id).where(
        Page.site_id == site_id, Page.content_type.in_((FAQ, "upload")), Chunk.embedding_model != embedder.name)).all()
    if not chunks:
        return 0
    vecs = embedder.embed_documents([embedding_text(c.page_title, c.heading, c.text) for c in chunks])
    for c, v in zip(chunks, vecs):
        c.embedding = np.asarray(v, dtype=np.float32).tobytes()
        c.embedding_model = embedder.name
    session.commit()
    index_cache.invalidate(site_id)
    return len(chunks)
