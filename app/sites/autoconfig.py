"""Create a site configuration automatically from just a URL ("connect any website").

Fetches the home page (when reachable) to learn the real address after redirects, the site's
name and language, and writes config/sites/<id>.yaml with sensible defaults. Everything can be
edited later in the YAML file (departments, contact cards, metadata rules, widget texts).
"""
from __future__ import annotations

import logging
import re
import secrets
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from app.config import get_settings
from app.sites.schemas import CrawlConfig, HandoffConfig, SiteConfig, WidgetConfig

log = logging.getLogger(__name__)

DEFAULT_EXCLUDES = ["/wp-admin", "/wp-login", "/wp-json", "/login", "/signin", "/logout", "/cart", "/checkout",
                    "/my-account", "/search", "/feed", "/tag/", "/author/", "/xmlrpc.php"]


def _normalize(url: str) -> str:
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    p = urlparse(url)
    return f"{p.scheme.lower()}://{p.netloc.lower()}{p.path or '/'}"


def slug_from_url(url: str) -> str:
    host = urlparse(url).hostname or "site"
    host = host[4:] if host.startswith("www.") else host
    return re.sub(r"[^a-z0-9]+", "-", host.lower()).strip("-")[:60] or "site"


def probe(url: str, user_agent: str | None = None, timeout: float = 15.0) -> dict:
    """Best effort: final URL after redirects, <title>, html lang. Never raises."""
    info = {"final_url": url, "title": "", "lang": "", "error": ""}
    try:
        from app.ingestion.identity import browser_headers

        headers = browser_headers(user_agent or get_settings().crawler_user_agent)
        r = httpx.get(url, headers=headers, timeout=timeout, follow_redirects=True)
        info["final_url"] = str(r.url)
        if r.status_code != 200:
            info["error"] = f"HTTP {r.status_code}"
            return info
        soup = BeautifulSoup(r.text, "lxml")
        og = soup.find("meta", attrs={"property": "og:site_name"})
        title = (og.get("content") if og else "") or (soup.title.get_text(strip=True) if soup.title else "")
        info["title"] = re.split(r"\s[|\-–—]\s", title)[-1].strip() if title else ""
        info["lang"] = ((soup.html.get("lang") if soup.html else "") or "")[:2].lower()
    except httpx.HTTPError as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
    return info


def make_site_config(url: str, *, name: str | None = None, site_id: str | None = None, max_pages: int | None = None,
                     language: str | None = None, include_path: str | None = None,
                     user_agent: str | None = None, check: bool = True) -> tuple[SiteConfig, dict]:
    url = _normalize(url)
    info = probe(url, user_agent) if check else {"final_url": url, "title": "", "lang": "", "error": ""}
    base = _normalize(info["final_url"])
    p = urlparse(base)
    lang = language or (info["lang"] if info["lang"] in ("he", "en") else "he")
    title = name or info["title"] or (p.hostname or "website")
    if include_path is None:
        # https://site/he/ -> crawl only under /he/ ; https://site/ or https://site/index.html -> whole site
        include_path = p.path if p.path.endswith("/") else (p.path.rsplit("/", 1)[0] + "/")
    origin = f"{p.scheme}://{p.netloc}"
    origins = ["{PUBLIC_BASE_URL}", origin]
    bare = p.netloc[4:] if p.netloc.startswith("www.") else f"www.{p.netloc}"
    origins.append(f"{p.scheme}://{bare}")

    section = re.sub(r"[^a-z0-9]+", "-", (include_path or "/").lower()).strip("-")[:40]
    site = SiteConfig(
        id=site_id or (slug_from_url(base) + (f"-{section}" if section else "")),
        name=title,
        public_key="pk_" + secrets.token_urlsafe(12).replace("-", "").replace("_", "")[:16],
        base_url=base,
        allowed_origins=origins,
        default_language=lang,
        crawl=CrawlConfig(
            start_urls=[base],
            include_paths=[include_path or "/"],
            exclude_paths=DEFAULT_EXCLUDES,
            max_pages=max_pages,
            user_agent=user_agent,
        ),
        widget=WidgetConfig(
            title={"he": f"העוזר של {title}", "en": f"{title} assistant"},
            welcome={"he": f"שלום! אני העוזר הדיגיטלי של {title}. אפשר לשאול אותי כל שאלה על המידע שבאתר.",
                     "en": f"Hi! I'm the {title} assistant. Ask me anything about the information on this website."},
        ),
        handoff=HandoffConfig(collect_fields=["name", "phone", "email"]),
    )
    return site, info
