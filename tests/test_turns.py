"""An answer that survives a cut connection: pings while thinking, the answer kept, the widget fetching it."""
import asyncio
import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.chat import turns
from app.main import app

KEY = "pk_demo_college"
ORIGIN = {"Origin": "http://localhost:8000"}


class SlowService:
    """Stands in for ChatService: thinks for a while (no events), then answers."""
    stage = "start"

    def __init__(self, think=0.3):
        self.think, self.runs = think, 0

    async def handle(self):
        self.runs += 1
        yield {"type": "meta", "conversation_id": "c1", "language": "he"}
        self.stage = "search"
        await asyncio.sleep(self.think)
        self.stage = "writing the answer"
        yield {"type": "token", "text": "שלום"}
        yield {"type": "final", "kind": "answer", "text": "התשובה המלאה", "sources": []}
        yield {"type": "done"}


@pytest.fixture(autouse=True)
def fast_pings(monkeypatch):
    monkeypatch.setattr(turns, "PING_SECONDS", 0.05)
    turns.TURNS.clear()
    yield
    turns.TURNS.clear()


def _start(svc, key="r1"):
    closed = []
    turn = turns.start(key, "site", lambda: (svc, svc.handle(), lambda: closed.append(True)))
    return turn, closed


def test_pings_while_thinking_and_the_whole_answer():
    async def go():
        svc = SlowService()
        turn, closed = _start(svc)
        return [chunk async for chunk in turns.stream(turn)], turn, closed

    chunks, turn, closed = asyncio.run(go())
    assert chunks[0].startswith("event: meta")
    assert ": ping\n\n" in chunks  # the silent part of the wait is filled
    assert chunks[-1].startswith("event: done")
    assert any("התשובה המלאה" in c for c in chunks)
    assert turn.done and closed == [True]  # the database session was closed
    assert [e["type"] for e in turn.events] == ["meta", "final", "done"]  # words are not kept, the final has them


def test_the_answer_is_finished_and_kept_when_the_visitor_disconnects(caplog):
    async def go():
        svc = SlowService()
        turn, _ = _start(svc, "cut-1")
        conn = turns.stream(turn, "cut-1")
        assert (await conn.__anext__()).startswith("event: meta")
        assert await conn.__anext__() == ": ping\n\n"
        await conn.aclose()  # the phone / the tunnel closed the connection
        await turn.task  # the answer is still written
        return turn, svc

    with caplog.at_level(logging.INFO, logger="app.chat.turns"):
        turn, svc = asyncio.run(go())
    assert turn.done and any(e["type"] == "final" and e["text"] == "התשובה המלאה" for e in turn.events)
    line = next(r.getMessage() for r in caplog.records if "disconnected" in r.getMessage())
    assert "at: search" in line and "cut-1" in line


def test_a_request_sent_again_joins_the_running_answer():
    async def go():
        svc = SlowService()
        turn, _ = _start(svc, "again")
        first = turns.stream(turn)
        await first.__anext__()
        await first.aclose()
        again = turns.get("again", "site")
        chunks = [c async for c in turns.stream(again)]
        return svc, chunks

    svc, chunks = asyncio.run(go())
    assert svc.runs == 1  # answered once
    assert chunks[0].startswith("event: meta") and any("התשובה המלאה" in c for c in chunks)
    assert turns.get("again", "other-site") is None  # another site's key never sees it


def test_a_failure_still_ends_with_an_answer():
    class Broken(SlowService):
        async def handle(self):
            yield {"type": "meta", "conversation_id": "c1", "language": "he"}
            raise RuntimeError("boom")

    async def go():
        turn, closed = _start(Broken(), "broken")
        return [c async for c in turns.stream(turn)], closed

    chunks, closed = asyncio.run(go())
    assert any('"kind": "error"' in c for c in chunks) and closed == [True]


def test_finished_turns_are_forgotten_after_a_while(monkeypatch):
    async def go():
        turn, _ = _start(SlowService(think=0), "old")
        await turn.task

    asyncio.run(go())
    monkeypatch.setattr(turns, "KEEP_SECONDS", -1)
    turns._sweep()
    assert "old" not in turns.TURNS


def test_cancelled_chat_does_not_swallow_the_stop(ingested):
    """A chat stopped from outside (server shutting down) ends cleanly: no "done" yielded after the stop."""
    from app.chat.service import ChatService
    from app.db.session import get_session
    from app.sites.registry import get_registry

    site = get_registry().get("demo-college")

    async def go():
        session = get_session()
        try:
            gen = ChatService(session, site).handle("מה שעות הפתיחה של הספרייה?")
            assert (await gen.__anext__())["type"] == "meta"
            await gen.aclose()  # would raise "async generator ignored GeneratorExit" before
        finally:
            session.close()

    asyncio.run(go())


@pytest.fixture(scope="module")
def client(ingested):
    with TestClient(app) as c:
        yield c


def test_widget_fetches_the_saved_answer_by_its_request_id(client):
    with client.stream("POST", "/api/v1/chat/stream", headers=ORIGIN,
                       json={"site_key": KEY, "message": "מה שעות הפתיחה של הספרייה?", "request_id": "w1abc"}) as r:
        body = "".join(r.iter_text())
    assert "event: final" in body
    res = client.get(f"/api/v1/chat/result?site_key={KEY}&request_id=w1abc", headers=ORIGIN).json()
    assert res["status"] == "done"
    final = next(e for e in res["events"] if e["type"] == "final")
    assert final["kind"] == "answer" and "8:00" in final["text"]
    # a message that never reached the server: the widget sends it again
    assert client.get(f"/api/v1/chat/result?site_key={KEY}&request_id=never", headers=ORIGIN).json() == \
        {"status": "unknown"}
    # sent again with the same id: the same answer, not a second one
    with client.stream("POST", "/api/v1/chat/stream", headers=ORIGIN,
                       json={"site_key": KEY, "message": "מה שעות הפתיחה של הספרייה?", "request_id": "w1abc"}) as r:
        again = "".join(r.iter_text())
    events = [json.loads(line[5:]) for line in again.splitlines() if line.startswith("data:")]
    assert next(e for e in events if e["type"] == "final")["message_id"] == final["message_id"]


def test_request_id_is_checked(client):
    r = client.post("/api/v1/chat/stream", headers=ORIGIN,
                    json={"site_key": KEY, "message": "שלום", "request_id": "../../etc"})
    assert r.status_code == 422
