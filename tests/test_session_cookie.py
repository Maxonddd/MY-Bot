"""Security, stage 2: the dashboard's session in an HttpOnly cookie, CSRF protection, and no CORS for the dashboard's API."""
import pytest
from fastapi.testclient import TestClient

from app.api import routes_auth
from app.config import get_settings
from app.main import app
from tests.test_bot_features import ADMIN

PASSWORD = "Secret1234"
CSRF = {"X-CSRF": "1"}


@pytest.fixture(scope="module")
def account(ingested):
    with TestClient(app) as c:
        r = c.post("/api/v1/admin/users", headers=ADMIN, json={"username": "cookie-user", "password": PASSWORD, "role": "manager"})
        assert r.status_code == 200, r.text
        yield r.json()
        c.delete(f"/api/v1/admin/users/{r.json()['id']}", headers=ADMIN)


@pytest.fixture(autouse=True)
def no_lockout():
    routes_auth._fails.clear()
    routes_auth._recent_fails.clear()


def browser(**kw):
    """A fresh browser: its own cookie jar."""
    return TestClient(app, **kw)


def sign_in(c, username="cookie-user", password=PASSWORD, **headers):
    return c.post("/api/v1/auth/login", json={"username": username, "password": password, "cookie": True}, headers=headers)


def test_the_session_is_an_httponly_cookie_not_in_the_page(account):
    c = browser()
    r = sign_in(c)
    assert r.status_code == 200 and "token" not in r.json()  # the page never gets the session
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("sb_session=") and "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert "Max-Age=43200" in cookie and "Secure" not in cookie  # plain http (localhost, local network)
    assert c.get("/api/v1/admin/me").json()["username"] == "cookie-user"
    # scripts still get a token in the answer when they do not ask for the cookie
    assert "token" in c.post("/api/v1/auth/login", json={"username": "cookie-user", "password": PASSWORD}).json()


def test_over_https_the_cookie_is_secure_and_bound_to_the_host(account):
    c = browser(base_url="https://bot.example.org")
    r = sign_in(c)
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("__Host-sb_session=") and "Secure" in cookie and "Path=/" in cookie and "Domain" not in cookie
    assert c.get("/api/v1/admin/me").status_code == 200
    # behind the share link the server itself sees http, and learns https from the tunnel's headers
    behind = sign_in(browser(), **{"X-Forwarded-Proto": "https"})
    assert behind.headers["set-cookie"].startswith("__Host-sb_session=")


def test_changes_with_the_cookie_need_the_csrf_header_and_this_site(account):
    c = browser()
    sign_in(c)
    beat = {"name": "cookie-user", "available": True}  # a small change any signed-in user may make
    seen = lambda **h: c.post("/api/v1/admin/agents/heartbeat", json=beat, headers=h).status_code
    assert c.get("/api/v1/admin/me").status_code == 200  # reading needs nothing more
    assert seen() == 403  # a form or script on another site cannot add the header
    assert seen(**CSRF) == 200
    assert seen(**CSRF, Origin="https://evil.example") == 403
    assert seen(**CSRF, **{"Sec-Fetch-Site": "cross-site"}) == 403
    assert seen(**CSRF, Origin="http://testserver", **{"Sec-Fetch-Site": "same-origin"}) == 200
    # a script with "Authorization: Bearer" uses no cookie, and needs no header
    tok = c.post("/api/v1/auth/login", json={"username": "cookie-user", "password": PASSWORD}).json()["token"]
    assert browser().post("/api/v1/admin/agents/heartbeat", json=beat,
                          headers={"Authorization": f"Bearer {tok}"}).status_code == 200


def test_sign_in_from_another_site_is_refused(account):
    r = sign_in(browser(), Origin="https://evil.example")
    assert r.status_code == 403 and "set-cookie" not in r.headers


def test_signing_out_ends_the_session_and_clears_the_cookie(account):
    c = browser()
    sign_in(c)
    r = c.post("/api/v1/admin/logout", headers=CSRF)
    assert r.status_code == 200 and 'sb_session=""' in r.headers.get("set-cookie", "")
    assert c.get("/api/v1/admin/me").status_code == 401


def test_admin_token_sign_in_makes_a_session_used_only_on_this_computer(monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_token_anywhere", False)
    local = browser(client=("127.0.0.1", 50000))
    r = sign_in(local, username="", password="test-admin-token")
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin" and "token" not in r.json()
    assert local.get("/api/v1/admin/me").status_code == 200
    # the same session cookie through the share link (forwarded) or from the network: refused
    assert local.get("/api/v1/admin/me", headers={"CF-Connecting-IP": "84.228.1.1"}).status_code == 403
    r = sign_in(browser(client=("192.168.1.20", 50000)), username="", password="test-admin-token")
    assert r.status_code == 403
    assert sign_in(local, username="", password="wrong-token-123").status_code == 401
    assert routes_auth._fails["#admin-token"][0] == 1  # wrong master passwords are counted too


def test_the_dashboard_api_has_no_cors_but_the_widget_api_does(account):
    c = browser()
    pre = c.options("/api/v1/admin/me", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in pre.headers
    login = c.options("/api/v1/auth/login", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in login.headers
    widget = c.get("/api/v1/widget-config?key=pk_demo_college", headers={"Origin": "http://localhost:8000"})
    assert widget.headers.get("access-control-allow-origin") == "*"
