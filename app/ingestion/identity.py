"""How the crawler introduces itself to a site.

Many sites (and the firewalls in front of them) refuse requests that do not look like a browser: a bare
"SmartWebsiteChatBot/0.1" with no Accept header often gets HTTP 403 on some pages. The crawler therefore
sends the headers a current Chrome sends, and keeps the bot's own name at the end of the User-Agent so a
site owner can still see who is reading. robots.txt rules are always checked against the bot's own name.
"""
from __future__ import annotations

CHROME_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
             "Chrome/143.0.0.0 Safari/537.36")
ACCEPT_HTML = "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"


def browser_user_agent(name: str | None) -> str:
    """'SmartWebsiteChatBot/0.1' -> Chrome's User-Agent followed by the bot's name.
    A value that already starts with 'Mozilla/' (set by hand for a site) is used exactly as given."""
    name = (name or "").strip()
    if not name:
        return CHROME_UA
    if name.startswith("Mozilla/"):
        return name
    return f"{CHROME_UA} {name}"


def accept_language(language: str = "he") -> str:
    return "he-IL,he;q=0.9,en;q=0.8" if (language or "he") == "he" else "en-US,en;q=0.9,he;q=0.8"


def browser_headers(name: str | None, language: str = "he", referer: str | None = None) -> dict[str, str]:
    """The headers of a normal visit in Chrome, for plain downloads of a site's pages."""
    headers = {
        "User-Agent": browser_user_agent(name),
        "Accept": ACCEPT_HTML,
        "Accept-Language": accept_language(language),
        "Upgrade-Insecure-Requests": "1",
    }
    if referer:
        headers["Referer"] = referer
    return headers
