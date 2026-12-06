import asyncio

from sqlalchemy import select

from app.db.models import Chunk, Page
from app.db.session import get_session
from app.ingestion.crawler import normalize_url
from app.ingestion.pipeline import ingest_site
from tests.conftest import mock_client


def test_normalize_url_strips_tracking_and_fragment():
    assert normalize_url("HTTP://Example.com/a?utm_source=x&id=2#top") == "http://example.com/a?id=2"


def test_ingest_demo_site(ingested):
    assert ingested.pages_seen >= 8
    with get_session() as s:
        urls = {p.url for p in s.scalars(select(Page))}
        assert not any("/private/" in u for u in urls), "robots.txt / exclude_paths not respected"
        assert not any(u.endswith(".pdf") for u in urls), "files linked from the site must not be crawled"
        chunk = s.scalars(select(Chunk).where(Chunk.url.like("%library.html"))).first()
        assert chunk.topic == "Student services" and chunk.audience == "Students"
        assert chunk.embedding is not None


def test_reingest_skips_unchanged_pages(site, ingested):
    with get_session() as s:
        run = asyncio.run(ingest_site(s, site, client=mock_client()))
    assert run.status == "done"
    assert run.pages_changed == 0
    assert run.chunks_total == ingested.chunks_total


def test_pages_the_site_refuses_are_kept_and_the_scan_stops(site, ingested, monkeypatch):
    """A site that starts refusing the crawler (HTTP 403) must not make the bot forget those pages."""
    import asyncio

    import httpx

    from app.db.models import Page
    from app.db.session import get_session
    from app.ingestion import crawler as crawler_mod
    from app.ingestion.pipeline import ingest_site
    from tests.conftest import HOST, demo_handler

    monkeypatch.setattr(crawler_mod, "BLOCKED_STOP", 3)
    with get_session() as s:
        before = {p.url for p in s.query(Page).filter(Page.site_id == site.id, Page.content_type == "html")}

    def refusing(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith(("index.html", "/site/", "robots.txt", "sitemap.xml")) or path == "/":
            return demo_handler(request)
        return httpx.Response(403, text="blocked")

    client = httpx.AsyncClient(transport=httpx.MockTransport(refusing), base_url=HOST)
    with get_session() as s:
        run = asyncio.run(ingest_site(s, site, client=client))
        after = {p.url for p in s.query(Page).filter(Page.site_id == site.id, Page.content_type == "html")}
    assert run.pages_removed == 0 and before <= after
    assert "חסם" in (run.error or "")


def test_a_section_of_a_site_gets_its_own_id():
    from app.sites.autoconfig import make_site_config

    whole, _ = make_site_config("https://www.example.ac.il/", check=False)
    part, _ = make_site_config("https://www.example.ac.il/academic-units1/beersheva/", check=False)
    assert whole.id == "example-ac-il" and part.id == "example-ac-il-academic-units1-beersheva"
    assert part.crawl.include_paths == ["/academic-units1/beersheva/"]


def test_quick_update_reads_only_new_and_changed_pages(site, ingested):
    import asyncio

    import httpx

    from app.db.models import Page
    from app.db.session import get_session
    from app.ingestion.pipeline import ingest_site
    from tests.conftest import HOST, demo_handler

    fetched = []

    def counting(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".html") or request.url.path.endswith("/site/"):
            fetched.append(request.url.path)
        return demo_handler(request)

    from app import features
    from app.db.models import Chunk

    # the old behaviour (switch off): pages without a date were never read again
    client = httpx.AsyncClient(transport=httpx.MockTransport(counting), base_url=HOST)
    with features.override(smart_update=False), get_session() as s:
        before = s.query(Page).filter(Page.site_id == site.id).count()
        run = asyncio.run(ingest_site(s, site, client=client, quick=True))
        after = s.query(Page).filter(Page.site_id == site.id).count()
    assert run.status == "done" and run.pages_removed == 0 and after == before
    assert run.pages_skipped and run.pages_skipped >= 5
    assert len(fetched) <= 2, fetched

    # now: the demo server sends no date and no version tag, so every page is read again, but pages whose
    # text did not change are not processed again (same passages, same ids)
    fetched.clear()
    with get_session() as s:
        chunk_ids = {c for (c,) in s.query(Chunk.id).filter(Chunk.site_id == site.id)}
        run = asyncio.run(ingest_site(s, site, client=httpx.AsyncClient(transport=httpx.MockTransport(counting),
                                                                         base_url=HOST), quick=True))
        assert run.status == "done" and run.pages_removed == 0
        assert {c for (c,) in s.query(Chunk.id).filter(Chunk.site_id == site.id)} == chunk_ids
    assert len(fetched) >= 5

    # a server with version tags answers "not modified" (304): nothing is downloaded again
    def tagged(request: httpx.Request) -> httpx.Response:
        tag = '"v-' + request.url.path.replace("/", "_") + '"'
        if request.headers.get("if-none-match") == tag:
            fetched.append("304")
            return httpx.Response(304)
        resp = demo_handler(request)
        if resp.status_code == 200:
            resp.headers["ETag"] = tag
        return resp

    with get_session() as s:
        asyncio.run(ingest_site(s, site, client=httpx.AsyncClient(transport=httpx.MockTransport(tagged),
                                                                   base_url=HOST), quick=True))
        fetched.clear()
        run = asyncio.run(ingest_site(s, site, client=httpx.AsyncClient(transport=httpx.MockTransport(tagged),
                                                                         base_url=HOST), quick=True))
    assert run.status == "done" and fetched.count("304") >= 5


def test_protected_emails_are_decoded_and_bad_ones_dropped():
    from app.ingestion.extractor import decode_protected_emails, extract_html
    from app.knowledge.profile import verify

    key, email = 0x42, "info@example.co.il"
    hexs = ("%02x" % key) + "".join("%02x" % (ord(c) ^ key) for c in email)
    html = (f'<html><body><main><p>דוא"ל: <a href="/cdn-cgi/l/email-protection#{hexs}">'
            f'<span data-cfemail="{hexs}">[email&#160;protected]</span></a></p></main></body></html>')
    text = extract_html(decode_protected_emails(html)).text
    assert email in text
    card = verify({"emails": ["@", "info@", email]}, text)
    assert card["emails"] == [email]


def test_the_same_page_under_another_address_is_stored_once(site, ingested):
    """Joomla-style "/index.php/students/library.html" next to "/students/library.html" (and any other alias):
    the same text under a second address is not stored twice, without guessing which address works."""
    import httpx

    from tests.conftest import HOST, demo_handler

    def aliasing(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/index.php/" in url:
            return demo_handler(httpx.Request("GET", url.replace("/index.php/", "/")))
        resp = demo_handler(request)
        if request.url.path.endswith("/site/") or request.url.path.endswith("index.html"):
            html = resp.text.replace("</body>", '<a href="index.php/students/library.html">ספרייה</a></body>')
            return httpx.Response(resp.status_code, headers={"content-type": "text/html; charset=utf-8"},
                                  text=html)
        return resp

    with get_session() as s:
        run = asyncio.run(ingest_site(s, site, client=httpx.AsyncClient(transport=httpx.MockTransport(aliasing),
                                                                         base_url=HOST)))
        urls = [u for (u,) in s.query(Page.url).filter(Page.site_id == site.id)]
    assert run.status == "done"
    assert not [u for u in urls if "index.php" in u] and any(u.endswith("students/library.html") for u in urls)
