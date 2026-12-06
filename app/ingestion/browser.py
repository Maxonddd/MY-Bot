"""Reading pages the way a visitor sees them: in a real (hidden) Chrome browser.

Many sites build their text with JavaScript (Wix, Elementor, React, menus that load later, tabs and
accordions, "load more" lists). A plain download only gets the empty template, so the bot misses answers.
The browser reader opens each page in headless Chromium, waits for it to finish, scrolls down so lazy
parts load, opens tabs / accordions / <details>, and then returns:

* the rendered HTML (what the extractor works on, the same as for a plain download),
* the visible text of the page (like "print" or selecting all the text on screen),
* the links in the rendered page (menus built by JavaScript included).

It also measures *coverage*: how much of the visible text of the page ended up in what the bot stored.
That number is shown per page and per scan in the dashboard, so a bad scan is visible, not guessed.

Two readers do this, and `make_reader` picks one:

* **Crawl4AI** (open source, Apache-2.0, https://github.com/unclecode/crawl4ai): a mature crawler built on
  Playwright for LLM / RAG pipelines. It scrolls the whole page, removes pop-ups and overlays, reads iframes,
  and gives the main content as clean Markdown ("fit markdown").
* our own small Playwright reader (below), used when Crawl4AI is not installed.

Both run on their own thread with their own event loop: on Windows the server's event loop cannot start the
browser process, a separate loop can.

Needs:  pip install crawl4ai   (or just playwright)   and once:  python -m playwright install chromium
Without them the scan simply uses the plain download (and says so in the scan log).
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import threading
from dataclasses import dataclass, field

from app.ingestion.identity import accept_language, browser_user_agent

os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")

log = logging.getLogger(__name__)

NAV_TIMEOUT_MS = 30000
SETTLE_MS = 6000

# Runs inside the page: open everything that hides text, without leaving the page.
EXPAND_JS = r"""
async () => {
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  // 1. scroll to the bottom in steps: lazy sections and "infinite" lists load as they come into view
  let last = -1;
  for (let i = 0; i < 25 && document.documentElement.scrollHeight !== last; i++) {
    last = document.documentElement.scrollHeight;
    window.scrollTo(0, last);
    await sleep(250);
  }
  window.scrollTo(0, 0);
  // 2. <details> blocks
  document.querySelectorAll('details:not([open])').forEach(d => d.setAttribute('open', ''));
  // 3. tabs and accordions: click the closed ones, but never a real link to another page
  const stay = (e) => { const a = e.target.closest && e.target.closest('a[href]');
    if (a && !/^#|^javascript:/i.test(a.getAttribute('href') || '')) { e.preventDefault(); } };
  document.addEventListener('click', stay, true);
  const sel = '[role=tab][aria-selected=false],[aria-expanded=false][aria-controls],button[aria-expanded=false],' +
              '.elementor-tab-title:not(.elementor-active),.accordion-button.collapsed,.e-n-accordion-item:not([open]) > summary';
  let clicked = 0;
  for (const el of Array.from(document.querySelectorAll(sel))) {
    if (clicked >= 60) break;
    const box = el.getBoundingClientRect();
    if (!box.width || !box.height) continue;
    if (el.closest('nav,header,[role=navigation],[class*=menu],[id*=menu]')) continue;
    try { el.click(); clicked++; await sleep(60); } catch (e) {}
  }
  document.removeEventListener('click', stay, true);
  await sleep(300);
  // 4. the visible text of the page, like a printout: menus, header and footer are hidden for a moment
  const chrome = Array.from(document.querySelectorAll('nav,header,footer,[role=navigation],[role=banner],[role=contentinfo]'));
  const before = chrome.map(el => el.style.display);
  chrome.forEach(el => { el.style.display = 'none'; });
  const visible = (document.body.innerText || '').trim();
  chrome.forEach((el, i) => { el.style.display = before[i]; });
  const links = Array.from(document.querySelectorAll('a[href]')).map(a => a.href);
  return { visible, links, clicked };
}
"""


@dataclass
class RenderedPage:
    url: str
    status: int
    html: str
    visible_text: str
    links: list[str] = field(default_factory=list)
    markdown: str = ""  # Crawl4AI's main-content Markdown (empty for the own reader)


def has_crawl4ai() -> bool:
    try:
        import crawl4ai  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def available() -> tuple[bool, str]:
    """(True, "") when a browser reader can run here, otherwise (False, what to install)."""
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False, "pip install crawl4ai"
    return True, ""


class BrowserReader:
    """Our own reader: one hidden Chromium for the whole scan. Use with `async with`."""

    def __init__(self, user_agent: str, language: str = "he"):
        self.user_agent = user_agent
        self.language = language
        self._pw = self._browser = self._context = None
        self.pages_read = 0

    async def __aenter__(self) -> "BrowserReader":
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        try:
            self._browser = await self._pw.chromium.launch(headless=True)
        except Exception:
            await self._pw.stop()
            raise
        self._context = await self._browser.new_context(
            user_agent=self.user_agent, locale="he-IL" if self.language == "he" else "en-US",
            viewport={"width": 1366, "height": 900}, java_script_enabled=True)
        # Pictures, video and fonts are not needed to read the text: skip them (much faster).
        await self._context.route("**/*", lambda route: route.abort()
                                  if route.request.resource_type in ("image", "media", "font") else route.continue_())
        return self

    async def __aexit__(self, *exc) -> None:
        for obj in (self._context, self._browser):
            try:
                if obj is not None:
                    await obj.close()
            except Exception:  # noqa: BLE001
                pass
        if self._pw is not None:
            await self._pw.stop()

    async def read(self, url: str) -> RenderedPage | None:
        page = await self._context.new_page()
        try:
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            status = resp.status if resp else 0
            if status >= 400:
                return RenderedPage(url=page.url, status=status, html="", visible_text="")
            try:
                await page.wait_for_load_state("networkidle", timeout=SETTLE_MS)
            except Exception:  # noqa: BLE001  (sites with endless background requests: go on)
                pass
            got = await page.evaluate(EXPAND_JS)
            try:
                await page.wait_for_load_state("networkidle", timeout=2500)
            except Exception:  # noqa: BLE001
                pass
            html = await page.content()
            self.pages_read += 1
            return RenderedPage(url=page.url, status=status, html=html, visible_text=got.get("visible") or "",
                                links=[u for u in got.get("links") or [] if isinstance(u, str)])
        except Exception as exc:  # noqa: BLE001
            log.info("browser could not read %s: %s", url, str(exc)[:160])
            return None
        finally:
            await page.close()


# The same "open everything" step for Crawl4AI (it scrolls the page itself): <details>, tabs and accordions.
EXPAND_STATEMENTS = r"""
document.querySelectorAll('details:not([open])').forEach(d => d.setAttribute('open', ''));
const __stay = (e) => { const a = e.target.closest && e.target.closest('a[href]');
  if (a && !/^#|^javascript:/i.test(a.getAttribute('href') || '')) { e.preventDefault(); } };
document.addEventListener('click', __stay, true);
let __n = 0;
for (const el of Array.from(document.querySelectorAll('[role=tab][aria-selected=false],[aria-expanded=false][aria-controls],' +
     'button[aria-expanded=false],.elementor-tab-title:not(.elementor-active),.accordion-button.collapsed'))) {
  if (__n >= 60) break;
  const b = el.getBoundingClientRect();
  if (!b.width || !b.height || el.closest('nav,header,[role=navigation],[class*=menu],[id*=menu]')) continue;
  try { el.click(); __n++; } catch (e) {}
}
document.removeEventListener('click', __stay, true);
"""

# Accessibility toolbars, cookie banners and chat bubbles: on screen on every page, not part of any page.
WIDGET_SELECTOR = ", ".join(f'[id*="{w}" i], [class*="{w}" i]' for w in (
    "nagish", "userway", "equalweb", "accessibe", "acsb", "a11y", "pojo-accessibility", "enable-toolbar",
    "cookie-banner", "cookie-notice", "cookie-consent", "cookieyes", "cky-consent", "cmplz", "onetrust",
    "gdpr", "moove", "borlabs", "tawk", "joinchat"))

_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")


def markdown_to_text(md: str) -> str:
    """Markdown as plain lines: links keep their text, images go, heading marks stay (the chunker uses them)."""
    text = _MD_LINK.sub(lambda m: "" if m.group(0).startswith("!") else m.group(1), md or "")
    return re.sub(r"[ \t]+\n", "\n", text)


class Crawl4AIReader:
    """Pages read with Crawl4AI. Same interface as BrowserReader."""

    def __init__(self, user_agent: str, language: str = "he"):
        self.user_agent = user_agent
        self.language = language
        self._crawler = None
        self.pages_read = 0

    async def __aenter__(self) -> "Crawl4AIReader":
        from crawl4ai import AsyncWebCrawler, BrowserConfig

        cfg = BrowserConfig(headless=True, verbose=False, text_mode=True, user_agent=self.user_agent,
                            headers={"Accept-Language": accept_language(self.language)})
        self._crawler = AsyncWebCrawler(config=cfg)
        await self._crawler.start()
        return self

    async def __aexit__(self, *exc) -> None:
        if self._crawler is not None:
            try:
                await self._crawler.close()
            except Exception:  # noqa: BLE001
                pass

    def _run_config(self):
        from crawl4ai import CacheMode, CrawlerRunConfig
        from crawl4ai.content_filter_strategy import PruningContentFilter
        from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator

        return CrawlerRunConfig(
            cache_mode=CacheMode.BYPASS, wait_until="domcontentloaded", page_timeout=NAV_TIMEOUT_MS,
            scan_full_page=True, scroll_delay=0.2, remove_overlay_elements=True, process_iframes=True,
            js_code=[EXPAND_STATEMENTS], delay_before_return_html=1.0, verbose=False,
            excluded_selector=WIDGET_SELECTOR,
            markdown_generator=DefaultMarkdownGenerator(
                content_filter=PruningContentFilter(threshold=0.45),
                options={"ignore_images": True, "body_width": 0}))

    async def read(self, url: str) -> RenderedPage | None:
        try:
            r = await self._crawler.arun(url, config=self._run_config())
        except Exception as exc:  # noqa: BLE001
            log.info("crawl4ai could not read %s: %s", url, str(exc)[:160])
            return None
        status = int(getattr(r, "status_code", 0) or 0)
        if not getattr(r, "success", False) or not r.html:
            return RenderedPage(url=getattr(r, "redirected_url", None) or url, status=status or 599, html="", visible_text="")
        md = r.markdown
        fit = (getattr(md, "fit_markdown", "") or "") if md is not None else ""
        raw = (getattr(md, "raw_markdown", "") or str(md or "")) if md is not None else ""
        links = [l.get("href") for kind in ("internal", "external") for l in (r.links or {}).get(kind, [])
                 if isinstance(l, dict) and l.get("href")]
        self.pages_read += 1
        return RenderedPage(url=getattr(r, "redirected_url", None) or r.url or url, status=status or 200, html=r.html,
                            visible_text=markdown_to_text(fit or raw), links=links, markdown=fit or raw)


class ThreadedReader:
    """Runs a reader on its own thread and event loop (a Proactor loop on Windows), so the browser can start
    whatever loop the web server uses. `await reader.read(url)` works from the server's loop as usual."""

    def __init__(self, inner):
        self.inner = inner
        self.kind = "crawl4ai" if isinstance(inner, Crawl4AIReader) else "browser"
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    @property
    def pages_read(self) -> int:
        return self.inner.pages_read

    def _call(self, coro):
        return asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, self._loop))

    async def __aenter__(self) -> "ThreadedReader":
        self._loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="page-reader", daemon=True)
        self._thread.start()
        try:
            await self._call(self.inner.__aenter__())
        except BaseException:
            await self._stop()
            raise
        return self

    async def read(self, url: str) -> RenderedPage | None:
        return await self._call(self.inner.read(url))

    async def _stop(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
            await asyncio.to_thread(self._thread.join, 5)
            self._loop = None

    async def __aexit__(self, *exc) -> None:
        try:
            if self._loop is not None:
                await self._call(self.inner.__aexit__(None, None, None))
        except Exception:  # noqa: BLE001
            pass
        await self._stop()


def make_reader(kind: str, user_agent: str, language: str = "he") -> ThreadedReader:
    user_agent = browser_user_agent(user_agent)  # a real Chrome name ("HeadlessChrome" is often refused)
    """kind: "crawl4ai" or "browser" (our own). "auto" = Crawl4AI when it is installed."""
    if kind in ("auto", "crawl4ai") and has_crawl4ai():
        return ThreadedReader(Crawl4AIReader(user_agent, language))
    return ThreadedReader(BrowserReader(user_agent, language))


_WORD = re.compile(r"[\w֐-׿]{2,}")


def missing_lines(visible_text: str, stored_text: str, limit: int = 6000) -> list[str]:
    """Lines shown on screen that the extractor left out (contact boxes, short facts, tab contents)."""
    have = re.sub(r"\s+", " ", stored_text or "")
    out, total, seen = [], 0, set()
    for line in (visible_text or "").splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if len(line) < 8 or len(_WORD.findall(line)) < 2 or line in seen or line in have:
            continue
        seen.add(line)
        out.append(line)
        total += len(line)
        if total >= limit:
            break
    return out


def coverage(visible_text: str, stored_text: str) -> float | None:
    """Share (0..1) of the words visible on the page that the bot stored. None when the page shows no text."""
    seen = _WORD.findall((visible_text or "").lower())
    if len(seen) < 15:
        return None
    have = set(_WORD.findall((stored_text or "").lower()))
    return round(sum(1 for w in seen if w in have) / len(seen), 3)


_SCRIPT_RE = re.compile(r"<script\b[^>]*>.*?</script>|<style\b[^>]*>.*?</style>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
JS_MARKERS = ("__NEXT_DATA__", "id=\"__nuxt\"", "ng-app", "data-reactroot", "wix-warmup-data", "window.__INITIAL_STATE__",
              "enable javascript", "javascript is required", "אנא אפשרו javascript", "<div id=\"root\"></div>",
              "<div id=\"app\"></div>")


def page_looks_incomplete(html: str) -> bool:
    """Cheap test on a plain download: little visible text, or the signs of a page built by JavaScript."""
    if not html:
        return True
    low = html[:400000].lower()
    if any(m.lower() in low for m in JS_MARKERS):
        return True
    text = _TAG_RE.sub(" ", _SCRIPT_RE.sub(" ", html))
    words = len(_WORD.findall(text))
    scripts = len(re.findall(r"<script\b", low))
    return words < 120 or (scripts >= 15 and words < 400)


def needs_browser(plain_text: str, rendered_text: str, plain_links: int, rendered_links: int) -> bool:
    """Decided on the start page: does the site show much more in a browser than in a plain download?"""
    a, b = len(_WORD.findall(plain_text or "")), len(_WORD.findall(rendered_text or ""))
    return b > max(40, a * 1.3) or rendered_links > max(8, plain_links * 1.5)


async def probe(url: str, user_agent: str, kind: str = "browser") -> RenderedPage | None:
    """Reads one page with one reader (used by the "test a page" tool and the comparison)."""
    async with make_reader(kind, user_agent) as br:
        return await br.read(url)

