"""A paused (or cut) scan continues from the same place: pages already read are not read again."""
import asyncio

from app.db.session import get_session
from app.ingestion import checkpoint, scheduler
from app.ingestion.crawler import Crawler
from app.ingestion.pipeline import ingest_site
from tests.conftest import mock_client


def test_pause_and_continue_from_the_same_place(site, ingested, monkeypatch):
    real_crawl = Crawler.crawl
    calls = {"n": 0}

    async def stop_after_three(self):
        async for doc in real_crawl(self):
            calls["n"] += 1
            if calls["n"] > 3:
                raise asyncio.CancelledError()  # the "pause" button, after 3 pages
            yield doc

    monkeypatch.setattr(Crawler, "crawl", stop_after_three)
    scheduler._pausing.add(site.id)
    try:
        with get_session() as s:
            try:
                asyncio.run(ingest_site(s, site, client=mock_client(), force=True))
            except asyncio.CancelledError:
                pass
    finally:
        scheduler._pausing.discard(site.id)
    place = checkpoint.info(site.id)
    assert place and place["paused"] and place["pages_done"] == 3 and place["pages_waiting"] > 0

    monkeypatch.setattr(Crawler, "crawl", real_crawl)
    read = []
    real_get = Crawler._get

    async def counting_get(self, client, url, **kw):
        read.append(url)
        return await real_get(self, client, url, **kw)

    monkeypatch.setattr(Crawler, "_get", counting_get)
    with get_session() as s:
        run = asyncio.run(ingest_site(s, site, client=mock_client(), resume=True))
    assert run.status == "done", run.error
    assert run.pages_seen + 3 >= ingested.pages_seen  # the rest of the site, not from the start
    assert run.pages_seen < ingested.pages_seen
    assert run.pages_removed == 0  # pages read before the pause are not "gone"
    assert checkpoint.load(site.id) is None  # finished: nothing left to continue


def test_new_scan_drops_an_old_place(site, ingested):
    checkpoint.save(site.id, {"crawlers": {"0": {"queue": ["x"], "fetched": 2}}, "paused": True})
    with get_session() as s:
        run = asyncio.run(ingest_site(s, site, client=mock_client(), quick=True))
    assert run.status == "done" and checkpoint.load(site.id) is None
