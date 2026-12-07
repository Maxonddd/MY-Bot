"""On a phone, the dashboard's test chat fills the screen. After the phone's Back (or the chat's X) the chat is
closed, the frame shrinks back to the corner, and the menu button and the chat can be used again. Runs the real
dashboard in a headless phone browser; skipped where no browser is installed."""
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "test-admin-token"

playwright = pytest.importorskip("playwright.sync_api")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server():
    port, tmp = _free_port(), tempfile.mkdtemp(prefix="chatbot-mobile-")
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp}/m.db", "PUBLIC_BASE_URL": f"http://127.0.0.1:{port}",
           "ADMIN_TOKEN": TOKEN, "ADMIN_TOKEN_ANYWHERE": "1", "DISABLE_SCHEDULER": "1"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            if httpx.get(base + "/admin/", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    else:
        proc.kill()
        pytest.skip("the server did not start")
    yield base
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture()
def phone(server):
    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception as e:  # no browser installed here
            pytest.skip(f"no browser: {e}")
        ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
                                  device_scale_factor=2)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server + "/admin/#tickets")
        page.fill("input[type=password]", TOKEN)
        page.keyboard.press("Enter")
        page.wait_for_function("() => !!document.getElementById('menuBtn') && document.body.offsetParent !== undefined")
        ok = page.locator("#wnOk")
        try:
            ok.click(timeout=2500)
        except Exception:
            pass
        page.goto(server + "/admin/#sites")
        page.wait_for_function("() => { const f = document.getElementById('botTry'); return f && !f.hidden && f.dataset.src; }")
        chat = page.frame_locator("#botTry")
        chat.locator("button.launcher").wait_for(timeout=15000)
        yield page, chat, errors
        browser.close()


def _open_chat(page, chat):
    chat.locator("button.launcher").tap()
    page.wait_for_function("() => document.getElementById('botTry').classList.contains('open')")
    chat.locator(".panel.shown").wait_for(timeout=5000)


def _menu_works(page):
    page.wait_for_function("() => !document.getElementById('botTry').classList.contains('open')")
    box = page.locator("#botTry").bounding_box()
    assert box["width"] <= 120 and box["height"] <= 120  # back in the corner, not over the page
    page.locator("#menuBtn").tap(timeout=3000)  # fails if something covers the button
    assert page.locator("#menuBtn").get_attribute("aria-expanded") == "true"
    page.keyboard.press("Escape")


def test_back_closes_the_chat_and_the_menu_still_works(phone):
    page, chat, errors = phone
    _open_chat(page, chat)
    page.go_back()
    chat.locator(".panel.shown").wait_for(state="detached", timeout=5000)
    assert page.evaluate("location.hash") == "#sites"  # only the chat closed, the page stayed
    _menu_works(page)
    if page.locator("#menuBtn").get_attribute("aria-expanded") == "true":
        page.locator("#menuBtn").tap()
    _open_chat(page, chat)  # and the chat opens again
    assert not errors, errors


def test_the_x_closes_the_chat_without_an_extra_back(phone):
    page, chat, errors = phone
    depth = page.evaluate("history.length")
    _open_chat(page, chat)
    chat.locator(".panel.shown .head button[aria-label]").last.tap()
    _menu_works(page)
    page.wait_for_timeout(300)
    assert page.evaluate("location.hash") == "#sites"  # the step added on opening was taken back, once
    assert page.evaluate("history.state && history.state.scbChat") in (None, False)
    page.go_back()  # the next Back leaves the page as usual: to the page before
    page.wait_for_timeout(500)
    assert page.evaluate("location.hash") == "#tickets"
    assert page.evaluate("history.length") >= depth
    assert not errors, errors


def test_if_the_chat_page_reloads_while_open_the_frame_shrinks(phone):
    """Whatever ends the chat (here its page reloads), the frame goes back to the corner and the step added
    on opening is taken back."""
    page, chat, errors = phone
    _open_chat(page, chat)
    page.evaluate("document.getElementById('botTry').contentWindow.location.reload()")
    _menu_works(page)
    page.wait_for_timeout(300)
    assert page.evaluate("history.state && history.state.scbChat") in (None, False)
    assert page.evaluate("location.hash") == "#sites"
    chat.locator("button.launcher").wait_for(timeout=15000)
    _open_chat(page, chat)
    assert not errors, errors


def test_the_theme_button_reloads_the_chat_without_a_history_step(phone):
    page, chat, errors = phone
    before, src = page.evaluate("history.length"), page.evaluate("document.getElementById('botTry').dataset.src")
    page.evaluate("document.getElementById('themeBtn').click()")
    page.wait_for_function("s => document.getElementById('botTry').dataset.src !== s", arg=src)
    chat.locator("button.launcher").wait_for(timeout=15000)
    assert page.evaluate("history.length") == before
    _open_chat(page, chat)
    page.go_back()
    _menu_works(page)
    assert page.evaluate("location.hash") == "#sites"
    assert not errors, errors
