"""Seeing what a long scan does: a progress line with the limit and the skipped addresses, the address shapes that
fill the queue (a chain of pages), a scheduler that stays quiet while a scan runs and never waits for one, and
paths the dashboard excludes from scanning."""
import asyncio
import logging
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.db.models import Chunk, Page
from app.db.session import get_session
from app.ingestion import crawler as crawler_mod, scheduler
from app.ingestion.crawler import Crawler, clean_exclude, path_under, progress_line, queue_shapes
from app.main import app
from app.sites.registry import get_registry
from tests.test_bot_features import ADMIN
from tests.test_scan_limits import HOST, _client, _crawl, _page, _site


# ---------- progress and the queue ----------

def test_the_progress_line_says_how_far_and_what_was_skipped():
    assert progress_line(200, 1500, 2134, 57) == "crawled 200 of 1500 pages, 2134 waiting, 57 skipped as endless lists"


def test_the_queue_shows_which_kind_of_address_fills_it():
    urls = [f"{HOST}/events/item-{i}/" for i in range(40)] + [f"{HOST}/news?id={i}" for i in range(7)] + [f"{HOST}/about"]
    assert queue_shapes(urls) == [("/events/…", 40), ("/news?id", 7), ("/about", 1)]
    assert queue_shapes(urls, top=1) == [("/events/…", 40)]
    # Hebrew addresses are shown in Hebrew, and pages of one area are counted together
    heb = [f"{HOST}/gd_meliya_prot/%D7%A4%D7%A8%D7%95%D7%98%D7%95%D7%A7%D7%95%D7%9C-{i}/" for i in range(3)]
    assert queue_shapes(heb) == [("/gd_meliya_prot/…", 3)]
    assert crawler_mod.queue_area(f"{HOST}/%D7%90%D7%95%D7%93%D7%95%D7%AA") == "/אודות"


def test_a_chain_of_pages_shows_in_the_log(caplog):
    """Every event page links to the next one: the queue stays the same size, and the log names the chain."""
    pages = {"/": _page([f"/events/item-{i}/" for i in range(1, 30)] + ["/about"])}
    for i in range(1, 400):
        pages[f"/events/item-{i}/"] = _page([f"/events/item-{i + 29}/"])
    cr = Crawler(_site(max_pages=150), client=_client(pages))
    cr.settings = cr.settings.model_copy(update={"crawler_delay_seconds": 0})
    with caplog.at_level(logging.INFO, logger=crawler_mod.__name__):
        _crawl(cr)
    lines = [r.getMessage() for r in caplog.records]
    progress = [x for x in lines if "of 150 pages" in x]
    assert progress and all("waiting" in x and "skipped as endless lists" in x for x in progress)
    assert any("most waiting: /events/…" in x for x in lines)


# ---------- the scheduler ----------

@pytest.fixture
def due(monkeypatch):
    """Every bot is due for a scan; run_ingestion is replaced by a scan that never ends by itself."""
    started = []

    async def fake_scan(site_id, *a, **kw):
        started.append(site_id)
        scheduler._running[site_id] = asyncio.current_task()
        try:
            await asyncio.sleep(3600)
        finally:
            scheduler._running.pop(site_id, None)

    monkeypatch.setattr(scheduler, "run_ingestion", fake_scan)
    monkeypatch.setattr(scheduler, "_last_run", lambda *a, **kw: None)
    monkeypatch.setattr(scheduler, "_knowledge_base_only", lambda site_id: False)
    yield started
    for t in list(scheduler._scheduled.values()):
        t.cancel()
    scheduler._scheduled.clear()


def test_the_scheduler_starts_scans_without_waiting_for_them(due, caplog):
    async def look():
        with caplog.at_level(logging.INFO, logger=scheduler.__name__):
            first = scheduler.refresh_once(datetime.now(timezone.utc))  # returns at once, the scans run on
            await asyncio.sleep(0.05)
            second = scheduler.refresh_once(datetime.now(timezone.utc))  # 10 minutes later: still running
        for t in list(scheduler._scheduled.values()):
            t.cancel()
        await asyncio.sleep(0)
        return first, second

    bots = [s.id for s in get_registry().all() if s.crawl.refresh_interval_hours > 0]
    first, second = asyncio.run(asyncio.wait_for(look(), timeout=5))
    assert first == bots and set(due) == set(bots)
    assert second == []  # nothing started twice
    lines = [r.getMessage() for r in caplog.records if "scheduled crawl" in r.getMessage()]
    assert len(lines) == len(bots)  # written once per real start, not on every look


def test_a_scan_started_from_the_dashboard_is_left_alone(due, caplog):
    site_id = get_registry().all()[0].id

    async def look():
        scheduler._running[site_id] = None  # running (started by a button, not by this loop)
        try:
            with caplog.at_level(logging.INFO, logger=scheduler.__name__):
                return scheduler.refresh_once(datetime.now(timezone.utc))
        finally:
            scheduler._running.pop(site_id, None)
            for t in list(scheduler._scheduled.values()):
                t.cancel()
            await asyncio.sleep(0)

    started = asyncio.run(look())
    assert site_id not in started
    assert not any(site_id in r.getMessage() for r in caplog.records if "scheduled crawl" in r.getMessage())


# ---------- paths not to scan ----------

def test_excluded_paths_are_cleaned():
    assert clean_exclude(["events", " /archive/ ", "https://x.co.il/news/old/", "", "events"]) == \
        ["/events", "/archive/", "/news/old/"]
    with pytest.raises(ValueError):
        clean_exclude(["/"])
    assert path_under("/%D7%90%D7%99%D7%A8%D7%95%D7%A2%D7%99%D7%9D/2026", "/אירועים/")  # any encoding
    assert path_under("/%d7%90%d7%99%d7%a8%d7%95%d7%a2%d7%99%d7%9d/", "/אירועים/")
    assert not path_under("/about", "/events")


def test_the_crawler_skips_excluded_paths():
    site = _site(max_pages=100)
    site.crawl.exclude_paths = ["/events/", "/אירועים"]
    cr = Crawler(site, client=_client({"/": _page(["/events/1", "/about", "/%D7%90%D7%99%D7%A8%D7%95%D7%A2%D7%99%D7%9D/x"])}))
    cr.settings = cr.settings.model_copy(update={"crawler_delay_seconds": 0})
    urls = _crawl(cr)
    assert f"{HOST}/about" in urls and not any("/events/" in u or "%D7%90" in u for u in urls)


@pytest.fixture
def client(ingested, tmp_path, monkeypatch):
    reg = get_registry()
    before = reg.get("demo-college").model_copy(deep=True)
    monkeypatch.setattr(reg, "sites_dir", tmp_path)  # the repository's demo file is not rewritten
    with TestClient(app) as c:
        yield c
    reg.add(before, persist=False)


def test_the_dashboard_excludes_paths_and_removes_what_was_read_there(client):
    site = get_registry().get("demo-college")
    with get_session() as s:
        from urllib.parse import urlparse

        root = urlparse(site.base_url)
        page = Page(site_id=site.id, url=f"{root.scheme}://{root.netloc}/events/open-day")
        s.add(page)
        s.flush()
        s.add(Chunk(site_id=site.id, page_id=page.id, text="יום פתוח", url=page.url))
        s.commit()
    r = client.put("/api/v1/admin/sites/demo-college/sources", headers=ADMIN, json={"exclude": ["/events/", "archive"]})
    assert r.status_code == 200, r.text
    assert r.json()["exclude"] == ["/events/", "/archive"] and r.json()["pages_removed"] == 1
    saved = get_registry().get("demo-college")
    assert "/events/" in saved.crawl.exclude_paths
    assert saved.crawl.extra_urls == site.crawl.extra_urls  # not sent: not changed
    with get_session() as s:
        assert s.get(Page, page.id) is None
    got = client.get("/api/v1/admin/sites/demo-college/sources", headers=ADMIN).json()
    assert got["exclude"] == ["/events/", "/archive"]
    assert client.put("/api/v1/admin/sites/demo-college/sources", headers=ADMIN, json={"exclude": ["/"]}).status_code == 422


# ---------- Cloudflare's hidden links ----------

def test_cloudflare_hidden_links_are_never_followed():
    """Seen on Gan Yavne: every page had a hidden /cdn-cgi/content?id=... link (only bots see it). Following them
    marks the crawler as a bot and leads to generated nonsense; they also kept the queue from ever shrinking."""
    links = [f"/cdn-cgi/content?id=x{i}" for i in range(20)] + ["/cdn-cgi/l/email-protection", "/about"]
    cr = Crawler(_site(max_pages=100), client=_client({"/": _page(links)}))
    cr.settings = cr.settings.model_copy(update={"crawler_delay_seconds": 0})
    urls = _crawl(cr)
    assert f"{HOST}/about" in urls and not any("/cdn-cgi/" in u for u in urls)
    assert cr.stats.traps["cloudflare"] == 21


def test_cloudflare_pages_read_before_are_removed(ingested):
    from app.ingestion.pipeline import ingest_site
    from tests.conftest import mock_client

    site = get_registry().get("demo-college")
    root = site.base_url.split("/demo/")[0]
    with get_session() as s:
        junk = Page(site_id=site.id, url=f"{root}/cdn-cgi/content?id=nonsense")
        s.add(junk)
        s.commit()
        junk_id = junk.id

    async def scan():
        with get_session() as s:
            await ingest_site(s, site, client=mock_client())

    asyncio.run(scan())
    with get_session() as s:
        assert s.get(Page, junk_id) is None
