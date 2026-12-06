"""Reading pages like a visitor sees them, and measuring how much of the screen text the bot keeps."""
import asyncio
from pathlib import Path

import pytest

from app.ingestion import browser
from app.ingestion.compare import stored_text

JS_PAGE = (Path(__file__).resolve().parent.parent / "demo" / "jstest" / "index.html").as_uri()


def test_coverage_and_missing_lines():
    screen = "מרכז השירות פתוח בימים ראשון עד חמישי\nהטלפון של המוקד הוא 03-5551234 בכל שעות הפעילות\n" * 2
    assert browser.coverage(screen, "") == 0.0
    assert browser.coverage(screen, screen) == 1.0
    assert browser.coverage("שתי מילים", "x") is None  # too little text to judge
    miss = browser.missing_lines(screen, "מרכז השירות פתוח בימים ראשון עד חמישי")
    assert miss == ["הטלפון של המוקד הוא 03-5551234 בכל שעות הפעילות"]


def test_markdown_to_text_keeps_link_words():
    assert browser.markdown_to_text("ראו [שכר לימוד](https://x.co/t) ![לוגו](a.png)") == "ראו שכר לימוד "


def test_needs_browser():
    assert browser.needs_browser("טוען", "מילה " * 200, 2, 30)
    assert not browser.needs_browser("מילה " * 200, "מילה " * 210, 30, 31)


def test_stored_text_adds_screen_lines():
    html = "<html><body><main><p>טקסט ראשי של העמוד עם כמה מילים</p></main></body></html>"
    out = stored_text(html, "https://x.co", "טקסט ראשי של העמוד עם כמה מילים\nשעות פתיחה: ראשון עד חמישי 8 עד 17")
    assert "שעות פתיחה" in out


def _launch_or_skip(kind):
    async def go():
        async with browser.make_reader(kind, "test-bot") as r:
            return await r.read(JS_PAGE)
    try:
        return asyncio.run(go())
    except Exception as exc:  # noqa: BLE001  (no Chromium on this machine)
        pytest.skip(f"browser not available: {exc}")


@pytest.mark.parametrize("kind", ["browser", "crawl4ai"])
def test_reader_sees_javascript_content_and_tabs(kind):
    if kind == "crawl4ai" and not browser.has_crawl4ai():
        pytest.skip("crawl4ai not installed")
    page = _launch_or_skip(kind)
    assert page is not None and page.html
    text = stored_text(page.html, JS_PAGE, page.visible_text)
    assert "03-5551234" in text  # written by JavaScript after the page loaded
    assert "שלושים יום" in text  # inside a tab that loads only when it is opened
    assert "ארבעה עשר יום" in text  # inside <details>
    plain = stored_text(Path(JS_PAGE.replace("file://", "")).read_text(encoding="utf-8"), JS_PAGE)
    assert "03-5551234" not in plain  # a plain download sees only the empty template
