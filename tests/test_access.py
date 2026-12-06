"""Organisation bots: who may talk to the bot (open / an ID number first / only IDs on the uploaded list)."""
import pytest
from sqlalchemy import func, select

from app import access
from app.db.models import AllowedPerson, Conversation, Ticket
from app.db.session import get_session
from app.sites.settings import BotSettings, get_bot_settings, save_bot_settings
from tests.test_new_features import ADMIN, KEY, ORIGIN, client  # noqa: F401

SITE = "demo-college"
GOOD = "123456782"     # valid check digit
OTHER = "000000018"    # valid check digit, not on the list
BAD = "123456789"      # wrong check digit


@pytest.fixture
def mode():
    """Sets the bot's access mode for one test and puts it back."""
    with get_session() as s:
        before = get_bot_settings(s, SITE).model_dump()

    def set_(m):
        with get_session() as s:
            data = get_bot_settings(s, SITE).model_dump()
            data["access"] = m
            save_bot_settings(s, SITE, BotSettings.model_validate(data))

    yield set_
    with get_session() as s:
        save_bot_settings(s, SITE, BotSettings.model_validate(before))
        access.clear_allowed(s, SITE)
    access._fails.clear()


def _identify(client, id_number, conv=None, name=""):
    return client.post("/api/v1/access/identify", json={"site_key": KEY, "id_number": id_number, "name": name,
                                                        "conversation_id": conv}, headers=ORIGIN)


def test_id_numbers_are_checked_and_never_kept_as_numbers():
    assert access.normalize("12345678-2") == GOOD and access.normalize(BAD) is None
    assert access.normalize("18") is None
    with get_session() as s:
        res = access.set_allowed(s, SITE, f"id\n{GOOD}\n{BAD}\n{GOOD}\n")
        assert res == {"count": 1, "invalid": 1}
        stored = s.scalars(select(AllowedPerson.id_hash).where(AllowedPerson.site_id == SITE)).all()
        assert stored and GOOD not in stored[0] and len(stored[0]) == 64  # a keyed hash, not the number
        assert access.is_allowed(s, SITE, GOOD) and not access.is_allowed(s, SITE, OTHER)
        access.clear_allowed(s, SITE)


def test_open_bot_is_unchanged(client, mode):
    mode("open")
    assert client.get(f"/api/v1/widget-config?key={KEY}", headers=ORIGIN).json()["access"] == "open"
    r = client.post("/api/v1/chat", json={"site_key": KEY, "message": "מה שעות הפתיחה של הספרייה?"}, headers=ORIGIN)
    assert r.status_code == 200


def test_identify_first_then_chat_and_the_ticket_has_the_id(client, mode):
    mode("identify")
    assert client.get(f"/api/v1/widget-config?key={KEY}", headers=ORIGIN).json()["access"] == "identify"
    with get_session() as s:
        before = s.scalar(select(func.count(Conversation.id)))
    r = client.post("/api/v1/chat", json={"site_key": KEY, "message": "מה שעות הפתיחה של הספרייה?"}, headers=ORIGIN)
    assert r.status_code == 403 and r.json()["detail"]["identify_required"] == "identify"
    with get_session() as s:
        assert s.scalar(select(func.count(Conversation.id))) == before  # nothing saved before identifying
    assert _identify(client, BAD).status_code == 422
    r = _identify(client, GOOD, name="דנה")
    assert r.status_code == 200
    conv = r.json()["conversation_id"]
    r = client.post("/api/v1/chat", json={"site_key": KEY, "message": "מה שעות הפתיחה של הספרייה?",
                                          "conversation_id": conv}, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["conversation_id"] == conv
    # a hand-over: the form does not ask for the ID again, and the ticket has it
    r = client.post("/api/v1/handoff/request", json={"site_key": KEY, "conversation_id": conv}, headers=ORIGIN)
    form = next((e for e in r.json()["events"] if e["type"] == "handoff_form"), None)
    if form:
        assert "id_number" not in [f["name"] for f in form["fields"]]
    r = client.post("/api/v1/handoff/submit", json={"site_key": KEY, "conversation_id": conv,
                                                    "contact": {"name": "דנה", "phone": "0501234567"}}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    with get_session() as s:
        t = s.get(Ticket, r.json()["ticket_id"])
        assert t.contact.get("id_number") == GOOD


def test_only_employees_on_the_list_and_guessing_is_stopped(client, mode):
    mode("employees")
    r = client.put(f"/api/v1/admin/sites/{SITE}/allowed-ids", json={"text": f"{GOOD}\n"}, headers=ADMIN)
    assert r.json() == {"count": 1, "invalid": 0}
    assert client.get(f"/api/v1/admin/sites/{SITE}/settings", headers=ADMIN).json()["allowed_ids"] == 1
    assert _identify(client, OTHER).status_code == 403
    assert _identify(client, GOOD).status_code == 200
    for _ in range(access.MAX_FAILS):
        _identify(client, OTHER)
    r = _identify(client, GOOD)  # even a good number waits now: the list cannot be guessed number by number
    assert r.status_code == 429 and r.json()["detail"]["retry_after"] > 0
    r = client.post("/api/v1/menu", json={"site_key": KEY, "item_id": "x"}, headers=ORIGIN)
    assert r.status_code == 403  # the topic menu is closed too


def test_the_bots_own_test_questions_need_no_id(site, ingested, mode):
    import asyncio

    from app.chat.service import ChatService

    mode("employees")
    with get_session() as s:
        svc = ChatService(s, site, internal=True)

        async def ask():
            return [e async for e in svc.handle("מה שעות הפתיחה של הספרייה?")]

        events = asyncio.run(ask())
    assert not any(e["type"] == "identify_required" for e in events)


def test_running_end_to_end_check_can_be_stopped(client, monkeypatch):
    import asyncio
    import time

    from app.quality import e2e

    async def slow(site_id, fresh=False):
        e2e.STATUS[site_id] = {"state": "running", "done": 0, "total": 63, "step_started": time.time()}
        await asyncio.sleep(30)

    monkeypatch.setattr(e2e, "run", slow)
    url = f"/api/v1/admin/sites/{SITE}/e2e-report"
    assert client.post(url, headers=ADMIN).json()["status"] == "started"
    assert client.get(url, headers=ADMIN).json()["status"]["state"] == "running"
    assert client.delete(url, headers=ADMIN).json()["status"] == "stopping"
    for _ in range(50):
        if client.get(url, headers=ADMIN).json()["status"]["state"] == "stopped":
            break
        time.sleep(0.05)
    assert client.get(url, headers=ADMIN).json()["status"]["state"] == "stopped"


def test_hand_over_is_one_step_at_a_time(client):
    """Mey Yavne: four bubbles at once (intro, agent offer, form, "sent to -.") on one click."""
    from app.chat import live

    start = client.post("/api/v1/chat", headers=ORIGIN, json={"site_key": KEY, "message": "שלום"}).json()
    cid = start["conversation_id"]
    live.reset_agents()
    live.heartbeat("דנה", True)
    try:
        ev = client.post("/api/v1/handoff/request", headers=ORIGIN, json={"site_key": KEY, "conversation_id": cid}).json()["events"]
        assert [e["type"] for e in ev] == ["handoff_choice"]  # one bubble, two choices, no form yet
        assert ev[0]["live_label"] and ev[0]["form_label"]
    finally:
        live.reset_agents()
    form = client.post("/api/v1/handoff/form", headers=ORIGIN, json={"site_key": KEY, "conversation_id": cid}).json()["events"]
    assert [e["type"] for e in form] == ["handoff_form"]
    ev = client.post("/api/v1/handoff/request", headers=ORIGIN, json={"site_key": KEY, "conversation_id": cid}).json()["events"]
    assert [e["type"] for e in ev] == ["handoff_form"]  # nobody online: the form at once, in the same bubble
    sub = client.post("/api/v1/handoff/submit", headers=ORIGIN, json={
        "site_key": KEY, "conversation_id": cid, "contact": {"name": "נועה", "phone": "050-1111111"}}).json()
    assert sub["ok"] and "ל-." not in sub["text"] and "ל." not in sub["text"]
    assert ("אלה פרטי הקשר" in sub["text"]) == bool(sub.get("contact_card"))


def test_agent_profile_header_and_rating(client):
    """An agent with a picture and a title: the visitor's widget gets them while the agent handles the chat,
    and the stars at the end count for that agent in the managers' table."""
    import base64

    from app.chat import live

    pic = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 40).decode()
    assert client.put("/api/v1/admin/agents/profile", headers=ADMIN,
                      json={"name": "דנה כהן", "title": "נציגת שירות", "avatar": pic}).json()["ok"]
    cid = client.post("/api/v1/chat", headers=ORIGIN, json={"site_key": KEY, "message": "שלום"}).json()["conversation_id"]
    live.reset_agents()
    live.heartbeat("דנה כהן", True)
    try:
        assert client.post("/api/v1/live/request", headers=ORIGIN, json={"site_key": KEY, "conversation_id": cid}).status_code == 200
        r = client.post(f"/api/v1/admin/live/{cid}/send", headers=ADMIN, json={"name": "דנה כהן", "text": "שלום, כאן דנה"})
        assert r.status_code == 200, r.text
        poll = client.get("/api/v1/live/poll", headers=ORIGIN, params={"site_key": KEY, "conversation_id": cid}).json()
        prof = poll["agent_profile"]
        assert prof["name"] == "דנה כהן" and prof["title"] == "נציגת שירות" and prof["avatar_url"]
        img = client.get(prof["avatar_url"].split("?")[0])
        assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    finally:
        live.reset_agents()
    # the bot's stars and the person's stars are kept apart
    assert client.post("/api/v1/feedback", headers=ORIGIN, json={"site_key": KEY, "conversation_id": cid, "rating": 2}).json()["ok"]
    assert client.post("/api/v1/feedback/agent", headers=ORIGIN, json={
        "site_key": KEY, "conversation_id": cid, "agent": "דנה כהן", "rating": 5}).json()["ok"]
    assert client.post("/api/v1/feedback/agent", headers=ORIGIN, json={  # rated again: replaces, not adds
        "site_key": KEY, "conversation_id": cid, "agent": "דנה כהן", "rating": 4}).json()["ok"]
    assert client.post("/api/v1/feedback/agent", headers=ORIGIN, json={  # not in this chat
        "site_key": KEY, "conversation_id": cid, "agent": "מישהו אחר", "rating": 1}).status_code == 404
    rows = {a["name"]: a for a in client.get("/api/v1/admin/agents", headers=ADMIN).json()["agents"]}
    assert rows["דנה כהן"]["rating"] == 4.0 and rows["דנה כהן"]["ratings"] == 1 and rows["דנה כהן"]["conversations"] >= 1
    from app.db.models import Conversation
    from app.db.session import get_session

    from app.db.models import AgentRating

    with get_session() as s:  # other tests count the site's ratings
        s.query(Conversation).filter(Conversation.id == cid).delete()
        s.query(AgentRating).filter(AgentRating.conversation_id == cid).delete()
        s.commit()


def test_the_bots_own_test_questions_never_show_in_the_dashboard(client, site):
    """Kannot: a check question's throw-away conversation appeared in "open chats" for a few seconds; a click on it
    then said "conversation not found"."""
    import asyncio

    from app.chat.service import ChatService
    from app.db.session import get_session

    with get_session() as s:
        svc = ChatService(s, site, internal=True)
        ev = asyncio.run((lambda: _collect(svc.handle("מה שעות הספרייה?")))())
        cid = next(e["conversation_id"] for e in ev if e["type"] == "meta")
    rows = client.get("/api/v1/admin/live", headers=ADMIN).json()
    assert cid not in [r["id"] for r in rows]


async def _collect(gen):
    return [e async for e in gen]


def test_tests_never_use_the_real_database():
    import os

    url = os.environ["DATABASE_URL"]
    assert "chatbot-test-" in url and not url.endswith("data/chatbot.db")


def test_a_message_sent_as_the_agent_closes_does_not_open_a_new_chat(client):
    from app.chat import live
    from app.db.models import Conversation
    from app.db.session import get_session

    cid = client.post("/api/v1/chat", headers=ORIGIN, json={"site_key": KEY, "message": "שלום"}).json()["conversation_id"]
    with get_session() as s:
        live.close(s, s.get(Conversation, cid), "agent", agent="מקסים")
    out = client.post("/api/v1/chat", headers=ORIGIN, json={"site_key": KEY, "message": "עוד שאלה", "conversation_id": cid}).json()
    assert out["conversation_id"] == cid and out["messages"][-1]["kind"] == "closed"
    with get_session() as s:
        assert not any(m.text == "עוד שאלה" for m in s.get(Conversation, cid).messages)  # nothing written into it


def test_a_conversation_deleted_while_answering_ends_quietly(site):
    """Deleted from the dashboard while the model was writing: no StaleDataError / PendingRollbackError, the
    visitor is told the chat ended, and the session keeps working."""
    import asyncio

    from app.chat.service import ChatService
    from app.db.models import Conversation
    from app.db.session import get_session

    with get_session() as s:
        svc = ChatService(s, site)

        async def answer(conv, text, core, user_msg, hidden):
            with get_session() as other:  # the dashboard deletes it meanwhile
                other.query(Conversation).filter(Conversation.id == conv.id).delete()
                other.commit()
            svc._add(conv, "assistant", "תשובה", kind="answer")
            yield {"type": "final", "kind": "answer", "text": "תשובה", "sources": []}

        svc._answer = answer
        events = asyncio.run(_collect(svc.handle("מה שעות הספרייה במכללה?")))
        final = [e for e in events if e["type"] == "final"][-1]
        assert final["kind"] == "closed" and final.get("closed") and events[-1]["type"] == "done"
        assert s.query(Conversation).count() >= 0  # the session is usable (no PendingRollbackError)


def test_a_database_from_before_gets_the_new_required_columns(tmp_path):
    """"no such column: conversations.internal": a required column added in a new version was skipped by the
    start-up migration, and every chat and dashboard request failed."""
    import sqlite3

    from sqlalchemy import create_engine, text

    from app.db.models import Base
    from app.db.session import _add_missing_columns

    path = tmp_path / "old.db"
    eng = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(eng)
    from sqlalchemy.orm import Session

    from app.db.models import Conversation

    with Session(eng) as s:
        s.add(Conversation(id="c1", site_id="s", language="he"))
        s.commit()
    with eng.begin() as c:  # an older database: the conversations table without "internal"
        c.execute(text("ALTER TABLE conversations DROP COLUMN internal"))
    _add_missing_columns(eng)
    con = sqlite3.connect(path)
    assert con.execute("SELECT internal FROM conversations WHERE id='c1'").fetchone() == (0,)
