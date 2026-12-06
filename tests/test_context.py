"""Contextual retrieval: a placing sentence per passage, used only for searching."""
import asyncio
import json

from sqlalchemy import select

from app.db.models import Chunk, Page
from app.db.session import get_session
from app.knowledge import enrich
from app.knowledge.embeddings import get_embedder
from app.knowledge.index import index_cache
from app.retrieval.retriever import Retriever


def test_parse_drops_invented_numbers():
    page = "הספרייה פתוחה בימים א-ה בין 8:00 ל-20:00"
    out = enrich.parse_contexts('{"1": "קטע מעמוד הספרייה על שעות הפתיחה", "2": "נפתחה בשנת 1999", "3": ""}', page)
    assert out == {1: "קטע מעמוד הספרייה על שעות הפתיחה"}


def test_context_makes_a_passage_findable(site, ingested):
    word = "קווזיפלקסיה"  # a word no page has: only the context sentence brings it

    class LLM:
        name = "fake"

        async def complete(self, system, user):
            n = user.count("\n[")
            return json.dumps({str(i): f"קטע מעמוד הספרייה בנושא {word}" for i in range(1, n + 2)}, ensure_ascii=False)

    with get_session() as s:
        page = s.scalars(select(Page).where(Page.url.like("%library.html"))).first()
        assert asyncio.run(enrich.contextualize_page(s, page, LLM(), get_embedder())) >= 1
        s.commit()
        page_id = page.id
    index_cache.invalidate("demo-college")
    with get_session() as s:
        with_ctx = Retriever(s).retrieve("demo-college", word, context=True, rerank=False)
        without = Retriever(s).retrieve("demo-college", word, context=False, rerank=False)
        assert with_ctx and with_ctx[0].chunk.page_id == page_id
        assert not without or without[0].chunk.page_id != page_id or without[0].sparse == 0
        # the answer text is still the site's own text, never the context sentence
        assert word not in with_ctx[0].chunk.text
        for c in s.scalars(select(Chunk).where(Chunk.page_id == page_id)).all():  # clean up for other tests
            c.context, c.ctx_embedding = None, None
        s.commit()
    index_cache.invalidate("demo-college")
