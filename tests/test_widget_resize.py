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


def _login_dashboard(page, base):
    page.goto(base + "/admin/#tickets")
    page.fill("input[type=password]", TOKEN)
    page.keyboard.press("Enter")
    try:
        page.locator("#wnOk").click(timeout=2500)
    except Exception:
        pass
    page.wait_for_function("() => { const f = document.getElementById('botTry'); return f && !f.hidden && f.dataset.src; }")


REC = """() => { const p = document.getElementById('smart-chatbot-root').shadowRoot.querySelector('.panel');
    window.__boxes = []; window.__rec = true;
    (function tick() { if (!window.__rec) return; const r = p.getBoundingClientRect();
      const o = window.frameElement ? window.frameElement.getBoundingClientRect() : {x: 0, y: 0};  // on screen
      window.__boxes.push({x: r.x + o.x, y: r.y + o.y, width: r.width, height: r.height}); requestAnimationFrame(tick); })(); }"""


def _steady_drag(page, handle, dx, dy, ctx=None, steps=24):
    """Drags in small steps while the page itself records the chat's box on every frame it draws."""
    ctx = ctx or page
    ctx.evaluate(REC)
    b = handle.bounding_box()
    x, y = b["x"] + b["width"] / 2, b["y"] + b["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    for i in range(1, steps + 1):
        page.mouse.move(x + dx * i / steps, y + dy * i / steps)
        page.wait_for_timeout(16)
    page.mouse.up()
    page.wait_for_timeout(400)
    boxes = ctx.evaluate("() => { window.__rec = false; return window.__boxes; }")
    assert len(boxes) > steps / 2
    return boxes


def _assert_steady(boxes, grow_w, grow_h, fixed_edge):
    ws = [round(b["width"]) for b in boxes]
    hs = [round(b["height"]) for b in boxes]
    # never back and forth: every frame is at least as big as the one before (or as small, when shrinking)
    for a, b in zip(ws, ws[1:]):
        assert (b >= a) if grow_w else (b <= a), ws
    for a, b in zip(hs, hs[1:]):
        assert (b >= a) if grow_h else (b <= a), hs
    # the edge away from the handle stays where it was
    edges = [round(b["x"] if fixed_edge == "left" else b["x"] + b["width"]) for b in boxes]
    assert max(edges) - min(edges) <= 1, edges
    bottoms = [round(b["y"] + b["height"]) for b in boxes]
    assert max(bottoms) - min(bottoms) <= 1, bottoms


def _selected_text(page, frame=None):
    js = """() => { const r = document.getElementById('smart-chatbot-root');
        const a = (window.getSelection() || '').toString();
        const b = r && r.shadowRoot && r.shadowRoot.getSelection ? (r.shadowRoot.getSelection() || '').toString() : '';
        return a + b; }"""
    return (frame or page).evaluate(js)


def test_no_jumping_or_text_selection_while_dragging_on_a_page(desktop):
    page, base, errors = desktop
    root = _open(page, base)
    panel = root.locator(".panel")
    boxes = _steady_drag(page, root.locator(".rz-corner"), -240, -90)
    _assert_steady(boxes, True, True, "right")
    assert _box(panel) == (640, 750)
    assert _selected_text(page) == ""
    boxes = _steady_drag(page, root.locator(".rz-corner"), 200, 150)  # and smaller again
    _assert_steady(boxes, False, False, "right")
    assert _selected_text(page) == ""
    assert not errors, errors


def test_no_jumping_while_dragging_in_the_dashboard(server):  # noqa: F811
    with playwright.sync_playwright() as pw:
        browser = _browser(pw)
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        _login_dashboard(page, server)
        frame = page.frame_locator("#botTry")
        frame.locator("button.launcher").click()
        frame.locator(".panel.rz-on").wait_for(timeout=5000)
        page.wait_for_timeout(400)
        panel = frame.locator(".panel")
        f = next(fr for fr in page.frames if "embed.html" in fr.url)
        boxes = _steady_drag(page, frame.locator(".rz-corner"), 260, -100, ctx=f)
        _assert_steady(boxes, True, True, "left")
        assert _box(panel) == (660, 760)
        boxes = _steady_drag(page, frame.locator(".rz-corner"), -200, 120, ctx=f)
        _assert_steady(boxes, False, False, "left")
        assert _box(panel) == (460, 640)
        fw, fh = _box(page.locator("#botTry"))
        assert (fw, fh) == (560, 760)  # the frame fits the chat exactly
        assert _selected_text(page, f) == "" and _selected_text(page) == ""
        assert not errors, errors
        browser.close()
