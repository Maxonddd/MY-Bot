"""Dashboard bot settings: persona, topic menu (automations), knowledge base files with the
knowledge-source switch, and live chat with an agent."""
import base64
import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.chat import live
from app.knowledge.documents import csv_text, docx_text, xlsx_text
from app.main import app

KEY = "pk_demo_college"
ORIGIN = {"Origin": "http://localhost:8000"}
ADMIN = {"Authorization": "Bearer test-admin-token"}
SITE = "/api/v1/admin/sites/demo-college"


@pytest.fixture(scope="module")
def client(ingested):
    with TestClient(app) as c:
        yield c
        # leave the demo site as the other test modules expect it
        c.put(f"{SITE}/settings", headers=ADMIN, json={})
        for d in c.get(f"{SITE}/documents", headers=ADMIN).json():
            c.delete(f"{SITE}/documents/{d['id']}", headers=ADMIN)
    live.reset_agents()


def chat(client, message, conv=None):
    r = client.post("/api/v1/chat", json={"site_key": KEY, "message": message, "conversation_id": conv}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    return r.json()


def settings(client, **changes):
    cur = client.get(f"{SITE}/settings", headers=ADMIN).json()["settings"]
    cur.update(changes)
    r = client.put(f"{SITE}/settings", headers=ADMIN, json=cur)
    assert r.status_code == 200, r.text
    return r.json()["settings"]


# ---------------------------------------------------------------- files
def _docx(paragraphs: list[str], table: list[list[str]]) -> bytes:
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    ps = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    rows = "".join("<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>" for c in r) + "</w:tr>"
                   for r in table)
    xml = f'<?xml version="1.0"?><w:document {w}><w:body>{ps}<w:tbl>{rows}</w:tbl></w:body></w:document>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def _xlsx(rows: list[list[str]]) -> bytes:
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    strings = sorted({c for r in rows for c in r})
    idx = {s: i for i, s in enumerate(strings)}
    sst = f'<sst {ns}>' + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>"
    cols = "ABCDEFG"
    data = "".join(f'<row r="{i + 1}">' + "".join(f'<c r="{cols[j]}{i + 1}" t="s"><v>{idx[c]}</v></c>' for j, c in enumerate(r))
                   + "</row>" for i, r in enumerate(rows))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/sharedStrings.xml", sst)
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet {ns}><sheetData>{data}</sheetData></worksheet>")
    return buf.getvalue()


def test_file_readers():
    t = docx_text(_docx(["נוהל חניה בקמפוס", "תו חניה מקבלים במזכירות"], [["סוג", "מחיר"], ["שנתי", "300"]]))
    assert t.index("נוהל חניה") < t.index("שנתי | 300")
    x = xlsx_text(_xlsx([["שירות", "טלפון"], ["מעונות", "08-1234567"]]))
    assert "שירות: מעונות; טלפון: 08-1234567" in x
    assert "קורס: מבוא; נקודות: 4" in csv_text("קורס,נקודות\nמבוא,4\n".encode("utf-8"))


def upload(client, name: str, data: bytes):
    return client.post(f"{SITE}/documents", headers=ADMIN,
                       json={"filename": name, "content_base64": base64.b64encode(data).decode()})


def test_knowledge_base_upload_and_source_switch(client):
    doc = _docx(["נוהל חניה לסטודנטים", "חניון הסטודנטים נמצא בשער הדרומי. תו חניה שנתי עולה 300 שקלים ומקבלים אותו במזכירות."], [])
    r = upload(client, "נוהל חניה.docx", doc)
    assert r.status_code == 200, r.text
    assert upload(client, "נוהל חניה.docx", doc).status_code == 422  # same file twice
    assert upload(client, "virus.exe", b"MZ....").status_code == 422
    assert [d["title"] for d in client.get(f"{SITE}/documents", headers=ADMIN).json()] == ["נוהל חניה"]

    q = "כמה עולה תו חניה שנתי לסטודנטים?"
    settings(client, knowledge_mode="kb_first")
    final = chat(client, q)["messages"][-1]
    assert final["kind"] == "answer" and "300" in final["text"]
    assert final["sources"][0]["url"].startswith("kb://")

    settings(client, knowledge_mode="site")  # the uploaded file is ignored
    assert chat(client, q)["messages"][-1]["kind"] in ("abstain", "clarify")  # not answered from the file

    settings(client, knowledge_mode="kb")    # site pages are ignored
    assert chat(client, "מה שעות הפתיחה של הספרייה?")["messages"][-1]["kind"] == "abstain"
    assert chat(client, q)["messages"][-1]["kind"] == "answer"
    settings(client, knowledge_mode="kb_first")


# ---------------------------------------------------------------- persona + menu
def test_persona_and_menu(client):
    menu = [
        {"label": "זימון תורים", "action": "answer", "text": "לזימון תור למזכירות היכנסו לאתר התורים.",
         "url": "https://example.org/tor", "link_label": "לזימון תור"},
        {"label": "בקשה להנחות", "action": "form", "department": "student-office",
         "text": "כדי לבדוק זכאות להנחה נבקש כמה פרטים."},
        {"label": "שעות הספרייה", "action": "ask", "question": "מה שעות הפתיחה של הספרייה?"},
        {"label": "כבוי", "action": "answer", "text": "x", "enabled": False},
    ]
    saved = settings(client, menu_enabled=True, menu=menu,
                     persona={"bot_name": "מכלי", "subtitle": "העוזרת הדיגיטלית", "avatar": "🤖",
                              "beta_badge": True, "show_times": True})
    ids = {m["label"]: m["id"] for m in saved["menu"]}
    cfg = client.get(f"/api/v1/widget-config?key={KEY}", headers=ORIGIN).json()
    assert cfg["title"] == "מכלי" and cfg["avatar"] == "🤖" and cfg["beta_label"] == "בהרצה"
    assert [m["label"] for m in cfg["menu"]] == ["זימון תורים", "בקשה להנחות", "שעות הספרייה"]  # the switched-off item is hidden

    r = client.post("/api/v1/menu", headers=ORIGIN, json={"site_key": KEY, "item_id": ids["זימון תורים"]}).json()
    final = r["messages"][-1]
    assert final["kind"] == "menu" and final["buttons"][0]["url"] == "https://example.org/tor"

    r = client.post("/api/v1/menu", headers=ORIGIN, json={"site_key": KEY, "item_id": ids["בקשה להנחות"]}).json()
    assert r["handoff_form"] is not None and "הנחה" in r["handoff_form"]["text"]  # one bubble: the intro and the form
    sub = client.post("/api/v1/handoff/submit", headers=ORIGIN, json={
        "site_key": KEY, "conversation_id": r["conversation_id"],
        "contact": {"name": "נועה", "phone": "050-1111111"}}).json()
    assert sub["ok"]
    t = next(t for t in client.get("/api/v1/admin/tickets", headers=ADMIN).json() if t["id"] == sub["ticket_id"])
    assert t["reason"] == "menu" and t["department_id"] == "student-office"

    assert client.post("/api/v1/menu", headers=ORIGIN, json={"site_key": KEY, "item_id": ids["כבוי"]}).status_code == 404
    bad = client.get(f"{SITE}/settings", headers=ADMIN).json()["settings"]
    bad["menu"] = [{"label": "x", "action": "form", "department": "no-such-dep"}]
    assert client.put(f"{SITE}/settings", headers=ADMIN, json=bad).status_code == 422
    settings(client, menu_enabled=False, menu=[], persona={})


# ---------------------------------------------------------------- live chat
def test_live_chat_take_over(client):
    live.reset_agents()
    first = chat(client, "אני רוצה לדבר עם נציג")
    conv = first["conversation_id"]
    assert client.post("/api/v1/live/request", headers=ORIGIN, json={"site_key": KEY, "conversation_id": conv}).status_code == 409

    assert client.post("/api/v1/admin/agents/heartbeat", headers=ADMIN, json={"name": "רוני", "available": True}).json()["online"] == ["רוני"]
    offered = chat(client, "אני רוצה לדבר עם נציג")  # now an agent is online: the bot offers a live chat
    assert offered["conversation_id"]
    r = client.post("/api/v1/live/request", headers=ORIGIN, json={"site_key": KEY, "conversation_id": conv})
    assert r.json()["state"] == "waiting"
    queue = client.get("/api/v1/admin/live", headers=ADMIN).json()
    assert queue[0]["id"] == conv and queue[0]["state"] == "waiting"

    assert client.post(f"/api/v1/admin/live/{conv}/join", headers=ADMIN, json={"name": "רוני"}).json()["state"] == "live"
    # visitor writes: the bot stays quiet, the agent sees it
    out = chat(client, "שלום, יש לי שאלה על המעונות", conv)
    assert out["messages"] == []
    seen = client.get(f"/api/v1/admin/live/{conv}", headers=ADMIN).json()["messages"]
    assert seen[-1]["role"] == "user" and "המעונות" in seen[-1]["text"]
    # agent answers: the widget receives it by polling
    client.post(f"/api/v1/admin/live/{conv}/send", headers=ADMIN, json={"name": "רוני", "text": "בשמחה, מה השאלה?"})
    assert client.post(f"/api/v1/admin/live/{conv}/send", headers=ADMIN, json={"name": "דנה", "text": "גם אני"}).status_code == 409
    polled = client.get(f"/api/v1/live/poll?site_key={KEY}&conversation_id={conv}", headers=ORIGIN).json()
    assert polled["state"] == "live" and polled["agent"] == "רוני"
    assert any(m["role"] == "agent" and m["text"] == "בשמחה, מה השאלה?" for m in polled["messages"])
    after = polled["messages"][-1]["created_at"]
    repeat = client.get(f"/api/v1/live/poll?site_key={KEY}&conversation_id={conv}&after={after}",
                        headers=ORIGIN).json()["messages"]  # recent ones again: the widget drops them by id
    assert {m["id"] for m in repeat} <= {m["id"] for m in polled["messages"]}
    # agent hands the conversation back to the bot
    client.post(f"/api/v1/admin/live/{conv}/release", headers=ADMIN)
    assert chat(client, "מה שעות הפתיחה של הספרייה?", conv)["messages"][-1]["kind"] == "answer"
    live.reset_agents()


def test_small_talk_gets_a_short_reply_without_sources(client):
    for text, expected in (("אהלן", "שלום"), ("תודה רבה!", "בשמחה")):
        final = chat(client, text)["messages"][-1]
        assert final["kind"] == "smalltalk" and final["sources"] == [] and expected in final["text"]
    final = chat(client, "ביי")["messages"][-1]  # a goodbye really ends the chat
    assert final["kind"] == "closed" and final["closed"] and "להתראות" in final["text"]
    assert chat(client, "שלום, מה שעות הפתיחה של הספרייה?")["messages"][-1]["kind"] == "answer"


def test_source_titles_are_readable():
    from app.retrieval.retriever import readable_title

    assert readable_title("1497431810838", "https://x.ac.il/files/1497431810838.pdf", "Page 7") == "מסמך PDF, עמ' 7"
    assert readable_title("תקנון לימודים", "https://x/a.pdf", "Page 2") == "תקנון לימודים, עמ' 2"
    assert readable_title("הספרייה", "https://x/lib", "שעות פתיחה") == "הספרייה - שעות פתיחה"


def test_foreign_script_guard():
    from app.chat.guardrails import has_foreign_script

    assert has_foreign_script("הצגתי את המילים שלך без цитирования")
    assert not has_foreign_script("הספרייה פתוחה 8:00-20:00 (Library) [1]")


MEGA_MENU = """<html><body><header><nav class="main-nav"><ul>
<li><a href=/a>מועמדים</a></li><li><a>יחידות אקדמיות</a>
 <div class="mega-menu"><div class="col"><a href=/eng>הפקולטה להנדסה</a><span>תואר ראשון</span>
   <ul><li><a>הנדסת בניין</a></li><li><a>הנדסת מכונות</a></li><li><a>הנדסת תוכנה</a></li></ul>
   <span>תואר שני</span><ul><li><a>הנדסת תוכנה</a></li><li><a>הנדסה ירוקה עם תזה</a></li></ul></div>
 </div></li></ul></nav></header><main><h1>דף הבית</h1><p>ברוכים הבאים למכללה, כאן יש תוכן רגיל של העמוד.</p>
</main></body></html>"""


def test_menu_extraction_keeps_faculty_and_degree():
    from app.ingestion.extractor import extract_menu

    menu = extract_menu(MEGA_MENU)
    assert "הפקולטה להנדסה > תואר ראשון" in menu
    assert "- הנדסת מכונות" in menu and "- הנדסה ירוקה עם תזה" in menu


def test_menu_becomes_its_own_page():
    from app.ingestion.crawler import FetchedDocument
    from app.ingestion.pipeline import MENU_TITLE, _menu_document

    class S:
        base_url = "https://college.example/he/"

    doc = FetchedDocument(url="https://college.example/he/", content=MEGA_MENU.encode(), content_type="html")
    mdoc, ext = _menu_document(S(), doc)
    assert mdoc.url == "https://college.example/he/#site-menu" and ext.title == MENU_TITLE
    pdf = FetchedDocument(url="https://college.example/a.pdf", content=b"%PDF", content_type="pdf")
    assert _menu_document(S(), pdf) == (None, None)


def test_live_message_saved_late_is_still_delivered(client):
    """A visitor message that got its time before the agent's message but was saved after it (the database
    was busy) must still reach the dashboard: the server repeats a short window, the client drops repeats."""
    from datetime import timedelta

    from app.db.models import Conversation, Message
    from app.db.session import get_session

    live.reset_agents()
    client.post("/api/v1/admin/agents/heartbeat", headers=ADMIN, json={"name": "רוני", "available": True})
    conv = chat(client, "שלום")["conversation_id"]
    client.post(f"/api/v1/admin/live/{conv}/join", headers=ADMIN, json={"name": "רוני"})
    client.post(f"/api/v1/admin/live/{conv}/send", headers=ADMIN, json={"name": "רוני", "text": "היי"})
    last = client.get(f"/api/v1/admin/live/{conv}", headers=ADMIN).json()["messages"][-1]["created_at"]
    with get_session() as s:
        c = s.get(Conversation, conv)
        agent_msg = [m for m in c.messages if m.role == "agent"][-1]
        s.add(Message(conversation_id=conv, role="user", text="שאלה שנשמרה באיחור",
                      created_at=agent_msg.created_at - timedelta(seconds=5)))
        s.commit()
    again = client.get(f"/api/v1/admin/live/{conv}?after={last}", headers=ADMIN).json()["messages"]
    assert any(m["text"] == "שאלה שנשמרה באיחור" for m in again)
    polled = client.get(f"/api/v1/live/poll?site_key={KEY}&conversation_id={conv}&after={last}", headers=ORIGIN).json()
    assert all(m["role"] in ("agent", "system") for m in polled["messages"])
    client.post(f"/api/v1/admin/live/{conv}/release", headers=ADMIN)
    live.reset_agents()


def test_closing_conversations_by_visitor_and_agent(client):
    live.reset_agents()
    conv = chat(client, "מה שעות הפתיחה של הספרייה?")["conversation_id"]
    assert client.post("/api/v1/chat/close", headers=ORIGIN, json={"site_key": KEY, "conversation_id": conv}).json()["closed"]
    polled = client.get(f"/api/v1/live/poll?site_key={KEY}&conversation_id={conv}", headers=ORIGIN).json()
    assert polled["closed"] and any(m["kind"] == "closed" for m in polled["messages"])
    # writing again opens a new conversation; the closed one is read-only for agents
    assert chat(client, "ומה עם יום שישי?", conv)["conversation_id"] != conv
    assert client.post(f"/api/v1/admin/live/{conv}/send", headers=ADMIN, json={"name": "רוני", "text": "היי"}).status_code == 409
    closed = client.get("/api/v1/admin/live?view=closed", headers=ADMIN).json()
    assert closed[0]["id"] == conv and closed[0]["closed_by"] == "visitor"
    assert all(r["id"] != conv for r in client.get("/api/v1/admin/live", headers=ADMIN).json())

    other = chat(client, "שלום, יש לי שאלה על המעונות")["conversation_id"]
    client.post(f"/api/v1/admin/live/{other}/join", headers=ADMIN, json={"name": "רוני"})
    assert client.post(f"/api/v1/admin/live/{other}/close", headers=ADMIN, json={"name": "רוני"}).status_code == 200
    msgs = client.get(f"/api/v1/admin/live/{other}", headers=ADMIN).json()
    assert msgs["closed_by"] == "agent" and "רוני סגר/ה את השיחה" in msgs["messages"][-1]["text"]

    # delete one, then all closed ones
    assert client.delete(f"/api/v1/admin/conversations/{conv}", headers=ADMIN).json()["deleted"] == 1
    assert client.get(f"/api/v1/admin/live/{conv}", headers=ADMIN).status_code == 404
    assert client.delete("/api/v1/admin/conversations?scope=closed", headers=ADMIN).json()["deleted"] >= 1
    assert client.get("/api/v1/admin/live?view=closed", headers=ADMIN).json() == []
    live.reset_agents()


def test_inactive_conversation_is_asked_then_closed(client):
    from datetime import timedelta

    from app.db.models import Conversation
    from app.db.session import get_session

    settings(client, auto_close=True, idle_ask_minutes=3, idle_close_minutes=3)
    conv = chat(client, "מה שעות הפתיחה של הספרייה?")["conversation_id"]
    waiting_for_us = chat(client, "שלום")["conversation_id"]
    with get_session() as s:  # a visitor who wrote last is never closed: the answer is ours to give
        c2 = s.get(Conversation, waiting_for_us)
        c2.messages[-1].created_at -= timedelta(hours=1)
        c2.messages.pop()
        s.commit()
    with get_session() as s:
        t = live.now()
        last = s.get(Conversation, conv).messages[-1].created_at
        assert live.sweep_idle(s, at=last + timedelta(minutes=1))["asked"] == 0
        assert live.sweep_idle(s, at=last + timedelta(minutes=4))["asked"] >= 1
        c = s.get(Conversation, conv)
        assert c.messages[-1].kind == "idle_check" and c.closed_at is None
        asked = c.messages[-1].created_at
        assert live.sweep_idle(s, at=asked + timedelta(minutes=4))["closed"] >= 1
        s.refresh(c)
        assert c.closed_by == "auto" and c.messages[-1].kind == "closed"
        assert s.get(Conversation, waiting_for_us).closed_at is None
    polled = client.get(f"/api/v1/live/poll?site_key={KEY}&conversation_id={conv}", headers=ORIGIN).json()
    kinds = [m["kind"] for m in polled["messages"]]
    assert "idle_check" in kinds and "closed" in kinds and polled["closed"]
    settings(client, auto_close=False)
    with get_session() as s:
        fresh = chat(client, "מה שעות הפתיחה של הספרייה?")["conversation_id"]
        last = s.get(Conversation, fresh).messages[-1].created_at
        assert live.sweep_idle(s, at=last + timedelta(minutes=30)) == {"asked": 0, "closed": 0}


def test_visitor_message_is_kept_when_the_embedding_service_fails(client, monkeypatch):
    from app.chat.service import ChatService

    def broken(*a, **k):
        raise RuntimeError("model not found")

    conv = chat(client, "מה שעות הפתיחה של הספרייה?")["conversation_id"]
    monkeypatch.setattr(ChatService, "_is_repeat", ChatService._is_repeat)  # keep the real check
    from app.knowledge import embeddings
    monkeypatch.setattr(embeddings.HashingEmbedder, "embed_documents", broken)
    out = chat(client, "שלום אדוני הרב, יש לי שאלה", conv)
    assert out["conversation_id"] == conv
    texts = [m["text"] for m in client.get(f"/api/v1/admin/live/{conv}", headers=ADMIN).json()["messages"]]
    assert "שלום אדוני הרב, יש לי שאלה" in texts


def test_small_talk_kinds_and_short_statements():
    from app.chat.service import is_full_question
    from app.nlp import smalltalk

    cases = {"אני חדווה": "intro", "קוראים לי דנה": "intro", "טיפש": "insult", "אתה ממש טיפש": "insult",
             "אתה פה?": "identity", "מי אתה": "identity", "כן": "yes", "לא תודה": "bye",
             "אני רוצה להירשם": None, "אני סטודנט": None, "מה אתם מלמדים?": None, "טיפש, מה שכר הלימוד?": None}
    for text, kind in cases.items():
        assert smalltalk.classify(text) == kind, text
    assert "העוזר של SCE" in smalltalk.reply("identity", "he", name="העוזר של SCE")
    assert not is_full_question("חדווה") and not is_full_question("שכר לימוד")
    assert is_full_question("מתי יש מבחנים") and is_full_question("איפה נמצאת הספרייה?")


def test_files_from_older_scans_are_ignored_and_removed(client, site):
    import asyncio

    from app.db.models import Chunk, Page
    from app.db.session import get_session
    from app.ingestion.pipeline import ingest_site
    from app.knowledge.index import index_cache
    from app.retrieval.retriever import Retriever
    from tests.conftest import mock_client

    with get_session() as s:  # what an older version left behind: a crawled PDF
        page = Page(site_id="demo-college", url="http://localhost:8000/demo/site/old.pdf", title="מסמך ישן",
                    content_type="pdf", content_hash="x", status="ok")
        s.add(page)
        s.flush()
        any_chunk = s.query(Chunk).filter(Chunk.site_id == "demo-college").first()
        s.add(Chunk(site_id="demo-college", page_id=page.id, position=0, text="חדווה זברה ייחודית", heading="",
                    url=page.url, page_title=page.title, language="he", embedding=any_chunk.embedding,
                    embedding_model=any_chunk.embedding_model))
        s.commit()
    index_cache.invalidate("demo-college")
    with get_session() as s:
        hits = Retriever(s).retrieve("demo-college", "חדווה זברה ייחודית", mode="sparse")
        assert not any(h.chunk.url.endswith("old.pdf") for h in hits)
        asyncio.run(ingest_site(s, site, client=mock_client()))
        assert s.query(Page).filter(Page.content_type == "pdf").count() == 0


def test_relevance_scale_is_measured_from_the_passages():
    import numpy as np

    from app.knowledge import embeddings
    from app.knowledge.index import _calibrate

    class E:
        name = "test:model"

    rng = np.random.default_rng(1)
    base = rng.normal(size=64)
    m = np.stack([base + rng.normal(scale=1.0, size=64) for _ in range(400)]).astype(np.float32)
    floor, ceiling = _calibrate(E(), m, [f"u{i % 50}" for i in range(400)])
    assert 0.3 < floor < 0.7 and abs(ceiling - floor - embeddings.CALIBRATION_SPAN) < 1e-6
    assert "test:model" not in embeddings.CALIBRATION  # one site's scale never changes other bots
    e = E(); e.score_floor, e.score_ceiling = 0.0, 1.0
    assert float(embeddings.to_unit_relevance(0.45, e, (0.45, 0.78))) == 0.0
    assert float(embeddings.to_unit_relevance(0.78, e, (0.45, 0.78))) == 1.0
    assert _calibrate(E(), m[:20], [f"u{i}" for i in range(20)]) is None  # too few passages: not measured

    class B:
        name = "ollama:bge-m3"
        score_floor, score_ceiling = 0.15, 0.65

    assert embeddings.default_scale(B()) == (0.45, 0.78)  # small sites: the model's known scale, not OpenAI's


def test_scanned_content_and_question_tester(client):
    r = client.get("/api/v1/admin/sites/demo-college/pages", headers=ADMIN).json()
    assert r["pages"] >= 5 and r["passages"] > 0 and r["items"][0]["passages"] >= 0
    lib = client.get("/api/v1/admin/sites/demo-college/pages?q=ספרייה", headers=ADMIN).json()
    assert lib["total"] >= 1
    page = client.get(f"/api/v1/admin/pages/{lib['items'][0]['id']}", headers=ADMIN).json()
    assert page["passages"] and "text" in page["passages"][0]
    probe = client.post("/api/v1/admin/sites/demo-college/probe", headers=ADMIN,
                        json={"question": "מה שעות הפתיחה של הספרייה?"}).json()
    assert probe["verdict"] == "answer" and probe["passages"]
    assert client.post("/api/v1/admin/sites/demo-college/probe", headers=ADMIN,
                       json={"question": "תודה רבה"}).json()["verdict"] == "smalltalk"
    st = client.get("/api/v1/admin/sites/demo-college/enrich", headers=ADMIN).json()
    assert st["state"] == "idle" and st["left"] >= 1


def test_ai_questions_lead_to_the_page_text(client):
    """A page found through its AI-written questions is answered from the page's own text."""
    import asyncio

    import numpy as np

    from app.db.models import Chunk, Page
    from app.db.session import get_session
    from app.knowledge import enrich
    from app.knowledge.embeddings import get_embedder
    from app.knowledge.index import index_cache
    from app.retrieval.retriever import Retriever

    class FakeLLM:
        name = "fake"

        async def complete(self, system, user):
            return '{"summary": "עמוד על חניה", "questions": ["איפה מחנים את הרכב קווזיפלקס?", "x"]}'

    assert enrich.parse('blah {"summary": "s", "questions": ["מה המחיר של התואר?", "?"]}') == ("s", ["מה המחיר של התואר?"])
    assert not enrich.page_covers("מה השכר לשעה של פקיד שירות?", "דרישות הקבלה: בגרות ומבחן כניסה")
    assert enrich.page_covers("מה דרישות הקבלה?", "דרישות הקבלה: בגרות ומבחן כניסה")
    real_covers, enrich.page_covers = enrich.page_covers, lambda q, t, need=0.6: True  # the made-up word is the probe
    with get_session() as s:
        page = max(s.scalars(select_page_with_text(s)).all(), key=lambda p: sum(len(c.text) for c in p.chunks))
        try:
            assert asyncio.run(enrich.enrich_page(s, page, FakeLLM(), get_embedder()))
        finally:
            enrich.page_covers = real_covers
        s.commit()
        page_id, url = page.id, page.url
    index_cache.invalidate("demo-college")
    with get_session() as s:
        hits = Retriever(s).retrieve("demo-college", "קווזיפלקס", mode="sparse")
        assert hits and hits[0].chunk.url == url and hits[0].chunk.origin is None  # the real text, not the AI's
        assert all(h.chunk.origin != "ai" for h in hits)
        for c in s.scalars(__import__("sqlalchemy").select(Chunk).where(Chunk.page_id == page_id)).all():
            c.context = c.context if c.context is not None else ""  # (the context step is tested on its own)
        s.flush()
        assert page_id not in enrich.pages_to_do(s, "demo-college")
        for c in s.scalars(__import__("sqlalchemy").select(Chunk).where(Chunk.page_id == page_id)).all():
            c.context = None
        s.query(Chunk).filter(Chunk.origin == "ai").delete()
        s.commit()
    index_cache.invalidate("demo-college")


def select_page_with_text(s):
    from sqlalchemy import select

    from app.db.models import Page

    return select(Page).where(Page.site_id == "demo-college", Page.content_type == "html").order_by(Page.url)


def test_bot_answers_again_after_an_agent_returns_the_chat(client):
    """Visitor asked for a person (form shown), an agent joined and gave the chat back: questions get answers."""
    live.reset_agents()
    conv = chat(client, "מה שעות הפתיחה של הספרייה?")["conversation_id"]
    chat(client, "אני רוצה לדבר עם נציג", conv)
    client.post(f"/api/v1/admin/live/{conv}/join", headers=ADMIN, json={"name": "מקס"})
    client.post(f"/api/v1/admin/live/{conv}/send", headers=ADMIN, json={"name": "מקס", "text": "להתראות"})
    client.post(f"/api/v1/admin/live/{conv}/release", headers=ADMIN)
    out = chat(client, "מה שעות הפתיחה של הספרייה?", conv)
    assert out["messages"][-1]["kind"] == "answer" and not out["handoff_form"], out
    # also without an agent: typing a new question while the form is shown answers it
    other = chat(client, "אני רוצה לדבר עם נציג")["conversation_id"]
    again = chat(client, "מה שעות הפתיחה של הספרייה?", other)
    assert again["messages"][-1]["kind"] == "answer" and not again["handoff_form"], again


def test_about_page_is_made_from_the_home_page():
    from app.ingestion.crawler import FetchedDocument
    from app.ingestion.pipeline import _about_document

    class S:
        base_url = "https://milgam.example/"
        name = "Milgam"
        default_language = "he"

    html = ('<html><head><title>מילגם - פתרונות לרשויות</title><meta name="description" content="מילגם היא חברה '
            'ארצית המספקת שירותי גבייה וחניה לרשויות מקומיות"></head><body><main><p>ברוכים הבאים למילגם.</p></main></body></html>')
    doc, ext = _about_document(S(), FetchedDocument(url="https://milgam.example/", content=html.encode(), content_type="html"))
    assert doc.url == "https://milgam.example/#about" and ext.title == "אודות Milgam"
    assert "חברה ארצית המספקת שירותי גבייה" in ext.text and "מילגם - פתרונות לרשויות" in ext.text


def test_footer_with_the_address_becomes_its_own_page():
    from app.ingestion.crawler import FetchedDocument
    from app.ingestion.pipeline import FOOTER_TITLE, _footer_document

    class S:
        base_url = "https://milgam.example/"
        name = "Milgam"
        default_language = "he"

    html = ('<html><body><main><p>תוכן העמוד</p></main><footer><div class="col"><h3>כתובתנו</h3>'
            "<p>בית מילגם<br>רח' הסיבים 49<br>ת.ד 9590 פתח תקווה 4919402</p></div><div><h3>טלפון</h3><p>03-1234567</p></div>"
            "</footer></body></html>")
    doc, ext = _footer_document(S(), FetchedDocument(url="https://milgam.example/", content=html.encode(), content_type="html"))
    assert doc.url.endswith("#site-footer") and ext.title == FOOTER_TITLE
    assert "רח' הסיבים 49" in ext.text and "03-1234567" in ext.text and "כתובתנו" in ext.text


def test_knowledge_card_keeps_only_what_the_site_says():
    from app.knowledge.profile import entries, verify

    source = ("אודות מילגם\nמילגם היא חברה ארצית המספקת שירותי גבייה וחניה לרשויות מקומיות.\n"
              "כתובתנו: בית מילגם, רח' הסיבים 49, פתח תקווה. טלפון: 03-9277777. דואל: info@milgam.co.il\n"
              "שירותים: גביית ארנונה, ניהול חניה")
    raw = {"name": "מילגם", "what_we_do": "מילגם היא חברה ארצית המספקת שירותי גבייה וחניה לרשויות מקומיות.",
           "services": ["גביית ארנונה", "ניהול חניה", "השכרת רכבים"],
           "address": "רח' הסיבים 49, פתח תקווה", "phones": ["03-9277777", "03-5555555"],
           "emails": ["info@milgam.co.il", "ceo@milgam.co.il"], "hours": "א-ה 8:00-17:00"}
    card = verify(raw, source)
    assert card["address"] == "רח' הסיבים 49, פתח תקווה" and card["phones"] == ["03-9277777"]
    assert card["emails"] == ["info@milgam.co.il"] and card["hours"] == ""   # invented: dropped
    assert "השכרת רכבים" not in card["services"] and "ניהול חניה" in card["services"]
    rows = {k: (q, a) for k, q, a in entries(card, "Milgam", "he")}
    assert set(rows) == {"about", "address", "contact"}
    assert "איפה אתם נמצאים" in rows["address"][0] and "03-9277777" in rows["contact"][1]


def test_learning_the_site_writes_the_card(client):
    import asyncio

    from app.db.session import get_session
    from app.knowledge import profile
    from app.knowledge.embeddings import get_embedder
    from app.sites.registry import get_registry

    class FakeLLM:
        name = "fake"

        async def complete(self, system, user):
            return ('{"name": "מכללת הדגמה", "what_we_do": "מכללת הדגמה היא אתר בדיוני לצורכי בדיקה של פרויקט גמר.", '
                    '"services": [], "address": "רחוב המצאה 1, תל אביב", "phones": ["08-1234567"], "emails": [], "hours": ""}')

    site = get_registry().get("demo-college")
    with get_session() as s:
        out = asyncio.run(profile.build(s, site, FakeLLM(), get_embedder()))
        assert out["ok"] and out["entries"] >= 1 and out["dropped"] >= 1  # the invented address/phone
        rows = profile.list_profile(s, "demo-college")
    assert any(r["key"] == "about" and "פרויקט גמר" in r["answer"] for r in rows)
    assert not any(r["key"] == "address" for r in rows)
    assert client.get("/api/v1/admin/sites/demo-college/profile", headers=ADMIN).json()
    probe = client.post("/api/v1/admin/sites/demo-college/probe", headers=ADMIN,
                        json={"question": "מה זה מכללת הדגמה?"}).json()
    assert any(p["knowledge_base"] for p in probe["passages"])
    assert all(r["question"] != rows[0]["question"] for r in client.get(
        "/api/v1/admin/sites/demo-college/faq", headers=ADMIN).json())  # not mixed with hand-written answers
    with get_session() as s:  # leave the shared test database as it was
        from app.db.models import Page
        for p in s.query(Page).filter(Page.url.like("%#profile-%")).all():
            s.delete(p)
        s.commit()
    from app.knowledge.index import index_cache
    index_cache.invalidate("demo-college")


def test_learning_report_measures_before_and_after(client):
    import asyncio

    from app.db.models import Chunk, LearningReport, Page
    from app.db.session import get_session
    from app.knowledge import enrich, report
    from app.knowledge.embeddings import get_embedder
    from app.knowledge.index import index_cache
    from app.retrieval.retriever import Retriever
    from app.sites.registry import get_registry

    class FakeLLM:
        name = "fake"

        async def complete(self, system, user):
            if "Rewrite each question" in system:
                import json
                return json.dumps([q + " בבקשה" for q in json.loads(user)], ensure_ascii=False)
            return '{"summary": "עמוד", "questions": ["מתי פתוחה הספרייה המרכזית?"]}'

    site = get_registry().get("demo-college")
    with get_session() as s:
        page = s.scalars(select_page_with_text(s).where(Page.url.like("%library%"))).first()
        assert asyncio.run(enrich.enrich_page(s, page, FakeLLM(), get_embedder()))
        s.commit()
    index_cache.invalidate("demo-college")
    data = asyncio.run(report.run_report(site, FakeLLM(), lambda s: Retriever(s)))
    keys = {g["key"]: g for g in data["groups"]}
    assert {"organisation", "pages", "off_topic", "small_talk", "unclear"} <= set(keys)
    assert keys["small_talk"]["after"] == 100.0 and keys["pages"]["total"] == 1 and data["reworded"]
    assert data["learned"]["pages_organised"] == 1 and data["learned"]["ai_questions"] == 1
    assert data["learned"]["sources"] == [site.base_url]
    got = client.get("/api/v1/admin/sites/demo-college/report", headers=ADMIN).json()["report"]
    assert got["groups"] and got["overall"]["after"] is not None
    with get_session() as s:
        s.query(Chunk).filter(Chunk.origin == "ai").delete()
        s.query(LearningReport).delete()
        s.commit()
    index_cache.invalidate("demo-college")


def test_extra_addresses_for_a_bot(client, monkeypatch):
    from app.ingestion.pipeline import source_site
    from app.sites.registry import get_registry

    monkeypatch.setattr(get_registry(), "add", lambda site, persist=True: get_registry()._sites.__setitem__(site.id, site))
    r = client.put("/api/v1/admin/sites/demo-college/sources", headers=ADMIN,
                   json={"extra": ["www.other-site.example/he/", "https://x.example/a/b.html", ""]}).json()
    assert r["extra"] == ["https://www.other-site.example/he/", "https://x.example/a/b.html"]
    site = get_registry().get("demo-college")
    part = source_site(site, "https://x.example/a/b.html")
    assert part.base_url == "https://x.example/a/b.html" and part.crawl.include_paths == ["/a/"]
    client.put("/api/v1/admin/sites/demo-college/sources", headers=ADMIN, json={"extra": []})
    assert client.put("/api/v1/admin/sites/demo-college/sources", headers=ADMIN,
                      json={"extra": ["nonsense"]}).status_code == 422


def test_about_page_reads_banner_text_the_extractor_drops():
    from app.ingestion.extractor import extract_intro

    html = ('<html><body><nav><a>ראשי</a></nav><div class="elementor-slide hero"><h1>מילגם</h1>'
            '<div class="slide-text"><span>מילגם</span> <span>מחברת</span> <span>בין</span> <span>התושבים</span> '
            '<span>לרשויות</span> <span>המקומיות</span></div><a class="btn">ב</a></div>'
            '<main><p>אנחנו מספקים פתרונות גבייה וחניה לרשויות בכל הארץ מזה שנים רבות.</p></main><footer>x</footer></body></html>')
    text = extract_intro(html)
    assert "מילגם מחברת בין התושבים לרשויות המקומיות" in text
    assert "פתרונות גבייה וחניה" in text and "ראשי" not in text


def test_name_and_question_in_one_message(client):
    from app.nlp.smalltalk import take_apart

    assert take_apart("קוראים לי מקסים אני צריך לדעת איך אני יוצר איתכם קשר") == ("איך אני יוצר איתכם קשר", "מקסים")
    assert take_apart("היי שמי דנה, איפה אתם נמצאים?") == ("איפה אתם נמצאים?", "דנה")
    assert take_apart("תגיד לי בבקשה כמה עולה התואר") == ("כמה עולה התואר", None)
    assert take_apart("מה זה מילגם?") == ("מה זה מילגם?", None)
    conv = chat(client, "קוראים לי מקסים")
    assert "מקסים" in conv["messages"][-1]["text"]
    out = chat(client, "שלום, אני רוצה לדעת מה שעות הפתיחה של הספרייה", conv["conversation_id"])
    assert out["messages"][-1]["kind"] == "answer", out
    hi = chat(client, "היי", conv["conversation_id"])
    assert "מקסים" in hi["messages"][-1]["text"]


def test_social_replies_never_state_facts():
    import asyncio

    from app.chat.social import acceptable, social_reply

    assert acceptable("נעים מאוד, מקסים! במה אפשר לעזור?")
    assert not acceptable("המשרד שלנו ברחוב הסיבים 49")  # a number: a fact
    assert not acceptable("כתבו ל-info@x.co.il") and not acceptable("ראו www.x.co.il") and not acceptable("")

    class LLM:
        name = "fake"

        def __init__(self, reply):
            self.reply = reply

        async def complete(self, system, user):
            assert "Never state any fact" in system
            return self.reply

    ok = asyncio.run(social_reply(LLM("נעים להכיר, מקסים! איך אפשר לעזור?"), "intro", "קוראים לי מקסים", "he",
                                  "העוזר", "Milgam", "מקסים", []))
    assert ok == "נעים להכיר, מקסים! איך אפשר לעזור?"
    assert asyncio.run(social_reply(LLM("אנחנו פתוחים 8-17"), "greeting", "היי", "he", "", "X", None, [])) is None


def test_frustration_with_a_sentiment_model(monkeypatch):
    from app.handoff import triggers
    from app.nlp import sentiment

    monkeypatch.setattr(sentiment, "negative_score", lambda text: 0.95)
    assert not triggers.is_frustrated("זה ממש לא מה שרציתי")            # first message: no
    assert triggers.is_frustrated("זה ממש לא מה שרציתי", unanswered=1)  # after an unanswered question: yes
    monkeypatch.setattr(sentiment, "negative_score", lambda text: None)  # no model configured
    assert not triggers.is_frustrated("זה ממש לא מה שרציתי", unanswered=1)


def test_short_contact_lines_are_added_back():
    from app.ingestion.extractor import missing_visible_lines

    html = ('<html><body><nav class="main-menu"><a>ראשי</a></nav><main><div class="contact-box">'
            '<h3>שעות הפעילות:</h3><span>ימים א׳-ה׳ | 08:00-17:00</span><a>קרא עוד</a></div>'
            '<p>טקסט שכבר נקרא על ידי החילוץ הרגיל של העמוד</p></main><footer class="site-footer">כל הזכויות 2026</footer></body></html>')
    lines = missing_visible_lines(html, have="טקסט שכבר נקרא על ידי החילוץ הרגיל של העמוד")
    assert "שעות הפעילות:" in lines and "ימים א׳-ה׳ | 08:00-17:00" in lines
    assert "קרא עוד" not in lines and "ראשי" not in lines and not any("2026" in x for x in lines)


def test_hand_over_after_no_answers_in_a_row_with_a_kind_text(client):
    conv = chat(client, "מה מחיר הכרטיס לירח?")["conversation_id"]
    for q in ("מה מחיר הכרטיס לנוגה?", "מה מחיר הכרטיס למאדים?", "מה מחיר הכרטיס לשבתאי?", "מה מחיר הכרטיס לצדק?"):
        first = chat(client, q, conv)
        second_kinds = [m["kind"] for m in first["messages"]]
        if "handoff" in second_kinds:
            break
    assert "handoff" in second_kinds  # "not found" again and again (a question back does not count): offered once
    texts = " ".join(m.get("text", "") for m in first["messages"])
    assert "בוט AI שעדיין לומד" in texts
    other = chat(client, "מה מחיר הכרטיס לירח?")["conversation_id"]
    chat(client, "מה שעות הפתיחה של הספרייה?", other)          # an answer in between resets the count
    third = chat(client, "מה מחיר הכרטיס למאדים?", other)
    assert "handoff" not in [m["kind"] for m in third["messages"]]


def test_slang_and_human_small_talk(client):
    from app.nlp import smalltalk
    from app.nlp.slang import expand, extra_terms

    assert "כתובת" in expand("איפה אתם יושבים") and "שעות" in extra_terms("עד מתי אתם פתוחים?")
    assert "טלפון" in extra_terms("איך תופסים אתכם") and extra_terms("מה זה מכינה") == ""
    assert smalltalk.classify("אבל מי אתה") == "identity" and smalltalk.classify("אני רוצה לדבר איתך") == "chat"
    assert smalltalk.classify("מה קורה אחי") == "greeting" and smalltalk.classify("תודה אחי") == "thanks"
    probe = client.post("/api/v1/admin/sites/demo-college/probe", headers=ADMIN,
                        json={"question": "עד מתי הספרייה פתוחה?"}).json()
    assert any(w["word"] == "הספרייה" and w["pages"] >= 1 for w in probe["word_hits"])
