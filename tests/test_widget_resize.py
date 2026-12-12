"""On a computer the open chat can be resized like a window: by its top edge, its inner side edge or the corner
between them. It never gets smaller than 300x380 or bigger than the screen allows, it keeps its size for the
next visit, a double-click on the corner brings back the normal size, and on a phone there are no handles.
Runs the real widget in a headless browser; skipped where no browser is installed."""
import pytest

from tests.test_mobile_back import TOKEN, playwright, server  # noqa: F401  (server is a fixture)


def _browser(pw):
    try:
        return pw.chromium.launch()
    except Exception as e:  # no browser installed here
        pytest.skip(f"no browser: {e}")


def _open(page, base):
    page.goto(base + "/demo/")
    root = page.locator("#smart-chatbot-root")
    root.locator("button.launcher").click()
    root.locator(".panel.shown").wait_for(timeout=10000)
    page.wait_for_timeout(400)  # the opening animation
    return root


def _box(loc):
    b = loc.bounding_box()
    return round(b["width"]), round(b["height"])


def _drag(page, handle, dx, dy):
    b = handle.bounding_box()
    x, y = b["x"] + b["width"] / 2, b["y"] + b["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx / 2, y + dy / 2, steps=4)
    page.mouse.move(x + dx, y + dy, steps=4)
    page.mouse.up()
    page.wait_for_timeout(100)


@pytest.fixture()
def desktop(server):  # noqa: F811
    with playwright.sync_playwright() as pw:
        browser = _browser(pw)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        yield page, server, errors
        browser.close()


def test_dragging_the_corner_resizes_and_the_size_is_kept(desktop):
    page, base, errors = desktop
    root = _open(page, base)
    panel = root.locator(".panel")
    assert _box(panel) == (400, 660)
    corner = root.locator(".rz-corner")
    assert corner.is_visible()
    # the demo bot sits at the right, so its inner side is the left one: left and up = bigger
    _drag(page, corner, -200, -100)
    assert _box(panel) == (600, 760)
    assert page.evaluate("JSON.parse(localStorage.getItem('scb-size:pk_demo_college'))") == {"w": 600, "h": 760}
    # the header and the text box are still inside the chat
    pb = panel.bounding_box()
    for part in (".head", ".foot"):
        b = root.locator(part).bounding_box()
        assert b["y"] >= pb["y"] - 1 and b["y"] + b["height"] <= pb["y"] + pb["height"] + 1
    # closed and opened again, and after a reload: the same size
    root.locator(".head button[aria-label]").last.click()
    root.locator("button.launcher").click()
    root.locator(".panel.shown").wait_for()
    page.wait_for_timeout(400)  # the opening animation scales the chat for a moment
    assert _box(panel) == (600, 760)
    root = _open(page, base)
    assert _box(root.locator(".panel")) == (600, 760)
    assert not errors, errors


def test_the_size_stays_between_the_limits(desktop):
    page, base, _ = desktop
    root = _open(page, base)
    panel, corner = root.locator(".panel"), root.locator(".rz-corner")
    _drag(page, corner, 1000, 1000)  # as small as possible
    assert _box(panel) == (300, 380)
    assert root.locator("textarea").is_visible()
    assert root.locator(".head button[aria-label]").last.is_visible()  # the X
    _drag(page, corner, -2000, -2000)  # as big as possible: 800 wide, 85% of 900 high
    assert _box(panel) == (800, 765)
    b = panel.bounding_box()
    assert b["x"] >= 0 and b["y"] >= 0  # still on the screen


def test_edges_change_one_side_and_double_click_resets(desktop):
    page, base, _ = desktop
    root = _open(page, base)
    panel = root.locator(".panel")
    _drag(page, root.locator(".rz-top"), 0, -80)
    assert _box(panel) == (400, 740)
    _drag(page, root.locator(".rz-side"), -120, 0)
    assert _box(panel) == (520, 740)
    root.locator(".rz-corner").dblclick()
    page.wait_for_timeout(100)
    assert _box(panel) == (400, 660)
    assert page.evaluate("localStorage.getItem('scb-size:pk_demo_college')") is None


def test_a_phone_has_no_handles_and_ignores_a_saved_size(server):  # noqa: F811
    with playwright.sync_playwright() as pw:
        browser = _browser(pw)
        page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        page.goto(server + "/demo/")
        page.evaluate("localStorage.setItem('scb-size:pk_demo_college', JSON.stringify({w: 700, h: 700}))")
        root = page.locator("#smart-chatbot-root")
        root.locator("button.launcher").tap()
        root.locator(".panel.shown").wait_for()
        page.wait_for_timeout(400)
        assert not root.locator(".rz-corner").is_visible()
        assert not root.locator(".rz-top").is_visible()
        w, _ = _box(root.locator(".panel"))
        assert w == 390  # the whole screen
        browser.close()


def test_in_the_dashboard_the_frame_grows_with_the_chat(server):  # noqa: F811
    with playwright.sync_playwright() as pw:
        browser = _browser(pw)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server + "/admin/#tickets")
        page.fill("input[type=password]", TOKEN)
        page.keyboard.press("Enter")
        try:
            page.locator("#wnOk").click(timeout=2500)
        except Exception:
            pass
        page.wait_for_function("() => { const f = document.getElementById('botTry'); return f && !f.hidden && f.dataset.src; }")
        frame = page.frame_locator("#botTry")
        frame.locator("button.launcher").click()
        page.wait_for_function("() => document.getElementById('botTry').classList.contains('open')")
        frame.locator(".panel.rz-on").wait_for(timeout=5000)  # the dashboard told the chat its window size
        page.wait_for_timeout(400)
        panel = frame.locator(".panel")
        assert _box(panel) == (400, 660)
        # the frame sits at the left of the dashboard, so the chat grows to the right
        corner = frame.locator(".rz-corner")
        assert corner.bounding_box()["x"] > panel.bounding_box()["x"] + 300
        _drag(page, corner, 250, -60)
        page.wait_for_timeout(200)
        assert _box(panel) == (650, 720)
        fw, fh = _box(page.locator("#botTry"))
        assert fw >= 650 + 40 and fh >= 720 + 96  # the whole chat fits in the frame
        # closed: the frame is small again
        frame.locator(".head button[aria-label]").last.click()
        page.wait_for_function("() => !document.getElementById('botTry').classList.contains('open')")
        fw, fh = _box(page.locator("#botTry"))
        assert fw <= 120 and fh <= 120
        assert not errors, errors
        browser.close()
