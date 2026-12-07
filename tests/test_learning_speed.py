"""Learning a big site without waiting a day (seen on Gan Yavne: 1,810 pages, about 20 hours): the pages visitors
ask about first, several pages at a time with an AI service, a cap on the context calls of very long pages, the
admin's "do not learn" paths with suggested archive areas, and a time estimate from the recent pace."""
import asyncio
import time

import pytest
from sqlalchemy import delete, select, update

from app import activity
from app.config import get_settings
from app.db.models import Chunk, Page
from app.db.session import get_session
from app.knowledge import enrich
from app.knowledge.embeddings import get_embedder
from app.sites.settings import BotSettings, save_bot_settings

H = "https://www.ganyavne.muni.il"


# ---------- the order ----------

def test_the_pages_visitors_ask_about_come_first():
    rows = [
        ("prot", f"{H}/gd_meliya_prot/%D7%A4%D7%A8%D7%95%D7%98%D7%95%D7%A7%D7%95%D7%9C-12/", 8, None),
        ("long", f"{H}/plans/master/", 60, None),
        ("deep", f"{H}/services/education/kindergartens/registration/", 6, None),
        ("old", f"{H}/contact/", 5, "2024-01-10"),
        ("new", f"{H}/arnona/", 5, "2026-11-30"),
        ("archive", f"{H}/archive/news-2019/", 4, None),
    ]
    assert [r[0] for r in enrich.learning_order(rows)] == ["new", "old", "deep", "long", "archive", "prot"]


# ---------- how many at a time ----------

@pytest.mark.parametrize("provider, base, setting, expected", [
    ("openai", "http://localhost:11434/v1", 0, 1),  # a model on this computer: one at a time
    ("openai", "http://127.0.0.1:11434/v1", 0, 1),
    ("openai", "https://generativelanguage.googleapis.com/v1beta/openai", 0, 4),  # an AI service
    ("anthropic", "", 0, 4),
    ("openai", "http://localhost:11434/v1", 2, 2),  # LEARNING_CONCURRENCY decides when set
    ("openai", "https://api.example.com/v1", 99, 16),
])
def test_how_many_pages_at_a_time(monkeypatch, provider, base, setting, expected):
    st = get_settings()
    monkeypatch.setattr(st, "llm_provider", provider)
    monkeypatch.setattr(st, "openai_base_url", base)
    monkeypatch.setattr(st, "learning_concurrency", setting)
    assert enrich.concurrency() == expected


def test_the_time_left_follows_the_recent_pace():
    start = 1000.0
    slow_then_fast = [start + i * 60 for i in range(10)] + [start + 540 + i * 5 for i in range(1, 21)]
    assert enrich.time_left(slow_then_fast, 100) == 500  # 5 seconds a page now, not the average since the start
    assert enrich.time_left(slow_then_fast[:2], 100) is None  # no pace yet
    assert enrich.time_left(slow_then_fast, 0) == 0


# ---------- very long pages ----------

class Recorder:
    """A model that answers every call after a short wait, and counts how many calls run at the same time."""
    name = "fake"

    def __init__(self, delay=0.05):
        self.delay, self.calls, self.now, self.most = delay, [], 0, 0

    async def complete(self, system, user):
        self.calls.append("ctx" if system is enrich.CTX_SYSTEM else "questions")
        self.now += 1
        self.most = max(self.most, self.now)
        await asyncio.sleep(self.delay)
        self.now -= 1
        if system is enrich.CTX_SYSTEM:
            return "\n".join(f"[{i}] קטע מתוך הפרוטוקול של ישיבת המועצה" for i in range(1, user.count("\n[") + 2))
        return "SUMMARY: שעות הפתיחה\nQ: מה שעות הפתיחה של הספרייה?"


@pytest.fixture
def quiet(monkeypatch):
    async def go(status=None):
        return None

    monkeypatch.setattr(activity, "wait_for_turn", go)


def test_a_very_long_page_gets_two_context_calls_at_most(site, ingested, quiet):
    with get_session() as s:
        page = Page(site_id=site.id, url=f"{H}/gd_meliya_prot/1/", title="פרוטוקול", content_type="html")
        s.add(page)
        s.flush()
        s.add_all([Chunk(site_id=site.id, page_id=page.id, position=i, text=f"סעיף {i} בפרוטוקול הישיבה", url=page.url)
                   for i in range(60)])
        s.commit()
        llm = Recorder(delay=0)
        done = asyncio.run(enrich.contextualize_page(s, page, llm, get_embedder()))
        s.commit()
        assert llm.calls == ["ctx", "ctx"] and done == enrich.CTX_MAX_PER_PAGE
        contexts = [c.context for c in sorted(page.chunks, key=lambda c: c.position)]
        assert all(contexts[:24]) and contexts[24:] == [""] * 36  # tried: searched as written, never asked again
        assert asyncio.run(enrich.contextualize_page(s, page, llm, get_embedder())) == 0 and len(llm.calls) == 2
        s.delete(page)
        s.commit()


# ---------- the admin's "do not learn" paths ----------

@pytest.fixture
def archive(site, ingested):
    """Six protocol pages and a few long plan pages on the demo bot, removed afterwards."""
    ids = []
    with get_session() as s:
        for i in range(6):
            p = Page(site_id=site.id, url=f"{H}/gd_meliya_prot/{i}/", title=f"פרוטוקול {i}", content_type="html")
            s.add(p)
            s.flush()
            s.add(Chunk(site_id=site.id, page_id=p.id, position=0, text="פרוטוקול ישיבת מליאה", url=p.url))
            ids.append(p.id)
        for i in range(5):
            p = Page(site_id=site.id, url=f"{H}/plans/{i}/", title=f"תוכנית {i}", content_type="html")
            s.add(p)
            s.flush()
            s.add_all([Chunk(site_id=site.id, page_id=p.id, position=j, text=f"סעיף {j}", url=p.url) for j in range(30)])
            ids.append(p.id)
        s.commit()
    yield ids
    with get_session() as s:
        s.execute(delete(Chunk).where(Chunk.page_id.in_(ids)))
        s.execute(delete(Page).where(Page.id.in_(ids)))
        save_bot_settings(s, site.id, BotSettings())
        s.commit()


def test_archive_areas_are_suggested_not_skipped(site, archive):
    with get_session() as s:
        suggested = {a["path"]: a for a in enrich.suggested_excludes(s, site.id)}
        assert suggested["/gd_meliya_prot/"]["why"] == "archive" and suggested["/gd_meliya_prot/"]["pages"] == 6
        assert suggested["/plans/"]["why"] == "long" and suggested["/plans/"]["pages"] == 5
        todo = enrich.pages_to_do(s, site.id)
        assert set(archive) <= set(todo)  # nothing skipped without the admin's click
        assert todo.index(archive[0]) > todo.index(archive[-1])  # protocols are learned after the long plans


def test_paths_the_admin_excludes_are_not_learned(site, archive):
    with get_session() as s:
        save_bot_settings(s, site.id, BotSettings(learn_exclude=["/gd_meliya_prot/"]))
        s.commit()
        todo = enrich.pages_to_do(s, site.id)
        assert not set(archive[:6]) & set(todo) and set(archive[6:]) <= set(todo)
        assert enrich.excluded_count(s, site.id) == 6
        assert "/gd_meliya_prot/" not in {a["path"] for a in enrich.suggested_excludes(s, site.id)}


def test_the_whole_site_cannot_be_excluded():
    with pytest.raises(ValueError):
        BotSettings(learn_exclude=["/"])


# ---------- several pages at a time ----------

def test_pages_are_learned_several_at_a_time(site, ingested, quiet, monkeypatch):
    from app.knowledge import profile
    from app.quality import checks

    async def no_card(*a, **kw):
        return {"entries": 0}

    async def no_report(*a, **kw):
        return None

    monkeypatch.setattr(profile, "build", no_card)
    monkeypatch.setattr(enrich, "_report", no_report)
    monkeypatch.setattr(checks, "start", lambda *a, **kw: None)
    monkeypatch.setattr(get_settings(), "learning_concurrency", 3)
    llm = Recorder()
    monkeypatch.setattr(enrich, "get_llm", lambda: llm)
    seen_eta = []
    real_time_left = enrich.time_left

    def watch(finished, left):
        value = real_time_left(finished, left)
        seen_eta.append(value)
        return value

    monkeypatch.setattr(enrich, "time_left", watch)
    try:
        t0 = time.perf_counter()
        st = asyncio.run(enrich.run(site.id))
        took = time.perf_counter() - t0
        assert st["state"] == "done", st
        assert st["done"] == st["total"] > 3 and st["workers"] == 3
        assert llm.most == 3  # three pages at once, never more
        assert took < 0.05 * len(llm.calls)  # faster than one after another
        assert any(v is not None for v in seen_eta) and "eta" not in st  # estimated while running, cleared at the end
    finally:
        with get_session() as s:  # the demo bot as the other tests know it
            s.execute(delete(Chunk).where(Chunk.site_id == site.id, Chunk.origin == "ai"))
            s.execute(update(Chunk).where(Chunk.site_id == site.id).values(context=None, ctx_embedding=None))
            s.execute(update(Page).where(Page.site_id == site.id).values(ai_skipped_hash=None))
            s.commit()
        from app.knowledge.index import index_cache

        index_cache.invalidate(site.id)
        enrich.STATUS.pop(site.id, None)
