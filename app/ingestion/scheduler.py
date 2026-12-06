"""Background refresh: re-crawls every site according to `crawl.refresh_interval_hours`."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.db.models import IngestionRun
from app.db.session import get_session
from app.ingestion.pipeline import ingest_site
from app.sites.registry import get_registry

log = logging.getLogger(__name__)

_running: dict[str, asyncio.Task | None] = {}
_one_at_a_time: asyncio.Lock | None = None  # scans run one after another (SQLite has one writer)
_lock_loop: asyncio.AbstractEventLoop | None = None


_pausing: set[str] = set()
_stopping: set[str] = set()  # stopped from the dashboard: the pages read so far are kept, and it ends there


def is_running(site_id: str) -> bool:
    return site_id in _running


def is_pausing(site_id: str) -> bool:
    return site_id in _pausing


def is_stopping(site_id: str) -> bool:
    return site_id in _stopping


async def finish_ingestion(site_id: str, timeout: float = 30) -> bool:
    """Stops a running scan for good ("עצירת הסריקה"): every page read so far stays (each page is saved as it is
    read), nothing the bot knew is removed, and the scan does not continue later from this place."""
    from app.ingestion import checkpoint

    checkpoint.clear(site_id)  # a paused scan's place is dropped too
    task = _running.get(site_id)
    if task is None or task.done():
        return False
    _stopping.add(site_id)
    task.cancel()
    await asyncio.wait({task}, timeout=timeout)
    log.info("scan of %s stopped from the dashboard; the pages read so far are kept", site_id)
    return True


async def run_ingestion(site_id: str, force: bool = False, quick: bool = True, resume: bool = True) -> None:
    """resume=True (automatic scans, after an update): a scan that stopped in the middle continues from
    the same place. A scan started from the dashboard buttons starts over (resume=False)."""
    site = get_registry().get(site_id)
    if site is None or site_id in _running:
        return
    global _one_at_a_time, _lock_loop
    _running[site_id] = asyncio.current_task()
    loop = asyncio.get_running_loop()
    if _one_at_a_time is None or _lock_loop is not loop:
        _one_at_a_time, _lock_loop = asyncio.Lock(), loop
    try:
        if _one_at_a_time.locked():
            log.info("scan of %s waits for the scan that is already running", site_id)
        from app.knowledge import enrich

        enrich.stop(site_id)  # AI organising pauses during a scan and resumes after it
        async with _one_at_a_time:
            session = get_session()
            ok = False
            try:
                await ingest_site(session, site, force=force, quick=quick and not force, resume=resume)
                ok = True
            except Exception:  # noqa: BLE001  (already recorded on the scan; don't crash the server task)
                log.exception("scan of %s failed", site_id)
            finally:
                session.close()
        if ok:
            from app.sites.settings import get_bot_settings

            with get_session() as s:
                wanted = get_bot_settings(s, site_id).ai_enrich
            if wanted:
                enrich.start(site_id)  # the check questions run when the learning finishes
            else:
                from app.quality import checks

                checks.start(site_id, "scan")
    finally:
        _running.pop(site_id, None)
        _pausing.discard(site_id)
        _stopping.discard(site_id)


async def pause_ingestion(site_id: str, timeout: float = 30) -> bool:
    """Pauses a running scan; it keeps its place and continues later with resume_ingestion."""
    task = _running.get(site_id)
    if task is None or task.done():
        return False
    _pausing.add(site_id)
    task.cancel()
    await asyncio.wait({task}, timeout=timeout)
    log.info("scan of %s paused", site_id)
    return True


async def stop_ingestion(site_id: str, timeout: float = 30) -> bool:
    """Stops a running crawl of the site (used before deleting its data). Returns True if one was stopped."""
    task = _running.get(site_id)
    if task is None or task.done():
        return False
    task.cancel()
    await asyncio.wait({task}, timeout=timeout)
    log.info("crawl of %s stopped", site_id)
    return True


def _aware(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _last_run(site_id: str, status: str | None = None) -> datetime | None:
    with get_session() as s:
        q = select(IngestionRun).where(IngestionRun.site_id == site_id, IngestionRun.finished_at.is_not(None))
        if status:
            q = q.where(IngestionRun.status == status)
        run = s.scalars(q.order_by(IngestionRun.started_at.desc()).limit(1)).first()
        return _aware(run.finished_at) if run else None


def _knowledge_base_only(site_id: str) -> bool:
    from app.sites.settings import get_bot_settings

    with get_session() as s:
        return get_bot_settings(s, site_id).knowledge_mode == "kb"


_scheduled: dict[str, asyncio.Task] = {}  # scans this loop started (kept so they are not garbage-collected)


def _scheduled_done(site_id: str, task: asyncio.Task) -> None:
    _scheduled.pop(site_id, None)
    if not task.cancelled() and task.exception() is not None:
        log.error("scheduled scan of %s failed", site_id, exc_info=task.exception())


def refresh_once(now: datetime | None = None) -> list[str]:
    """One look at every bot: starts (in the background) the scans that are due, and returns their ids.
    A bot whose scan is running, waiting for its turn or paused is left alone, and nothing is written about it.
    Scans still run one after another (run_ingestion's lock); the look itself never waits for one."""
    from app.ingestion import checkpoint

    now = now or datetime.now(timezone.utc)
    started = []
    for site in get_registry().all():
        hours = site.crawl.refresh_interval_hours
        if hours <= 0 or _knowledge_base_only(site.id):
            continue  # automatic refresh off, or the bot answers only from its knowledge base
        if is_running(site.id) or site.id in _scheduled:
            continue  # already scanning, or started by this loop and waiting for its turn
        if (checkpoint.load(site.id) or {}).get("paused"):
            continue  # paused from the dashboard: it waits for "continue"
        last_ok = _last_run(site.id, "done")
        last_any = _last_run(site.id)
        if last_any and last_ok != last_any and now - last_any < timedelta(hours=1):
            continue  # the last attempt failed recently: retry later, not every few minutes
        if last_ok is None or now - last_ok >= timedelta(hours=hours):
            log.info("scheduled crawl of %s", site.id)
            task = asyncio.get_running_loop().create_task(run_ingestion(site.id))
            _scheduled[site.id] = task
            task.add_done_callback(lambda t, sid=site.id: _scheduled_done(sid, t))
            started.append(site.id)
    return started


async def refresh_loop(check_every_seconds: int = 600, startup_delay_seconds: int = 5) -> None:
    """Crawls new sites right after start-up and refreshes every site on its interval."""
    await asyncio.sleep(startup_delay_seconds)  # let the web server start listening first
    while True:
        try:
            refresh_once()
        except Exception:  # noqa: BLE001
            log.exception("refresh loop error")
        await asyncio.sleep(check_every_seconds)
