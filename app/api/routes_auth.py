"""Signing in to the dashboard, and managing its users."""
from __future__ import annotations

import re

import logging
import secrets
import time
from collections import deque

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.api import auth
from app.api.audit import record
from app.api.security import AdminDep
from app.db.models import User, UserSession
from app.db.session import get_session

public = APIRouter(prefix="/api/v1/auth", tags=["auth"])
users = APIRouter(prefix="/api/v1/admin", tags=["users"], dependencies=[AdminDep])

log = logging.getLogger(__name__)

# Wrong passwords are counted per user name, whatever address they come from (through the share link every
# request comes from the same address, and an attacker can use many): after 5 in a row the next try waits,
# longer each time. A success clears the count; an hour with no wrong password clears it too.
LOCK_AFTER = 5
LOCK_STEPS = (30, 60, 300, 900)  # seconds: the 5th wrong password, the 6th, the 7th, then every next one
FORGET_AFTER = 3600
# And for everyone together: a flood of wrong passwords (many user names) stops all sign-ins for a minute.
GLOBAL_LIMIT, GLOBAL_WINDOW = 50, 60.0
_fails: dict[str, tuple[int, float]] = {}  # user name -> (wrong passwords in a row, time of the last one)
_recent_fails: deque = deque()


def _now() -> float:
    return time.monotonic()


def _wait_text(seconds: float) -> str:
    seconds = max(1, int(seconds + 0.999))
    return f"{seconds} שניות" if seconds < 90 else f"{(seconds + 59) // 60} דקות"


def _locked_for(name: str) -> float:
    """Seconds this user name must still wait before the next try (0 = may try now)."""
    count, last = _fails.get(name, (0, 0.0))
    if count and _now() - last > FORGET_AFTER:
        _fails.pop(name, None)
        return 0.0
    if count < LOCK_AFTER:
        return 0.0
    wait = LOCK_STEPS[min(count - LOCK_AFTER, len(LOCK_STEPS) - 1)]
    return max(0.0, last + wait - _now())


def _failed(name: str, ip: str) -> None:
    now = _now()
    count, last = _fails.get(name, (0, 0.0))
    count = 1 if count and now - last > FORGET_AFTER else count + 1
    _fails[name] = (count, now)
    _recent_fails.append(now)
    log.warning("wrong password or code for user name '%s' from %s (%d in a row)", name[:64], ip, count)


class LoginRequest(BaseModel):
    username: str = Field(default="", max_length=64)  # empty: the password is ADMIN_TOKEN (this computer only)
    password: str = Field(min_length=1, max_length=200)
    # the dashboard: the session goes into an HttpOnly cookie and is not in the answer. Scripts: the token
    # is in the answer, for "Authorization: Bearer".
    cookie: bool = False


class UserCreate(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    display_name: str = Field(default="", max_length=128)
    password: str = Field(min_length=1, max_length=200)
    role: str = "agent"
    bots: list[str] = Field(default_factory=list)


class UserUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=200)
    role: str | None = None
    bots: list[str] | None = None
    active: bool | None = None
    reset_mfa: bool = False  # a lost phone: two-step sign-in starts over (set up again at the next sign-in)


class MfaLogin(BaseModel):
    ticket: str = Field(min_length=10, max_length=100)
    code: str = Field(min_length=6, max_length=20)  # 6 digits from the app, or a recovery code
    cookie: bool = False


class PasswordChange(BaseModel):
    current: str = Field(min_length=1, max_length=200)
    new: str = Field(min_length=1, max_length=200)


class MfaCode(BaseModel):
    code: str = Field(min_length=6, max_length=20)


class MfaConfirm(BaseModel):
    password: str = Field(min_length=1, max_length=200)
    code: str = Field(default="", max_length=20)


# Signed in with the password, waiting for the second step: ticket hash -> (user id, user name, until, wrong codes)
PENDING_SECONDS, PENDING_TRIES = 300, 5
_pending: dict[str, list] = {}


def _session_answer(request: Request, token: str, who, cookie: bool, **extra):
    from fastapi.responses import JSONResponse

    if not cookie:
        return {"token": token, "user": who.as_dict(), **extra}
    response = JSONResponse({"user": who.as_dict(), **extra})
    auth.set_session_cookie(response, request, token)
    return response


@public.post("/login")
def login(body: LoginRequest, request: Request):
    from fastapi.responses import JSONResponse

    from app.api.security import _same_origin, client_ip

    origin = request.headers.get("origin")
    if origin and not _same_origin(request, origin):  # a sign-in form on another site (login CSRF)
        raise HTTPException(403, "הכניסה אפשרית רק מלוח הבקרה עצמו")
    name, ip = (body.username.strip().lower() or "#admin-token"), client_ip(request)
    while _recent_fails and _now() - _recent_fails[0] > GLOBAL_WINDOW:
        _recent_fails.popleft()
    shown = "admin (ADMIN_TOKEN)" if name == "#admin-token" else name
    if len(_recent_fails) >= GLOBAL_LIMIT:
        log.warning("sign-in paused for a minute: %d wrong passwords in the last minute", len(_recent_fails))
        record("login_locked", request, actor=shown, detail="כל הכניסות הושהו לדקה", ok=False)
        raise HTTPException(429, "יותר מדי ניסיונות כניסה שגויים במערכת. נסו שוב בעוד דקה")
    wait = _locked_for(name)
    if wait:
        record("login_locked", request, actor=shown, detail=f"עוד {int(wait)} שניות", ok=False)
        raise HTTPException(429, f"יותר מדי ניסיונות עם שם המשתמש הזה. נסו שוב בעוד {_wait_text(wait)}")
    if name == "#admin-token":
        token = auth.admin_token_login(body.password, request)
        who = auth.BUILTIN_ADMIN if token else None
    else:
        who = auth.authenticate(body.username, body.password)
        token = None
    if who is None:
        _failed(name, ip)
        record("login_failed", request, actor=shown, detail="סיסמה שגויה או משתמש לא קיים", ok=False)
        raise HTTPException(401, "הסיסמה לא נכונה" if name == "#admin-token" else "שם המשתמש או הסיסמה לא נכונים")
    if who.mfa:
        # The password is right; the session comes only after the code from the app (POST /login/mfa)
        ticket = secrets.token_urlsafe(24)
        now = _now()
        for k in [k for k, v in _pending.items() if v[2] < now]:
            _pending.pop(k, None)
        _pending[auth._token_hash(ticket)] = [who.id, name, now + PENDING_SECONDS, 0]
        return JSONResponse({"mfa_required": True, "ticket": ticket})
    _fails.pop(name, None)
    if token:
        record("admin_token_login", request, actor=shown)
    else:
        record("login_ok", request, actor=who.username, actor_id=who.id, detail="סיסמה")
    return _session_answer(request, token or auth.start_session(who.id, request), who, body.cookie)


@public.post("/login/mfa")
def login_mfa(body: MfaLogin, request: Request):
    """The second step: the 6-digit code from the authenticator app, or one of the recovery codes."""
    from app.api import mfa
    from app.api.security import _same_origin, client_ip

    origin = request.headers.get("origin")
    if origin and not _same_origin(request, origin):
        raise HTTPException(403, "הכניסה אפשרית רק מלוח הבקרה עצמו")
    key = auth._token_hash(body.ticket)
    entry = _pending.get(key)
    if entry is None or entry[2] < _now():
        _pending.pop(key, None)
        raise HTTPException(401, "עבר יותר מדי זמן. היכנסו שוב עם הסיסמה")
    user_id, name = entry[0], entry[1]
    wait = _locked_for(name)
    if wait:
        raise HTTPException(429, f"יותר מדי ניסיונות עם שם המשתמש הזה. נסו שוב בעוד {_wait_text(wait)}")
    left = None
    with get_session() as s:
        u = s.get(User, user_id)
        if u is None or not u.active or not u.totp_enabled:
            _pending.pop(key, None)
            raise HTTPException(401, "היכנסו שוב עם הסיסמה")
        ok = False
        if mfa.looks_like_recovery(body.code):
            rest = mfa.use_recovery(body.code, u.recovery_codes)
            if rest is not None:
                u.recovery_codes, ok, left = rest, True, len(rest)
                log.warning("user '%s' signed in with a recovery code (%d left)", name, len(rest))
        else:
            step = mfa.check_code(mfa.unseal(u.totp_secret) or "", body.code, u.totp_last_step)
            if step is not None:
                u.totp_last_step, ok = step, True
        if not ok:
            entry[3] += 1
            _failed(name, client_ip(request))
            record("login_mfa_failed", request, actor=name, actor_id=user_id, ok=False,
                   detail=f"ניסיון {entry[3]} מתוך {PENDING_TRIES}")
            if entry[3] >= PENDING_TRIES:
                _pending.pop(key, None)
                raise HTTPException(401, "הקוד לא נכון. היכנסו שוב עם הסיסמה")
            raise HTTPException(401, "הקוד לא נכון. בדקו שהשעה בטלפון נכונה ונסו את הקוד הבא")
        s.commit()
        who = auth.who_of(u)
    _pending.pop(key, None)
    _fails.pop(name, None)
    extra = {"recovery_left": left} if left is not None else {}
    if left is not None:
        record("login_recovery_code", request, actor=who.username, actor_id=who.id, detail=f"נשארו {left} קודים")
    else:
        record("login_ok", request, actor=who.username, actor_id=who.id, detail="סיסמה וקוד מהאפליקציה")
    return _session_answer(request, auth.start_session(who.id, request), who, body.cookie, **extra)


# ---------- the signed-in user's own profile: password and two-step sign-in ----------

def _me(s, request: Request) -> User:
    who = auth.current(request)
    if not who.id:
        raise HTTPException(400, "סיסמת המנהל (ADMIN_TOKEN) היא לא חשבון. צרו משתמש בדף \"משתמשים\" ונהלו אותו מכאן")
    u = s.get(User, who.id)
    if u is None:
        raise HTTPException(404, "user not found")
    return u


def _profile(u: User) -> dict:
    from app.api import mfa

    return {"username": u.username, "name": u.display_name or u.username, "role": u.role,
            "role_name": auth.ROLE_NAMES.get(u.role, u.role),
            "mfa": {"enabled": bool(u.totp_enabled), "required": mfa.is_required(u.role),
                    "recovery_left": len(u.recovery_codes or []) if u.totp_enabled else 0}}


def _check_password(u: User, password: str, request: Request) -> None:
    from app.api.security import client_ip

    name = u.username
    wait = _locked_for(name)
    if wait:
        raise HTTPException(429, f"יותר מדי ניסיונות. נסו שוב בעוד {_wait_text(wait)}")
    if not auth.check_password(password, u.password_hash):
        _failed(name, client_ip(request))
        record("login_failed", request, detail="סיסמה נוכחית שגויה בדף הפרופיל", ok=False)
        raise HTTPException(403, "הסיסמה הנוכחית לא נכונה")


def _sign_out_others(s, u: User, request: Request) -> None:
    mine, _ = auth.request_token(request)
    s.execute(delete(UserSession).where(UserSession.user_id == u.id, UserSession.token_hash != auth._token_hash(mine)))


@users.get("/profile")
def profile(request: Request):
    with get_session() as s:
        return _profile(_me(s, request))


@users.put("/profile/password")
def change_own_password(body: PasswordChange, request: Request):
    """Anyone, agents too: the current password first. Every other device is signed out."""
    with get_session() as s:
        u = _me(s, request)
        _check_password(u, body.current, request)
        problem = auth.password_problem(body.new)
        if problem:
            raise HTTPException(422, problem)
        u.password_hash = auth.hash_password(body.new)
        _sign_out_others(s, u, request)
        s.commit()
        log.info("user '%s' changed their password", u.username)
    record("password_changed", request, target=u.username, detail="בדף הפרופיל; שאר המכשירים נותקו")
    return {"ok": True}


@users.post("/profile/mfa/setup")
def mfa_setup(request: Request):
    """A new secret, waiting for its first code (the one in use, if any, keeps working until then)."""
    from app.api import mfa

    with get_session() as s:
        u = _me(s, request)
        secret = mfa.new_secret()
        u.totp_pending = mfa.seal(secret)
        s.commit()
        uri = mfa.otpauth_uri(secret, u.username)
        return {"secret": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), "uri": uri,
                "qr_svg": mfa.qr_svg(uri)}


@users.post("/profile/mfa/enable")
def mfa_enable(body: MfaCode, request: Request):
    """The first code from the app proves it was added: two-step sign-in is on, and the recovery codes are shown
    (only now, once)."""
    from app.api import mfa

    with get_session() as s:
        u = _me(s, request)
        secret = mfa.unseal(u.totp_pending)
        if not secret:
            raise HTTPException(409, "התחילו מחדש: לחצו על \"הפעלת אימות דו-שלבי\"")
        step = mfa.check_code(secret, body.code)
        if step is None:
            raise HTTPException(422, "הקוד לא נכון. בדקו שהשעה בטלפון נכונה ונסו את הקוד הבא")
        codes, hashes = mfa.new_recovery_codes()
        u.totp_secret, u.totp_pending, u.totp_enabled = u.totp_pending, None, True
        u.totp_last_step, u.recovery_codes = step, hashes
        _sign_out_others(s, u, request)
        s.commit()
        log.info("user '%s' turned on two-step sign-in", u.username)
        record("mfa_enabled", request, target=u.username)
        return {"ok": True, "recovery_codes": codes, "profile": _profile(u)}


@users.post("/profile/mfa/recovery")
def mfa_new_recovery(body: MfaConfirm, request: Request):
    from app.api import mfa

    with get_session() as s:
        u = _me(s, request)
        if not u.totp_enabled:
            raise HTTPException(409, "אימות דו-שלבי לא פעיל")
        _check_password(u, body.password, request)
        codes, u.recovery_codes = mfa.new_recovery_codes()
        s.commit()
        record("mfa_recovery_codes", request, target=u.username)
        return {"ok": True, "recovery_codes": codes, "profile": _profile(u)}


@users.post("/profile/mfa/disable")
def mfa_disable(body: MfaConfirm, request: Request):
    """Optional roles only, with the password and a current code."""
    from app.api import mfa

    with get_session() as s:
        u = _me(s, request)
        if mfa.is_required(u.role):
            raise HTTPException(403, "בתפקיד שלך אימות דו-שלבי הוא חובה")
        if not u.totp_enabled:
            return {"ok": True, "profile": _profile(u)}
        _check_password(u, body.password, request)
        if mfa.check_code(mfa.unseal(u.totp_secret) or "", body.code, u.totp_last_step) is None:
            raise HTTPException(422, "הקוד מהאפליקציה לא נכון")
        u.totp_secret = u.totp_pending = None
        u.totp_enabled, u.totp_last_step, u.recovery_codes = False, None, None
        s.commit()
        log.info("user '%s' turned off two-step sign-in", u.username)
        record("mfa_disabled", request, target=u.username)
        return {"ok": True, "profile": _profile(u)}


@users.get("/me")
def me(request: Request):
    return auth.current(request).as_dict()


@users.post("/logout")
def logout(request: Request):
    from fastapi.responses import JSONResponse

    token, _ = auth.request_token(request)
    record("logout", request)
    auth.logout(token)
    response = JSONResponse({"ok": True})
    auth.clear_session_cookie(response, request)
    return response


def _user_dict(u: User) -> dict:
    return {"id": u.id, "username": u.username, "name": u.display_name, "role": u.role,
            "role_name": auth.ROLE_NAMES.get(u.role, u.role), "bots": list(u.bots or []), "active": u.active,
            "created_at": u.created_at.isoformat() if u.created_at else None,
            "last_login": u.last_login.isoformat() if u.last_login else None, "mfa": bool(u.totp_enabled)}


def _may_manage(who: auth.Who, role: str) -> bool:
    return who.role == "admin" or (who.role == "manager" and role == "agent")


def _check_bots(who: auth.Who, bots: list[str]) -> list[str]:
    from app.sites.registry import get_registry

    known = {s.id for s in get_registry().all()}
    bots = [b for b in dict.fromkeys(bots) if b in known]
    if who.role == "manager" and who.bots:
        if not bots:
            bots = list(who.bots)  # a manager's agent sees at most the manager's bots
        if any(b not in who.bots for b in bots):
            raise HTTPException(403, "אפשר לתת לנציג רק בוטים שיש לך הרשאה אליהם")
    return bots


@users.get("/users")
def list_users(request: Request):
    who = auth.current(request)
    if who.role == "agent":
        raise HTTPException(403, "אין לך הרשאה לפעולה הזו")
    with get_session() as s:
        rows = s.scalars(select(User).order_by(User.role, User.username)).all()
        return [_user_dict(u) for u in rows if who.role == "admin" or u.role == "agent"]


@users.post("/users")
def create_user(body: UserCreate, request: Request):
    who = auth.current(request)
    role = body.role if body.role in auth.ROLES else "agent"
    if not _may_manage(who, role):
        raise HTTPException(403, "אין לך הרשאה ליצור משתמש בתפקיד הזה")
    username = body.username.strip().lower()
    if not re.fullmatch(r"[a-z0-9._\-]{2,64}", username):
        raise HTTPException(422, "שם משתמש באנגלית: אותיות, ספרות, נקודה, מקף או קו תחתון")
    problem = auth.password_problem(body.password)
    if problem:
        raise HTTPException(422, problem)
    with get_session() as s:
        if s.scalars(select(User).where(User.username == username)).first():
            raise HTTPException(409, "שם המשתמש הזה כבר קיים")
        u = User(username=username, display_name=body.display_name.strip() or username,
                 password_hash=auth.hash_password(body.password), role=role, bots=_check_bots(who, body.bots))
        s.add(u)
        s.commit()
        record("user_created", request, target=username,
               detail=f"תפקיד: {auth.ROLE_NAMES.get(role, role)}; בוטים: {', '.join(u.bots or []) or 'כולם'}")
        return _user_dict(u)


@users.patch("/users/{user_id}")
def update_user(user_id: str, body: UserUpdate, request: Request):
    who = auth.current(request)
    with get_session() as s:
        u = s.get(User, user_id)
        if u is None:
            raise HTTPException(404, "user not found")
        self_edit = who.id == u.id
        if not self_edit and not _may_manage(who, u.role):
            raise HTTPException(403, "אין לך הרשאה לשנות את המשתמש הזה")
        events: list[tuple[str, str]] = []  # (action, detail), written after the change is saved
        if body.role is not None and body.role != u.role:
            if self_edit or body.role not in auth.ROLES or not _may_manage(who, body.role):
                raise HTTPException(403, "אין לך הרשאה לתת את התפקיד הזה")
            events.append(("user_role_changed", f"{auth.ROLE_NAMES.get(u.role, u.role)} ← {auth.ROLE_NAMES.get(body.role, body.role)}"))
            u.role = body.role
        if body.display_name is not None and (body.display_name.strip() or u.username) != u.display_name:
            events.append(("user_renamed", f"{u.display_name} ← {body.display_name.strip() or u.username}"))
            u.display_name = body.display_name.strip() or u.username
        if body.password:
            problem = auth.password_problem(body.password)
            if problem:
                raise HTTPException(422, problem)
            u.password_hash = auth.hash_password(body.password)
            events.append(("password_changed", "שאר המכשירים נותקו") if self_edit else ("password_reset", "נותק/ה מכל המכשירים"))
            # signed out everywhere: after a reset by someone else, or (own change) on every other device
            q = delete(UserSession).where(UserSession.user_id == u.id)
            if self_edit:
                mine, _ = auth.request_token(request)
                q = q.where(UserSession.token_hash != auth._token_hash(mine))
            s.execute(q)
        if body.bots is not None and not self_edit:
            new_bots = _check_bots(who, body.bots)
            if sorted(new_bots) != sorted(u.bots or []):
                events.append(("user_bots_changed", f"{', '.join(u.bots or []) or 'כולם'} ← {', '.join(new_bots) or 'כולם'}"))
            u.bots = new_bots
        if body.reset_mfa and not self_edit:
            events.append(("mfa_reset", "נותק/ה מכל המכשירים ויגדיר/תגדיר מחדש בכניסה הבאה"))
            # a lost phone: set up again at the next sign-in; signed out everywhere meanwhile
            u.totp_secret = u.totp_pending = None
            u.totp_enabled, u.totp_last_step, u.recovery_codes = False, None, None
            s.execute(delete(UserSession).where(UserSession.user_id == u.id))
            log.warning("two-step sign-in of '%s' was reset by '%s'", u.username, who.username)
        if body.active is not None and not self_edit and body.active != u.active:
            events.append(("user_activated", "") if body.active else ("user_deactivated", "נותק/ה מכל המכשירים"))
        if body.active is not None and not self_edit:
            u.active = body.active
            if not body.active:
                s.execute(delete(UserSession).where(UserSession.user_id == u.id))
        s.commit()
        for action, detail in events:
            record(action, request, target=u.username, detail=detail)
        return _user_dict(u)


@users.delete("/users/{user_id}")
def delete_user(user_id: str, request: Request):
    who = auth.current(request)
    with get_session() as s:
        u = s.get(User, user_id)
        if u is None:
            raise HTTPException(404, "user not found")
        if who.id == u.id or not _may_manage(who, u.role):
            raise HTTPException(403, "אין לך הרשאה למחוק את המשתמש הזה")
        s.execute(delete(UserSession).where(UserSession.user_id == u.id))
        name, role = u.username, u.role
        s.delete(u)
        s.commit()
    record("user_deleted", request, target=name, detail=f"תפקיד: {auth.ROLE_NAMES.get(role, role)}")
    return {"deleted": True}


# ---------- active sessions: the user's own devices, and (admins) everyone's ----------

def _session_row(sess: UserSession, mine: str, username: str = "") -> dict:
    from app.api.audit import device_name

    return {"id": sess.token_hash, "current": sess.token_hash == mine, "ip": sess.ip or "",
            "device": device_name(sess.user_agent) or "לא ידוע", "user_agent": (sess.user_agent or "")[:200],
            "created_at": sess.created_at.isoformat() if sess.created_at else None,
            "last_seen_at": sess.last_seen_at.isoformat() if sess.last_seen_at else None,
            "expires_at": sess.expires_at.isoformat() if sess.expires_at else None,
            "user_id": sess.user_id, "username": username}


def _live_sessions(s, user_id: str | None = None) -> list[UserSession]:
    """Sessions still valid (not over 12 hours, not idle 2 hours), newest activity first."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    q = select(UserSession)
    if user_id is not None:
        q = q.where(UserSession.user_id == user_id)
    out = [x for x in s.scalars(q).all()
           if auth._aware(x.expires_at) > now and x.last_seen_at and now - auth._aware(x.last_seen_at) <= auth.SESSION_IDLE]
    return sorted(out, key=lambda x: auth._aware(x.last_seen_at), reverse=True)


@users.get("/profile/sessions")
def my_sessions(request: Request):
    """The devices signed in to this account; `current` marks this one."""
    mine = auth._token_hash(auth.request_token(request)[0])
    with get_session() as s:
        u = _me(s, request)
        return [_session_row(x, mine, u.username) for x in _live_sessions(s, u.id)]


@users.delete("/profile/sessions/{session_id}")
def end_my_session(session_id: str, request: Request):
    mine = auth._token_hash(auth.request_token(request)[0])
    with get_session() as s:
        u = _me(s, request)
        sess = s.get(UserSession, session_id)
        if sess is None or sess.user_id != u.id:
            raise HTTPException(404, "החיבור לא נמצא (אולי כבר הסתיים)")
        if sess.token_hash == mine:
            raise HTTPException(422, "זה המכשיר הזה. כדי לצאת ממנו לוחצים \"יציאה\"")
        where = _session_row(sess, mine)
        s.delete(sess)
        s.commit()
    record("session_ended", request, target=u.username, detail=f"{where['device']} {where['ip']}".strip())
    return {"ok": True}


@users.post("/profile/sessions/end-others")
def end_my_other_sessions(request: Request):
    """One click: every other device of this account is signed out; this one stays."""
    mine = auth._token_hash(auth.request_token(request)[0])
    with get_session() as s:
        u = _me(s, request)
        n = s.execute(delete(UserSession).where(UserSession.user_id == u.id, UserSession.token_hash != mine)).rowcount
        s.commit()
    record("sessions_ended_others", request, target=u.username, detail=f"חיבורים שנותקו: {n}")
    return {"ok": True, "ended": n}


@users.get("/sessions")
def all_sessions(request: Request):
    """Admins: every active session, of every user (and of the ADMIN_TOKEN sign-in)."""
    mine = auth._token_hash(auth.request_token(request)[0])
    with get_session() as s:
        names = {u.id: u.username for u in s.scalars(select(User)).all()}
        return [_session_row(x, mine, names.get(x.user_id, "admin (ADMIN_TOKEN)" if x.user_id == "" else "?"))
                for x in _live_sessions(s)]


@users.delete("/sessions/{session_id}")
def end_session(session_id: str, request: Request):
    mine = auth._token_hash(auth.request_token(request)[0])
    with get_session() as s:
        sess = s.get(UserSession, session_id)
        if sess is None:
            raise HTTPException(404, "החיבור לא נמצא (אולי כבר הסתיים)")
        if sess.token_hash == mine:
            raise HTTPException(422, "זה החיבור שלך עכשיו. כדי לצאת לוחצים \"יציאה\"")
        u = s.get(User, sess.user_id) if sess.user_id else None
        who_name = u.username if u else "admin (ADMIN_TOKEN)"
        where = _session_row(sess, mine)
        s.delete(sess)
        s.commit()
    record("session_ended", request, target=who_name, detail=f"על ידי מנהל/ת: {where['device']} {where['ip']}".strip())
    return {"ok": True}
