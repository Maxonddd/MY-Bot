"""\"What's new\": the changelog file is valid, matches the app's version, and each user sees it once per version."""
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import __version__, changelog
from app.main import app
from tests.test_bot_features import ADMIN


def test_every_new_version_has_an_entry():
    """Raising app.__version__ without an entry in app/changelog.json (or the other way round) fails here."""
    assert changelog.entries()[0]["version"] == __version__


def test_changelog_is_valid_and_newest_first():
    rows = changelog.entries()
    versions = [e["version"] for e in rows]
    assert len(set(versions)) == len(versions), "a version appears twice"
    keys = [changelog.version_key(v) for v in versions]
    assert keys == sorted(keys, reverse=True), "entries must be newest first"
    dates = []
    for e in rows:
        assert re.fullmatch(r"\d{4}\.\d{2}\.\d{2}(\.\d+)?", e["version"]), e["version"]
        d = date.fromisoformat(e["date"])
        assert e["version"].startswith(d.strftime("%Y.%m.%d")), (e["version"], e["date"])
        dates.append(d)
        assert e["title"].strip() and e["items"], e["version"]
        assert set(e["audience"]) <= set(changelog.ROLES) and e["audience"]
        for item in e["items"]:
            assert item["tag"] in changelog.TAGS and item["text"].strip()
            assert set(item.get("audience", e["audience"])) <= set(e["audience"]), (e["version"], item["text"][:30])
            assert "–" not in item["text"] and "—" not in item["text"]  # plain "-" only
    assert dates == sorted(dates, reverse=True)


def test_entries_follow_the_role():
    agent, admin = changelog.for_role("agent"), changelog.for_role("admin")
    agent_versions = {e["version"] for e in agent}
    assert "2026.12.05.7" not in agent_versions  # the crawler: managers and admins only
    assert len(admin) == len(changelog.entries())
    # an item meant for managers only is left out of the agent's copy of the same entry
    live_agent = next(e for e in agent if e["version"] == "2026.12.06.2")
    live_admin = next(e for e in admin if e["version"] == "2026.12.06.2")
    assert len(live_agent["items"]) == len(live_admin["items"]) - 1


def test_the_pop_up_shows_only_what_is_new():
    rows = changelog.for_role("admin")
    assert changelog.newer_than(rows, None) == rows[:1]  # never seen: the newest only, not the whole history
    assert changelog.newer_than(rows, __version__) == []
    older = changelog.newer_than(rows, "2026.12.05")
    assert [e["version"] for e in older] == [e["version"] for e in rows if changelog.version_key(e["version"]) >
                                             changelog.version_key("2026.12.05")]
    assert changelog.version_key("2026.12.06.10") > changelog.version_key("2026.12.06.9")  # numbers, not text


@pytest.fixture(scope="module")
def client(ingested):
    with TestClient(app) as c:
        yield c


def test_each_account_sees_it_once(client):
    client.post("/api/v1/admin/users", headers=ADMIN, json={
        "username": "wn-agent", "password": "agent1234", "role": "agent", "bots": ["demo-college"]})
    tok = client.post("/api/v1/auth/login", json={"username": "wn-agent", "password": "agent1234"}).json()["token"]
    A = {"Authorization": f"Bearer {tok}"}
    try:
        r = client.get("/api/v1/admin/changelog", headers=A).json()
        assert r["version"] == __version__ and r["account"] is True and r["seen"] is None
        assert r["unseen"] == [r["entries"][0]["version"]]
        assert all(e["version"] != "2026.12.05.7" for e in r["entries"])  # the agent's entries only
        assert client.post("/api/v1/admin/changelog/seen", headers=A, json={"version": __version__}).json()["stored"] == "account"
        r = client.get("/api/v1/admin/changelog", headers=A).json()
        assert r["seen"] == __version__ and r["unseen"] == []
        # an older version sent later (another open tab) never moves it back
        client.post("/api/v1/admin/changelog/seen", headers=A, json={"version": "2026.12.04"})
        assert client.get("/api/v1/admin/changelog", headers=A).json()["seen"] == __version__
    finally:
        for u in client.get("/api/v1/admin/users", headers=ADMIN).json():
            if u["username"] == "wn-agent":
                client.delete(f"/api/v1/admin/users/{u['id']}", headers=ADMIN)


def test_the_token_sign_in_keeps_it_in_the_browser(client):
    r = client.get("/api/v1/admin/changelog", headers=ADMIN).json()
    assert r["account"] is False and r["seen"] is None
    assert client.post("/api/v1/admin/changelog/seen", headers=ADMIN, json={"version": __version__}).json()["stored"] == "browser"
