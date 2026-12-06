"""Big sites: endless addresses (calendars, page numbers, repeating paths) are skipped, every scan has a page limit
(the bot's setting), a scan can be stopped keeping what it read, and questions about who holds a role are searched
before a person is offered."""
import asyncio

import httpx
import pytest

from app.ingestion import checkpoint, crawler as crawler_mod, scheduler
from app.ingestion.crawler import Crawler, normalize_url, trap_reason, url_shape
from app.sites.registry import get_registry

HOST = "https://muni.example"


# ---------- addresses ----------

def test_endless_addresses_are_recognised():
    traps = {
        f"{HOST}/events/2026/12": "calendar", f"{HOST}/calendar/2026-12-05": "calendar",
        f"{HOST}/cal?month=12&year=2026": "calendar", f"{HOST}/events?date=2026-12-05": "calendar",
        f"{HOST}/news?page=73": "page number", f"{HOST}/blog/page/80/": "page number",
        f"{HOST}/a/b/a/b/c": "repeating path", f"{HOST}/x/x/x": "repeating path",
        f"{HOST}/" + "/".join("abcdefghijk"): "deep path", f"{HOST}/s?a=1&b=2&c=3&d=4&e=5": "many parameters",
        f"{HOST}/p?q=" + "x" * 300: "long address",
    }
    for url, why in traps.items():
        assert trap_reason(url) == why, url
    for url in (f"{HOST}/news/2025/03/new-park-opened", f"{HOST}/item?ItemID=12345", f"{HOST}/news?page=3",
                f"{HOST}/departments/education", f"{HOST}/about/"):
        assert trap_reason(url) is None, url


def test_one_address_per_page():
    assert normalize_url(f"{HOST}/a?b=2&a=1&PHPSESSID=x&e=&utm_source=f#top") == f"{HOST}/a?a=1&b=2"
    assert normalize_url(f"{HOST}/a?a=1&b=2") == normalize_url(f"{HOST}/a?b=2&a=1")
    assert url_shape(f"{HOST}/events/2026/12?view=month") == url_shape(f"{HOST}/events/2025/1?view=month")


def _site(max_pages=None):
    site = get_registry().get("demo-college").model_copy(deep=True)
    site.base_url = HOST + "/"
    site.crawl.start_urls, site.crawl.include_paths, site.crawl.exclude_paths = [], ["/"], []
    site.crawl.max_pages = max_pages
    return site


def _page(links):
    body = " ".join(f"מילה{i}" for i in range(200)) + "".join(f'<a href="{u}">x</a>' for u in links)
    return f"<html><body><main>{body}</main></body></html>"


def _client(pages, delay=0.0):
    async def handler(request):
        if delay:
            await asyncio.sleep(delay)
        path = request.url.path + (f"?{request.url.query.decode()}" if request.url.query else "")
        if request.url.path in ("/robots.txt",) or "sitemap" in request.url.path:
            return httpx.Response(404)
        return httpx.Response(200, html=pages.get(path, _page([])))
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _crawl(cr):
    async def run():
        return [d.url async for d in cr.crawl()]
    return asyncio.run(run())


def test_a_calendar_does_not_swallow_the_scan(monkeypatch):
    calendar = [f"/calendar?month={m}&year=2026" for m in range(1, 13)] + [f"/calendar?month={m}&year=2027" for m in range(1, 13)]
    days = [f"/events/2026/12/{d}" for d in range(1, 31)]
    pages = [f"/news?page={n}" for n in range(1, 120)]
    real = ["/about", "/departments/education", "/contact"]
    site = _site(max_pages=500)
    cr = Crawler(site, client=_client({"/": _page(calendar + days + pages + real)}))
    cr.settings = cr.settings.model_copy(update={"crawler_delay_seconds": 0})
    urls = _crawl(cr)
    assert all(f"{HOST}{u}" in urls for u in real)  # the real pages are read
    assert sum("/calendar" in u for u in urls) == crawler_mod.CALENDAR_PER_SHAPE  # a few months, not all of them
    assert sum("/events/" in u for u in urls) == crawler_mod.CALENDAR_PER_SHAPE
    assert sum("/news?page=" in u for u in urls) == crawler_mod.MAX_PAGE_NUMBER
    assert cr.stats.traps["calendar"] == 24 + 30 - 2 * crawler_mod.CALENDAR_PER_SHAPE
    assert cr.stats.traps["page number"] == 119 - crawler_mod.MAX_PAGE_NUMBER


def test_the_page_limit_ends_the_scan_and_keeps_what_was_read():
    site = _site(max_pages=None)
    cr = Crawler(site, client=_client({"/": _page([f"/p{i}" for i in range(40)])}))
    cr.settings = cr.settings.model_copy(update={"crawler_delay_seconds": 0})
    cr.set_page_limit(5)
    urls = _crawl(cr)
    assert len(urls) == 5 and cr.stats.page_cap and cr.stats.truncated  # unvisited pages are never removed
    assert Crawler(_site(None), client=_client({})).max_pages == cr.settings.crawler_max_pages == 1500
    big = Crawler(_site(None), client=_client({}))
    big.set_page_limit(10 ** 9)
    assert big.max_pages == big.settings.crawler_max_pages_limit


# ---------- the bot's setting and the scan's notes ----------

@pytest.fixture
def demo_settings(ingested):
    from app.db.session import get_session
    from app.sites.settings import get_bot_settings, save_bot_settings

    with get_session() as s:
        before = get_bot_settings(s, "demo-college").model_copy(deep=True)
    yield
    with get_session() as s:
        save_bot_settings(s, "demo-college", before)


def test_the_bots_page_limit_is_used_and_reported(demo_settings):
    from tests.conftest import mock_client

    from app.db.session import get_session
    from app.ingestion.pipeline import ingest_site
    from app.sites.settings import get_bot_settings, save_bot_settings

    with get_session() as s:
        cfg = get_bot_settings(s, "demo-college").model_copy(update={"max_pages": 2})
        save_bot_settings(s, "demo-college", cfg)
        run = asyncio.run(ingest_site(s, get_registry().get("demo-college"), client=mock_client()))
    assert run.status == "done" and run.pages_seen == 2 and run.pages_removed == 0
    assert "תקרה של 2 עמודים" in (run.error or "")


def test_saving_settings_keeps_what_the_form_did_not_send(demo_settings):
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.test_bot_features import ADMIN

    with TestClient(app) as c:
        url = "/api/v1/admin/sites/demo-college/settings"
        full = c.get(url, headers=ADMIN).json()
        assert full["default_max_pages"] == 1500 or full["default_max_pages"] > 0
        cfg = full["settings"]
        cfg["ai_enrich"] = False
        assert c.put(url, headers=ADMIN, json=cfg).status_code == 200
        assert c.put(url, headers=ADMIN, json={"max_pages": 800}).status_code == 200  # only one field sent
        saved = c.get(url, headers=ADMIN).json()["settings"]
        assert saved["max_pages"] == 800 and saved["ai_enrich"] is False  # the other field was not reset
        assert c.put(url, headers=ADMIN, json={"max_pages": 60000}).status_code == 422


# ---------- stopping a scan ----------

def test_a_stopped_scan_keeps_the_pages_it_read(ingested):
    from sqlalchemy import select

    from app.db.models import IngestionRun
    from app.db.session import get_session
    from app.ingestion.pipeline import ingest_site
    from tests.conftest import demo_handler

    async def slow(request):
        await asyncio.sleep(0.15)
        return demo_handler(request)

    site = get_registry().get("demo-college")

    async def go():
        session = get_session()
        try:
            task = asyncio.create_task(ingest_site(session, site, force=True,
                                                   client=httpx.AsyncClient(transport=httpx.MockTransport(slow),
                                                                            base_url="http://localhost:8000")))
            scheduler._running[site.id] = task
            await asyncio.sleep(1.5)
            stopped = await scheduler.finish_ingestion(site.id)
            return stopped, task
        finally:
            scheduler._running.pop(site.id, None)
            scheduler._stopping.discard(site.id)
            session.close()

    stopped, task = asyncio.run(go())
    assert stopped and task.cancelled()
    with get_session() as s:
        run = s.scalars(select(IngestionRun).where(IngestionRun.site_id == site.id).order_by(IngestionRun.started_at.desc())).first()
    assert run.status == "stopped" and "נשמרו" in run.error and run.pages_removed == 0
    assert checkpoint.load(site.id) is None  # it does not continue from there


def test_the_stop_button_answers_even_with_nothing_running(ingested):
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.test_bot_features import ADMIN

    with TestClient(app) as c:
        r = c.post("/api/v1/admin/sites/demo-college/stop", headers=ADMIN)
        assert r.status_code == 200 and r.json()["stopped"] is False
        assert c.post("/api/v1/admin/sites/no-such-bot/stop", headers=ADMIN).status_code == 404


# ---------- questions about who holds a role ----------

class FakeLLM:
    name = "fake"

    def __init__(self, intent):
        self.intent = intent

    async def complete(self, system, user):
        return f"INTENT: {self.intent}\nQUESTION: מי מנהל מחלקת מדעי המחשב?\nSEARCH: מנהל מחלקה מדעי המחשב"


@pytest.mark.parametrize("text", ["מי מנהל מחלקה מדעי מחשב", "מי מנהל אגף חינוך", "מי המנהלת של בית הספר?",
                                  "מנהל אגף חינוך", "מה הטלפון של מנהל האגף", "who is the head of the department",
                                  "מי אחראית על המלגות", "ראש המחלקה להנדסה", "מה המייל של רכזת הסטודנטים?"])
def test_a_question_about_a_role_is_searched_first(text):
    from app.chat.understand import understand

    u = asyncio.run(understand(FakeLLM("person"), text, site_name="מכללה", names="מכללה", lang="he", history=[]))
    assert u.intent == "site" and u.searches  # searched; a person is offered only if the site has no answer


@pytest.mark.parametrize("text", ["אני רוצה לדבר עם מנהל המחלקה", "תחבר אותי לנציג", "נציג בבקשה",
                                  "שמישהו יחזור אליי", "אני רוצה להשאיר פנייה", "I want to talk to a manager",
                                  # wordings only the understanding step catches: they stay with a person
                                  "אפשר שמישהו מהמשרד יסתכל על המקרה שלי?", "אפשר לקבל טיפול אישי בפנייה שלי?"])
def test_asking_for_a_person_still_reaches_one(text):
    from app.chat.understand import understand

    u = asyncio.run(understand(FakeLLM("person"), text, site_name="מכללה", names="מכללה", lang="he", history=[]))
    assert u.intent == "person"


def test_the_chat_answers_a_role_question_instead_of_passing_it_on(ingested):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        out = c.post("/api/v1/chat", headers={"Origin": "http://localhost:8000"},
                     json={"site_key": "pk_demo_college", "message": "מי מנהל הספרייה"}).json()
    assert out["handoff_form"] is None and out["handoff_choice"] is None
    assert out["messages"][-1]["kind"] != "handoff"
