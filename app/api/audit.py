"""The audit log (security, stage 5): who did what sensitive thing in the dashboard, when, from where, and whether it
worked. Admins read it on the "יומן ביקורת" page, filter it and export it as CSV.

Two kinds of entries:
* explicit ones, written where the action happens, with what changed (sign-ins, two-step sign-in, passwords,
  users and their roles / bots, blocked addresses, sessions ended);
* the dashboard's other sensitive requests (bots, their access lists, files, deleting conversations or tickets,
  restarting the server, the share link), written by `middleware` from the list in AUDITED.
Routine requests (chat messages, heartbeats, reading pages) are never written, so the log stays readable.
Entries are kept for RETENTION_DAYS.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

RETENTION_DAYS = 365
_writes = 0

# Hebrew names, also used by the dashboard
ACTIONS = {
    "login_ok": "כניסה", "login_failed": "כניסה נכשלה", "login_locked": "כניסה נחסמה זמנית",
    "login_mfa_failed": "קוד אימות שגוי", "login_recovery_code": "כניסה עם קוד שחזור", "logout": "יציאה",
    "admin_token_login": "כניסה עם סיסמת המנהל", "admin_token_refused": "סיסמת המנהל מחוץ למחשב השרת",
    "password_changed": "שינוי סיסמה", "password_reset": "איפוס סיסמה למשתמש",
    "mfa_enabled": "הפעלת אימות דו-שלבי", "mfa_disabled": "כיבוי אימות דו-שלבי", "mfa_reset": "איפוס אימות דו-שלבי",
    "mfa_recovery_codes": "קודי שחזור חדשים",
    "user_created": "יצירת משתמש", "user_deleted": "מחיקת משתמש", "user_role_changed": "שינוי תפקיד",
    "user_bots_changed": "שינוי בוטים של משתמש", "user_deactivated": "השבתת משתמש", "user_activated": "הפעלת משתמש",
    "user_renamed": "שינוי שם משתמש",
    "session_ended": "ניתוק חיבור", "sessions_ended_others": "ניתוק מכל המכשירים האחרים",
    "ip_blocked": "חסימת כתובת", "ip_unblocked": "ביטול חסימת כתובת",
    "bot_created": "יצירת בוט", "bot_deleted": "מחיקת בוט וכל הנתונים שלו",
    "conversations_expired": "מחיקה אוטומטית של שיחות ישנות", "bot_settings_changed": "שינוי הגדרות בוט",
    "bot_sources_changed": "שינוי מקורות מידע", "bot_reset": "איפוס הידע של בוט", "bot_scan_stopped": "עצירת סריקה",
    "bot_access_list_changed": "שינוי רשימת המורשים לבוט", "bot_document_added": "הוספת קובץ לידע",
    "bot_document_removed": "מחיקת קובץ מהידע", "bot_faq_changed": "שינוי תשובה ידנית",
    "agent_profile_changed": "שינוי פרופיל נציג",
    "conversations_deleted": "מחיקת שיחות", "tickets_deleted": "מחיקת פניות",
    "share_link": "קישור שיתוף", "server_restart": "הפעלה מחדש של השרת",
}

# The dashboard's other sensitive requests: (methods, path under /api/v1/admin, action). The bot id, when the
# path has one, is the entry's target.
AUDITED = [
    ("POST", r"/sites(/quick)?", "bot_created"),
    ("DELETE", r"/sites/(?P<bot>[^/]+)", "bot_deleted"),
    ("PUT", r"/sites/(?P<bot>[^/]+)/settings", "bot_settings_changed"),
    ("PUT", r"/sites/(?P<bot>[^/]+)/sources", "bot_sources_changed"),
    ("POST", r"/sites/(?P<bot>[^/]+)/reset", "bot_reset"),
    ("POST", r"/sites/(?P<bot>[^/]+)/stop", "bot_scan_stopped"),
    ("PUT|DELETE", r"/sites/(?P<bot>[^/]+)/allowed-ids", "bot_access_list_changed"),
    ("POST", r"/sites/(?P<bot>[^/]+)/documents", "bot_document_added"),
    ("DELETE", r"/sites/(?P<bot>[^/]+)/documents/[^/]+", "bot_document_removed"),
    ("POST|DELETE", r"/sites/(?P<bot>[^/]+)/faq(/[^/]+)?", "bot_faq_changed"),
    ("PUT", r"/agents/profile", "agent_profile_changed"),
    ("DELETE", r"/conversations(/[^/]+)?", "conversations_deleted"),
    ("DELETE", r"/tickets/[^/]+", "tickets_deleted"),
    ("POST", r"/tickets/delete", "tickets_deleted"),
    ("POST", r"/share", "share_link"),
    ("POST|DELETE", r"/restart", "server_restart"),
]
_AUDITED = [(re.compile(m), re.compile(r"/api/v1/admin" + p + r"/?"), a) for m, p, a in AUDITED]


def client_info(request) -> tuple[str, str]:
    if request is None:
        return "", ""
    from app.api.security import client_ip

    return client_ip(request), (request.headers.get("user-agent") or "")[:300]


def actor_of(request) -> tuple[str, str]:
    """(user name, user id) of the signed-in user, if any."""
    who = getattr(getattr(request, "state", None), "who", None) if request is not None else None
    if who is None:
        return "", ""
    return (who.username if who.id else "admin (ADMIN_TOKEN)"), who.id


def record(action: str, request=None, *, actor: str | None = None, actor_id: str | None = None, target: str = "",
           detail: str = "", ok: bool = True) -> None:
    """Writes one entry. Never raises: the action itself must not fail because of its log."""
    global _writes
    from app.db.models import AuditEvent
    from app.db.session import get_session

    ip, ua = client_info(request)
    a_name, a_id = actor_of(request)
    try:
        with get_session() as s:
            s.add(AuditEvent(action=action, actor=(actor if actor is not None else a_name)[:64],
                             actor_id=(actor_id if actor_id is not None else a_id) or "", target=str(target)[:120],
                             detail=str(detail)[:500], ip=ip[:64], device=device_name(ua)[:80], ok=ok))
            s.commit()
        _writes += 1
        if _writes % 500 == 1:
            prune()
    except Exception:  # noqa: BLE001
        log.warning("could not write the audit log entry %s", action, exc_info=True)


def prune() -> None:
    from sqlalchemy import delete

    from app.db.models import AuditEvent
    from app.db.session import get_session

    try:
        with get_session() as s:
            s.execute(delete(AuditEvent).where(AuditEvent.at < datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)))
            s.commit()
    except Exception:  # noqa: BLE001
        log.debug("could not prune the audit log", exc_info=True)


def matched(method: str, path: str) -> tuple[str, str] | None:
    for m, p, action in _AUDITED:
        hit = p.fullmatch(path)
        if hit and m.fullmatch(method):
            return action, (hit.groupdict().get("bot") or "")
    return None


async def middleware(request, call_next):
    """Writes the sensitive dashboard requests in AUDITED (after they ran, with whether they worked)."""
    response = await call_next(request)
    hit = matched(request.method, request.url.path) if request.method not in ("GET", "HEAD", "OPTIONS") else None
    if hit and getattr(request.state, "who", None) is not None:
        action, bot = hit
        detail = "" if response.status_code < 400 else f"HTTP {response.status_code}"
        await asyncio.to_thread(record, action, request, target=bot, detail=detail, ok=response.status_code < 400)
    return response


# ---------- which device ----------

def device_name(ua: str | None) -> str:
    """'Chrome on Windows', 'Safari on iPhone', or 'script' for tools without a browser."""
    ua = ua or ""
    low = ua.lower()
    if not ua:
        return ""
    if any(t in low for t in ("python", "httpx", "curl", "powershell", "wget", "testclient", "okhttp")):
        return "סקריפט"
    if "edg/" in low:
        browser = "Edge"
    elif "opr/" in low or "opera" in low:
        browser = "Opera"
    elif "firefox/" in low or "fxios" in low:
        browser = "Firefox"
    elif "samsungbrowser" in low:
        browser = "Samsung Internet"
    elif "chrome/" in low or "crios" in low:
        browser = "Chrome"
    elif "safari/" in low:
        browser = "Safari"
    else:
        browser = "דפדפן"
    if "iphone" in low:
        system = "iPhone"
    elif "ipad" in low:
        system = "iPad"
    elif "android" in low:
        system = "Android"
    elif "windows" in low:
        system = "Windows"
    elif "mac os" in low or "macintosh" in low:
        system = "Mac"
    elif "linux" in low:
        system = "Linux"
    else:
        system = ""
    return f"{browser} ב-{system}" if system else browser
