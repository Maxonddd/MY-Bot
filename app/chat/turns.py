"""One visitor message being answered ("a turn"), kept apart from the connection that asked for it.

Why: the widget receives the answer over one long HTTP connection (Server-Sent Events). On a phone, and
through tunnels such as Cloudflare's, a connection that stays silent for ~15 seconds (the bot is still
understanding and searching) can be closed on the way. The answer used to be thrown away with it, and the
visitor saw "something went wrong" and had to ask again.

Now:
* the answer is written by a background task that does not depend on the connection: it finishes and is
  saved in the conversation even when the visitor's connection closed;
* while the bot thinks, the connection gets an SSE comment (": ping") every few seconds, so nothing on the
  way sees it as idle;
* every event except the streamed words is kept for a few minutes under the widget's request id, so a
  widget whose connection was cut fetches the finished answer (GET /chat/result) instead of an error, and
  a request sent again with the same id joins the running turn instead of answering twice;
* a visitor who disconnects in the middle is written to the log, with how long it took and at which step.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Callable

log = logging.getLogger(__name__)

PING_SECONDS = 3.0  # an SSE comment this often while the bot thinks
KEEP_SECONDS = 600.0  # finished turns are kept this long for a widget that lost its connection
MAX_TURNS = 2000  # memory guard


@dataclass
class Turn:
    site_id: str
    events: list = field(default_factory=list)  # every event except "token" (the final event has the whole text)
    done: bool = False
    started: float = field(default_factory=time.monotonic)
    finished: float = 0.0
    service: object = None  # the ChatService answering (its .stage says which step it is at)
    queue: asyncio.Queue | None = None  # the open connection listening, if any
    task: asyncio.Task | None = None

    @property
    def stage(self) -> str:
        return getattr(self.service, "stage", "") or "start"


TURNS: dict[str, Turn] = {}


def sse(ev: dict) -> str:
    return f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"


def _sweep() -> None:
    now = time.monotonic()
    for key in [k for k, t in TURNS.items() if t.done and now - t.finished > KEEP_SECONDS]:
        TURNS.pop(key, None)
    if len(TURNS) > MAX_TURNS:  # oldest finished first
        for key, _ in sorted(((k, t) for k, t in TURNS.items() if t.done), key=lambda kv: kv[1].finished)[
                :len(TURNS) - MAX_TURNS]:
            TURNS.pop(key, None)


def get(key: str | None, site_id: str) -> Turn | None:
    turn = TURNS.get(key or "")
    return turn if turn is not None and turn.site_id == site_id else None


def start(key: str, site_id: str, run: Callable[[], tuple[object, AsyncIterator[dict], Callable[[], None]]]) -> Turn:
    """run() -> (service, its event iterator, cleanup). The iterator is driven by a background task."""
    _sweep()
    service, events, cleanup = run()
    turn = Turn(site_id=site_id, service=service)
    TURNS[key] = turn
    turn.task = asyncio.create_task(_drive(turn, events, cleanup))
    return turn


async def _drive(turn: Turn, events: AsyncIterator[dict], cleanup: Callable[[], None]) -> None:
    try:
        async for ev in events:
            if ev.get("type") != "token":
                turn.events.append(ev)
            if turn.queue is not None:
                turn.queue.put_nowait(ev)
    except Exception:  # noqa: BLE001  (ChatService catches its own errors; this is a last guard)
        log.exception("chat turn failed")
        if not any(e.get("type") == "final" for e in turn.events):
            from app.llm.prompts import msg

            ev = {"type": "final", "kind": "error", "text": msg("error", "he"), "sources": [], "handoff_offer": True}
            turn.events.append(ev)
            if turn.queue is not None:
                turn.queue.put_nowait(ev)
    finally:
        try:
            cleanup()
        except Exception:  # noqa: BLE001
            log.debug("closing the chat session failed", exc_info=True)
        turn.done, turn.finished = True, time.monotonic()
        if turn.queue is not None:
            turn.queue.put_nowait(None)  # the end, for the connection listening


async def stream(turn: Turn, key: str = "") -> AsyncIterator[str]:
    """The SSE body for one connection: what already happened (a request sent again), then the events as they
    come, with a ping while nothing comes. The connection closing never stops the turn itself."""
    queue: asyncio.Queue = asyncio.Queue()
    already = list(turn.events)  # no await between these two lines: nothing is lost or sent twice
    turn.queue = queue
    finished = turn.done
    complete = False
    try:
        for ev in already:
            yield sse(ev)
        if finished:
            complete = True
            return
        while True:
            try:
                ev = await asyncio.wait_for(queue.get(), timeout=PING_SECONDS)
            except asyncio.TimeoutError:
                yield ": ping\n\n"
                continue
            if ev is None:
                complete = True
                return
            yield sse(ev)
    finally:
        if turn.queue is queue:
            turn.queue = None
        if not complete and not turn.done:
            log.info("visitor disconnected while answering (after %.1fs, at: %s): the answer is still written and "
                     "saved, and the widget fetches it%s", time.monotonic() - turn.started, turn.stage,
                     f" (request {key[:12]})" if key else "")
