"""Live chat with a human agent (take-over).

Agents who mark themselves available in the dashboard send a heartbeat. When a visitor asks for
a person and an agent is online, the widget offers "talk to an agent now": the conversation moves
to "waiting", an agent joins it ("live"), messages go both ways, and the agent can hand it back
to the bot ("ended"). Both sides poll every couple of seconds (plain HTTP, so it also works through
proxies and tunnels). When nobody is online, the visitor gets the contact form as before.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.db.models import Conversation, Message

ONLINE_SECONDS = 60
_agents: dict[str, tuple[float, bool]] = {}  # name -> (last heartbeat, available)
_lock = threading.Lock()

TEXT = {
    "choice": {"he": "נציג/ה זמין/ה עכשיו. איך נוח לך להמשיך?", "en": "An agent is available now. How would you like to continue?"},
    "choice_live": {"he": "שיחה עם נציג אונליין", "en": "Chat with an agent now"},
    "choice_form": {"he": "השארת פנייה למחלקה", "en": "Leave a request"},
    "offer": {"he": "נציג/ה זמין/ה עכשיו בצ'אט. אפשר להתחיל שיחה, או להשאיר פרטים ונחזור אליך.",
              "en": "An agent is available in the chat now. Start a chat, or leave your details and we'll get back to you."},
    "waiting": {"he": "מעביר/ה אותך לנציג/ה. זה ייקח רגע, אפשר כבר לכתוב מה צריך.",
                "en": "Connecting you to an agent. It takes a moment; you can already write what you need."},
    "joined": {"he": "{agent} הצטרף/ה לשיחה.", "en": "{agent} joined the chat."},
    "returned": {"he": "הנציג/ה סיים/ה את השיחה. אני כאן אם יש עוד שאלות.",
                 "en": "The agent ended the chat. I'm here if you have more questions."},
    "visitor_left": {"he": "הפונה סיים/ה את השיחה עם הנציג.", "en": "The visitor ended the chat."},
    "idle_check": {"he": "האם יש עוד משהו שאפשר לעזור בו? אם לא נשמע ממך, השיחה תיסגר בעוד {minutes} דקות.",
                   "en": "Is there anything else I can help with? If we don't hear from you, the chat closes in {minutes} minutes."},
    "closed_auto": {"he": "השיחה נסגרה כי לא התקבלה תגובה. אפשר לכתוב שוב בכל רגע ותיפתח שיחה חדשה.",
                    "en": "The chat was closed because there was no reply. Write again any time to start a new one."},
    "closed_agent": {"he": "{agent} סגר/ה את השיחה. תודה שפנית אלינו!",
                     "en": "{agent} closed the chat. Thank you for contacting us!"},
    "closed_visitor": {"he": "השיחה הסתיימה. תודה!", "en": "The chat has ended. Thank you!"},
}


def text(key: str, lang: str, **kw) -> str:
    t = TEXT[key]
    return (t.get(lang) or t["en"]).format(**kw)


def now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- agents
def heartbeat(name: str, available: bool) -> None:
    with _lock:
        _agents[name.strip()[:128] or "נציג"] = (time.monotonic(), available)


def agents_online() -> list[str]:
    cutoff = time.monotonic() - ONLINE_SECONDS
    with _lock:
        return sorted(n for n, (seen, available) in _agents.items() if available and seen >= cutoff)


def reset_agents() -> None:  # tests
    with _lock:
        _agents.clear()


# ---------------------------------------------------------------- conversation state
def _system(session: Session, conv: Conversation, kind: str, body: str, role: str = "system",
            author: str | None = None) -> Message:
    m = Message(conversation_id=conv.id, role=role, text=body, kind=kind, author=author)
    session.add(m)
    conv.messages.append(m)
    conv.last_activity_at = now()
    return m


def request_live(session: Session, conv: Conversation) -> Message:
    conv.live_state = "waiting"
    conv.live_requested_at = now()
    conv.handoff_state = "none"  # the contact form is no longer needed
    conv.handoff_reason = conv.handoff_reason or "explicit_request"
    m = _system(session, conv, "live_wait", text("waiting", conv.language))
    session.commit()
    return m


def join(session: Session, conv: Conversation, agent: str) -> Message:
    conv.live_state = "live"
    conv.live_agent = agent
    conv.handoff_state = "none"  # a person took over: the contact form is no longer needed
    m = _system(session, conv, "live_join", text("joined", conv.language, agent=agent), author=agent)
    session.commit()
    return m


def agent_message(session: Session, conv: Conversation, agent: str, body: str) -> Message:
    if conv.live_state != "live" or conv.live_agent != agent:
        join(session, conv, agent)
    m = _system(session, conv, "live", body.strip()[:4000], role="agent", author=agent)
    session.commit()
    return m


def end(session: Session, conv: Conversation, by_visitor: bool = False) -> Message:
    conv.live_state = "ended"
    m = _system(session, conv, "live_end", text("visitor_left" if by_visitor else "returned", conv.language))
    session.commit()
    return m


def close(session: Session, conv: Conversation, by: str, agent: str | None = None) -> Message | None:
    """Closes the conversation for good: it moves to "closed chats" in the dashboard, and the next
    message from the visitor starts a new conversation."""
    if conv.closed_at is not None:
        return None
    key = {"auto": "closed_auto", "agent": "closed_agent"}.get(by, "closed_visitor")
    name = agent or conv.live_agent or ("הנציג/ה" if conv.language == "he" else "The agent")
    m = _system(session, conv, "closed", text(key, conv.language, agent=name), role="system")
    if is_live(conv):
        conv.live_state = "ended"
    conv.closed_at = now()
    conv.closed_by = by
    session.commit()
    return m


def is_closed(conv: Conversation) -> bool:
    return conv.closed_at is not None


def sweep_idle(session: Session, at: datetime | None = None) -> dict:
    """Run every half minute: asks "anything else?" in conversations where the visitor went quiet after
    our last message, and closes those that stay quiet. Conversations waiting for an agent, or where
    the visitor wrote last (the answer is ours to give), are left alone."""
    from datetime import timedelta

    from sqlalchemy import select

    from app.sites.settings import get_bot_settings

    at = at or now()
    asked = closed = 0
    convs = session.scalars(select(Conversation).where(
        Conversation.closed_at.is_(None), Conversation.internal.isnot(True),
        Conversation.last_activity_at >= at - timedelta(hours=6))).all()
    for conv in convs:
        bot = get_bot_settings(session, conv.site_id)
        if not bot.auto_close or conv.live_state == "waiting":
            continue
        msgs = conv.messages
        if not msgs or not any(m.role == "user" for m in msgs):
            continue
        last = msgs[-1]
        if last.role == "user" or last.created_at is None:
            continue
        quiet = at - last.created_at
        if last.kind == "idle_check":
            if quiet >= timedelta(minutes=bot.idle_close_minutes):
                close(session, conv, "auto")
                closed += 1
        elif quiet >= timedelta(minutes=bot.idle_ask_minutes):
            _system(session, conv, "idle_check",
                    text("idle_check", conv.language, minutes=bot.idle_close_minutes), role="assistant")
            session.commit()
            asked += 1
    return {"asked": asked, "closed": closed}


async def idle_loop(interval: float = 30.0) -> None:
    import asyncio
    import logging

    from app.db.session import get_session

    log = logging.getLogger(__name__)
    while True:
        await asyncio.sleep(interval)
        try:
            with get_session() as s:
                r = await asyncio.to_thread(sweep_idle, s)
            if r["closed"]:
                log.info("closed %d inactive conversation(s)", r["closed"])
        except Exception:  # noqa: BLE001
            log.exception("inactivity check failed")


def is_live(conv: Conversation) -> bool:
    return conv.live_state in ("waiting", "live")


def message_dict(m: Message) -> dict:
    return {"id": m.id, "role": m.role, "kind": m.kind, "text": m.text, "author": m.author,
            "created_at": m.created_at.isoformat() if m.created_at else None}


# A message gets its time when it is created, but is saved a moment later (longer while a scan holds the
# database). Clients therefore ask again for a short window before the last time they saw, and drop the
# messages they already have by id.
OVERLAP_SECONDS = 120


def newer_than(messages, after: str):
    """Messages created after `after` (ISO time) minus the overlap window."""
    from datetime import datetime, timedelta, timezone

    if not after:
        return list(messages)
    try:
        t = datetime.fromisoformat(after.strip().replace(" ", "+").replace("Z", "+00:00"))
    except ValueError:
        return list(messages)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    cutoff = t - timedelta(seconds=OVERLAP_SECONDS)
    return [m for m in messages if m.created_at is None or m.created_at > cutoff]


# ---------------------------------------------------------------- agent profiles
def profile(session: Session, name: str | None) -> dict | None:
    """{name, title, avatar_url} of an agent, for the visitor's widget (None without a name)."""
    from app.db.models import AgentProfile
    from sqlalchemy import select

    if not name:
        return None
    p = session.scalars(select(AgentProfile).where(AgentProfile.name == name)).first()
    return {"name": name, "title": (p.title if p else None) or None,
            "avatar_url": f"/api/v1/agents/{p.id}/avatar?v={int(p.updated_at.timestamp())}" if p and p.avatar else None}


def last_agent(conv: Conversation) -> str | None:
    """The person who last wrote (or joined) in this conversation."""
    for m in reversed(conv.messages):
        if m.author and m.role in ("agent", "system"):
            return m.author
    return conv.live_agent
