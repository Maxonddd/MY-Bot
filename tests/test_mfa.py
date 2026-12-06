"""Security, stage 3: two-step sign-in (TOTP + recovery codes), required for admins and managers, and the profile page
where every user changes their own password."""
import base64

import pytest
from fastapi.testclient import TestClient

from app.api import mfa, routes_auth
from app.config import get_settings
from app.db.models import User, UserSession
from app.db.session import get_session
from app.main import app
from tests.test_bot_features import ADMIN

PW = "Secret1234"


@pytest.fixture(scope="module")
def client(ingested):
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def real_rule(monkeypatch):
    monkeypatch.setattr(get_settings(), "mfa_required_roles", "admin,manager")
    routes_auth._fails.clear()
    routes_auth._recent_fails.clear()
    routes_auth._pending.clear()


@pytest.fixture
def account(client):
    made = []

    def make(name, role):
        r = client.post("/api/v1/admin/users", headers=ADMIN, json={"username": name, "password": PW, "role": role})
        assert r.status_code == 200, r.text
        made.append(r.json()["id"])
        return r.json()

    yield make
    for uid in made:
        client.delete(f"/api/v1/admin/users/{uid}", headers=ADMIN)


def login(client, name, password=PW):
    return client.post("/api/v1/auth/login", json={"username": name, "password": password}).json()


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def turn_on(client, h):
    """Setup + first code. Returns (secret, recovery codes, the step used)."""
    secret = client.post("/api/v1/admin/profile/mfa/setup", headers=h).json()["secret"].replace(" ", "")
    step = mfa.current_step()
    r = client.post("/api/v1/admin/profile/mfa/enable", headers=h, json={"code": mfa.code_at(secret, step)})
    assert r.status_code == 200, r.text
    return secret, r.json()["recovery_codes"], step


# ---------- the codes ----------

def test_totp_matches_rfc_6238():
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert [mfa.code_at(secret, t // 30) for t in (59, 1111111109, 2000000000)] == ["287082", "081804", "279037"]


def test_a_code_works_in_its_window_and_only_once():
    secret, now = mfa.new_secret(), 1_800_000_000.0
    step = mfa.current_step(now)
    assert mfa.check_code(secret, mfa.code_at(secret, step), now=now) == step
    assert mfa.check_code(secret, mfa.code_at(secret, step - 1), now=now) == step - 1  # a clock a little behind
    assert mfa.check_code(secret, mfa.code_at(secret, step - 3), now=now) is None  # too old
    assert mfa.check_code(secret, mfa.code_at(secret, step), last_step=step, now=now) is None  # used already
    assert mfa.check_code(secret, "12 34 56", now=now) in (None, step - 1, step, step + 1)  # spaces are fine
    assert mfa.check_code(secret, "abc", now=now) is None


def test_recovery_codes_work_once_and_only_hashes_are_kept():
    codes, hashes = mfa.new_recovery_codes()
    assert len(codes) == 10 and len(set(codes)) == 10 and all(len(c) == 9 and c[4] == "-" for c in codes)
    assert not any(c in "".join(hashes) for c in codes)
    left = mfa.use_recovery(codes[3].upper().replace("-", " "), hashes)  # any letter case, any separator
    assert left is not None and len(left) == 9
    assert mfa.use_recovery(codes[3], left) is None


def test_the_secret_is_kept_encrypted():
    secret = mfa.new_secret()
    sealed = mfa.seal(secret)
    assert sealed.startswith("v1:") and secret not in sealed and mfa.seal(secret) != sealed  # a fresh nonce each time
    assert mfa.unseal(sealed) == secret
    broken = sealed[:-1] + ("0" if sealed[-1] != "0" else "1")
    assert mfa.unseal(broken) is None and mfa.unseal(None) is None


# ---------- required for managers ----------

def test_a_manager_must_turn_it_on_before_anything_else(client, account):
    account("mfa-mgr", "manager")
    h = bearer(login(client, "mfa-mgr")["token"])  # no two-step yet: the password is enough to start
    me = client.get("/api/v1/admin/me", headers=h).json()
    assert me["mfa_required"] and me["mfa_setup_required"] and not me["mfa_enabled"]
    blocked = client.get("/api/v1/admin/tickets", headers=h)
    assert blocked.status_code == 403 and blocked.headers.get("x-mfa-setup") == "required"
    assert client.get("/api/v1/admin/profile", headers=h).status_code == 200
    setup = client.post("/api/v1/admin/profile/mfa/setup", headers=h).json()
    assert setup["uri"].startswith("otpauth://totp/") and "secret=" in setup["uri"]
    assert client.post("/api/v1/admin/profile/mfa/enable", headers=h, json={"code": "000000"}).status_code in (422,)
    secret = setup["secret"].replace(" ", "")
    r = client.post("/api/v1/admin/profile/mfa/enable", headers=h, json={"code": mfa.code_at(secret, mfa.current_step())})
    assert r.status_code == 200 and len(r.json()["recovery_codes"]) == 10
    assert client.get("/api/v1/admin/tickets", headers=h).status_code == 200  # open now
    with get_session() as s:
        u = s.scalars(__import__("sqlalchemy").select(User).where(User.username == "mfa-mgr")).one()
        assert u.totp_enabled and u.totp_secret.startswith("v1:") and secret not in u.totp_secret
    # managers cannot turn it off
    assert client.post("/api/v1/admin/profile/mfa/disable", headers=h, json={"password": PW, "code": "123456"}).status_code == 403


def test_sign_in_asks_for_the_code_after_the_password(client, account):
    account("mfa-flow", "manager")
    h = bearer(login(client, "mfa-flow")["token"])
    secret, codes, step = turn_on(client, h)
    first = login(client, "mfa-flow")
    assert first["mfa_required"] and "token" not in first  # no session from the password alone
    ticket = first["ticket"]
    post = lambda code, t=ticket: client.post("/api/v1/auth/login/mfa", json={"ticket": t, "code": code})
    assert post("000000").status_code == 401
    assert post(mfa.code_at(secret, step)).status_code == 401  # the code used to turn it on: never twice
    ok = post(mfa.code_at(secret, step + 1))
    assert ok.status_code == 200 and client.get("/api/v1/admin/me", headers=bearer(ok.json()["token"])).status_code == 200
    assert post(mfa.code_at(secret, step + 1)).status_code == 401  # a ticket is used once
    # a recovery code instead of the app, once
    rec = client.post("/api/v1/auth/login/mfa", json={"ticket": login(client, "mfa-flow")["ticket"], "code": codes[0]})
    assert rec.status_code == 200 and rec.json()["recovery_left"] == 9
    again = client.post("/api/v1/auth/login/mfa", json={"ticket": login(client, "mfa-flow")["ticket"], "code": codes[0]})
    assert again.status_code == 401


def test_too_many_wrong_codes_end_the_attempt(client, account, monkeypatch):
    account("mfa-guess", "manager")
    turn_on(client, bearer(login(client, "mfa-guess")["token"]))
    monkeypatch.setattr(routes_auth, "LOCK_AFTER", 100)  # here: the ticket's own limit
    ticket = login(client, "mfa-guess")["ticket"]
    for _ in range(routes_auth.PENDING_TRIES):
        r = client.post("/api/v1/auth/login/mfa", json={"ticket": ticket, "code": "111111"})
    assert "היכנסו שוב" in r.json()["detail"]
    assert client.post("/api/v1/auth/login/mfa", json={"ticket": ticket, "code": "111111"}).status_code == 401
    assert routes_auth._fails["mfa-guess"][0] == routes_auth.PENDING_TRIES  # counted for the user name lockout too


def test_the_second_step_expires(client, account, monkeypatch):
    account("mfa-slow", "manager")
    secret, _, step = turn_on(client, bearer(login(client, "mfa-slow")["token"]))
    ticket = login(client, "mfa-slow")["ticket"]
    later = routes_auth._now() + routes_auth.PENDING_SECONDS + 1
    monkeypatch.setattr(routes_auth, "_now", lambda: later)
    r = client.post("/api/v1/auth/login/mfa", json={"ticket": ticket, "code": mfa.code_at(secret, step + 1)})
    assert r.status_code == 401 and "יותר מדי זמן" in r.json()["detail"]


def test_an_admin_resets_a_lost_phone(client, account):
    u = account("mfa-lost", "manager")
    h = bearer(login(client, "mfa-lost")["token"])
    turn_on(client, h)
    assert any(x["username"] == "mfa-lost" and x["mfa"] for x in client.get("/api/v1/admin/users", headers=ADMIN).json())
    assert client.patch(f"/api/v1/admin/users/{u['id']}", headers=ADMIN, json={"reset_mfa": True}).status_code == 200
    assert client.get("/api/v1/admin/me", headers=h).status_code == 401  # signed out everywhere
    again = login(client, "mfa-lost")
    assert "token" in again and again["user"]["mfa_setup_required"]  # sets the app up again


# ---------- optional for agents, and everyone's own password ----------

def test_an_agent_may_turn_it_on_and_off(client, account):
    account("mfa-agent", "agent")
    h = bearer(login(client, "mfa-agent")["token"])
    assert not client.get("/api/v1/admin/me", headers=h).json()["mfa_setup_required"]  # optional
    assert client.get("/api/v1/admin/tickets", headers=h).status_code == 200
    secret, _, step = turn_on(client, h)
    bad = client.post("/api/v1/admin/profile/mfa/disable", headers=h, json={"password": "Wrong1234", "code": mfa.code_at(secret, step + 1)})
    assert bad.status_code == 403
    off = client.post("/api/v1/admin/profile/mfa/disable", headers=h, json={"password": PW, "code": mfa.code_at(secret, step + 1)})
    assert off.status_code == 200 and not off.json()["profile"]["mfa"]["enabled"]
    assert "token" in login(client, "mfa-agent")  # the password is enough again


def test_every_user_changes_their_own_password(client, account):
    account("own-pass", "agent")
    here, there = login(client, "own-pass")["token"], login(client, "own-pass")["token"]
    put = lambda body: client.put("/api/v1/admin/profile/password", headers=bearer(here), json=body)
    assert put({"current": "Wrong1234", "new": "NewPass5678"}).status_code == 403
    assert put({"current": PW, "new": "short"}).status_code == 422
    assert put({"current": PW, "new": "NewPass5678"}).status_code == 200
    assert client.get("/api/v1/admin/me", headers=bearer(here)).status_code == 200  # this device stays signed in
    assert client.get("/api/v1/admin/me", headers=bearer(there)).status_code == 401  # the others are signed out
    assert "token" in login(client, "own-pass", "NewPass5678")


def test_the_admin_token_has_no_profile(client):
    r = client.get("/api/v1/admin/profile", headers=ADMIN)
    assert r.status_code == 400 and "ADMIN_TOKEN" in r.json()["detail"]
    assert not client.get("/api/v1/admin/me", headers=ADMIN).json()["mfa_setup_required"]  # never asked
