"""Security, stage 4: layered rate limits with a polite answer, a queue for answers, the IP block list, request size
limits, and warnings about bots open to any website."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.api import limits
from app.config import get_settings
from app.main import app
from app.sites.registry import get_registry
from tests.test_bot_features import ADMIN

KEY = "pk_demo_college"
ORIGIN = {"Origin": "http://localhost:8000"}


@pytest.fixture(autouse=True)
def fresh():
    for w in (limits.MINUTE, limits.HOUR, limits.CONVERSATION):
        w.hits.clear()
    limits._daily.clear()
    limits.EVENTS.clear()
    limits._seen_event.clear()
    yield
    for w in (limits.MINUTE, limits.HOUR, limits.CONVERSATION):
        w.hits.clear()


@pytest.fixture
def setting(monkeypatch):
    def put(**kw):
        for k, v in kw.items():
            monkeypatch.setattr(get_settings(), k, v)
    return put


@pytest.fixture(scope="module")
def client(ingested):
    with TestClient(app) as c:
        yield c


def stream(c, message, **extra):
    with c.stream("POST", "/api/v1/chat/stream", headers=ORIGIN, json={"site_key": KEY, "message": message, **extra}) as r:
        body = "".join(r.iter_text())
    return r.status_code, [json.loads(l[5:]) for l in body.splitlines() if l.startswith("data:")]


# ---------- the layers ----------

def test_each_layer_of_limits(setting):
    setting(rate_limit_per_minute=3, rate_limit_per_hour=1000, rate_limit_per_conversation=1000, daily_messages_per_bot=0)
    assert [limits.check_chat("1.1.1.1", "b", None) for _ in range(4)] == [None, None, None, "minute"]
    assert limits.check_chat("2.2.2.2", "b", None) is None  # another address is not affected
    setting(rate_limit_per_minute=1000, rate_limit_per_hour=2)
    assert [limits.check_chat("3.3.3.3", "b", None) for _ in range(3)] == [None, None, "hour"]
    setting(rate_limit_per_hour=1000, rate_limit_per_conversation=2)
    assert [limits.check_chat("4.4.4.4", "b", "conv-1") for _ in range(3)] == [None, None, "conversation"]
    assert limits.check_chat("4.4.4.4", "b", "conv-2") is None  # a new conversation is fine
    setting(rate_limit_per_conversation=1000, daily_messages_per_bot=2)
    assert [limits.check_chat(f"5.5.5.{i}", "quiet-bot", None) for i in range(3)] == [None, None, "daily"]
    assert {e["kind"] for e in limits.EVENTS} >= {"limit_minute", "limit_hour", "limit_conversation", "limit_daily"}


def test_a_refused_message_is_not_counted(setting):
    setting(rate_limit_per_minute=1, rate_limit_per_hour=1000, rate_limit_per_conversation=1000, daily_messages_per_bot=0)
    assert limits.check_chat("6.6.6.6", "b", None) is None
    for _ in range(5):
        assert limits.check_chat("6.6.6.6", "b", None) == "minute"
    assert len(limits.MINUTE.hits["6.6.6.6"]) == 1  # waiting a minute is enough


def test_the_widget_gets_a_polite_answer_not_an_error(client, setting):
    setting(rate_limit_per_minute=1)
    status, events = stream(client, "מה שעות הפתיחה של הספרייה?")
    assert status == 200 and any(e["type"] == "final" and e["kind"] == "answer" for e in events)
    status, events = stream(client, "ומה עם יום שישי?")
    final = next(e for e in events if e["type"] == "final")
    assert status == 200 and final["kind"] == "limited" and "בעוד דקה" in final["text"] and events[-1]["type"] == "done"
    r = client.post("/api/v1/chat", headers=ORIGIN, json={"site_key": KEY, "message": "שלום"})
    assert r.status_code == 429 and "בעוד דקה" in r.json()["detail"] and r.headers["retry-after"] == "60"


def test_a_message_sent_again_after_a_cut_is_not_counted_twice(client, setting):
    setting(rate_limit_per_minute=1)
    _, first = stream(client, "מה שעות הפתיחה של הספרייה?", request_id="again01")
    _, again = stream(client, "מה שעות הפתיחה של הספרייה?", request_id="again01")  # the widget's retry
    pick = lambda evs: next(e for e in evs if e["type"] == "final")
    assert pick(again)["kind"] == "answer" and pick(again)["message_id"] == pick(first)["message_id"]


def test_the_daily_cap_offers_a_person(client, setting):
    setting(daily_messages_per_bot=1)
    limits._daily[("demo-college", limits._today())] = 1
    _, events = stream(client, "שאלה")
    final = next(e for e in events if e["type"] == "final")
    assert final["limit"] == "daily" and final["handoff_offer"] is True


# ---------- the queue ----------

def test_answers_wait_their_turn_and_a_full_queue_says_busy(setting):
    setting(max_concurrent_answers=1, answer_queue_max=1, answer_queue_wait_seconds=0.3)

    async def go():
        order = []

        async def answer(name, hold):
            async with limits.answer_slot() as ok:
                order.append((name, ok))
                if ok:
                    await asyncio.sleep(hold)

        first = asyncio.create_task(answer("first", 0.2))
        await asyncio.sleep(0.01)
        second = asyncio.create_task(answer("second", 0))  # waits, then gets the place
        await asyncio.sleep(0.01)
        third = asyncio.create_task(answer("third", 0))  # the queue (1) is full: busy at once
        await asyncio.gather(first, second, third)
        slow = asyncio.create_task(answer("slow", 0.5))
        await asyncio.sleep(0.01)
        await answer("too-long", 0)  # waits 0.3s, then gives up
        await slow
        return order

    order = asyncio.run(go())
    assert ("first", True) in order and ("second", True) in order and ("third", False) in order
    assert ("too-long", False) in order
    assert {e["kind"] for e in limits.EVENTS} >= {"queue_full", "queue_timeout"}
    assert limits.queue_state()["answering"] == 0 and limits.queue_state()["waiting"] == 0


def test_a_busy_queue_answers_politely(setting):
    setting(max_concurrent_answers=1, answer_queue_max=0)

    async def never_runs():
        raise AssertionError("must not be written")
        yield  # makes this an async generator

    async def go():
        async with limits.answer_slot():
            return [e async for e in limits.queued(never_runs(), "b", "7.7.7.7", "he")]

    events = asyncio.run(go())
    assert events[0]["kind"] == "limited" and events[0]["limit"] == "busy" and events[-1]["type"] == "done"


# ---------- the block list ----------

def test_blocked_addresses_get_nothing(client):
    r = client.post("/api/v1/admin/security/blocked", headers=ADMIN, json={"ip": "203.0.113.7", "note": "spam"})
    assert r.status_code == 200 and r.json()["blocked"][0]["ip"] == "203.0.113.7"
    bad = TestClient(app, client=("203.0.113.7", 5000))
    assert bad.get(f"/api/v1/widget-config?key={KEY}", headers=ORIGIN).status_code == 403
    assert bad.get("/admin/").status_code == 403
    assert TestClient(app, client=("203.0.113.8", 5000)).get(f"/api/v1/widget-config?key={KEY}", headers=ORIGIN).status_code == 200
    # a range
    client.post("/api/v1/admin/security/blocked", headers=ADMIN, json={"ip": "198.51.100.0/24"})
    assert TestClient(app, client=("198.51.100.77", 5000)).get("/health").status_code == 403
    # the server's own computer is never blocked
    assert TestClient(app, client=("127.0.0.1", 5000)).get("/health").status_code == 200
    rows = client.get("/api/v1/admin/security", headers=ADMIN).json()
    assert {"203.0.113.7", "198.51.100.0/24"} <= {b["ip"] for b in rows["blocked"]}
    assert any(e["kind"] == "blocked_ip" for e in rows["events"])
    for b in rows["blocked"]:
        assert client.delete(f"/api/v1/admin/security/blocked/{b['id']}", headers=ADMIN).status_code == 200
    assert bad.get(f"/api/v1/widget-config?key={KEY}", headers=ORIGIN).status_code == 200


def test_what_cannot_be_blocked(client):
    post = lambda ip, c=client: c.post("/api/v1/admin/security/blocked", headers=ADMIN, json={"ip": ip})
    assert post("not-an-ip").status_code == 422
    assert post("127.0.0.1").status_code == 422 and post("10.0.0.0/4").status_code == 422
    me = TestClient(app, client=("192.0.2.10", 5000))
    r = post("192.0.2.0/24", me)
    assert r.status_code == 422 and "הכתובת שלך" in r.json()["detail"]
    assert post("192.0.2.99").status_code == 200 and post("192.0.2.99").status_code == 409
    for b in client.get("/api/v1/admin/security", headers=ADMIN).json()["blocked"]:
        client.delete(f"/api/v1/admin/security/blocked/{b['id']}", headers=ADMIN)


def test_only_admins_see_security(client):
    client.post("/api/v1/admin/users", headers=ADMIN, json={"username": "sec-mgr", "password": "Secret1234", "role": "manager"})
    tok = client.post("/api/v1/auth/login", json={"username": "sec-mgr", "password": "Secret1234"}).json()["token"]
    try:
        assert client.get("/api/v1/admin/security", headers={"Authorization": f"Bearer {tok}"}).status_code == 403
    finally:
        for u in client.get("/api/v1/admin/users", headers=ADMIN).json():
            if u["username"] == "sec-mgr":
                client.delete(f"/api/v1/admin/users/{u['id']}", headers=ADMIN)


# ---------- websites, sizes ----------

def test_a_website_that_is_not_allowed_is_logged(client):
    r = client.get(f"/api/v1/widget-config?key={KEY}", headers={"Origin": "https://copycat.example"})
    assert r.status_code == 403
    client.get(f"/api/v1/widget-config?key={KEY}", headers={"Origin": "https://copycat.example"})
    ev = [e for e in limits.EVENTS if e["kind"] == "origin_not_allowed"]
    assert len(ev) == 1 and ev[0]["detail"] == "https://copycat.example" and ev[0]["count"] == 2  # once, counted


def test_bots_open_to_any_website_are_reported(client, monkeypatch):
    site = get_registry().get("demo-college")
    monkeypatch.setattr(site, "allowed_origins", [])
    problems = client.get("/api/v1/admin/config-problems", headers=ADMIN).json()["problems"]
    assert any("demo-college.yaml" in p and "allowed_origins" in p for p in problems)
    assert client.get("/api/v1/admin/security", headers=ADMIN).json()["open_bots"][0]["id"] == "demo-college"


def test_requests_that_are_too_large_are_refused(client, setting):
    setting(max_request_mb=0.01)  # about 10 KB
    big = {"site_key": KEY, "message": "x" * 20000}
    r = client.post("/api/v1/chat", headers=ORIGIN, json=big)
    assert r.status_code == 413 and "גדולה מדי" in r.json()["detail"]

    def pieces():  # no Content-Length: sent in pieces
        for _ in range(20):
            yield b"x" * 1024

    assert client.post("/api/v1/chat", headers={**ORIGIN, "Content-Type": "application/json"}, content=pieces()).status_code == 413
    # a file for the knowledge base has its own, larger limit
    upload = client.post("/api/v1/admin/sites/demo-college/documents", headers=ADMIN,
                         json={"filename": "big.txt", "content_base64": "eA==" * 5000})
    assert upload.status_code != 413
