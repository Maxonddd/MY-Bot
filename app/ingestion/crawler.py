"""A polite, same-site web crawler for real-world websites.

* Resolves the site's canonical address first (http -> https, example.com <-> www.example.com).
* Discovers pages from sitemaps (robots.txt `Sitemap:` lines, /sitemap.xml, /sitemap_index.xml,
  /wp-sitemap.xml, gzip sitemaps) and from links.
* Obeys robots.txt (RFC 9309) and waits between requests.
* Stays on the site and inside the configured include/exclude paths.
* Skips very large files and reports clearly when the site blocks the crawler.
* Sends the headers a normal browser visit sends (see identity.py). A page the site refuses (403/429/503)
  is read in the browser when one is ready, and pages that still failed get one more try at the end.
* Returns HTML pages only. Files linked from the site (PDF, Word, Excel...) are skipped: documents
  enter the knowledge base only when someone uploads them in the dashboard.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import gzip
import logging
import re
from collections import deque
from dataclasses import dataclass, field
from typing import AsyncIterator
from urllib.parse import parse_qsl, urldefrag, unquote, urlencode, urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from app.config import get_settings
from app.ingestion.identity import browser_headers, browser_user_agent
from app.sites.schemas import SiteConfig

log = logging.getLogger(__name__)

SKIP_EXT = re.compile(
    r"\.(jpe?g|png|gif|svg|webp|ico|bmp|tiff?|css|js|mjs|json|zip|rar|7z|gz|tar|mp3|wav|mp4|avi|mov|wmv|webm|"
    r"woff2?|ttf|eot|otf|xlsx?|docx?|pptx?|exe|dmg|apk|ics|rss|atom)$",
    re.I,
)
TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid", "_ga"}
# URLs with these query keys are duplicates or actions, not content.
JUNK_PARAMS = {"replytocom", "share", "print", "action", "sort", "orderby", "filter", "add-to-cart", "s", "q", "search"}
SITEMAP_TIMEOUT = 60.0
SITEMAP_PATHS = ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml", "/sitemap-index.xml")


BLOCKED_STOP = 8  # refusals in a row before the scan stops (keeping what the bot knows)
REFUSED = (403, 429, 503)  # "not now / not you" answers: a browser, or a later try, often gets the page
BLOCKED_BROWSER_TRIES = 5  # refused pages tried in the browser with no success before it stops trying
RETRY_PAUSE_SECONDS = 5.0  # pause before the last try of the pages that failed
FILE_EXTENSIONS = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip", ".rar", ".jpg", ".jpeg",
                   ".png", ".gif", ".mp4", ".mp3", ".csv")


@dataclass
class FetchedDocument:
    url: str
    content: bytes
    content_type: str  # html | pdf
    last_modified: str | None = None
    etag: str | None = None
    links: list[str] = field(default_factory=list)
    visible_text: str = ""  # what a visitor sees on screen (browser reading only)
    read_mode: str = "plain"  # plain download | browser

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


@dataclass
class CrawlStats:
    fetched: int = 0
    blocked: int = 0  # 401/403/429 responses
    errors: int = 0
    too_large: int = 0
    first_error: str = ""
    truncated: bool = False  # stopped before visiting everything: pages not seen are NOT removed
    blocked_stop: bool = False  # the site kept refusing the crawler, so the crawl stopped early
    failed: set = field(default_factory=set)  # URLs that could not be read now (blocked, error): kept as they are
    blocked_in_a_row: int = 0
    skipped: int = 0  # quick update: known pages that were not downloaded again
    unchanged: int = 0  # quick update: the site answered "not modified"
    traps: dict = field(default_factory=dict)  # addresses skipped as endless lists, by reason
    trap_examples: list = field(default_factory=list)
    page_cap: bool = False  # stopped because the bot's page limit was reached
    via_browser: int = 0  # refused plain downloads that the browser read
    retried: int = 0  # failed pages tried once more at the end of the scan
    recovered: int = 0  # ... and read that time


SESSION_PARAMS = {"sessionid", "session_id", "sid", "phpsessid", "jsessionid", "aspsessionid", "cfid", "cftoken", "_hsenc",
                  "_hsmi", "mc_cid", "mc_eid", "msclkid", "yclid", "igshid", "_gl"}


def normalize_url(url: str) -> str:
    """One address per page: no #fragment, no tracking or session parameters, no empty parameters, and the
    parameters in a fixed order (?b=2&a=1 and ?a=1&b=2 are the same page)."""
    url, _ = urldefrag(url.strip())
    p = urlparse(url)
    params = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
              if k not in TRACKING_PARAMS and k.lower() not in SESSION_PARAMS and v != ""]
    query = urlencode(sorted(params))
    path = p.path or "/"
    return urlunparse((p.scheme.lower(), p.netloc.lower(), path, "", query, ""))


# ---------- addresses that never end (calendars, page numbers, repeating paths) ----------
MAX_URL_LENGTH = 300
MAX_QUERY_PARAMS = 4
MAX_PATH_DEPTH = 10
MAX_PAGE_NUMBER = 50  # ?page=51 and beyond: an old list nobody reads, and often endless
CALENDAR_PER_SHAPE = 10  # a calendar: at most this many months / days / weeks of the same kind
CALENDAR_KEYS = {"date", "day", "month", "year", "week", "cal", "calendar", "ym", "yearmonth", "startdate", "enddate",
                 "start_date", "end_date", "from_date", "to_date", "eventdate", "event_date", "tribe-bar-date", "time",
                 "mon", "yr", "dt", "datefrom", "dateto"}
PAGE_KEYS = {"page", "p", "pg", "paged", "pagenum", "pageno", "pagenumber", "pn", "start", "offset", "pageindex", "currentpage"}
_DATE_VALUE = re.compile(r"^(?:\d{4}[-/.]\d{1,2}(?:[-/.]\d{1,2})?|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|\d{6}|\d{8})$")
_DATE_SEGMENT = re.compile(r"^(?:19|20)\d{2}(?:-\d{1,2}(?:-\d{1,2})?)?$")


def url_shape(url: str) -> str:
    """The address with its numbers taken out: every month of a calendar has the same shape."""
    p = urlparse(url)
    keys = sorted(k.lower() for k, _ in parse_qsl(p.query, keep_blank_values=True))
    return re.sub(r"\d+", "#", p.path.lower()) + ("?" + "&".join(keys) if keys else "")


def path_under(path: str, prefix: str) -> bool:
    """The address path starts with the prefix, whatever the encoding: "/אירועים/", "/%D7%90..." and "/%d7%90..."
    are the same path."""
    return unquote(path or "/").lower().startswith(unquote(prefix).lower())


def clean_exclude(values, limit: int = 30) -> list[str]:
    """Paths typed in the dashboard ("events", "/archive/", a full address) -> ["/events", "/archive/"].
    "/" alone would skip the whole site: refused with ValueError."""
    out: list[str] = []
    for v in values or []:
        v = str(v).strip()
        if not v:
            continue
        if v.startswith(("http://", "https://")):
            v = urlparse(v).path or "/"
        v = "/" + v.lstrip("/")
        v = unquote(v)[:200]
        if v == "/":
            raise ValueError("הנתיב / הוא כל האתר: אי אפשר להחריג אותו")
        if v not in out:
            out.append(v)
    return out[:limit]


# Cloudflare's own addresses on every site it serves (bot checks, e-mail protection, hidden links that only
# bots see and follow: "AI Labyrinth", pages of generated nonsense). Never part of the site; Cloudflare asks
# crawlers to leave them alone, and a crawler that follows them is marked as a bot.
CLOUDFLARE_PATH = "/cdn-cgi/"


def queue_area(url: str) -> str:
    """Where in the site an address is, readable: "/gd_meliya_prot/…", "/events/…?id", "/about". The path is
    decoded (Hebrew stays Hebrew) and only its first part is kept, so pages of one kind are counted together."""
    p = urlparse(url)
    parts = [x for x in unquote(p.path or "/").split("/") if x]
    keys = sorted({k.lower() for k, _ in parse_qsl(p.query, keep_blank_values=True)})
    area = "/" + re.sub(r"\d+", "#", parts[0]) + ("/…" if len(parts) > 1 else "") if parts else "/"
    return area + ("?" + "&".join(keys) if keys else "")


def queue_shapes(urls, top: int = 3) -> list[tuple[str, int]]:
    """The areas of the site most waiting in the queue, e.g. [("/events/…", 1840)]. A chain of pages that each
    link to one more of the same kind ("next day", a hidden link on every page) shows up here."""
    counts: dict[str, int] = {}
    for u in urls:
        shape = queue_area(u)
        counts[shape] = counts.get(shape, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:top]


def progress_line(fetched: int, max_pages: int, waiting: int, skipped_traps: int) -> str:
    return (f"crawled {fetched} of {max_pages} pages, {waiting} waiting, "
            f"{skipped_traps} skipped as endless lists")


SHAPES_EVERY = 100  # pages between two "most waiting" lines in the log


def trap_reason(url: str) -> str | None:
    """Why this address looks like an endless list (and is not worth reading), or None. Calendars are
    handled by `Crawler` (a few of each kind are kept): this returns "calendar" for them."""
    if len(url) > MAX_URL_LENGTH:
        return "long address"
    p = urlparse(url)
    if path_under(p.path, CLOUDFLARE_PATH):
        return "cloudflare"
    params = parse_qsl(p.query, keep_blank_values=True)
    if len(params) > MAX_QUERY_PARAMS:
        return "many parameters"
    segments = [x for x in p.path.split("/") if x]
    if len(segments) > MAX_PATH_DEPTH:
        return "deep path"
    low = [x.lower() for x in segments]
    if any(low.count(x) >= 3 for x in set(low)) or any(low[i:i + 2] == low[i + 2:i + 4] for i in range(len(low) - 3)):
        return "repeating path"  # /a/b/a/b/ or /x/x/x/: relative links that grow on every page
    for k, v in params:
        if k.lower() in PAGE_KEYS and v.isdigit() and int(v) > MAX_PAGE_NUMBER:
            return "page number"
    for i, x in enumerate(low[:-1]):
        if x == "page" and low[i + 1].isdigit() and int(low[i + 1]) > MAX_PAGE_NUMBER:
            return "page number"  # WordPress: /news/page/73/
    if any((k.lower() in CALENDAR_KEYS and any(ch.isdigit() for ch in v)) or _DATE_VALUE.match(v) for k, v in params):
        return "calendar"
    dates = [x for x in low if _DATE_SEGMENT.match(x)]
    if dates and (low[-1] in dates or (low[-1].isdigit() and len(low[-1]) <= 2)):
        return "calendar"  # /events/2026/12 or /calendar/2026-12-05 (an article /2025/03/its-title is not)
    return None


def _bare_host(netloc: str) -> str:
    """'WWW.Example.com:8080' -> 'example.com' (hostname without www, without port)."""
    host = (urlparse(f"//{netloc}").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


class Crawler:
    def __init__(self, site: SiteConfig, client: httpx.AsyncClient | None = None,
                 known: dict | None = None, quick: bool = False, reader=None):
        self.site = site
        # Quick update: pages the bot already has {url: (fetched_at, Last-Modified header)} are downloaded
        # again only when the sitemap or the site itself says they changed.
        self.known = known or {}
        self.quick = quick and bool(known)
        self.lastmod: dict[str, str] = {}
        self.reader = reader  # BrowserReader: pages are read in a hidden browser, like a visitor sees them
        self.resume_from: dict | None = None  # where an earlier scan stopped (see checkpoint.py)
        # A browser kept ready during a fast scan: only pages that look empty or cut are read in it.
        self.page_reader = None
        self.page_browser = {"tried": 0, "gained": 0}
        self.blocked_browser = {"tried": 0, "gained": 0}  # refused pages sent to that browser
        self._retrying = False  # the last try of the pages that failed is running
        self._queue: deque[str] = deque()
        self._seen: set[str] = set()
        self._yielded: set[str] = set()
        self.last_status = 0
        self.settings = get_settings()
        # robots.txt is checked with the bot's own name; requests carry a browser's headers (identity.py)
        self.robots_name = site.crawl.user_agent or self.settings.crawler_user_agent
        self.user_agent = browser_user_agent(self.robots_name)
        base = urlparse(site.base_url)
        self.scheme_host = f"{base.scheme}://{base.netloc}"
        self.netloc = base.netloc.lower()
        # the site file's crawl.max_pages, else the default (CRAWLER_MAX_PAGES); the bot's dashboard setting, when
        # there is one, is applied by the pipeline (set_page_limit)
        self.max_pages = 0
        self.set_page_limit(site.crawl.max_pages or self.settings.crawler_max_pages)
        self._shapes: dict[str, int] = {}  # calendar shape -> addresses of it accepted
        self.max_bytes = int(site.crawl.max_document_mb * 1024 * 1024)
        self._client = client
        self._robots: RobotFileParser | None = None
        self._robot_sitemaps: list[str] = []
        self.stats = CrawlStats()

    def set_page_limit(self, n: int) -> None:
        self.max_pages = max(1, min(int(n), self.settings.crawler_max_pages_limit))

    # ---------- scope rules ----------
    def same_site(self, url: str) -> bool:
        p = urlparse(url)
        if p.scheme not in ("http", "https"):
            return False
        if p.netloc.lower() == self.netloc:
            return True
        # Treat example.com / www.example.com and http / https as the same site (explicit ports must match).
        return _bare_host(p.netloc) == _bare_host(self.netloc) and p.port == urlparse(f"//{self.netloc}").port

    def canonical(self, url: str) -> str:
        """Rewrite http/https and www variants of this site to the canonical scheme and host."""
        p = urlparse(url)
        if p.netloc != self.netloc and self.same_site(url):
            return urlunparse((urlparse(self.scheme_host).scheme, self.netloc, p.path or "/", "", p.query, ""))
        return url

    def in_scope(self, url: str) -> bool:
        if not self.same_site(url):
            return False
        p = urlparse(url)
        path = p.path or "/"
        if SKIP_EXT.search(path):
            return False
        if any(k.lower() in JUNK_PARAMS for k, _ in parse_qsl(p.query)):
            return False
        if path.lower().endswith(FILE_EXTENSIONS):  # files are added by upload, never crawled
            return False
        if not any(path_under(path, prefix) for prefix in self.site.crawl.include_paths):
            return False
        if any(path_under(path, prefix) for prefix in self.site.crawl.exclude_paths):
            return False
        if not self.allowed_by_robots(url):
            return False
        return self._not_a_trap(url)

    def _not_a_trap(self, url: str) -> bool:
        """Endless lists are skipped (counted for the scan's summary); of a calendar, a few months are kept."""
        reason = trap_reason(url)
        if reason == "calendar":
            shape = url_shape(url)
            self._shapes[shape] = self._shapes.get(shape, 0) + 1
            if self._shapes[shape] <= CALENDAR_PER_SHAPE:
                return True
        if reason is None:
            return True
        self.stats.traps[reason] = self.stats.traps.get(reason, 0) + 1
        if len(self.stats.trap_examples) < 5:
            self.stats.trap_examples.append(url)
        return False

    def allowed_by_robots(self, url: str) -> bool:
        if self._robots is None:
            return True
        return self._robots.can_fetch(self.robots_name, url)

    # ---------- network ----------
    @property
    def headers(self) -> dict[str, str]:
        """A normal browser visit: Chrome's headers, Hebrew first, coming from the site's home page."""
        return browser_headers(self.robots_name, self.site.default_language, referer=self.scheme_host + "/")

    async def _get(self, client: httpx.AsyncClient, url: str, *, quiet: bool = False,
                   timeout: float | None = None, headers: dict | None = None) -> tuple[httpx.Response, bytes] | None:
        try:
            kwargs = {"timeout": timeout} if timeout else {}
            kwargs["headers"] = {**self.headers, **(headers or {})}
            async with client.stream("GET", url, follow_redirects=True, **kwargs) as resp:
                self.last_status = resp.status_code
                if resp.status_code == 304:  # quick update: "not modified since you last read it"
                    self.stats.unchanged += 1
                    self.stats.blocked_in_a_row = 0
                    return None
                if resp.status_code != 200:
                    if resp.status_code in (401, 403, 429):
                        self.stats.blocked += 1
                        self.stats.blocked_in_a_row += 1
                    if resp.status_code not in (404, 410):  # only "not found" means the page is gone
                        self.stats.failed.add(url)
                    if not quiet:
                        log.info("skip %s (HTTP %s)", url, resp.status_code)
                        self.stats.first_error = self.stats.first_error or f"HTTP {resp.status_code} for {url}"
                    return None
                length = int(resp.headers.get("content-length") or 0)
                if length > self.max_bytes:
                    self.stats.too_large += 1
                    log.info("skip %s (%.1f MB is too large)", url, length / 1e6)
                    return None
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > self.max_bytes:
                        self.stats.too_large += 1
                        log.info("skip %s (too large)", url)
                        return None
                self.stats.blocked_in_a_row = 0
                if url in self.stats.failed and self._retrying:
                    self.stats.recovered += 1
                self.stats.failed.discard(url)  # read now (e.g. on the last try)
                return resp, bytes(body)
        except httpx.HTTPError as exc:
            self.last_status = 0
            self.stats.failed.add(url)
            if not quiet:
                self.stats.errors += 1
                self.stats.first_error = self.stats.first_error or f"{type(exc).__name__} for {url}: {exc}"
                log.warning("fetch failed %s: %s", url, exc)
            return None

    def _quick_decision(self, url: str) -> tuple[str, dict | None]:
        """Quick update of a page the bot already has: "fetch" (changed or unknown), "skip" (unchanged),
        or "fetch" with If-Modified-Since so the site can answer "not modified" without sending the page."""
        from email.utils import parsedate_to_datetime

        from app import features

        fetched_at, last_modified, etag = (tuple(self.known[url]) + (None,))[:3]
        lm = self.lastmod.get(url)
        if lm and fetched_at:
            try:
                changed = datetime.fromisoformat(lm.replace("Z", "+00:00"))
                if changed.tzinfo is None:
                    changed = changed.replace(tzinfo=timezone.utc)
                return ("fetch", None) if changed > fetched_at else ("skip", None)
            except ValueError:
                pass
        cond = {}
        if etag:
            cond["If-None-Match"] = etag
        if last_modified and "GMT" in last_modified:
            try:
                parsedate_to_datetime(last_modified)
                cond["If-Modified-Since"] = last_modified
            except (TypeError, ValueError):
                pass
        if cond:
            return "fetch", cond  # the server answers "not modified" (304) without sending the page
        if not features.on("smart_update"):
            return "skip", None  # the old behaviour: pages without a date were never read again
        # No date and no version tag (common in WordPress and Wix): the page is downloaded again. If its text
        # did not change, the scan notices (same content hash) and does not process it again.
        return "fetch", None

    async def _resolve_base(self, client: httpx.AsyncClient) -> None:
        """Follow redirects of the base URL so that http/https and www variants are handled."""
        got = await self._get(client, self.site.base_url, quiet=True)
        if got is None:
            return
        final = urlparse(str(got[0].url))
        if final.netloc and final.netloc.lower() != self.netloc:
            log.info("site %s redirects to %s://%s", self.site.base_url, final.scheme, final.netloc)
        self.scheme_host = f"{final.scheme}://{final.netloc}"
        self.netloc = final.netloc.lower()

    async def _load_robots(self, client: httpx.AsyncClient) -> None:
        rp = RobotFileParser()
        got = await self._get(client, f"{self.scheme_host}/robots.txt", quiet=True)
        if got is None:
            rp.parse([])  # no robots.txt -> everything allowed
        else:
            lines = got[1].decode("utf-8", errors="replace").splitlines()
            rp.parse(lines)
            self._robot_sitemaps = [ln.split(":", 1)[1].strip() for ln in lines if ln.lower().startswith("sitemap:")]
        self._robots = rp

    async def _get_sitemap(self, client: httpx.AsyncClient, url: str) -> tuple[httpx.Response, bytes] | None:
        # Sitemaps of big sites are often generated on request and can take a while: allow more time
        # than for a normal page, and try twice before giving up.
        for attempt in range(2):
            got = await self._get(client, url, quiet=True, timeout=SITEMAP_TIMEOUT)
            if got is not None:
                return got
            if attempt == 0:
                await asyncio.sleep(2)
        return None

    async def _sitemap_urls(self, client: httpx.AsyncClient) -> list[str]:
        found = await self._read_sitemaps(client, list(self._robot_sitemaps))
        if not found:  # robots.txt lists none, or the ones it lists failed: try the usual places
            found = await self._read_sitemaps(client, [self.scheme_host + p for p in SITEMAP_PATHS])
        if found:
            log.info("sitemap: %d URLs", len(found))
        else:
            log.info("no sitemap found; discovering pages by following links (the queue grows as it goes)")
        return found

    async def _read_sitemaps(self, client: httpx.AsyncClient, todo: list[str]) -> list[str]:
        seen: set[str] = set()
        found: list[str] = []
        while todo and len(seen) < 50 and len(found) < self.max_pages * 5:
            sm = todo.pop(0)
            if not (sm or "").strip():
                continue
            # robots.txt and sitemap indexes sometimes give a relative address ("/sitemap.xml"): it is
            # relative to the site, and anything that is still not a web address is skipped
            sm = urljoin(self.site.base_url, (sm or "").strip())
            if sm in seen or urlparse(sm).scheme not in ("http", "https"):
                continue
            seen.add(sm)
            got = await self._get_sitemap(client, sm)
            if got is None:
                continue
            data = got[1]
            if sm.endswith(".gz") or data[:2] == b"\x1f\x8b":
                try:
                    data = gzip.decompress(data)
                except OSError:
                    continue
            soup = BeautifulSoup(data, "xml")
            if soup.find("sitemapindex"):
                todo += [loc.get_text(strip=True) for loc in soup.find_all("loc")]
            elif soup.find("urlset"):
                for u in soup.find_all("url"):
                    loc = u.find("loc")
                    if not loc:
                        continue
                    page_url = urljoin(self.site.base_url, loc.get_text(strip=True))
                    found.append(page_url)
                    lm = u.find("lastmod")
                    if lm and lm.get_text(strip=True):
                        self.lastmod[normalize_url(page_url)] = lm.get_text(strip=True)
        return found

    @staticmethod
    def extract_links(html: str, base_url: str) -> list[str]:
        soup = BeautifulSoup(html, "lxml")
        base_tag = soup.find("base", href=True)
        if base_tag:
            base_url = urljoin(base_url, base_tag["href"])
        out = []
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith(("mailto:", "tel:", "javascript:", "#", "whatsapp:")):
                continue
            out.append(normalize_url(urljoin(base_url, href)))
        return out

    def snapshot(self) -> dict:
        """Where the scan is now: pages waiting, pages found, pages read."""
        return {"queue": list(self._queue), "seen": sorted(self._seen), "yielded": sorted(self._yielded),
                "fetched": self.stats.fetched}

    PAGE_BROWSER_TRIES = 8  # after this many tries with no gain, the site's inner pages are read plainly

    async def _page_in_browser(self, url: str, got):
        """Fast scan, one page: if the plain download looks empty or cut, read it in the browser and keep the
        browser's version when it shows clearly more. Learns per site: when the browser never helps, it is
        not tried again; when it helps on most pages, every page is read in it from then on."""
        from app.ingestion.browser import needs_browser, page_looks_incomplete
        from app.ingestion.extractor import extract_html

        resp, body = got
        if "html" not in resp.headers.get("content-type", "html").lower():
            return None
        st = self.page_browser
        if st["tried"] >= self.PAGE_BROWSER_TRIES and st["gained"] == 0:
            return None
        html = body.decode("utf-8", errors="replace")
        if not page_looks_incomplete(html):
            return None
        st["tried"] += 1
        try:
            rendered = await self.page_reader.read(url)
        except Exception as exc:  # noqa: BLE001  (the plain version is kept)
            log.info("browser reading of %s failed: %s", url, str(exc)[:120])
            return None
        if rendered is None or rendered.status >= 400 or not rendered.html:
            return None
        plain_text = extract_html(html, url).text
        shown = rendered.visible_text + "\n" + extract_html(rendered.html, url).text
        if not needs_browser(plain_text, shown, len(self.extract_links(html, url)), len(rendered.links)):
            return None
        st["gained"] += 1
        if st["tried"] >= 5 and st["gained"] >= 0.6 * st["tried"] and self.reader is None:
            log.info("%s: most pages show more in a browser: reading every page in it from now on", self.site.id)
            self.reader = self.page_reader
        return rendered

    def _rescued(self, url: str) -> None:
        """A page the site refused to a plain download was read in the browser: it is not blocked."""
        self.stats.blocked_in_a_row = 0
        if self.last_status in (401, 403, 429):  # counted as blocked by _get
            self.stats.blocked = max(0, self.stats.blocked - 1)
        self.stats.via_browser += 1
        if url in self.stats.failed and self._retrying:
            self.stats.recovered += 1
        self.stats.failed.discard(url)

    async def _refused_in_browser(self, url: str):
        """Fast scan: read a page the site refused (403/429/503) in the browser kept ready. When the browser
        is refused too, again and again, it is not tried for refused pages any more in this scan."""
        st = self.blocked_browser
        if st["tried"] >= BLOCKED_BROWSER_TRIES and st["gained"] == 0:
            return None
        st["tried"] += 1
        try:
            rendered = await self.page_reader.read(url)
        except Exception as exc:  # noqa: BLE001  (the page stays "failed" and gets the last try)
            log.info("browser reading of refused %s failed: %s", url, str(exc)[:120])
            return None
        if rendered is None or rendered.status >= 400 or not rendered.html:
            return None
        st["gained"] += 1
        self._rescued(url)
        log.info("%s refused a plain download (HTTP %s): read in the browser", url, self.last_status)
        return rendered

    def _last_try_urls(self) -> list[str]:
        """Pages that failed for a reason that may pass (refused, server error, network): not 404/410."""
        return sorted(u for u in self.stats.failed if u in self._seen)  # pages only, not robots.txt or sitemaps

    # ---------- main loop ----------
    async def crawl(self) -> AsyncIterator[FetchedDocument]:
        own_client = self._client is None
        client = self._client or httpx.AsyncClient(
            headers=self.headers,
            timeout=self.settings.crawler_timeout_seconds,
        )
        try:
            await self._resolve_base(client)
            await self._load_robots(client)
            starts = [normalize_url(u) for u in (self.site.crawl.start_urls or [self.site.base_url])]
            if self.site.crawl.use_sitemap:
                starts += [normalize_url(u) for u in await self._sitemap_urls(client)]

            queue: deque[str] = deque()
            seen: set[str] = set()
            yielded: set[str] = set()
            for u in starts:
                u = self.canonical(u)
                if u not in seen and self.in_scope(u):
                    seen.add(u)
                    queue.append(u)

            start_set = set(starts[:len(self.site.crawl.start_urls or [self.site.base_url])])
            if self.resume_from:  # continue where the earlier scan stopped
                st = self.resume_from
                before = set(st.get("seen") or [])
                queue = deque(list(st.get("queue") or []) + [u for u in queue if u not in before])  # + new sitemap pages
                seen = before | seen
                yielded = set(st.get("yielded") or [])
                self.stats.fetched = int(st.get("fetched") or 0)
                start_set = set()  # the start page was already read
                log.info("%s: continuing the scan: %d pages read before, %d waiting", self.site.id,
                         self.stats.fetched, len(queue))
            self._queue, self._seen, self._yielded = queue, seen, yielded
            retry_done = False
            while True:
                while queue and self.stats.fetched < self.max_pages:
                    url = queue.popleft()
                    cond = None
                    if self.quick and url in self.known and url not in start_set:
                        decision, cond = self._quick_decision(url)
                        if decision == "skip":
                            self.stats.skipped += 1
                            continue
                    if self.stats.fetched or self.stats.errors:
                        await asyncio.sleep(self.settings.crawler_delay_seconds)
                    got = await self._get(client, url, headers=cond)
                    rendered = None
                    if self.reader is not None and (got is not None or self.last_status in REFUSED):
                        # The browser reads the page as a visitor sees it. A site that refuses plain downloads
                        # (403/429) often lets a browser in: that page is not counted as blocked.
                        rendered = await self.reader.read(url)
                        if rendered is not None and (rendered.status >= 400 or not rendered.html):
                            rendered = None
                        if got is None and rendered is not None:
                            self._rescued(url)
                    elif got is None and self.page_reader is not None and self.last_status in REFUSED:
                        # Fast scan: the site refused the plain download. The browser kept ready reads it instead.
                        rendered = await self._refused_in_browser(url)
                    if rendered is None and got is not None and self.page_reader is not None:
                        rendered = await self._page_in_browser(url, got)
                    if got is None and rendered is None:
                        if self.stats.blocked_in_a_row >= BLOCKED_STOP:
                            self.stats.blocked_stop = True
                            log.warning("%s keeps refusing the crawler (HTTP 403/429 %d times in a row): stopping the "
                                        "scan. Nothing that the bot already knows is removed. Try again later (the "
                                        "block is usually temporary), or ask the site to allow the crawler.",
                                        self.site.id, self.stats.blocked_in_a_row)
                            break
                        if self.stats.blocked_in_a_row:  # being refused: slow down before the next request
                            await asyncio.sleep(min(30.0, self.settings.crawler_delay_seconds * 2 ** self.stats.blocked_in_a_row))
                        continue
                    if got is not None:
                        resp, body = got
                        final_url = self.canonical(normalize_url(str(resp.url)))
                        ctype = resp.headers.get("content-type", "").lower()
                        last_modified = resp.headers.get("last-modified")
                        etag = resp.headers.get("etag")
                    else:
                        body, ctype, last_modified, etag = b"", "text/html", None, None
                        final_url = self.canonical(normalize_url(rendered.url))
                    if not self.same_site(final_url) or final_url in yielded:
                        continue  # redirected off-site, or to a page we already have
                    yielded.add(final_url)
                    if "pdf" in ctype or final_url.lower().endswith(FILE_EXTENSIONS):
                        continue  # a file (PDF, Word...): only the site's own pages are read
                    elif "html" in ctype or "xml" in ctype or not ctype:
                        kind = "html"
                    else:
                        continue
                    self.stats.fetched += 1
                    if self.stats.fetched % 10 == 0:
                        log.info("%s: %s", self.site.id, progress_line(self.stats.fetched, self.max_pages, len(queue),
                                                                       sum(self.stats.traps.values())))
                    if self.stats.fetched % SHAPES_EVERY == 0 and queue:
                        log.info("%s: most waiting: %s", self.site.id, ", ".join(
                            f"{shape} ({n})" for shape, n in queue_shapes(queue)))
                    doc = FetchedDocument(url=final_url, content=body, content_type=kind, last_modified=last_modified,
                                          etag=etag)
                    if rendered is not None:
                        doc.content = rendered.html.encode("utf-8")
                        doc.visible_text = rendered.visible_text
                        doc.read_mode = getattr(self.reader, "kind", "browser")
                    if kind == "html":
                        from app.ingestion.extractor import decode_protected_emails

                        try:
                            doc.content = decode_protected_emails(doc.text).encode("utf-8")
                        except Exception:  # noqa: BLE001  (never lose a page over this)
                            pass
                        doc.links = self.extract_links(doc.text, final_url)
                        if rendered is not None:  # menus and lists built by JavaScript
                            doc.links += [normalize_url(u) for u in rendered.links if u.startswith(("http://", "https://"))]
                        for link in doc.links:
                            link = self.canonical(link)
                            if link not in seen and self.in_scope(link):
                                seen.add(link)
                                queue.append(link)
                    yield doc
                if retry_done or self.stats.blocked_stop or self.stats.fetched >= self.max_pages:
                    break
                retry_done = True
                again = [u for u in self._last_try_urls() if u not in yielded]
                if not again:
                    break
                # One more try for the pages that failed (a refusal or an error is often temporary).
                log.info("%s: trying %d pages that failed once more", self.site.id, len(again))
                self.stats.retried = len(again)
                self.stats.blocked_in_a_row = 0
                await asyncio.sleep(RETRY_PAUSE_SECONDS)
                queue.extend(again)
                self._retrying = True
            self._retrying = False
            if self.stats.retried:
                log.info("%s: %d of %d pages that failed were read on the last try", self.site.id,
                         self.stats.recovered, self.stats.retried)
            self.stats.truncated = bool(queue) or self.stats.blocked_stop
            self.stats.page_cap = bool(queue) and self.stats.fetched >= self.max_pages
            if self.stats.traps:
                log.info("%s: skipped %d addresses that look like endless lists (%s), e.g. %s", self.site.id,
                         sum(self.stats.traps.values()), ", ".join(f"{k}: {v}" for k, v in self.stats.traps.items()),
                         "; ".join(self.stats.trap_examples[:3]))
            log.info("crawl of %s finished: %d documents (blocked=%d errors=%d too_large=%d)", self.site.id,
                     self.stats.fetched, self.stats.blocked, self.stats.errors, self.stats.too_large)
            if self.stats.truncated:
                log.warning("stopped at the page limit (%d) with %d pages not visited yet", self.max_pages, len(queue))
        finally:
            if own_client:
                await client.aclose()
