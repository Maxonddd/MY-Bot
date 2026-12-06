"""Who gets the model first: visitors before background learning and background test runs.

Ollama answers one request at a time, so a visitor's question waited behind the AI learning of another
site (a page can take a minute). The learning now waits for its turn:
- while any scan runs (the scan of any site: it uses the database and the machine), and
- while a visitor's question is being answered, and a few seconds after it (a conversation usually goes on).
A busy site never stops the learning for good: after MAX_CHAT_WAIT seconds of chat it takes one turn.
"""
from __future__ import annotations

import asyncio
import time

QUIET_AFTER_CHAT = 8.0  # seconds without a new question before the learning goes on
MAX_CHAT_WAIT = 90.0  # the learning still gets a turn on a site where visitors never stop
POLL = 2.0

_active = 0
_last_chat = 0.0


class chat_turn:
    """`with chat_turn():` around answering a visitor."""

    def __enter__(self):
        global _active, _last_chat
        _active += 1
        _last_chat = time.monotonic()
        return self

    def __exit__(self, *exc):
        global _active, _last_chat
        _active = max(0, _active - 1)
        _last_chat = time.monotonic()
        return False


def chat_busy() -> bool:
    return _active > 0 or time.monotonic() - _last_chat < QUIET_AFTER_CHAT


def scan_running() -> bool:
    from app.ingestion import scheduler

    return any(not t.done() for t in scheduler._running.values())


async def wait_for_turn(status: dict | None = None) -> None:
    """Called by the background learning before each call to the model."""
    waited_chat = 0.0
    while True:
        if scan_running():
            if status is not None:
                status["waiting"] = "scan"
            await asyncio.sleep(POLL)
            continue
        if chat_busy() and waited_chat < MAX_CHAT_WAIT:
            if status is not None:
                status["waiting"] = "chat"
            await asyncio.sleep(POLL)
            waited_chat += POLL
            continue
        break
    if status is not None:
        status.pop("waiting", None)


async def wait_for_visitors(status: dict | None = None) -> None:
    """Called by the background test runs (check questions, the end-to-end report) before each question: a
    visitor's question is answered first, since the model and the re-ranker share one machine. Scans do not
    stop them (the checks after a scan start when it ends anyway)."""
    waited = 0.0
    while chat_busy() and waited < MAX_CHAT_WAIT:
        if status is not None:
            status["waiting"] = "chat"
        await asyncio.sleep(POLL)
        waited += POLL
    if status is not None:
        status.pop("waiting", None)
