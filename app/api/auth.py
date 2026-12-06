"""Dashboard users: passwords, sessions and what each role may do.

* admin   - everything, including users and the server log.
* manager - everything for the bots assigned to them (all bots when none are assigned); can create and
            manage agent accounts, not admins or other managers.
* agent   - tickets, live chats, knowledge gaps (read) and KPIs, for their bots.

The ADMIN_TOKEN from .env still signs in as a built-in admin, so the first real accounts can be created, but
only on the computer the server runs on (never through the share link or the local network): it is a master
key with no second step. Passwords are stored as PBKDF2-SHA256 hashes (600,000 rounds; an older hash is
redone at the next sign-in); sessions are random tokens kept only as hashes, and end after 2 hours with no
request or 12 hours after signing in, whichever comes first.

The dashboard keeps its session in a cookie that page scripts cannot read (HttpOnly, SameSite=Strict, Secure on
HTTPS), never in the page's storage: a script injected into the page cannot carry the session away. A request
that changes something with that cookie must also carry the X-CSRF header and come from this server's own
address (Origin / Sec-Fetch-Site), so another site cannot make the browser act for the user. Scripts and tests
may still send "Authorization: Bearer <token>" (they do not use the cookie, so they need no X-CSRF).
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from fastapi import Header, HTTPException, Request, status
from sqlalchemy import delete, select

from app.config import get_settings
from app.db.models import User, UserSession
from app.db.session import get_session

ROLES = ("admin", "manager", "agent")
ROLE_NAMES = {"admin": "מנהל/ת מערכת", "manager": "מנהל/ת", "agent": "נציג/ה"}
SESSION_MAX = timedelta(hours=12)  # a shift: signing in again every day
SESSION_IDLE = timedelta(hours=2)  # no request at all for this long (the dashboard closed): signed out
ITERATIONS = 600_000  # OWASP 2023 for PBKDF2-HMAC-SHA256
WEAK_ADMIN_TOKENS = {"", "change-me", "changeme", "admin", "password", "123456"}
_DUMMY_HASH = None  # checked for unknown user names, so a wrong name takes as long as a wrong password


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode(), ITERATIONS).hex()
    return f"pbkdf2${ITERATIONS}${salt}${digest}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt, digest = stored.split("$")
        got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode(), int(iters)).hex()
        return hmac.compare_digest(got, digest)
    except (ValueError, AttributeError):
        return False


def needs_rehash(stored: str) -> bool:
    try:
        return int(stored.split("$")[1]) < ITERATIONS
    except (IndexError, ValueError, AttributeError):
        return True


def admin_token_is_weak(token: str | None = None) -> bool:
    token = get_settings().admin_token if token is None else token
    return token.strip().lower() in WEAK_ADMIN_TOKENS or len(token.strip()) < 16


FORWARDED = ("x-forwarded-for", "x-real-ip", "forwarded", "cf-connecting-ip", "cf-ray")


def is_local(request: Request | None) -> bool:
    """A request made on the server's own computer. Through the share link (cloudflared) or another proxy on
    this computer the connection also comes from 127.0.0.1, but carries forwarding headers: not local."""
    if request is None or request.client is None:
        return False
    if request.client.host not in ("127.0.0.1", "::1", "localhost"):
        return False
    return not any(request.headers.get(h) for h in FORWARDED)


def password_problem(password: str) -> str | None:
    if len(password) < 8:
        return "הסיסמה צריכה להיות באורך 8 תווים לפחות"
    if not re.search(r"[A-Za-z\u0590-\u05ff]", password) or not re.search(r"\d", password):
        return "הסיסמה צריכה לכלול גם אותיות וגם ספרות"
    return None


COOKIE = "sb_session"  # over plain http (localhost, the local network)
COOKIE_HTTPS = "__Host-sb_session"  # over https (the share link): the browser also refuses it from any other host
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def is_https(request: Request) -> bool:
    return (request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"
            or '"https"' in request.headers.get("cf-visitor", ""))


def set_session_cookie(response, request: Request, token: str) -> None:
    secure = is_https(request)
    response.set_cookie(COOKIE_HTTPS if secure else COOKIE, token, max_age=int(SESSION_MAX.total_seconds()),
                        path="/", httponly=True, secure=secure, samesite="strict")


def clear_session_cookie(response, request: Request) -> None:
    for name, secure in ((COOKIE, False), (COOKIE_HTTPS, True)):
        response.delete_cookie(name, path="/", httponly=True, secure=secure, samesite="strict")


def cookie_token(request: Request) -> str:
    return request.cookies.get(COOKIE_HTTPS) or request.cookies.get(COOKIE) or ""


def check_csrf(request: Request) -> None:
    """A request with the session cookie that changes something: it must come from the dashboard itself."""
    from app.api.security import _same_origin

    if request.method in SAFE_METHODS:
        return
    site = request.headers.get("sec-fetch-site")
    origin = request.headers.get("origin")
    if (not request.headers.get("x-csrf") or (site and site not in ("same-origin", "none"))
            or (origin and not _same_origin(request, origin))):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "הבקשה נחסמה (הגנת CSRF). רעננו את הדף ונסו שוב")


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class Who:
    id: str
    username: str
    name: str
    role: str
    bots: list[str] = field(default_factory=list)  # empty = all bots
    mfa: bool = False  # two-step sign-in is on for this account

    def can_see(self, site_id: str | None) -> bool:
        return self.role == "admin" or not self.bots or (site_id in self.bots)

    @property
    def mfa_setup_required(self) -> bool:
        """An account whose role must use two-step sign-in, and has not turned it on yet: until it does, only its
        profile is open (see require_user). The built-in admin (ADMIN_TOKEN, this computer only) is not asked."""
        from app.api import mfa

        return bool(self.id) and not self.mfa and mfa.is_required(self.role)

    def as_dict(self) -> dict:
        from app.api import mfa

        return {"id": self.id, "username": self.username, "name": self.name, "role": self.role,
                "role_name": ROLE_NAMES.get(self.role, self.role), "bots": self.bots, "mfa_enabled": self.mfa,
                "mfa_required": bool(self.id) and mfa.is_required(self.role),
                "mfa_setup_required": self.mfa_setup_required}


def who_of(u: User) -> Who:
    return Who(u.id, u.username, u.display_name or u.username, u.role, list(u.bots or []), bool(u.totp_enabled))


BUILTIN_ADMIN = Who(id="", username="admin", name="מנהל/ת מערכת", role="admin")


def login(username: str, password: str) -> tuple[str, Who] | None:
    """Password only: a session at once. (The sign-in endpoint asks for the second step first when the account
    uses two-step sign-in, see authenticate.)"""
    who = authenticate(username, password)
    return (start_session(who.id), who) if who else None


def authenticate(username: str, password: str) -> Who | None:
    """The account, when the user name and password are right (no session yet)."""
    global _DUMMY_HASH
    with get_session() as s:
        u = s.scalars(select(User).where(User.username == username.strip().lower())).first()
        if u is None:
            _DUMMY_HASH = _DUMMY_HASH or hash_password(secrets.token_hex(8))
            check_password(password, _DUMMY_HASH)
            return None
        if not u.active or not check_password(password, u.password_hash):
            return None
        if needs_rehash(u.password_hash):  # an older, weaker hash: redone now that the password is known
            u.password_hash = hash_password(password)
        u.last_login = datetime.now(timezone.utc)
        s.commit()
        return who_of(u)


def start_session(user_id: str, request: Request | None = None) -> str:
    """A new session; user_id "" is the built-in admin (ADMIN_TOKEN), used only on this computer. The address and
    browser are kept with it, for the list of the user's devices."""
    from app.api.audit import client_info

    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    ip, ua = client_info(request)
    with get_session() as s:
        s.add(UserSession(token_hash=_token_hash(token), user_id=user_id, expires_at=now + SESSION_MAX, last_seen_at=now,
                          ip=ip or None, user_agent=ua or None))
        s.execute(delete(UserSession).where(UserSession.expires_at < now))
        s.commit()
    return token


def admin_token_login(password: str, request: Request) -> str | None:
    """The dashboard's sign-in with ADMIN_TOKEN (no user name): a session of the built-in admin, in the cookie,
    so the master key itself is never kept in the browser."""
    s_ = get_settings()
    if not hmac.compare_digest(password.strip().encode(), s_.admin_token.encode()):
        return None
    if not (is_local(request) or s_.admin_token_anywhere):
        from app.api.audit import record

        record("admin_token_refused", request, actor="admin (ADMIN_TOKEN)", ok=False)
        raise HTTPException(status.HTTP_403_FORBIDDEN, ADMIN_TOKEN_LOCAL_ONLY)
    return start_session("", request)


def logout(token: str) -> None:
    with get_session() as s:
        s.execute(delete(UserSession).where(UserSession.token_hash == _token_hash(token)))
        s.commit()


ADMIN_TOKEN_LOCAL_ONLY = "סיסמת המנהל (ADMIN_TOKEN) עובדת רק במחשב שעליו רץ השרת. מכאן נכנסים עם שם משתמש וסיסמה."


def _aware(d: datetime | None) -> datetime | None:
    return d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)


def who_is(token: str, request: Request | None = None) -> Who | None:
    if not token:
        return None
    s_ = get_settings()
    if hmac.compare_digest(token.encode(), s_.admin_token.encode()):
        if is_local(request) or s_.admin_token_anywhere:
            return BUILTIN_ADMIN
        raise HTTPException(status.HTTP_403_FORBIDDEN, ADMIN_TOKEN_LOCAL_ONLY)
    with get_session() as s:
        sess = s.get(UserSession, _token_hash(token))
        if sess is None:
            return None
        now = datetime.now(timezone.utc)
        seen = _aware(sess.last_seen_at)
        if _aware(sess.expires_at) < now or seen is None or now - seen > SESSION_IDLE:
            s.delete(sess)  # ended: 12 hours after signing in, or 2 hours with no request
            s.commit()
            return None
        if now - seen > timedelta(minutes=1):  # not a write on every request
            sess.last_seen_at = now
            s.commit()
        if sess.user_id == "":  # signed in with ADMIN_TOKEN: still only on this computer
            if is_local(request) or s_.admin_token_anywhere:
                return BUILTIN_ADMIN
            raise HTTPException(status.HTTP_403_FORBIDDEN, ADMIN_TOKEN_LOCAL_ONLY)
        u = s.get(User, sess.user_id)
        if u is None or not u.active:
            return None
        return who_of(u)


# ---- what each role may call (method, path pattern under /api/v1/admin) ----
AGENT_ALLOWED = [
    ("GET", r"/me$"), ("POST", r"/logout$"), ("GET", r"/sites$"), ("GET", r"/config-problems$"),
    ("GET", r"/tickets.*"), ("PATCH", r"/tickets/[^/]+$"), ("POST", r"/tickets/[^/]+/notes$"),
    ("GET", r"/live.*"), ("POST", r"/live/[^/]+/(join|send|release|close)$"), ("POST", r"/agents/heartbeat$"),
    ("GET", r"/conversations/[^/]+$"), ("GET", r"/sites/[^/]+/(gaps|faq|kpis)$"),
    ("GET", r"/agents/me$"), ("PUT", r"/agents/me$"),  # their own picture and title
    ("GET", r"/changelog$"), ("POST", r"/changelog/seen$"),  # "what's new"
    ("GET", r"/profile$"), ("PUT", r"/profile/password$"),  # their own password and two-step sign-in
    ("POST", r"/profile/mfa/(setup|enable|disable|recovery)$"),
    ("GET", r"/profile/sessions$"), ("DELETE", r"/profile/sessions/[^/]+$"), ("POST", r"/profile/sessions/end-others$"),
]
# What an account that must turn on two-step sign-in may still open until it does
MFA_SETUP_OPEN = (r"/me$", r"/logout$", r"/profile(/.*)?$")
# Managers may do everything for their bots except these (bots are created and users are managed by
# admins; managers may manage agent accounts only, checked in the users endpoints).
ADMIN_ONLY = [(r"GET", r"/agents$"), (r"PUT", r"/agents/profile$"), (r"GET", r"/users/[^/]+/agent-profile$"),  # every agent's ratings; editing others' profiles
              (r".*", r"/logs.*"), (r"POST", r"/sites/quick$"), (r"POST", r"/sites$"), (r"DELETE", r"/sites/[^/]+$"), (r"POST", r"/sites/reload$"), (r"POST|DELETE", r"/restart$"), (r"GET|POST", r"/share$"),
              (r".*", r"/security.*"), (r".*", r"/audit.*"), (r".*", r"/sessions.*")]  # + the audit log, everyone's sessions  # the block list and the security events


def allowed(who: Who, method: str, path: str) -> bool:
    sub = path.split("/api/v1/admin", 1)[-1] or "/"
    if who.role == "admin":
        return True
    if who.role == "manager":
        if any(re.fullmatch(m, method) and re.fullmatch(p, sub) for m, p in ADMIN_ONLY):
            return False
        return True
    return any(method == m and re.match(p, sub) for m, p in AGENT_ALLOWED)


def site_in_path(path: str) -> str | None:
    m = re.search(r"/api/v1/admin/sites/([^/]+)", path)
    return m.group(1) if m and m.group(1) not in ("quick",) else None


def request_token(request: Request) -> tuple[str, bool]:
    """(token, came from the cookie). A script's Authorization header wins over the cookie."""
    bearer = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    return (bearer, False) if bearer else (cookie_token(request), True)


def require_user(request: Request, authorization: str = Header(default="")) -> Who:
    token, by_cookie = request_token(request)
    if by_cookie and token:
        check_csrf(request)
    who = who_is(token, request)
    if who is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired sign-in")
    if who.mfa_setup_required:
        sub = request.url.path.split("/api/v1/admin", 1)[-1] or "/"
        if not any(re.match(p, sub) for p in MFA_SETUP_OPEN):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "צריך להפעיל אימות דו-שלבי לפני שממשיכים (בדף הפרופיל)",
                                headers={"X-MFA-Setup": "required"})
    if not allowed(who, request.method, request.url.path):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "אין לך הרשאה לפעולה הזו")
    sid = site_in_path(request.url.path)
    if sid and not who.can_see(sid):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "אין לך הרשאה לבוט הזה")
    request.state.who = who
    return who


def current(request: Request) -> Who:
    return getattr(request.state, "who", BUILTIN_ADMIN)
