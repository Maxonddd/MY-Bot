"""The visitor's real address behind a proxy (TRUSTED_PROXY: cloudflare / caddy / none).

Behind Caddy or the share link every connection comes from 127.0.0.1. The real address is read only from the
header our own proxy writes, and only when the connection comes from that proxy on this computer, so a visitor
who writes the same headers himself cannot pass as someone else, escape a block or a limit, or lock others out.
"""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import access
from app.api import limits
from app.api.security import _same_origin, client_ip
from app.config import get_settings
from app.main import app
from tests.test_access import _identify, mode  # noqa: F401
from tests.test_new_features import ADMIN, KEY, ORIGIN, client  # noqa: F401

PROXY = ("127.0.0.1", 40000)  # Caddy / cloudflared on the server itself


def _req(host, headers=()):
    return Request({"type": "http", "client": (host, 1),
                    "headers": [(k.lower().encode(), v.encode()) for k, v in headers]})


@pytest.fixture
def proxy(monkeypatch):
    def put(value):
        monkeypatch.setattr(get_settings(), "trusted_proxy", value)
    return put


# ---------- which header counts, and when ----------

def test_cloudflare_reads_only_its_own_header(proxy):
    proxy("cloudflare")
    assert client_ip(_req("127.0.0.1", [("CF-Connecting-IP", "84.228.1.1")])) == "84.228.1.1"
    # X-Forwarded-For is not Cloudflare's header for this
    assert client_ip(_req("127.0.0.1", [("X-Forwarded-For", "84.228.1.1")])) == "127.0.0.1"
    # a visitor reaching the server directly cannot claim another address
    assert client_ip(_req("203.0.113.9", [("CF-Connecting-IP", "84.228.1.1")])) == "203.0.113.9"
    # rubbish in the header is ignored
    assert client_ip(_req("127.0.0.1", [("CF-Connecting-IP", "not-an-ip; drop table")])) == "127.0.0.1"
    assert client_ip(_req("::1", [("CF-Connecting-IP", "2001:db8::7")])) == "2001:db8::7"


def test_caddy_trusts_only_the_address_caddy_added(proxy):
    proxy("caddy")
    assert client_ip(_req("127.0.0.1", [("X-Forwarded-For", "84.228.1.1")])) == "84.228.1.1"
    # the visitor wrote "1.2.3.4" himself; the proxy added the real address at the end
    assert client_ip(_req("127.0.0.1", [("X-Forwarded-For", "1.2.3.4, 84.228.1.1")])) == "84.228.1.1"
    assert client_ip(_req("127.0.0.1", [("X-Forwarded-For", "1.2.3.4"), ("X-Forwarded-For", "84.228.1.1")])) \
        == "84.228.1.1"
    # Cloudflare's header means nothing behind Caddy (a visitor could send it and Caddy passes it on)
    assert client_ip(_req("127.0.0.1", [("CF-Connecting-IP", "1.2.3.4")])) == "127.0.0.1"
    assert client_ip(_req("203.0.113.9", [("X-Forwarded-For", "1.2.3.4")])) == "203.0.113.9"


def test_none_and_unknown_values_ignore_every_header(proxy):
    for value in ("none", "nginx-maybe", ""):
        proxy(value)
        r = _req("127.0.0.1", [("CF-Connecting-IP", "1.2.3.4"), ("X-Forwarded-For", "1.2.3.4")])
        assert client_ip(r) == "127.0.0.1"


def test_forwarded_host_counts_only_from_the_proxy(proxy):
    proxy("caddy")
    evil = [("Host", "bot.example.com"), ("X-Forwarded-Host", "evil.example")]
    assert not _same_origin(_req("203.0.113.9", evil), "https://evil.example")
    assert _same_origin(_req("127.0.0.1", evil), "https://evil.example")  # the proxy says so: believed
    assert _same_origin(_req("203.0.113.9", evil), "https://bot.example.com")


def test_no_code_reads_the_connection_address_on_its_own():
    """Every place that needs the visitor's address goes through client_ip."""
    allowed = {Path("app/api/security.py"), Path("app/api/auth.py")}  # auth: is_local needs the connection itself
    root = Path(__file__).resolve().parent.parent
    for path in (root / "app").rglob("*.py"):
        rel = path.relative_to(root)
        if rel not in allowed:
            assert "request.client" not in path.read_text(encoding="utf-8"), rel


# ---------- through the whole server ----------

def test_a_block_holds_behind_the_proxy_and_cannot_be_dodged(client, proxy):  # noqa: F811
    proxy("caddy")
    client.post("/api/v1/admin/security/blocked", headers=ADMIN, json={"ip": "203.0.113.7"})
    try:
        via = TestClient(app, client=PROXY)
        blocked = via.get(f"/api/v1/widget-config?key={KEY}", headers={**ORIGIN, "X-Forwarded-For": "203.0.113.7"})
        assert blocked.status_code == 403
        # writing another address in front does not help: Caddy's own address is the last one
        dodge = {**ORIGIN, "X-Forwarded-For": "8.8.8.8, 203.0.113.7", "CF-Connecting-IP": "8.8.8.8"}
        assert via.get(f"/api/v1/widget-config?key={KEY}", headers=dodge).status_code == 403
        # another visitor through the same proxy is not affected
        other = via.get(f"/api/v1/widget-config?key={KEY}", headers={**ORIGIN, "X-Forwarded-For": "203.0.113.8"})
        assert other.status_code == 200
    finally:
        for b in client.get("/api/v1/admin/security", headers=ADMIN).json()["blocked"]:
            client.delete(f"/api/v1/admin/security/blocked/{b['id']}", headers=ADMIN)
        limits.reload_blocked()


def test_rate_limits_count_each_visitor_behind_the_proxy(proxy, monkeypatch):
    proxy("cloudflare")
    monkeypatch.setattr(get_settings(), "rate_limit_per_minute", 2)
    for w in (limits.MINUTE, limits.HOUR, limits.CONVERSATION):
        w.hits.clear()
    a = {"CF-Connecting-IP": "84.228.1.1"}
    b = {"CF-Connecting-IP": "84.228.1.2"}
    assert limits.check_chat(client_ip(_req("127.0.0.1", a.items())), "demo-college", "") is None
    assert limits.check_chat(client_ip(_req("127.0.0.1", a.items())), "demo-college", "") is None
    assert limits.check_chat(client_ip(_req("127.0.0.1", a.items())), "demo-college", "") is not None
    # the next visitor through the same tunnel still gets answers
    assert limits.check_chat(client_ip(_req("127.0.0.1", b.items())), "demo-college", "") is None
    for w in (limits.MINUTE, limits.HOUR, limits.CONVERSATION):
        w.hits.clear()


def test_a_wrong_id_number_locks_only_that_visitor(client, mode, proxy):  # noqa: F811
    """Before the fix the ID-number lock used the connection address: behind a proxy, one visitor's wrong
    guesses locked every visitor of the bot."""
    proxy("caddy")
    mode("identify")
    via = TestClient(app, client=PROXY)
    guesser = {**ORIGIN, "X-Forwarded-For": "84.228.1.1"}
    for _ in range(access.MAX_FAILS):
        via.post("/api/v1/access/identify", json={"site_key": KEY, "id_number": "123456789"}, headers=guesser)
    locked = via.post("/api/v1/access/identify", json={"site_key": KEY, "id_number": "123456782"}, headers=guesser)
    assert locked.status_code == 429
    honest = {**ORIGIN, "X-Forwarded-For": "84.228.1.2"}
    ok = via.post("/api/v1/access/identify", json={"site_key": KEY, "id_number": "123456782"}, headers=honest)
    assert ok.status_code == 200
