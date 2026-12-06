"""Security, stage 1: ADMIN_TOKEN and /docs only on the server's computer, security headers, sign-in lockout per user
name, stronger password hashes, and sessions that end."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.api import auth, routes_auth
from app.config import get_settings
from app.db.models import User, UserSession
from app.db.session import get_session
from app.main import app
from tests.test_bot_features import ADMIN

LOCAL = ("127.0.0.1", 50000)


def _req(host, headers=None):
    return Request({"type": "http", "client": (host, 1), "headers": [(k.encode(), v.encode()) for k, v in (headers or {}).items()]})


@pytest.fixture(scope="module")
def client(ingested):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def strict(monkeypatch):
    """The real rule (tests normally allow ADMIN_TOKEN from anywhere)."""
    monkeypatch.setattr(get_settings(), "admin_token_anywhere", False)


@pytest.fixture
def clock(monkeypatch):
    t = {"now": 1000.0}
    monkeypatch.setattr(routes_auth, "_now", lambda: t["now"])
    routes_auth._fails.clear()
    routes_auth._recent_fails.clear()
    yield t
    routes_auth._fails.clear()
    routes_auth._recent_fails.clear()


@pytest.fixture
def user(client):
    """A real account; removed afterwards."""
    made = []

    def make(name, password="Secret1234", role="agent"):
        r = client.post("/api/v1/admin/users", headers=ADMIN, json={"username": name, "password": password, "role": role})
        assert r.status_code == 200, r.text
        made.append(r.json()["id"])
        return r.json()

    yield make
    for uid in made:
        client.delete(f"/api/v1/admin/users/{uid}", headers=ADMIN)


def _login(client, name, password="Secret1234"):
    return client.post("/api/v1/auth/login", json={"username": name, "password": password})


# ---------- ADMIN_TOKEN and /docs: this computer only ----------

def test_what_counts_as_this_computer():
    assert auth.is_local(_req("127.0.0.1")) and auth.is_local(_req("::1"))
    assert not auth.is_local(_req("192.168.1.20"))  # the local network
    # the share link: cloudflared connects from this computer but says who the visitor is
    assert not auth.is_local(_req("127.0.0.1", {"cf-connecting-ip": "84.228.1.1"}))
    assert not auth.is_local(_req("127.0.0.1", {"x-forwarded-for": "84.228.1.1"}))
    assert not auth.is_local(None)


def test_admin_token_signs_in_only_on_this_computer(strict):
    with TestClient(app, client=LOCAL) as local:
        assert local.get("/api/v1/admin/me", headers=ADMIN).status_code == 200
        shared = local.get("/api/v1/admin/me", headers={**ADMIN, "CF-Connecting-IP": "84.228.1.1"})
        assert shared.status_code == 403 and "רק במחשב" in shared.json()["detail"]
    with TestClient(app, client=("192.168.1.20", 50000)) as lan:
        assert lan.get("/api/v1/admin/me", headers=ADMIN).status_code == 403


def test_api_docs_only_on_this_computer(strict):
    with TestClient(app, client=("192.168.1.20", 50000)) as lan:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert lan.get(path).status_code == 404, path
    with TestClient(app, client=LOCAL) as local:
        assert local.get("/openapi.json").status_code == 200
        assert local.get("/openapi.json", headers={"X-Forwarded-For": "84.228.1.1"}).status_code == 404


def test_weak_admin_token_is_reported(monkeypatch):
    from app.config_check import check_env

    assert auth.admin_token_is_weak("change-me") and auth.admin_token_is_weak("short-one")
    assert not auth.admin_token_is_weak("k3P9xQ2mVt7LwZ8rYc4N")
    monkeypatch.setattr(get_settings(), "admin_token", "change-me")
    assert any("ADMIN_TOKEN" in p for p in check_env())


# ---------- security headers ----------

def test_security_headers(client):
    r = client.get("/admin/")
    assert r.headers["X-Frame-Options"] == "DENY" and "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert "https://fonts.gstatic.com" in r.headers["Content-Security-Policy"]  # the dashboard's font still loads
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["Cache-Control"] == "no-store"
    assert client.get("/api/v1/admin/me", headers=ADMIN).headers["Cache-Control"] == "no-store"
    widget = client.get("/widget.js")
    assert widget.headers["X-Content-Type-Options"] == "nosniff" and "X-Frame-Options" not in widget.headers


# ---------- sign-in lockout per user name ----------

def test_wrong_passwords_lock_the_user_name_for_longer_each_time(client, user, clock):
    user("lock-me")
    for _ in range(routes_auth.LOCK_AFTER):
        assert _login(client, "lock-me", "Wrong1234").status_code == 401
    r = _login(client, "lock-me")  # even the right password waits now
    assert r.status_code == 429 and "30 שניות" in r.json()["detail"]
    assert _login(client, "someone-else", "Wrong1234").status_code == 401  # other user names are not affected
    clock["now"] += 31
    assert _login(client, "lock-me", "Wrong1234").status_code == 401  # the 6th: a minute now
    assert "60 שניות" in _login(client, "lock-me").json()["detail"]
    clock["now"] += 61
    assert _login(client, "LOCK-ME").status_code == 200  # the right password, after the wait (any letter case)
    assert "lock-me" not in routes_auth._fails  # a success clears the count


def test_a_flood_of_wrong_passwords_pauses_all_sign_ins(client, user, clock, monkeypatch):
    user("flood-ok")
    monkeypatch.setattr(routes_auth, "GLOBAL_LIMIT", 3)
    for i in range(3):
        _login(client, f"nobody{i}", "Wrong1234")
    assert _login(client, "flood-ok").status_code == 429
    clock["now"] += routes_auth.GLOBAL_WINDOW + 1
    assert _login(client, "flood-ok").status_code == 200


# ---------- password hashes ----------

def test_old_password_hashes_are_made_stronger_at_the_next_sign_in(client, user, monkeypatch):
    u = user("old-hash")
    monkeypatch.setattr(auth, "ITERATIONS", 1000)
    weak = auth.hash_password("Secret1234")
    monkeypatch.undo()
    with get_session() as s:
        s.get(User, u["id"]).password_hash = weak
        s.commit()
    assert auth.needs_rehash(weak) and weak.split("$")[1] == "1000"
    assert _login(client, "old-hash").status_code == 200
    with get_session() as s:
        stored = s.get(User, u["id"]).password_hash
    assert stored.split("$")[1] == str(auth.ITERATIONS) == "600000" and auth.check_password("Secret1234", stored)


# ---------- sessions that end ----------

def _session_of(token):
    return auth._token_hash(token)


def _move(token, **fields):
    with get_session() as s:
        sess = s.get(UserSession, _session_of(token))
        for k, v in fields.items():
            setattr(sess, k, v)
        s.commit()


def test_sessions_end_after_idle_time_and_after_a_shift(client, user):
    user("shift")
    now = datetime.now(timezone.utc)
    tok = _login(client, "shift").json()["token"]
    me = lambda t: client.get("/api/v1/admin/me", headers={"Authorization": f"Bearer {t}"}).status_code
    assert me(tok) == 200
    _move(tok, last_seen_at=now - auth.SESSION_IDLE - timedelta(minutes=1))
    assert me(tok) == 401  # 2 hours with no request
    tok = _login(client, "shift").json()["token"]
    _move(tok, expires_at=now - timedelta(seconds=1))
    assert me(tok) == 401  # 12 hours after signing in, even if used all along
    tok = _login(client, "shift").json()["token"]
    _move(tok, last_seen_at=None)
    assert me(tok) == 401  # a session from before this version: signs in again once
    with get_session() as s:
        assert s.get(UserSession, _session_of(tok)) is None  # ended sessions are deleted
    with get_session() as s:
        new = s.get(UserSession, _session_of(_login(client, "shift").json()["token"]))
        assert new.expires_at - new.created_at <= auth.SESSION_MAX + timedelta(seconds=5)


def test_changing_your_password_signs_out_your_other_devices(client, user):
    u = user("two-devices", role="manager")
    here, there = _login(client, "two-devices").json()["token"], _login(client, "two-devices").json()["token"]
    r = client.patch(f"/api/v1/admin/users/{u['id']}", headers={"Authorization": f"Bearer {here}"},
                     json={"password": "NewSecret5678"})
    assert r.status_code == 200, r.text
    assert client.get("/api/v1/admin/me", headers={"Authorization": f"Bearer {here}"}).status_code == 200
    assert client.get("/api/v1/admin/me", headers={"Authorization": f"Bearer {there}"}).status_code == 401
