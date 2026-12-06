"""Crawler behaviour on real-world patterns, simulated with a mock HTTP transport."""
import asyncio

import httpx
from sqlalchemy import select

from app.db.models import Page
from app.db.session import get_session
from app.ingestion.pipeline import ingest_site
from app.sites.autoconfig import make_site_config, slug_from_url
from app.sites.registry import SiteRegistry

ARTICLE = """<html lang="he"><head><title>{title} | מכללה לדוגמה</title></head><body>
<nav><a href="/">בית</a> <a href="http://example.org/about/">אודות</a> <a href="https://other-site.com/x">אתר אחר</a>
<a href="/files/big.pdf">קובץ גדול</a> <a href="/?s=search">חיפוש</a></nav>
<main><h1>{title}</h1><p>{body}</p></main><footer>כל הזכויות שמורות</footer></body></html>"""


def wordpress_like_site(request: httpx.Request) -> httpx.Response:
    host, path = request.url.host, request.url.path
    if request.url.scheme == "http" or host == "example.org":  # canonical: https://www.example.org
        return httpx.Response(301, headers={"location": f"https://www.example.org{path}"})
    if path == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nDisallow: /wp-admin/\nSitemap: https://www.example.org/sitemap_index.xml\n")
    if path == "/sitemap_index.xml":
        return httpx.Response(200, text='<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                                        "<sitemap><loc>https://www.example.org/page-sitemap.xml</loc></sitemap></sitemapindex>")
    if path == "/page-sitemap.xml":
        locs = "".join(f"<url><loc>https://www.example.org{p}</loc></url>" for p in ("/", "/about/", "/admissions/"))
        return httpx.Response(200, text=f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{locs}</urlset>')
    pages = {
        "/": ("דף הבית", "ברוכים הבאים למכללה לדוגמה. כאן תמצאו מידע על לימודים, הרשמה ושירותים לסטודנטים."),
        "/about/": ("אודות", "המכללה לדוגמה נוסדה כדי לבדוק את הסורק על אתר אמיתי עם הפניות ומפת אתר."),
        "/admissions/": ("הרשמה", "ההרשמה לשנה הבאה נפתחת באפריל ונסגרת בספטמבר. דמי הרישום הם 400 שקלים."),
    }
    if path in pages:
        t, b = pages[path]
        return httpx.Response(200, text=ARTICLE.format(title=t, body=b), headers={"content-type": "text/html; charset=utf-8"})
    if path == "/files/big.pdf":
        return httpx.Response(200, content=b"%PDF" + b"0" * 100, headers={"content-type": "application/pdf",
                                                                       "content-length": str(50 * 1024 * 1024)})
    return httpx.Response(404)


def test_add_site_and_crawl_wordpress_like_site(tmp_path):
    site, _ = make_site_config("example.org", name="מכללה לדוגמה", check=False, max_pages=50)
    assert site.id == "example-org" and site.base_url == "https://example.org/"
    reg = SiteRegistry(tmp_path)
    path = reg.add(site)
    loaded = reg.get("example-org")
    assert path.exists() and "{PUBLIC_BASE_URL}" not in " ".join(loaded.allowed_origins)

    client = httpx.AsyncClient(transport=httpx.MockTransport(wordpress_like_site))
    with get_session() as s:
        run = asyncio.run(ingest_site(s, loaded, client=client))
        assert run.status == "done", run.error
        urls = sorted(p.url for p in s.scalars(select(Page).where(Page.site_id == "example-org")))
    # canonical host only, no duplicates, no off-site page, big PDF and search URL skipped
    assert urls == ["https://www.example.org/", "https://www.example.org/about/", "https://www.example.org/admissions/"]


def test_blocked_site_reports_clear_error():
    site, _ = make_site_config("https://blocked.example", check=False)
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(403)))
    with get_session() as s:
        run = asyncio.run(ingest_site(s, site, client=client))
    assert run.status == "failed"
    assert "blocked" in run.error


def test_slug_from_url():
    assert slug_from_url("https://www.sce.ac.il/he/") == "sce-ac-il"


def test_page_limit_does_not_delete_unvisited_pages():
    site, _ = make_site_config("example.org", name="מכללה", site_id="limit-test", check=False, max_pages=50)
    with get_session() as s:
        full = asyncio.run(ingest_site(s, site, client=httpx.AsyncClient(transport=httpx.MockTransport(wordpress_like_site))))
        assert full.status == "done" and full.pages_seen == 3
        small = site.model_copy(update={"crawl": site.crawl.model_copy(update={"max_pages": 1})})
        run = asyncio.run(ingest_site(s, small, client=httpx.AsyncClient(transport=httpx.MockTransport(wordpress_like_site))))
        assert run.status == "done" and run.pages_removed == 0
        assert len(s.scalars(select(Page).where(Page.site_id == "limit-test")).all()) == 3


def test_whole_site_by_default_and_old_limit_removed(tmp_path):
    site, _ = make_site_config("example.org", name="מכללה", site_id="old-limit", check=False)
    assert site.crawl.max_pages is None  # no limit: the whole site
    reg = SiteRegistry(tmp_path)
    path = reg.add(site)
    text = path.read_text(encoding="utf-8")
    assert "max_pages" not in text
    # a file written by an older version with the old default limit
    path.write_text(text.replace("crawl:\n", "crawl:\n  max_pages: 500\n", 1), encoding="utf-8")
    assert SiteRegistry.parse_file(path).crawl.max_pages is None
    assert "max_pages" not in path.read_text(encoding="utf-8")


def test_sitemap_found_when_robots_points_to_a_broken_one_and_first_try_fails():
    from app.ingestion.crawler import Crawler

    calls = {"sitemap": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nSitemap: https://www.example.org/old-sitemap.xml\n")
        if path == "/old-sitemap.xml":
            return httpx.Response(404)
        if path == "/sitemap.xml":
            calls["sitemap"] += 1
            if calls["sitemap"] == 1:  # slow, generated on request: the first try times out
                raise httpx.ReadTimeout("slow", request=request)
            urls = "".join(f"<url><loc>https://www.example.org/p{i}</loc></url>" for i in range(5))
            return httpx.Response(200, text=f'<?xml version="1.0"?><urlset>{urls}</urlset>')
        return httpx.Response(200, html="<html><head><title>t</title></head><body>שלום</body></html>")

    site, _ = make_site_config("example.org", name="מכללה", site_id="sm-test", check=False)
    crawler = Crawler(site, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    async def run():
        await crawler._resolve_base(crawler._client)
        await crawler._load_robots(crawler._client)
        return await crawler._sitemap_urls(crawler._client)

    found = asyncio.run(run())
    assert len(found) == 5 and calls["sitemap"] == 2
