"""Pages a site refuses (HTTP 403/429/503): browser headers, the browser kept ready, and one last try."""
import asyncio

import httpx

from app.ingestion import crawler as crawler_mod
from app.ingestion.browser import RenderedPage
from app.ingestion.crawler import Crawler
from app.ingestion.identity import CHROME_UA, browser_headers, browser_user_agent
from app.sites.registry import get_registry

HOST = "https://example.test"
TEXT = " ".join(f"מילה{i}" for i in range(300))


def page(links=()):
    a = "".join(f'<a href="{u}">{u}</a>' for u in links)
    return f"<html><body><main>{TEXT}{a}</main></body></html>"


class FakeBrowser:
    kind = "browser"

    def __init__(self, status=200):
        self.status, self.read_urls = status, []

    async def read(self, url):
        self.read_urls.append(url)
        html = f"<html><body><main>דף מהדפדפן {TEXT}</main></body></html>"
        return RenderedPage(url=url, status=self.status, html=html, visible_text="דף מהדפדפן", links=[])


def make(handler, robots=None, monkeypatch=None):
    site = get_registry().get("demo-college").model_copy(deep=True)
    site.base_url = HOST + "/"
    site.crawl.start_urls = []
    site.crawl.include_paths, site.crawl.exclude_paths = ["/"], []
    site.crawl.max_pages = 20
    site.crawl.user_agent = None
    seen_headers = []

    def wrapped(request):
        seen_headers.append(dict(request.headers))
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(200, text=robots) if robots else httpx.Response(404)
        if path.endswith("sitemap.xml") or path.endswith("sitemap-index.xml") or "sitemap" in path:
            return httpx.Response(404)
        return handler(request)

    cr = Crawler(site, client=httpx.AsyncClient(transport=httpx.MockTransport(wrapped)))
    cr.settings = cr.settings.model_copy(update={"crawler_delay_seconds": 0})
    if monkeypatch is not None:
        monkeypatch.setattr(crawler_mod, "RETRY_PAUSE_SECONDS", 0)
    return cr, seen_headers


def crawl(cr):
    async def run():
        return [d async for d in cr.crawl()]

    return {d.url: d for d in asyncio.run(run())}


def test_browser_user_agent_keeps_the_bot_name():
    ua = browser_user_agent("SmartWebsiteChatBot/0.1")
    assert ua.startswith("Mozilla/5.0") and "Chrome/" in ua and ua.endswith("SmartWebsiteChatBot/0.1")
    assert browser_user_agent("Mozilla/5.0 custom") == "Mozilla/5.0 custom"  # set by hand: sent as is
    assert browser_user_agent("") == CHROME_UA
    h = browser_headers("bot/1", "he", referer=HOST + "/")
    assert h["Accept-Language"] == "he-IL,he;q=0.9,en;q=0.8" and "text/html" in h["Accept"]
    assert h["Referer"] == HOST + "/"


def test_requests_look_like_a_browser_and_robots_uses_the_bot_name(monkeypatch):
    def handler(request):
        if request.url.path == "/":
            return httpx.Response(200, html=page(["/open", "/secret"]))
        return httpx.Response(200, html=page())

    robots = "User-agent: SmartWebsiteChatBot\nDisallow: /secret\n"
    cr, headers = make(handler, robots=robots, monkeypatch=monkeypatch)
    docs = crawl(cr)
    assert HOST + "/open" in docs and HOST + "/secret" not in docs  # robots.txt rules for the bot still apply
    h = headers[-1]
    assert h["user-agent"].startswith("Mozilla/5.0") and "SmartWebsiteChatBot" in h["user-agent"]
    assert h["accept-language"].startswith("he-IL") and "text/html" in h["accept"]
    assert h["referer"] == HOST + "/"


def test_refused_page_is_read_in_the_browser_during_a_fast_scan(monkeypatch):
    def handler(request):
        if request.url.path == "/":
            return httpx.Response(200, html=page(["/staff"]))
        return httpx.Response(403, text="blocked")

    cr, _ = make(handler, monkeypatch=monkeypatch)
    cr.page_reader = FakeBrowser()
    docs = crawl(cr)
    staff = docs[HOST + "/staff"]
    assert staff.read_mode == "browser" and "דף מהדפדפן" in staff.text
    assert cr.page_reader.read_urls == [HOST + "/staff"]  # the readable start page was not sent to it
    assert cr.stats.via_browser == 1 and cr.stats.blocked == 0 and not cr.stats.failed
    assert cr.stats.retried == 0  # nothing left for the last try


def test_browser_is_not_tried_forever_when_it_is_refused_too(monkeypatch):
    links = [f"/p{i}" for i in range(10)]

    def handler(request):
        if request.url.path == "/":
            return httpx.Response(200, html=page(links))
        return httpx.Response(403, text="blocked")

    monkeypatch.setattr(crawler_mod, "BLOCKED_STOP", 100)
    cr, _ = make(handler, monkeypatch=monkeypatch)
    cr.page_reader = FakeBrowser(status=403)
    crawl(cr)
    assert len(cr.page_reader.read_urls) == crawler_mod.BLOCKED_BROWSER_TRIES
    assert cr.stats.via_browser == 0 and len(cr.stats.failed) == 10  # kept, never removed


def test_failed_pages_get_one_more_try_at_the_end(monkeypatch):
    calls = {}

    def handler(request):
        path = request.url.path
        calls[path] = calls.get(path, 0) + 1
        if path == "/":
            return httpx.Response(200, html=page(["/flaky", "/busy", "/gone", "/always"]))
        if path in ("/flaky", "/busy") and calls[path] == 1:  # refused or overloaded the first time only
            return httpx.Response(403 if path == "/flaky" else 503)
        if path == "/gone":
            return httpx.Response(404)
        if path == "/always":
            return httpx.Response(403)
        return httpx.Response(200, html=page())

    cr, _ = make(handler, monkeypatch=monkeypatch)
    docs = crawl(cr)
    assert HOST + "/flaky" in docs and HOST + "/busy" in docs
    assert calls["/gone"] == 1  # "not found" is not tried again
    assert calls["/always"] == 2  # exactly one more try, no endless loop
    assert cr.stats.retried == 3 and cr.stats.recovered == 2
    assert cr.stats.failed == {HOST + "/always"}  # still refused: kept as it is


def test_no_last_try_after_the_site_blocked_the_scan(monkeypatch):
    links = [f"/p{i}" for i in range(6)]
    calls = {"n": 0}

    def handler(request):
        if request.url.path == "/":
            return httpx.Response(200, html=page(links))
        calls["n"] += 1
        return httpx.Response(403)

    monkeypatch.setattr(crawler_mod, "BLOCKED_STOP", 3)
    cr, _ = make(handler, monkeypatch=monkeypatch)
    crawl(cr)
    assert cr.stats.blocked_stop and cr.stats.retried == 0 and calls["n"] == 3
