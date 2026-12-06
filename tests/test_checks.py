"""Check questions (what worked keeps working) and learning from the answers of agents."""
import asyncio
import shutil
import subprocess

import pytest

from app.chat import live
from app.db.models import CheckQuestion, Conversation
from app.db.session import get_session
from app.quality import checks
from tests.test_new_features import ADMIN, KEY, ORIGIN, chat, client  # noqa: F401


def test_grade_rules():
    class E:
        def embed_documents(self, texts):
            import numpy as np
            return [np.array([1.0, 0.0]), np.array([1.0, 0.0])]

    assert checks.grade("פתוח עד 20:00", "", "abstain", E()) == "broken"
    assert checks.grade("פתוח עד 20:00", "הספרייה פתוחה עד 18:00", "answer", E()) == "changed"  # a number changed
    assert checks.grade("פתוח עד 20:00", "הספרייה פתוחה עד 20:00", "answer", E()) == "ok"


def test_liked_answer_becomes_a_check_and_runs(client, site, ingested):
    out = chat(client, "מה שעות הפתיחה של הספרייה?")
    final = out["messages"][-1]
    assert final["kind"] == "answer"
    client.post("/api/v1/feedback/message", headers=ORIGIN, json={
        "site_key": KEY, "conversation_id": out["conversation_id"], "message_id": final["message_id"], "helpful": True})
    c = client.get("/api/v1/admin/sites/demo-college/checks", headers=ADMIN).json()
    q = [x for x in c["questions"] if "הספרייה" in x["question"]]
    assert q and q[0]["origin"] == "like" and q[0]["good_answer"]
    client.post("/api/v1/admin/sites/demo-college/checks", headers=ADMIN,
                json={"question": "כמה עולה כרטיס טיסה לאילת?", "good_answer": ""})

    with get_session() as s:
        before = s.query(Conversation).count()
    res = asyncio.run(checks.run("demo-college", "manual"))
    assert res["total"] >= 2 and res["ok"] >= 1 and res["broken"] >= 1  # the flight question is not on the site
    with get_session() as s:
        assert s.query(Conversation).count() == before  # the checks leave no conversations behind
        flight = s.query(CheckQuestion).filter(CheckQuestion.question.like("%טיסה%")).one()
        assert flight.last_result == "broken"
        s.delete(flight)
        s.commit()
    c = client.get("/api/v1/admin/sites/demo-college/checks", headers=ADMIN).json()
    assert c["runs"][0]["total"] == res["total"]


def test_agent_answer_can_be_taught_to_the_bot(client):
    live.reset_agents()
    client.post("/api/v1/admin/agents/heartbeat", headers=ADMIN, json={"name": "רוני", "available": True})
    conv = chat(client, "אני רוצה לדבר עם נציג")["conversation_id"]
    client.post("/api/v1/live/request", headers=ORIGIN, json={"site_key": KEY, "conversation_id": conv})
    client.post(f"/api/v1/admin/live/{conv}/join", headers=ADMIN, json={"name": "רוני"})
    chat(client, "האם מותר להכניס כלב לקמפוס?", conv)
    client.post(f"/api/v1/admin/live/{conv}/send", headers=ADMIN, json={"name": "רוני", "text": "מה השאלה?"})
    client.post(f"/api/v1/admin/live/{conv}/send", headers=ADMIN,
                json={"name": "רוני", "text": "כלבי נחייה מותרים בכל הקמפוס, כלבים אחרים רק ברצועה ובשטחים הפתוחים."})
    rows = client.get("/api/v1/admin/sites/demo-college/agent-answers", headers=ADMIN).json()
    mine = [r for r in rows if r["conversation_id"] == conv]
    assert mine and mine[0]["question"] == "האם מותר להכניס כלב לקמפוס?" and "ברצועה" in mine[0]["answer"]
    client.post(f"/api/v1/admin/live/{conv}/close", headers=ADMIN, json={"name": "רוני"})
    live.reset_agents()


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_dashboard_and_widget_scripts_parse(tmp_path):
    """A syntax error in the dashboard script makes the whole dashboard blank: never ship one."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    html = (root / "admin" / "index.html").read_text(encoding="utf-8")
    js = "\n;\n".join(re.findall(r"<script>([\s\S]*?)</script>", html))
    (tmp_path / "dash.js").write_text(js, encoding="utf-8")
    for f in (tmp_path / "dash.js", root / "widget" / "chat-widget.js"):
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[:500]


def test_rude_welcome_text_is_refused(client):
    s = client.get("/api/v1/admin/sites/demo-college/settings", headers=ADMIN).json()["settings"]
    s["persona"]["welcome"] = "שלום! אני הבן זונה שצריך לעזור לך"
    r = client.put("/api/v1/admin/sites/demo-college/settings", headers=ADMIN, json=s)
    assert r.status_code == 422 and "הודעת הפתיחה" in r.json()["detail"]
