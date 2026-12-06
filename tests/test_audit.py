"""Security, stage 5: the audit log (who did what, filters, CSV) and active sessions (own devices, and admins')."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api import audit, routes_auth
from app.db.models import AuditEvent
from app.db.session import get_session
from app.main import app
from tests.test_bot_features import ADMIN

PW = "Secret1234"
CHROME_WIN = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
SAFARI_IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"


@pytest.fixture(scope="module")
def client(ingested):
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def clean():
    routes_auth._fails.clear()
    routes_auth._recent_fails.clear()
    with get_session() as s:
        s.query(AuditEvent).delete()
        s.commit()


@pytest.fixture
def account(client):
    made = []

    def make(name, role="agent"):
        r = client.post("/api/v1/admin/users", headers=ADMIN, json={"username": name, "password": PW, "role": role})
        assert r.status_code == 200, r.text
        made.append(r.json()["id"])
        return r.json()

    yield make
    for uid in made:
        client.delete(f"/api/v1/admin/users/{uid}", headers=ADMIN)


def login(client, name, ua=CHROME_WIN, password=PW):
    return client.post("/api/v1/auth/login", json={"username": name, "password": password}, headers={"User-Agent": ua})


def events(**where):
    with get_session() as s:
        rows = s.query(AuditEvent).order_by(AuditEvent.at).all()
        return [r for r in rows if all(getattr(r, k) == v for k, v in where.items())]


def bearer(tok):
    return {"Authorization": f"Bearer {tok}"}


# ---------- what is written ----------

def test_sign_ins_are_written_with_where_from(client, account):
    account("au-dana")
    assert login(client, "au-dana", password="Wrong1234").status_code == 401
    assert login(client, "au-dana").status_code == 200
    bad, good = events(action="login_failed")[0], events(action="login_ok")[0]
    assert bad.actor == "au-dana" and not bad.ok and good.ok and good.device == "Chrome ב-Windows" and good.ip
    for _ in range(routes_auth.LOCK_AFTER):
        login(client, "au-dana", password="Wrong1234")
    login(client, "au-dana")
    assert events(action="login_locked")[0].actor == "au-dana"


def test_users_roles_and_passwords_are_written(client, account):
    u = account("au-yossi")
    assert events(action="user_created")[0].target == "au-yossi"
    client.patch(f"/api/v1/admin/users/{u['id']}", headers=ADMIN, json={"role": "manager", "bots": ["demo-college"]})
    role = events(action="user_role_changed")[0]
    assert role.target == "au-yossi" and "נציג/ה" in role.detail and "מנהל/ת" in role.detail
    assert "demo-college" in events(action="user_bots_changed")[0].detail
    client.patch(f"/api/v1/admin/users/{u['id']}", headers=ADMIN, json={"password": "NewPass5678"})
    assert events(action="password_reset")[0].target == "au-yossi"
    client.patch(f"/api/v1/admin/users/{u['id']}", headers=ADMIN, json={"active": False})
    assert events(action="user_deactivated")
    client.patch(f"/api/v1/admin/users/{u['id']}", headers=ADMIN, json={"active": False})  # no change: nothing new
    assert len(events(action="user_deactivated")) == 1
    client.delete(f"/api/v1/admin/users/{u['id']}", headers=ADMIN)
    assert events(action="user_deleted")[0].target == "au-yossi"


def test_own_password_and_two_step_changes_are_written(client, account, monkeypatch):
    from app.api import mfa

    account("au-rina")
    h = bearer(login(client, "au-rina").json()["token"])
    client.put("/api/v1/admin/profile/password", headers=h, json={"current": PW, "new": "NewPass5678"})
    assert events(action="password_changed")[0].actor == "au-rina"
    secret = client.post("/api/v1/admin/profile/mfa/setup", headers=h).json()["secret"].replace(" ", "")
    client.post("/api/v1/admin/profile/mfa/enable", headers=h, json={"code": mfa.code_at(secret, mfa.current_step())})
    assert events(action="mfa_enabled")[0].target == "au-rina"


def test_sensitive_dashboard_requests_are_written_and_routine_ones_are_not(client):
    settings = client.get("/api/v1/admin/sites/demo-college/settings", headers=ADMIN).json()
    assert client.put("/api/v1/admin/sites/demo-college/settings", headers=ADMIN, json=settings).status_code == 200
    changed = events(action="bot_settings_changed")
    assert len(changed) == 1 and changed[0].target == "demo-college" and changed[0].ok
    assert client.delete("/api/v1/admin/sites/no-such-bot", headers=ADMIN).status_code == 404
    failed = events(action="bot_deleted")[0]
    assert failed.target == "no-such-bot" and not failed.ok and "404" in failed.detail
    client.post("/api/v1/admin/agents/heartbeat", headers=ADMIN, json={"name": "נציג", "available": False})
    client.get("/api/v1/admin/tickets", headers=ADMIN)
    assert {e.action for e in events()} == {"bot_settings_changed", "bot_deleted"}  # nothing routine


def test_blocking_an_address_is_written(client):
    r = client.post("/api/v1/admin/security/blocked", headers=ADMIN, json={"ip": "203.0.113.50", "note": "ספאם"})
    client.delete(f"/api/v1/admin/security/blocked/{r.json()['blocked'][0]['id']}", headers=ADMIN)
    assert events(action="ip_blocked")[0].detail == "ספאם" and events(action="ip_unblocked")[0].target == "203.0.113.50"


# ---------- reading it ----------

def test_the_log_page_filters_and_exports(client, account):
    account("au-filter")
    login(client, "au-filter", password="Wrong1234")
    login(client, "au-filter")
    get = lambda q="": client.get("/api/v1/admin/audit" + q, headers=ADMIN).json()
    everything = get()
    assert everything["total"] >= 3 and everything["rows"][0]["label"]  # newest first, with the Hebrew name
    assert "au-filter" in everything["actors"] and any(a["id"] == "login_ok" for a in everything["actions"])
    only = get("?actor=au-filter&action=login_failed")
    assert only["total"] == 1 and only["rows"][0]["ok"] is False
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    assert get(f"?since={today}")["total"] == everything["total"] and get(f"?until={yesterday}")["total"] == 0
    assert get("?q=au-filter")["total"] >= 3
    assert client.get("/api/v1/admin/audit?since=12/2026", headers=ADMIN).status_code == 422
    csv = client.get("/api/v1/admin/audit/export?actor=au-filter", headers=ADMIN)
    assert csv.status_code == 200 and csv.text.startswith("﻿זמן (UTC),פעולה") and "au-filter" in csv.text
    assert "attachment" in csv.headers["content-disposition"]


def test_only_admins_read_the_log(client, account):
    account("au-mgr", "manager")
    h = bearer(login(client, "au-mgr").json()["token"])
    assert client.get("/api/v1/admin/audit", headers=h).status_code == 403
    assert client.get("/api/v1/admin/audit/export", headers=h).status_code == 403
    assert client.get("/api/v1/admin/sessions", headers=h).status_code == 403


def test_old_entries_are_removed():
    with get_session() as s:
        s.add(AuditEvent(action="login_ok", actor="old", at=datetime.now(timezone.utc) - timedelta(days=audit.RETENTION_DAYS + 1)))
        s.add(AuditEvent(action="login_ok", actor="new"))
        s.commit()
    audit.prune()
    assert [e.actor for e in events()] == ["new"]


# ---------- active sessions ----------

def test_device_names():
    assert audit.device_name(CHROME_WIN) == "Chrome ב-Windows"
    assert audit.device_name(SAFARI_IPHONE) == "Safari ב-iPhone"
    assert audit.device_name("Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/143.0 Safari/537.36 Edg/143.0") == "Edge ב-Windows"
    assert audit.device_name("python-httpx/0.27") == "סקריפט" and audit.device_name("") == ""


def test_my_devices_and_signing_them_out(client, account):
    account("au-two")
    pc = login(client, "au-two").json()["token"]
    phone = login(client, "au-two", ua=SAFARI_IPHONE).json()["token"]
    tablet = login(client, "au-two", ua=SAFARI_IPHONE.replace("iPhone", "iPad")).json()["token"]
    rows = client.get("/api/v1/admin/profile/sessions", headers=bearer(pc)).json()
    assert len(rows) == 3 and [r["current"] for r in rows].count(True) == 1
    assert {r["device"] for r in rows} == {"Chrome ב-Windows", "Safari ב-iPhone", "Safari ב-iPad"}
    mine = next(r for r in rows if r["current"])
    assert client.delete(f"/api/v1/admin/profile/sessions/{mine['id']}", headers=bearer(pc)).status_code == 422
    phone_row = next(r for r in rows if r["device"] == "Safari ב-iPhone")
    assert client.delete(f"/api/v1/admin/profile/sessions/{phone_row['id']}", headers=bearer(pc)).status_code == 200
    assert client.get("/api/v1/admin/me", headers=bearer(phone)).status_code == 401
    assert client.post("/api/v1/admin/profile/sessions/end-others", headers=bearer(pc)).json()["ended"] == 1
    assert client.get("/api/v1/admin/me", headers=bearer(tablet)).status_code == 401
    assert client.get("/api/v1/admin/me", headers=bearer(pc)).status_code == 200  # this device stays
    assert {e.action for e in events(actor="au-two")} >= {"session_ended", "sessions_ended_others"}


def test_someone_elses_session_cannot_be_ended_from_the_profile(client, account):
    account("au-a")
    account("au-b")
    a, b = login(client, "au-a").json()["token"], login(client, "au-b").json()["token"]
    b_id = client.get("/api/v1/admin/profile/sessions", headers=bearer(b)).json()[0]["id"]
    assert client.delete(f"/api/v1/admin/profile/sessions/{b_id}", headers=bearer(a)).status_code == 404
    assert client.get("/api/v1/admin/me", headers=bearer(b)).status_code == 200


def test_admins_see_and_end_anyones_sessions(client, account):
    account("au-agent")
    tok = login(client, "au-agent", ua=SAFARI_IPHONE).json()["token"]
    rows = client.get("/api/v1/admin/sessions", headers=ADMIN).json()
    row = next(r for r in rows if r["username"] == "au-agent")
    assert row["device"] == "Safari ב-iPhone" and row["ip"]
    assert client.delete(f"/api/v1/admin/sessions/{row['id']}", headers=ADMIN).status_code == 200
    assert client.get("/api/v1/admin/me", headers=bearer(tok)).status_code == 401
    ended = events(action="session_ended")[0]
    assert ended.target == "au-agent" and "מנהל" in ended.detail
