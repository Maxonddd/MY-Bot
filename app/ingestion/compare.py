"""Comparing the ways of reading a page, with one shared yardstick.

For every page the same reference is taken: the text a visitor sees on screen (a hidden browser, menus,
header and footer left out). Each reading method is then scored by *coverage*: the share of the words on
screen that ended up in the text the bot would store.

Methods:
  plain     - a plain download + our extractor (the original scanner)
  browser   - our own hidden-browser reader + our extractor + the on-screen lines it left out
  crawl4ai  - Crawl4AI (open source) + our extractor + the lines of its main-content Markdown it left out

Used by the "test a page" tool in the dashboard and by:
    python -m app.cli compare <bot id or https://address> --pages 20 --out compare_results
which writes report.csv (per page and method), summary.txt and the text of every page per method,
so you can open the files and see exactly what the bot would read.
"""
from __future__ import annotations

import asyncio
import csv
import logging
import re
import time
from pathlib import Path

import httpx

from app.ingestion import browser
from app.ingestion.extractor import extract_html
from app.ingestion.identity import browser_headers
from app.nlp.text import clean_whitespace

log = logging.getLogger(__name__)

METHODS = ("plain", "browser", "crawl4ai")
METHOD_NAMES = {"plain": "הורדה רגילה (השיטה המקורית)", "browser": "דפדפן נסתר (שלנו)", "crawl4ai": "Crawl4AI"}


def _words(text: str) -> int:
    return len(browser._WORD.findall(text or ""))


def stored_text(html: str, url: str, extra_source: str = "") -> str:
    """What the scan would store for this page: our extractor, plus lines from extra_source it left out."""
    text = extract_html(html, url).text if html else ""
    if extra_source:
        miss = browser.missing_lines(extra_source, text)
        if miss:
            text = clean_whitespace(text + "\n\n" + "\n".join(miss))
    return text


class Comparer:
    """Opens each reader once and compares page after page."""

    def __init__(self, user_agent: str, methods=METHODS, language: str = "he"):
        self.ua = user_agent
        self.language = language
        self.methods = [m for m in methods if m != "crawl4ai" or browser.has_crawl4ai()]
        self.skipped = [m for m in methods if m not in self.methods]
        self._readers: dict[str, browser.ThreadedReader] = {}
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "Comparer":
        self._client = httpx.AsyncClient(headers=browser_headers(self.ua, self.language),
                                         timeout=30, follow_redirects=True)
        # the reference is always our own browser; Crawl4AI only when it is compared
        kinds = {"browser"} | ({"crawl4ai"} if "crawl4ai" in self.methods else set())
        for kind in kinds:
            r = browser.make_reader(kind, self.ua, self.language)
            try:
                await r.__aenter__()
                self._readers[kind] = r
            except Exception as exc:  # noqa: BLE001
                log.warning("%s reader could not start: %s", kind, str(exc)[:200])
                if kind in self.methods:
                    self.methods.remove(kind)
                    self.skipped.append(kind)
        return self

    async def __aexit__(self, *exc) -> None:
        for r in self._readers.values():
            await r.__aexit__(None, None, None)
        if self._client is not None:
            await self._client.aclose()

    async def page(self, url: str) -> dict:
        out: dict = {"url": url, "methods": {}, "skipped": list(self.skipped)}
        reference = ""
        ref_page = None
        if "browser" in self._readers:
            t = time.perf_counter()
            ref_page = await self._readers["browser"].read(url)
            ref_secs = time.perf_counter() - t
            if ref_page is not None and ref_page.status < 400:
                reference = ref_page.visible_text
        out["reference_words"] = _words(reference)
        for m in self.methods:
            t = time.perf_counter()
            text, status, error = "", 0, ""
            try:
                if m == "plain":
                    resp = await self._client.get(url)
                    status = resp.status_code
                    if status == 200:
                        text = stored_text(resp.text, url)
                elif m == "browser":
                    p = ref_page
                    status = p.status if p else 0
                    if p and p.html:
                        text = stored_text(p.html, url, p.visible_text)
                else:
                    p = await self._readers[m].read(url)
                    status = p.status if p else 0
                    if p and p.html:
                        text = stored_text(p.html, url, p.visible_text)
            except Exception as exc:  # noqa: BLE001
                error = str(exc)[:200]
            secs = (ref_secs if m == "browser" and ref_page is not None else time.perf_counter() - t)
            cov = browser.coverage(reference, text) if reference else None
            out["methods"][m] = {"status": status, "words": _words(text), "chars": len(text),
                                 "coverage": cov, "seconds": round(secs, 2), "text": text, "error": error}
        return out


async def compare_one(url: str, user_agent: str) -> dict:
    async with Comparer(user_agent) as c:
        return await c.page(url)


def _slug(url: str) -> str:
    s = re.sub(r"^https?://", "", url).strip("/")
    return (re.sub(r"[^\w\-.]+", "_", s) or "index")[:120]


async def compare_site(urls: list[str], user_agent: str, out_dir: Path) -> dict:
    """Runs the comparison on a list of pages and writes the report files. Returns the summary."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rows, per_method = [], {}
    async with Comparer(user_agent) as c:
        methods = list(c.methods)
        for i, url in enumerate(urls, 1):
            log.info("[%d/%d] %s", i, len(urls), url)
            res = await c.page(url)
            for m, r in res["methods"].items():
                rows.append({"url": url, "method": m, "status": r["status"], "reference_words": res["reference_words"],
                             "words": r["words"], "coverage": "" if r["coverage"] is None else r["coverage"],
                             "seconds": r["seconds"], "error": r["error"]})
                (out_dir / m).mkdir(exist_ok=True)
                (out_dir / m / f"{i:03d}_{_slug(url)}.txt").write_text(f"{url}\n\n{r['text']}", encoding="utf-8")
                pm = per_method.setdefault(m, {"coverage": [], "words": 0, "seconds": 0.0, "failed": 0})
                if r["coverage"] is not None:
                    pm["coverage"].append(r["coverage"])
                pm["words"] += r["words"]
                pm["seconds"] += r["seconds"]
                pm["failed"] += 0 if r["words"] else 1
    with open(out_dir / "report.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["url"])
        w.writeheader()
        w.writerows(rows)
    summary = {}
    lines = [f"Pages compared: {len(urls)}", ""]
    for m in methods:
        pm = per_method.get(m, {"coverage": [], "words": 0, "seconds": 0, "failed": 0})
        cov = sum(pm["coverage"]) / len(pm["coverage"]) if pm["coverage"] else None
        summary[m] = {"coverage": round(cov, 3) if cov is not None else None, "words": pm["words"],
                      "seconds_per_page": round(pm["seconds"] / max(1, len(urls)), 2), "empty_pages": pm["failed"]}
        lines.append(f"{m:9s} coverage {('%.1f%%' % (cov * 100)) if cov is not None else '-':>7}   words {pm['words']:>8}"
                     f"   {summary[m]['seconds_per_page']:>5}s/page   empty pages {pm['failed']}")
    lines += ["", "coverage = share of the words shown on screen (hidden browser, without menus, header and footer)",
              "that ended up in the text the bot stores. Texts per method are in the folders next to this file."]
    (out_dir / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


async def site_urls(site, limit: int) -> list[str]:
    """The first pages of a site, found by the normal (plain) crawler: home page first."""
    from app.ingestion.crawler import Crawler

    site = site.model_copy(deep=True)
    site.crawl.max_pages = limit
    urls = []
    async for doc in Crawler(site).crawl():
        urls.append(doc.url)
        if len(urls) >= limit:
            break
    return urls or [site.base_url]


def run_cli(target: str, pages: int, out: str) -> None:
    from app.config import get_settings
    from app.sites.registry import get_registry
    from app.sites.schemas import SiteConfig

    settings = get_settings()
    site = get_registry().get(target)
    if site is None:
        if not target.startswith(("http://", "https://")):
            raise SystemExit(f"No bot '{target}'. Give a bot id or a full https:// address.")
        site = SiteConfig(id="compare", name=target, public_key="compare", base_url=target)
    ua = site.crawl.user_agent or settings.crawler_user_agent

    async def go():
        urls = await site_urls(site, pages)
        print(f"Comparing {len(urls)} pages of {site.base_url} ...")
        return await compare_site(urls, ua, Path(out))

    summary = asyncio.run(go())
    print((Path(out) / "summary.txt").read_text(encoding="utf-8"))
    print(f"Files: {Path(out).resolve()}")
    return summary
