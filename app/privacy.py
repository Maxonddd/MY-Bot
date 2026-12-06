"""Keeping personal data only as long as needed.

* `purge_old_conversations`: each bot's conversations older than its "keep conversations" setting (BotSettings.
  keep_conversations_days) are deleted with their messages, tickets and the stars for the agent. A conversation
  with a ticket that is still open, or a live chat in progress, waits until it is handled.
* `delete_bot_completely`: a customer leaves. Everything of the bot goes: its scans and knowledge base, its
  conversations and tickets, its gaps and check questions, its ID list, its settings, its report files and its
  configuration file. The audit log keeps that it happened (who and when), not what was in it.

Deleted rows are overwritten with zeros in the database file (SQLite secure_delete) and the write-ahead log is
emptied, so they cannot be read back from the file. Copies in backups made before stay until those backups
roll off (deploy/backup.conf: 7 days, 4 weeks).
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, or_, select, text

log = logging.getLogger(__name__)

BATCH = 400  # conversations per delete statement (SQLite's limit on bound values is 32766)
KEEP_DEFAULT_DAYS = 180


@contextmanager
def _overwriting(session):
    """Deleted content is overwritten with zeros (SQLite), then the write-ahead log is emptied."""
    sqlite = session.get_bind().dialect.name == "sqlite"
    if sqlite:
        session.execute(text("PRAGMA secure_delete = ON"))
    try:
        yield
    finally:
        if sqlite:
            try:
                session.execute(text("PRAGMA secure_delete = OFF"))  # the pooled connection goes back as it was
                session.commit()
                session.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
            except Exception:  # noqa: BLE001  (best effort: another connection may be reading)
                log.debug("could not empty the write-ahead log", exc_info=True)


def _delete_conversation_rows(session, ids: list[str]) -> dict:
    from app.db.models import AgentRating, Conversation, Message, Ticket

    counts = {"conversations": 0, "messages": 0, "tickets": 0}
    for i in range(0, len(ids), BATCH):
        part = ids[i:i + BATCH]
        counts["tickets"] += session.execute(delete(Ticket).where(Ticket.conversation_id.in_(part))).rowcount or 0
        session.execute(delete(AgentRating).where(AgentRating.conversation_id.in_(part)))
        counts["messages"] += session.execute(delete(Message).where(Message.conversation_id.in_(part))).rowcount or 0
        counts["conversations"] += session.execute(delete(Conversation).where(Conversation.id.in_(part))).rowcount or 0
    return counts


def expired_conversations(session, site_id: str, days: int, now: datetime | None = None) -> list[str]:
    """Ids of the bot's conversations whose last activity is older than `days` and that nobody still handles."""
    from app.db.models import Conversation, Ticket

    if days <= 0:
        return []
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    still_open = select(Ticket.conversation_id).where(Ticket.status != "resolved")
    q = (select(Conversation.id)
         .where(Conversation.site_id == site_id,
                func.coalesce(Conversation.last_activity_at, Conversation.started_at) < cutoff,
                or_(Conversation.live_state.is_(None), Conversation.live_state.not_in(("waiting", "live"))),
                Conversation.id.not_in(still_open)))
    return list(session.scalars(q))


def purge_old_conversations(now: datetime | None = None) -> dict[str, dict]:
    """Runs over every bot that has conversations (also bots deleted before full deletion existed: the default
    applies to them). Returns what was deleted per bot (only bots where something was)."""
    from app.db.models import Conversation
    from app.db.session import get_session
    from app.sites.settings import get_bot_settings

    done: dict[str, dict] = {}
    with get_session() as s:
        for site_id in list(s.scalars(select(Conversation.site_id).distinct())):
            days = get_bot_settings(s, site_id).keep_conversations_days
            ids = expired_conversations(s, site_id, days, now)
            if not ids:
                continue
            with _overwriting(s):
                counts = _delete_conversation_rows(s, ids)
                s.commit()
            done[site_id] = {**counts, "days": days}
    for site_id, c in done.items():
        log.info("deleted %d conversation(s) of %s older than %d days (%d tickets)", c["conversations"], site_id,
                 c["days"], c["tickets"])
        from app.api.audit import record

        record("conversations_expired", actor="המערכת", target=site_id,
               detail=f"{c['conversations']} שיחות, {c['tickets']} פניות, ישנות מ-{c['days']} ימים")
    return done


async def privacy_loop(first_delay: float = 120, every: float = 6 * 3600) -> None:
    """In the background: old conversations are deleted soon after start and then every few hours."""
    await asyncio.sleep(first_delay)
    while True:
        try:
            await asyncio.to_thread(purge_old_conversations)
        except Exception:  # noqa: BLE001
            log.exception("could not delete old conversations")
        await asyncio.sleep(every)


def _report_files(site_id: str) -> list:
    from app.ingestion import checkpoint
    from app.knowledge.report import _testset_path

    base = _testset_path(site_id)
    files = [base, checkpoint._path(site_id)]
    for suffix in ("e2e", "e2e.questions", "pipelines", "pipelines.questions"):
        files.append(base.with_name(f"{base.stem}.{suffix}.json"))
    return files


async def delete_bot_completely(site_id: str) -> dict:
    """Everything of one bot, in the database, in files and in memory. Returns what was deleted."""
    from app.db.models import (AllowedPerson, CheckQuestion, CheckRun, Chunk, Conversation, IngestionRun,
                               LearningReport, Page, SiteFrame, SiteSettings, User)
    from app.db.session import get_session
    from app.ingestion.scheduler import stop_ingestion
    from app.knowledge import enrich
    from app.knowledge.index import index_cache
    from app.quality import checks, e2e
    from app.sites.registry import get_registry
    from app.sites.settings import forget

    # 1. nothing keeps writing for this bot
    await stop_ingestion(site_id)
    enrich.stop(site_id)
    task = e2e.TASKS.get(site_id)
    if task is not None and not task.done():
        task.cancel()

    # 2. the database
    counts: dict = {}
    with get_session() as s, _overwriting(s):
        conv_ids = list(s.scalars(select(Conversation.id).where(Conversation.site_id == site_id)))
        counts.update(_delete_conversation_rows(s, conv_ids))
        from app.db.models import AgentRating, Ticket

        # tickets and stars whose conversation was already gone
        counts["tickets"] += s.execute(delete(Ticket).where(Ticket.site_id == site_id)).rowcount or 0
        s.execute(delete(AgentRating).where(AgentRating.site_id == site_id))
        counts["chunks"] = s.execute(delete(Chunk).where(Chunk.site_id == site_id)).rowcount or 0
        counts["pages"] = s.execute(delete(Page).where(Page.site_id == site_id)).rowcount or 0
        counts["allowed_ids"] = s.execute(delete(AllowedPerson).where(AllowedPerson.site_id == site_id)).rowcount or 0
        counts["checks"] = s.execute(delete(CheckQuestion).where(CheckQuestion.site_id == site_id)).rowcount or 0
        for model in (CheckRun, IngestionRun, LearningReport, SiteFrame, SiteSettings):
            s.execute(delete(model).where(model.site_id == site_id))
        # Dashboard users: the bot leaves their list. An empty list means "every bot", so a manager or agent who
        # had only this bot is switched off instead of suddenly seeing every other customer.
        disabled = []
        for user in s.scalars(select(User).where(User.role != "admin")).all():
            bots = list(user.bots or [])
            if site_id not in bots:
                continue
            user.bots = [b for b in bots if b != site_id]
            if not user.bots:
                user.active = False
                disabled.append(user.username)
        counts["users_disabled"] = disabled
        s.commit()

    # 3. files: report questions and results, the scan's resume point, the configuration file
    removed = 0
    for path in _report_files(site_id):
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    counts["files"] = removed
    counts["config_file"] = bool(get_registry().remove(site_id))

    # 4. memory
    index_cache.invalidate(site_id)
    forget(site_id)
    for status in (enrich.STATUS, e2e.STATUS, checks.STATUS):
        status.pop(site_id, None)
    e2e.TASKS.pop(site_id, None)
    from app.api import limits

    for key in [k for k in limits._daily if k[0] == site_id]:
        limits._daily.pop(key, None)
    log.info("bot %s deleted completely: %s", site_id, counts)
    return counts


def leftovers(site_id: str) -> dict[str, int]:
    """Rows still carrying the bot's id (tests, and a check after deleting): every table with a site_id column."""
    from app.db.models import Base, Conversation, Message
    from app.db.session import get_session

    found: dict[str, int] = {}
    with get_session() as s:
        for table in Base.metadata.sorted_tables:
            if "site_id" in table.c:
                n = s.scalar(select(func.count()).select_from(table).where(table.c.site_id == site_id)) or 0
                if n:
                    found[table.name] = n
        orphans = s.scalar(select(func.count()).select_from(Message).where(
            ~Message.conversation_id.in_(select(Conversation.id)))) or 0
        if orphans:
            found["messages_without_conversation"] = orphans
    return found


