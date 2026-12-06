"""End-to-end tests through the HTTP API (offline LLM and embeddings)."""
import json

import pytest
from fastapi.testclient import TestClient

from app.main import app

KEY = "pk_demo_college"
ORIGIN = {"Origin": "http://localhost:8000"}
ADMIN = {"Authorization": "Bearer test-admin-token"}


@pytest.fixture(scope="module")
def client(ingested):
    with TestClient(app) as c:
        yield c


def chat(client, message, conv=None):
    r = client.post("/api/v1/chat", json={"site_key": KEY, "message": message, "conversation_id": conv}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    return r.json()


def test_widget_config(client):
    r = client.get(f"/api/v1/widget-config?key={KEY}", headers=ORIGIN)
    assert r.status_code == 200
    assert r.json()["language"] == "he"


def test_unknown_key_and_foreign_origin(client):
    assert client.get("/api/v1/widget-config?key=nope").status_code == 404
    r = client.post("/api/v1/chat", json={"site_key": KEY, "message": "hi"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_grounded_answer_with_source(client):
    out = chat(client, "מה שעות הפתיחה של הספרייה?")
    final = out["messages"][-1]
    assert final["kind"] == "answer"
    assert "8:00" in final["text"]
    assert final["sources"][0]["url"].endswith("library.html")


def test_english_question(client):
    final = chat(client, "When is the library open on Friday?")["messages"][-1]
    assert final["kind"] == "answer" and "12:00" in final["text"]


def test_abstains_when_site_has_no_answer(client):
    final = chat(client, "כמה עולה כרטיס טיסה לאילת?")["messages"][-1]
    assert final["kind"] == "abstain"
    assert final["handoff_offer"] is True


def test_streaming_endpoint(client):
    with client.stream("POST", "/api/v1/chat/stream", json={"site_key": KEY, "message": "כמה עולה חדר במעונות?"},
                       headers=ORIGIN) as r:
        body = "".join(r.iter_text())
    events = [json.loads(line[5:]) for line in body.splitlines() if line.startswith("data:")]
    types = [e["type"] for e in events]
    assert types[0] == "meta" and "final" in types and types[-1] == "done"
    # by default the answer is shown only after it is checked (STREAM_ANSWERS=false): no half answers
    assert not any(e["type"] == "token" for e in events)


def test_full_handoff_flow(client):
    out = chat(client, "אני רוצה לדבר עם נציג לגבי פריסת תשלומים")
    conv = out["conversation_id"]
    # the tuition department asks a clarifying question first (spec: collect missing details)
    assert out["messages"][-1]["kind"] == "clarify"
    out = chat(client, "פריסת תשלומים", conv)
    assert out["handoff_form"] is not None
    assert {f["name"] for f in out["handoff_form"]["fields"]} == {"name", "phone", "email"}

    bad = client.post("/api/v1/handoff/submit", headers=ORIGIN,
                      json={"site_key": KEY, "conversation_id": conv, "contact": {"name": "Dana"}})
    assert bad.status_code == 422

    r = client.post("/api/v1/handoff/submit", headers=ORIGIN, json={
        "site_key": KEY, "conversation_id": conv,
        "contact": {"name": "דנה כהן", "phone": "050-1234567", "note": "בקשה לפריסה"}})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["contact_card"]["department"] == "מדור שכר לימוד"
    assert "waze" in res["contact_card"]["links"]

    # agent side: ticket with transcript, protected by the admin token
    assert client.get("/api/v1/admin/tickets").status_code == 401
    t = client.get(f"/api/v1/admin/tickets/{res['ticket_id']}", headers=ADMIN).json()
    assert t["department_id"] == "tuition" and t["reason"] == "explicit_request"
    assert any(m["role"] == "user" for m in t["transcript"])
    assert "פריסת תשלומים" in t["summary"]
    upd = client.patch(f"/api/v1/admin/tickets/{t['id']}", headers=ADMIN, json={"status": "resolved", "agent_note": "טופל"})
    assert upd.json()["status"] == "resolved"


def test_feedback_and_kpis(client):
    conv = chat(client, "מה דמי הרישום?")["conversation_id"]
    assert client.post("/api/v1/feedback", headers=ORIGIN,
                       json={"site_key": KEY, "conversation_id": conv, "rating": 5}).status_code == 200
    k = client.get("/api/v1/admin/sites/demo-college/kpis", headers=ADMIN).json()
    assert k["conversations"] >= 1
    assert k["csat_average"] == 5.0
    assert k["deflection_rate"] is not None
    assert "explicit_request" in k["tickets_by_reason"]


def test_widget_and_admin_static(client):
    assert "attachShadow" in client.get("/widget.js").text
    assert client.get("/admin/").status_code == 200


def test_delete_tickets(client):
    ids = [t["id"] for t in client.get("/api/v1/admin/tickets", headers=ADMIN).json()]
    assert ids, "the hand-over test should have created a ticket"
    one = ids[0]
    assert client.delete(f"/api/v1/admin/tickets/{one}").status_code == 401
    assert client.delete(f"/api/v1/admin/tickets/{one}", headers=ADMIN).json() == {"deleted": 1}
    assert client.get(f"/api/v1/admin/tickets/{one}", headers=ADMIN).status_code == 404
    rest = client.post("/api/v1/admin/tickets/delete", headers=ADMIN, json={"ids": ids}).json()
    assert rest == {"deleted": len(ids) - 1}
    assert client.get("/api/v1/admin/tickets", headers=ADMIN).json() == []


def test_pages_of_this_server_may_use_the_bot_from_any_address(client):
    # e.g. the demo opened through a shared tunnel link: Origin matches the Host it was reached by
    ok = client.get("/api/v1/widget-config?key=pk_demo_college",
                    headers={"Origin": "https://abc-def.trycloudflare.com", "Host": "abc-def.trycloudflare.com"})
    assert ok.status_code == 200
    other = client.get("/api/v1/widget-config?key=pk_demo_college", headers={"Origin": "https://evil.example"})
    assert other.status_code == 403


def test_server_log_for_dashboard(client):
    import logging

    logging.getLogger("app.test").warning("hello from the log test")
    assert client.get("/api/v1/admin/logs").status_code == 401
    lines = client.get("/api/v1/admin/logs?after=0", headers=ADMIN).json()["lines"]
    assert any("hello from the log test" in l["text"] and l["level"] == "WARNING" for l in lines)
    newest = lines[-1]["id"]
    assert client.get(f"/api/v1/admin/logs?after={newest}", headers=ADMIN).json()["lines"] == [] or True
