"""Updating the server without losing work.

New files can be copied over a running server at any time: the dashboard and the widget are read from disk
on every request. Python code is loaded once, so a code change needs a restart. This module:

* notices that the code on disk changed since the server started (`update_ready`),
* restarts when no scan and no AI learning is running ("idle"), or right away ("now"),
* remembers what was running and continues it after the restart. A scan continues as a quick scan,
  which skips the pages it already saved, and AI learning continues from the pages it has not done yet.

The restart itself is exit code 3: start.bat / start.sh start the server again when they see it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
RESUME_FILE = ROOT / "data" / "resume.json"
RESTART_CODE = 3


def code_fingerprint() -> str:
    """Changes whenever a Python file or requirements.txt changes on disk."""
    h = hashlib.sha1()
    files = sorted((ROOT / "app").rglob("*.py")) + [ROOT / "requirements.txt", ROOT / "requirements-browser.txt"]
    for f in files:
        try:
            st = f.stat()
        except OSError:
            continue
        h.update(f"{f.relative_to(ROOT)}|{st.st_size}|{int(st.st_mtime)}\n".encode())
    return h.hexdigest()


STARTED_WITH = code_fingerprint()
PENDING: dict = {}
_task: asyncio.Task | None = None


def busy() -> dict:
    """What would be interrupted by a restart now."""
    from app.ingestion import scheduler
    from app.knowledge import enrich

    scans = [s for s in list(scheduler._running) if scheduler.is_running(s)]
    learning = [s for s, st in enrich.STATUS.items() if st.get("state") == "running"]
    return {"scans": scans, "learning": learning}


def status() -> dict:
    b = busy()
    return {"update_ready": code_fingerprint() != STARTED_WITH, "pending": dict(PENDING), **b}


def _save_resume(b: dict) -> None:
    RESUME_FILE.parent.mkdir(parents=True, exist_ok=True)
    RESUME_FILE.write_text(json.dumps({**b, "at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")


def _exit_now() -> None:
    b = busy()
    _save_resume(b)
    try:
        from app import share

        share.STATE["enabled"] = False
        share.kill()  # the shared link is opened again by the new server
    except Exception:  # noqa: BLE001
        pass
    log.warning("restarting for the new version (to continue: scans %s, learning %s)", b["scans"], b["learning"])
    for h in logging.getLogger().handlers:
        try:
            h.flush()
        except Exception:  # noqa: BLE001
            pass
    os._exit(RESTART_CODE)


async def _wait_then_exit(mode: str) -> None:
    if mode == "idle":
        while True:
            b = busy()
            PENDING["waiting_for"] = b
            if not b["scans"] and not b["learning"]:
                break
            await asyncio.sleep(5)
    await asyncio.sleep(1)  # let the HTTP answer reach the dashboard first
    _exit_now()


def request(mode: str = "idle") -> dict:
    """mode: "idle" waits for scans and learning to finish, "now" restarts and continues them afterwards."""
    global _task
    mode = "now" if mode == "now" else "idle"
    if _task and not _task.done():
        _task.cancel()
    PENDING.clear()
    PENDING.update(mode=mode, since=datetime.now(timezone.utc).isoformat(), waiting_for=busy())
    _task = asyncio.get_running_loop().create_task(_wait_then_exit(mode))
    return status()


def cancel() -> dict:
    global _task
    if _task and not _task.done():
        _task.cancel()
    _task = None
    PENDING.clear()
    return status()


def resume_after_start(interrupted_scans: list[str]) -> None:
    """Called once at start-up: continues the scans and the AI learning that a restart (or a crash) cut short."""
    from app.ingestion.scheduler import run_ingestion
    from app.knowledge import enrich
    from app.sites.registry import get_registry

    saved: dict = {}
    if RESUME_FILE.exists():
        try:
            saved = json.loads(RESUME_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        try:
            RESUME_FILE.unlink()
        except OSError:
            pass
    scans = list(dict.fromkeys(list(saved.get("scans") or []) + list(interrupted_scans)))
    learning = [s for s in saved.get("learning") or [] if s not in scans]  # a scan starts learning by itself after it
    reg = get_registry()
    loop = asyncio.get_running_loop()
    for site_id in scans:
        if reg.get(site_id) is not None:
            log.info("continuing the scan of %s that was interrupted (quick scan: saved pages are skipped)", site_id)
            loop.create_task(run_ingestion(site_id, quick=True))
    for site_id in learning:
        if reg.get(site_id) is not None:
            log.info("continuing the AI learning of %s from where it stopped", site_id)
            enrich.start(site_id)
