"""Privacy before real customers: ID numbers encrypted in the database, old conversations deleted per bot, and
a bot deleted with everything it has when a customer leaves."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app import privacy
from app.db import session as db
from app.db.models import (AgentRating, AllowedPerson, AuditEvent, CheckQuestion, CheckRun, Chunk, Conversation,
                           IngestionRun, LearningReport, Message, Page, SiteFrame, SiteSettings, Ticket, User)
from app.db.session import get_session
from app.main import app
from app.sites.autoconfig import make_site_config
from app.sites.registry import get_registry
from app.sites.settings import BotSettings, get_bot_settings, save_bot_settings
from tests.test_bot_features import ADMIN

GOOD = "123456782"  # a valid ID number (check digit)
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _raw(sql: str, **kw):
    with db._engine.connect() as c:
        return c.execute(text(sql), kw).scalar()


# ---------- ID numbers are encrypted ----------

def test_id_numbers_are_stored_encrypted_and_read_back_plain():
    with get_session() as s:
        conv = Conversation(site_id="privacy-test", visitor_id_number=GOOD)
        s.add(conv)
        s.flush()
        t = Ticket(site_id="privacy-test", conversation_id=conv.id, contact={"name": "דנה", "id_number": GOOD})
        s.add(t)
        s.commit()
        cid, tid = conv.id, t.id
    stored = _raw("SELECT visitor_id_number FROM conversations WHERE id = :i", i=cid)
    assert stored.startswith("v1:") and GOOD not in stored
    import json

    contact = json.loads(_raw("SELECT contact FROM tickets WHERE id = :i", i=tid))
    assert contact["id_number"].startswith("v1:") and contact["name"] == "דנה"  # only the ID number is encrypted
    with get_session() as s:
        assert s.get(Conversation, cid).visitor_id_number == GOOD
        assert s.get(Ticket, tid).contact == {"name": "דנה", "id_number": GOOD}
        # two encryptions of the same number differ (no way to match people across the table)
        other = Conversation(site_id="privacy-test", visitor_id_number=GOOD)
        s.add(other)
        s.commit()
        assert _raw("SELECT visitor_id_number FROM conversations WHERE id = :i", i=other.id) != stored
        s.execute(text("DELETE FROM tickets WHERE site_id = 'privacy-test'"))
        s.execute(text("DELETE FROM conversations WHERE site_id = 'privacy-test'"))
        s.commit()


def test_numbers_stored_by_older_versions_are_encrypted_at_start():
    with db._engine.begin() as c:
        c.execute(text("INSERT INTO conversations (id, site_id, started_at, language, page_url, handoff_state, "
                       "abstentions, answered, internal, visitor_id_number) VALUES ('oldplain', 'privacy-test', "
                       "'2026-01-01 00:00:00', 'he', '', 'none', 0, 0, 0, :n)"), {"n": GOOD})
        c.execute(text("INSERT INTO tickets (id, site_id, conversation_id, created_at, department_id, reason, contact, "
                       "summary, actions_taken, status, agent_note, notified) VALUES ('oldticket', 'privacy-test', "
                       "'oldplain', '2026-01-01 00:00:00', '', '', :c, '', '', 'open', '', 0)"),
                  {"c": '{"name": "x", "id_number": "%s"}' % GOOD})
    assert db.seal_plain_ids(db._engine) == 2
    assert GOOD not in _raw("SELECT visitor_id_number FROM conversations WHERE id = 'oldplain'")
    assert '"v1:' in _raw("SELECT contact FROM tickets WHERE id = 'oldticket'")
    assert db.seal_plain_ids(db._engine) == 0  # once only
    with get_session() as s:
        assert s.get(Conversation, "oldplain").visitor_id_number == GOOD
        assert s.get(Ticket, "oldticket").contact["id_number"] == GOOD
        s.execute(text("DELETE FROM tickets WHERE site_id = 'privacy-test'"))
        s.execute(text("DELETE FROM conversations WHERE site_id = 'privacy-test'"))
        s.commit()


# ---------- old conversations are deleted ----------

def _conv(s, site, days_ago, *, closed=True, live=None, ticket=None, messages=2):
    when = NOW - timedelta(days=days_ago)
    c = Conversation(site_id=site, started_at=when, last_activity_at=when, live_state=live,
                     closed_at=when if closed else None)
    s.add(c)
    s.flush()
    for i in range(messages):
        s.add(Message(conversation_id=c.id, role="user" if i % 2 == 0 else "assistant", text=f"הודעה {i}",
                      created_at=when))
    if ticket:
        s.add(Ticket(site_id=site, conversation_id=c.id, status=ticket, contact={"name": "א"}))
    s.add(AgentRating(conversation_id=c.id, site_id=site, agent="נציג", rating=5))
    return c.id


@pytest.fixture
def keep_days():
    site = "retention-test"

    def put(days):
        with get_session() as s:
            save_bot_settings(s, site, BotSettings(keep_conversations_days=days))
    yield site, put
    with get_session() as s:
        s.execute(text("DELETE FROM tickets WHERE site_id = :s"), {"s": site})
        s.execute(text("DELETE FROM agent_ratings WHERE site_id = :s"), {"s": site})
        s.execute(text("DELETE FROM messages WHERE conversation_id IN (SELECT id FROM conversations WHERE site_id = :s)"),
                  {"s": site})
        s.execute(text("DELETE FROM conversations WHERE site_id = :s"), {"s": site})
        s.execute(text("DELETE FROM site_settings WHERE site_id = :s"), {"s": site})
        s.commit()
    from app.sites.settings import forget
    forget(site)


def test_the_default_keeps_conversations_half_a_year():
    assert BotSettings().keep_conversations_days == 180
    with pytest.raises(ValueError):
        BotSettings(keep_conversations_days=-1)


def test_old_conversations_go_with_their_messages_tickets_and_stars(keep_days):
    site, put = keep_days
    put(30)
    with get_session() as s:
        old = _conv(s, site, 45, ticket="resolved")
        recent = _conv(s, site, 10)
        open_ticket = _conv(s, site, 90, ticket="open")
        live_now = _conv(s, site, 90, closed=False, live="live")
        never_closed = _conv(s, site, 60, closed=False)  # the visitor left; no one handles it
        s.commit()
    done = privacy.purge_old_conversations(now=NOW)
    assert done[site]["conversations"] == 2 and done[site]["tickets"] == 1 and done[site]["messages"] == 4
    with get_session() as s:
        left = set(s.scalars(select(Conversation.id).where(Conversation.site_id == site)))
        assert left == {recent, open_ticket, live_now}
        assert old not in left and never_closed not in left
        assert not s.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == old))
        assert not s.scalar(select(func.count()).select_from(AgentRating).where(AgentRating.conversation_id == old))
        event = s.scalars(select(AuditEvent).where(AuditEvent.action == "conversations_expired",
                                                   AuditEvent.target == site)).first()
        assert event is not None and "2 שיחות" in event.detail
    # a second run finds nothing more
    assert site not in privacy.purge_old_conversations(now=NOW)


def test_zero_keeps_everything(keep_days):
    site, put = keep_days
    put(0)
    with get_session() as s:
        _conv(s, site, 2000)
        s.commit()
    assert site not in privacy.purge_old_conversations(now=NOW)


def test_the_setting_is_saved_from_the_dashboard(client):
    site = "demo-college"
    r = client.get(f"/api/v1/admin/sites/{site}/settings", headers=ADMIN)
    before = r.json()["settings"]
    assert before["keep_conversations_days"] == 180
    try:
        r = client.put(f"/api/v1/admin/sites/{site}/settings", headers=ADMIN, json={"keep_conversations_days": 30})
        assert r.status_code == 200
        with get_session() as s:
            assert get_bot_settings(s, site).keep_conversations_days == 30
            assert get_bot_settings(s, site).knowledge_mode == before["knowledge_mode"]  # the rest kept
    finally:
        client.put(f"/api/v1/admin/sites/{site}/settings", headers=ADMIN, json=before)


# ---------- a customer leaves ----------

@pytest.fixture
def doomed(tmp_path, monkeypatch):
    """A bot with something in every table, plus a neighbour bot that must stay untouched."""
    reg = get_registry()
    monkeypatch.setattr(reg, "sites_dir", tmp_path)
    site, _ = make_site_config("https://leaving.example/", site_id="leaving-bot", check=False)
    reg.add(site)
    from app.knowledge.report import _testset_path

    reports = [_testset_path("leaving-bot")]
    reports.append(reports[0].with_name("leaving-bot.e2e.json"))
    for p in reports:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{}", encoding="utf-8")
    with get_session() as s:
        for bot in ("leaving-bot", "staying-bot"):
            page = Page(site_id=bot, url=f"https://{bot}.example/", content_type="upload")
            s.add(page)
            s.flush()
            s.add(Chunk(site_id=bot, page_id=page.id, text="קטע", url=page.url))
            c = _conv(s, bot, 1, ticket="open")
            s.get(Conversation, c).visitor_id_number = GOOD
            s.add(Ticket(site_id=bot, conversation_id=c, contact={}))  # a second ticket
            s.add_all([AllowedPerson(site_id=bot, id_hash="h" * 64), CheckQuestion(site_id=bot, question="מה?"),
                       CheckRun(site_id=bot), IngestionRun(site_id=bot), LearningReport(site_id=bot),
                       SiteFrame(site_id=bot, lines=["תפריט"]), SiteSettings(site_id=bot, data={})])
        from app.api.auth import hash_password

        s.add_all([User(username="only-leaving", password_hash=hash_password("x1234567"), role="manager",
                        bots=["leaving-bot"]),
                   User(username="two-bots", password_hash=hash_password("x1234567"), role="agent",
                        bots=["leaving-bot", "staying-bot"])])
        s.commit()
    yield reports
    with get_session() as s:
        for table in ("tickets", "agent_ratings", "chunks", "pages", "allowed_people", "check_questions",
                      "check_runs", "ingestion_runs", "learning_reports", "site_frames", "site_settings"):
            s.execute(text(f"DELETE FROM {table} WHERE site_id = 'staying-bot'"))
        s.execute(text("DELETE FROM messages WHERE conversation_id IN "
                       "(SELECT id FROM conversations WHERE site_id = 'staying-bot')"))
        s.execute(text("DELETE FROM conversations WHERE site_id = 'staying-bot'"))
        s.execute(text("DELETE FROM users WHERE username IN ('only-leaving', 'two-bots')"))
        s.commit()


def test_deleting_a_bot_leaves_nothing_of_it(client, doomed):
    before = privacy.leftovers("staying-bot")
    assert privacy.leftovers("leaving-bot")  # there is something to delete
    r = client.delete("/api/v1/admin/sites/leaving-bot", headers=ADMIN)
    assert r.status_code == 200, r.text
    deleted = r.json()["deleted"]
    assert deleted["conversations"] == 1 and deleted["tickets"] == 2 and deleted["pages"] == 1
    assert deleted["config_file"] and deleted["files"] == 2
    assert privacy.leftovers("leaving-bot") == {}
    assert get_registry().get("leaving-bot") is None
    assert not any(p.exists() for p in doomed)
    # the neighbour is untouched
    assert privacy.leftovers("staying-bot") == before
    with get_session() as s:
        only = s.scalars(select(User).where(User.username == "only-leaving")).one()
        both = s.scalars(select(User).where(User.username == "two-bots")).one()
        # an empty list would mean "every bot": switched off instead
        assert only.active is False and only.bots == []
        assert both.active is True and both.bots == ["staying-bot"]
    assert deleted["users_disabled"] == ["only-leaving"]
    with get_session() as s:
        event = s.scalars(select(AuditEvent).where(AuditEvent.action == "bot_deleted",
                                                   AuditEvent.target == "leaving-bot")).first()
        assert event is not None


def test_only_an_admin_may_delete_a_bot():
    from app.api.auth import Who, allowed

    manager = Who(id="m", username="m", name="m", role="manager", bots=["demo-college"])
    assert not allowed(manager, "DELETE", "/api/v1/admin/sites/demo-college")
    assert allowed(manager, "PUT", "/api/v1/admin/sites/demo-college/settings")
