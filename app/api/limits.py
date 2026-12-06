"""Protecting the public bot and the server (security, stage 4).

* Rate limits in layers, for the chat: per address a minute and an hour, per conversation a minute (messages in a
  row), and per bot a day. A visitor over a limit gets a polite answer in the chat, not an error.
* A queue for answers: at most MAX_CONCURRENT_ANSWERS are written at the same time (the model and the CPU are
  shared); the next ones wait their turn, up to ANSWER_QUEUE_MAX waiting and ANSWER_QUEUE_WAIT_SECONDS each.
* A block list of addresses (single addresses or ranges), managed in the dashboard ("אבטחה"); the server's own
  computer is never blocked.
* Recent events (limits reached, blocked addresses, requests from websites that are not allowed), kept in memory
  for the dashboard, and written to the server log.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from app.config import get_settings

log = logging.getLogger(__name__)

EVENTS: deque = deque(maxlen=300)
_seen_event: dict[tuple, float] = {}  # (kind, ip, site, detail) -> last time logged: the same event once in 10 minutes
EVENT_QUIET = 600.0


def event(kind: str, ip: str = "", site: str = "", detail: str = "") -> None:
    now = time.monotonic()
    key = (kind, ip, site, detail)
    if now - _seen_event.get(key, -1e9) < EVENT_QUIET:
        for e in reversed(EVENTS):  # the same thing again: counted on its line
            if (e["kind"], e["ip"], e["site"], e["detail"]) == key:
                e["count"] += 1
                e["last"] = datetime.now(timezone.utc).isoformat()
                break
        return
    _seen_event[key] = now
    if len(_seen_event) > 5000:
        _seen_event.clear()
    at = datetime.now(timezone.utc).isoformat()
    EVENTS.append({"kind": kind, "ip": ip, "site": site, "detail": detail[:200], "at": at, "last": at, "count": 1})
    log.warning("security: %s ip=%s site=%s %s", kind, ip or "-", site or "-", detail[:200])


# ---------- rate limits ----------

class Window:
    """How many accepted hits each key had in the last `seconds`."""

    def __init__(self, seconds: float):
        self.seconds = seconds
        self.hits: dict[str, deque] = defaultdict(deque)

    def full(self, key: str, limit: int) -> bool:
        if limit <= 0:
            return False
        now, q = time.monotonic(), self.hits[key]
        while q and now - q[0] > self.seconds:
            q.popleft()
        return len(q) >= limit

    def add(self, key: str) -> None:
        self.hits[key].append(time.monotonic())
        if len(self.hits) > 20000:  # memory guard: drop keys with nothing recent
            for k in [k for k, q in self.hits.items() if not q or time.monotonic() - q[-1] > self.seconds]:
                self.hits.pop(k, None)


MINUTE, HOUR, CONVERSATION = Window(60), Window(3600), Window(60)
_daily: dict[tuple[str, str], int] = {}  # (bot id, UTC date) -> visitor messages today


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def daily_count(site_id: str) -> int:
    key = (site_id, _today())
    if key not in _daily:  # first time today (or after a restart): what is already in the database
        _daily.clear() if len(_daily) > 500 else None
        _daily[key] = _count_today(site_id)
    return _daily[key]


def _count_today(site_id: str) -> int:
    from sqlalchemy import func, select

    from app.db.models import Conversation, Message
    from app.db.session import get_session

    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        with get_session() as s:
            return int(s.scalar(select(func.count(Message.id)).join(Conversation, Message.conversation_id == Conversation.id)
                                .where(Conversation.site_id == site_id, Conversation.internal.isnot(True),
                                       Message.role == "user", Message.created_at >= start)) or 0)
    except Exception:  # noqa: BLE001  (a count must never stop the chat)
        log.debug("could not count today's messages", exc_info=True)
        return 0


def check_chat(ip: str, site_id: str, conversation_id: str | None) -> str | None:
    """Which limit a new visitor message is over ("minute", "hour", "conversation", "daily"), or None: then it is
    counted. A message over a limit is not counted, so waiting is enough to be let in again."""
    s = get_settings()
    if MINUTE.full(ip, s.rate_limit_per_minute):
        kind = "minute"
    elif HOUR.full(ip, s.rate_limit_per_hour):
        kind = "hour"
    elif conversation_id and CONVERSATION.full(conversation_id, s.rate_limit_per_conversation):
        kind = "conversation"
    elif s.daily_messages_per_bot > 0 and daily_count(site_id) >= s.daily_messages_per_bot:
        kind = "daily"
    else:
        MINUTE.add(ip)
        HOUR.add(ip)
        if conversation_id:
            CONVERSATION.add(conversation_id)
        if s.daily_messages_per_bot > 0:
            _daily[(site_id, _today())] = daily_count(site_id) + 1
        return None
    event("limit_" + kind, ip, site_id)
    return kind


POLITE = {
    "he": {
        "minute": "נשלחו הרבה הודעות בזמן קצר. אפשר לנסות שוב בעוד דקה 🙂",
        "conversation": "נשלחו הרבה הודעות בזמן קצר. אפשר לנסות שוב בעוד דקה 🙂",
        "hour": "הגעת למספר ההודעות המרבי לשעה. אפשר לנסות שוב מאוחר יותר.",
        "daily": "הבוט קיבל היום יותר שאלות מהרגיל ולא יכול לענות כרגע. אפשר לנסות שוב מחר.",
        "busy": "יש עכשיו הרבה פניות במקביל ולא הספקתי לענות. אפשר לשלוח את השאלה שוב בעוד רגע 🙏",
    },
    "en": {
        "minute": "Many messages were sent in a short time. Please try again in a minute 🙂",
        "conversation": "Many messages were sent in a short time. Please try again in a minute 🙂",
        "hour": "You reached the maximum number of messages for this hour. Please try again later.",
        "daily": "The bot received more questions than usual today and cannot answer right now. Please try again tomorrow.",
        "busy": "Many people are asking right now and I could not answer in time. Please send your question again in a moment 🙏",
    },
}


def polite(kind: str, lang: str, handoff: bool = False) -> dict:
    """The chat's answer when a limit was reached (or the queue was full): shown like any bot message."""
    text = POLITE.get(lang if lang in POLITE else "he", POLITE["he"])[kind]
    return {"type": "final", "kind": "limited", "limit": kind, "text": text, "sources": [],
            "handoff_offer": bool(handoff and kind == "daily")}


# ---------- the queue for answers ----------

_sems: dict[int, asyncio.Semaphore] = {}
_waiting = 0
_answering = 0


def _sem(n: int) -> asyncio.Semaphore:
    loop = id(asyncio.get_running_loop())
    sem = _sems.get(loop)
    if sem is None:
        sem = _sems[loop] = asyncio.Semaphore(n)
    return sem


def queue_state() -> dict:
    return {"answering": _answering, "waiting": _waiting, "max": get_settings().max_concurrent_answers}


@asynccontextmanager
async def answer_slot(site_id: str = "", ip: str = ""):
    """Yields True with a free place to answer (waiting for one if needed), or False when the queue is full or the
    wait was too long: the caller then answers politely instead."""
    global _waiting, _answering
    s = get_settings()
    if s.max_concurrent_answers <= 0:
        yield True
        return
    sem = _sem(s.max_concurrent_answers)
    if sem.locked() and _waiting >= s.answer_queue_max:
        event("queue_full", ip, site_id, f"{_waiting} waiting")
        yield False
        return
    _waiting += 1
    try:
        await asyncio.wait_for(sem.acquire(), timeout=s.answer_queue_wait_seconds)
        got = True
    except asyncio.TimeoutError:
        got = False
        event("queue_timeout", ip, site_id, f"waited {s.answer_queue_wait_seconds:.0f}s")
    finally:
        _waiting -= 1
    if not got:
        yield False
        return
    _answering += 1
    try:
        yield True
    finally:
        _answering -= 1
        sem.release()


async def queued(events, site_id: str = "", ip: str = "", lang: str = "he"):
    """The chat's events, written only when there is a free place (see answer_slot); otherwise a polite answer."""
    async with answer_slot(site_id, ip) as ok:
        if not ok:
            await events.aclose()
            yield polite("busy", lang)
            yield {"type": "done"}
            return
        async for ev in events:
            yield ev


# ---------- the block list ----------

_blocked: list[tuple[str, object]] | None = None  # (as written, network)


def _load() -> list:
    from sqlalchemy import select

    from app.db.models import BlockedIP
    from app.db.session import get_session

    out = []
    try:
        with get_session() as s:
            for b in s.scalars(select(BlockedIP)).all():
                try:
                    out.append((b.ip, ipaddress.ip_network(b.ip, strict=False)))
                except ValueError:
                    continue
    except Exception:  # noqa: BLE001  (no table yet: nothing blocked)
        log.debug("could not read the block list", exc_info=True)
    return out


def reload_blocked() -> None:
    global _blocked
    _blocked = _load()


def parse_network(value: str):
    """'1.2.3.4', '1.2.3.0/24' or an IPv6 address/range; raises ValueError."""
    return ipaddress.ip_network(value.strip(), strict=False)


def is_blocked(ip: str) -> bool:
    global _blocked
    if _blocked is None:
        _blocked = _load()
    if not _blocked or not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for _, net in _blocked if addr.version == net.version)
