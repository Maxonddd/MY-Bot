"""Live chats by bot: the dashboard's bot filter, waiting visitors of other bots, and per-bot permissions on every
conversation action (a user never reads, joins, closes or deletes another bot's conversation)."""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.db.models import Conversation, Message
from app.db.session import get_session
from app.main import app
from tests.test_bot_features import ADMIN

OURS, OTHER = "demo-college", "other-bot"


@pytest.fixture(scope="module")
def client(ingested):
    with TestClient(app) as c:
        yield c


def _conv(site_id, *, state=None, closed=False, text="שאלה"):
    now = datetime.now(timezone.utc)
    with get_session() as s:
        c = Conversation(site_id=site_id, live_state=state, last_activity_at=now,
                         live_requested_at=now if state == "waiting" else None,
                         closed_at=now if closed else None, closed_by="visitor" if closed else None)
        s.add(c)
        s.flush()
        s.add(Message(conversation_id=c.id, role="user", text=text))
        s.commit()
        return c.id


def _exists(cid):
    with get_session() as s:
        return s.get(Conversation, cid) is not None


@pytest.fixture(scope="module")
def people(client):
    """A manager and an agent who may see only the demo bot."""
    client.post("/api/v1/admin/users", headers=ADMIN, json={
        "username": "scope-mgr", "password": "manager123", "role": "manager", "bots": [OURS]})
    client.post("/api/v1/admin/users", headers=ADMIN, json={
        "username": "scope-agent", "password": "agent1234", "role": "agent", "bots": [OURS]})

    def token(u, p):
        return {"Authorization": "Bearer " + client.post("/api/v1/auth/login", json={"username": u, "password": p}).json()["token"]}

    yield token("scope-mgr", "manager123"), token("scope-agent", "agent1234")
    for u in client.get("/api/v1/admin/users", headers=ADMIN).json():
        if u["username"].startswith("scope-"):
            client.delete(f"/api/v1/admin/users/{u['id']}", headers=ADMIN)


def test_the_list_follows_the_open_bot(client):
    mine, theirs = _conv(OURS, text="שאלה של הבוט שלנו"), _conv(OTHER, text="שאלה של בוט אחר")
    ids = lambda q: {r["id"] for r in client.get("/api/v1/admin/live" + q, headers=ADMIN).json()}
    assert {mine, theirs} <= ids("?view=open")  # all bots
    only = ids(f"?view=open&site={OURS}")
    assert mine in only and theirs not in only
    assert theirs in ids(f"?view=open&site={OTHER}")


def test_waiting_visitors_per_bot_only_for_permitted_bots(client, people):
    _, agent = people
    _conv(OTHER, state="waiting")
    _conv(OURS, state="waiting")
    every = client.get("/api/v1/admin/live/waiting", headers=ADMIN).json()
    assert every["waiting"][OTHER] >= 1 and every["waiting"][OURS] >= 1 and every["names"][OTHER] == OTHER
    assert set(client.get("/api/v1/admin/live/waiting", headers=agent).json()["waiting"]) == {OURS}


def test_another_bots_conversation_is_not_found_for_every_action(client, people):
    manager, agent = people
    theirs, mine = _conv(OTHER, state="waiting"), _conv(OURS, state="waiting")
    body = {"name": "נציג", "text": "שלום"}
    for method, path, who in [("GET", f"/live/{theirs}", agent), ("POST", f"/live/{theirs}/join", agent),
                              ("POST", f"/live/{theirs}/send", agent), ("POST", f"/live/{theirs}/release", agent),
                              ("POST", f"/live/{theirs}/close", agent), ("GET", f"/conversations/{theirs}", agent),
                              ("DELETE", f"/conversations/{theirs}", manager)]:
        r = client.request(method, "/api/v1/admin" + path, headers=who, json=body if method == "POST" else None)
        assert r.status_code == 404, (method, path, r.status_code)
    assert _exists(theirs)
    assert all(r["site_id"] == OURS for r in client.get("/api/v1/admin/live", headers=agent).json())
    # their own bot's conversation still works
    assert client.get(f"/api/v1/admin/live/{mine}", headers=agent).status_code == 200
    assert client.post(f"/api/v1/admin/live/{mine}/join", headers=agent, json=body).status_code == 200


def test_deleting_closed_conversations_keeps_other_bots(client, people):
    manager, _ = people
    mine, theirs = _conv(OURS, closed=True), _conv(OTHER, closed=True)
    # the open bot only (what the dashboard sends)
    assert client.delete(f"/api/v1/admin/conversations?scope=closed&site={OURS}", headers=ADMIN).status_code == 200
    assert not _exists(mine) and _exists(theirs)
    # a bot the user may not see: refused
    assert client.delete(f"/api/v1/admin/conversations?scope=closed&site={OTHER}", headers=manager).status_code == 403
    # "all my bots": only the bots the user may see
    again = _conv(OURS, closed=True)
    assert client.delete("/api/v1/admin/conversations?scope=closed", headers=manager).status_code == 200
    assert not _exists(again) and _exists(theirs)
    client.delete(f"/api/v1/admin/conversations?scope=closed&site={OTHER}", headers=ADMIN)
    assert not _exists(theirs)
