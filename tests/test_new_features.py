"""Privacy masking, per-answer feedback, follow-up rewriting, hand-written answers (FAQ),
knowledge gaps, response times and the webhook connector."""
import asyncio
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.chat.service import ChatService
from app.db.models import Message, Page
from app.db.session import get_session
from app.handoff.notifier import WebhookConnector
from app.main import app
from app.nlp.pii import mask_pii, valid_israeli_id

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


# ---------------------------------------------------------------- privacy
def test_mask_pii_rules():
    assert valid_israeli_id("123456782") and not valid_israeli_id("123456789")
    assert mask_pii("הת\"ז שלי 123456782")[1] == ["id"]
    assert mask_pii("כרטיס 4111 1111 1111 1111")[1] == ["card"]
    assert "Abc123" not in mask_pii("הסיסמה שלי היא Abc123")[0]
    for keep in ("הטלפון שלי 050-1234567", "30 נקודות זכות בשנת 2026", "קורס 123456789"):
        assert mask_pii(keep)[1] == [], keep


def test_chat_hides_id_number_before_saving(client):
    out = chat(client, "מה שעות הספרייה? הת\"ז שלי 123456782")
    assert any(m.get("kind") == "notice" for m in out["messages"])
    with get_session() as s:
        texts = [m.text for m in s.scalars(select(Message).where(Message.conversation_id == out["conversation_id"]))]
    assert all("123456782" not in t for t in texts)


# ---------------------------------------------------------------- 👍 / 👎 + response times + gaps
def test_answer_feedback_and_metrics(client):
    out = chat(client, "מה שעות הפתיחה של הספרייה?")
    final = out["messages"][-1]
    assert final["kind"] == "answer" and final["message_id"]
    r = client.post("/api/v1/feedback/message", headers=ORIGIN, json={
        "site_key": KEY, "conversation_id": out["conversation_id"], "message_id": final["message_id"],
        "helpful": False, "reason": "חסרות שעות הפתיחה בחגים"})
    assert r.json() == {"ok": True}
    bad = client.post("/api/v1/feedback/message", headers=ORIGIN, json={
        "site_key": KEY, "conversation_id": out["conversation_id"], "message_id": "nope", "helpful": True})
    assert bad.status_code == 404

    k = client.get("/api/v1/admin/sites/demo-college/kpis", headers=ADMIN).json()
    assert k["votes_down"] >= 1 and k["median_response_ms"] is not None

    for q in ("כמה עולה כרטיס טיסה לאילת?", "כמה עולה כרטיס טיסה לאילת?", "יש חניה לסטודנטים?"):
        chat(client, q)
    g = client.get("/api/v1/admin/sites/demo-college/gaps", headers=ADMIN).json()
    weather = [t for t in g["topics"] if "טיסה" in t["question"]]
    assert weather and weather[0]["count"] >= 2
    assert any(d["reason"] == "חסרות שעות הפתיחה בחגים" for d in g["disliked_answers"])


# ---------------------------------------------------------------- hand-written answers (FAQ)
def test_faq_is_answered_and_survives_reset_and_scans(client, site):
    q = "האם יש חניה לסטודנטים בקמפוס?"
    a = "כן, יש חניון סטודנטים בכניסה הצפונית, החניה בו חינם עם תו סטודנט."
    r = client.post("/api/v1/admin/sites/demo-college/faq", headers=ADMIN, json={"question": q, "answer": a})
    faq_id = r.json()["id"]
    final = chat(client, "יש חניה לסטודנטים בקמפוס?")["messages"][-1]
    assert final["kind"] == "answer" and "חניון" in final["text"]
    assert any("#faq-" in src["url"] for src in final["sources"])

    # a new scan compares crawled pages only: the hand-written answer is not removed
    from tests.conftest import mock_client
    from app.ingestion.pipeline import ingest_site

    with get_session() as s:
        run = asyncio.run(ingest_site(s, site, client=mock_client()))
    assert run.status == "done"
    listed = client.get("/api/v1/admin/sites/demo-college/faq", headers=ADMIN).json()
    assert [f["id"] for f in listed] == [faq_id] and listed[0]["answer"] == a

    assert client.delete(f"/api/v1/admin/sites/demo-college/faq/{faq_id}", headers=ADMIN).json() == {"ok": True}
    with get_session() as s:
        assert s.get(Page, faq_id) is None


# ---------------------------------------------------------------- follow-ups
def test_followup_is_understood_with_the_conversation(site, ingested):
    """"ובשישי?" after a question about the library: the understanding step sees the conversation and
    searches the complete question; a complete question is searched as it was written."""

    class LLM:
        name = "fake"
        seen: list[str] = []

        async def complete(self, system, user):
            self.seen.append(user)
            q = "מה שעות הפתיחה של הספרייה ביום שישי?" if "ובשישי" in user.split("New message:")[-1] else \
                "מה שעות הפתיחה של הספרייה?"
            return f"INTENT: site\nQUESTION: {q}\nSEARCH: שעות פתיחה ספרייה"

        async def stream(self, req):
            yield "הספרייה פתוחה בימים א'-ה' 8:00-20:00 [1]"

    llm = LLM()
    with get_session() as s:
        svc = ChatService(s, site, llm=llm)

        async def run():
            first = [e async for e in svc.handle("מה שעות הפתיחה של הספרייה?")]
            conv_id = first[0]["conversation_id"]
            return [e async for e in svc.handle("ובשישי?", conv_id)], conv_id

        events, conv_id = asyncio.run(run())
        users = s.scalars(select(Message).where(Message.conversation_id == conv_id, Message.role == "user")
                          .order_by(Message.created_at)).all()
    assert "ובשישי?" in llm.seen[-1] and "הספרייה" in llm.seen[-1].split("New message:")[0]
    assert users[0].search_query is None  # a complete question is searched as it is
    assert users[1].search_query == "מה שעות הפתיחה של הספרייה ביום שישי?"
    assert events[-2]["kind"] == "answer"


# ---------------------------------------------------------------- webhook
def test_webhook_payloads(monkeypatch):
    sent = []

    def fake_post(url, content, headers, timeout):
        sent.append((url, json.loads(content), headers, content))

        class R:
            status_code, text = 200, "ok"
        return R()

    import httpx

    monkeypatch.setattr(httpx, "post", fake_post)
    ticket = {"id": "t1", "site": "demo", "site_name": "מכללה", "status": "open", "summary": "שאלה על מעונות",
              "contact": {"name": "דנה", "phone": "050-1234567", "id_number": "123456782"}, "link": "http://x/admin"}

    assert WebhookConnector("https://example.org/hook", secret="s3cret").open_case(ticket) == "t1"
    url, body, headers, raw = sent[-1]
    assert body["event"] == "ticket.created" and "id_number" not in body["ticket"]["contact"]
    assert headers["X-Chatbot-Signature"] == "sha256=" + hmac.new(b"s3cret", raw, hashlib.sha256).hexdigest()

    WebhookConnector("https://hooks.slack.com/services/T/B/X").notify("ticket.created", ticket)
    assert "דנה" in sent[-1][1]["text"] and "123456782" not in sent[-1][1]["text"]
    WebhookConnector("https://discord.com/api/webhooks/1/abc").notify("ticket.updated", ticket)
    assert "content" in sent[-1][1]


# ---------------------------------------------------------------- Hebrew PDFs stored in reverse order
def test_reversed_hebrew_pdf_text_is_fixed():
    import re

    from app.ingestion.extractor import fix_visual_order, is_visual_order

    logical = "התואר במדעי המחשב נמשך שלוש שנים וכולל 120 נקודות זכות.\nהלימודים בקמפוס באר שבע (B.Sc) בשעות 8:00-16:00."
    visual = "\n".join(line[::-1] for line in logical.splitlines())
    visual = re.sub(r"[A-Za-z0-9][A-Za-z0-9.:\-]*[A-Za-z0-9]", lambda m: m.group(0)[::-1], visual)
    visual = visual.translate(str.maketrans("()", ")("))
    assert is_visual_order(visual) and not is_visual_order(logical)
    assert fix_visual_order(visual) == logical
