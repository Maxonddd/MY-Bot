"""Stage 3: the browser per page (not only by the start page), and updates that do not skip blindly."""
import asyncio

import httpx

from app.ingestion.browser import RenderedPage, page_looks_incomplete
from app.ingestion.crawler import Crawler
from app.sites.registry import get_registry

FULL = "<html><body><main>" + " ".join(f"מילה{i}" for i in range(300)) + "</main></body></html>"
EMPTY_JS = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
TABS_TEXT = " ".join(f"תוכן{i}" for i in range(250))


def test_page_looks_incomplete():
    assert page_looks_incomplete(EMPTY_JS)
    assert page_looks_incomplete("<html><body><p>שלום</p></body></html>")
    assert not page_looks_incomplete(FULL)


class FakeBrowser:
    kind = "browser"

    def __init__(self):
        self.read_urls = []

    async def read(self, url):
        self.read_urls.append(url)
        html = f"<html><body><main>{TABS_TEXT}</main></body></html>"
        return RenderedPage(url=url, status=200, html=html, visible_text=TABS_TEXT, links=[])


def _site_and_client(pages: dict):
    site = get_registry().get("demo-college").model_copy(deep=True)
    site.base_url = "https://example.test/"
    site.crawl.start_urls = []
    site.crawl.include_paths, site.crawl.exclude_paths = ["/"], []
    site.crawl.max_pages = 10

    def handler(request):
        path = request.url.path
        if path == "/robots.txt" or path.endswith("sitemap.xml"):
            return httpx.Response(404)
        if path in pages:
            return httpx.Response(200, html=pages[path])
        return httpx.Response(404)

    return site, httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_only_the_empty_page_is_read_in_the_browser():
    home = FULL.replace("</main>", '<a href="/tabs">tabs</a></main>')
    site, client = _site_and_client({"/": home, "/tabs": EMPTY_JS})
    cr = Crawler(site, client=client)
    cr.page_reader = FakeBrowser()

    async def run():
        return [d async for d in cr.crawl()]

    docs = {d.url: d for d in asyncio.run(run())}
    assert cr.page_reader.read_urls == ["https://example.test/tabs"]  # the full start page was not re-read
    tabs = docs["https://example.test/tabs"]
    assert tabs.read_mode == "browser" and "תוכן10" in tabs.text
    assert cr.page_browser == {"tried": 1, "gained": 1}


def test_update_reads_pages_without_a_date_again():
    from datetime import datetime, timezone

    site, client = _site_and_client({"/": FULL})
    now = datetime.now(timezone.utc)
    cr = Crawler(site, client=client, known={"https://example.test/": (now, None, None)}, quick=True)
    assert cr._quick_decision("https://example.test/") == ("fetch", None)  # used to be "skip"
    cr.known["https://example.test/"] = (now, "Wed, 02 Dec 2026 10:00:00 GMT", '"v1"')
    decision, cond = cr._quick_decision("https://example.test/")
    assert decision == "fetch" and cond == {"If-None-Match": '"v1"', "If-Modified-Since": "Wed, 02 Dec 2026 10:00:00 GMT"}

    from app import features

    with features.override(smart_update=False):
        cr.known["https://example.test/"] = (now, None, None)
        assert cr._quick_decision("https://example.test/") == ("skip", None)
