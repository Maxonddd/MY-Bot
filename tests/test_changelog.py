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
    assert changelog.core_entries()[0]["version"] == __version__


@pytest.mark.parametrize("which", ["core", "edition"])
def test_changelog_is_valid_and_newest_first(which):
    rows = changelog.core_entries() if which == "core" else changelog.edition_entries()
    versions = [e["version"] for e in rows]
    assert len(set(versions)) == len(versions), "a version appears twice"
    keys = [changelog.version_key(v) for v in versions]
    assert keys == sorted(keys, reverse=True), "entries must be newest first"
    dates = []
    for e in rows:
        pattern = r"\d{4}\.\d{2}\.\d{2}(\.\d+)?" if which == "core" else r"\d{4}\.\d{2}\.\d{2}\.\d+\.\d+"
        assert re.fullmatch(pattern, e["version"]), e["version"]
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


def test_an_edition_file_is_merged_in_version_order(tmp_path, monkeypatch):
    """changelog.product.json (only where an edition exists) adds its entries between the core versions."""
    import json

    core = changelog.core_entries()
    newest = core[0]["version"]
    extra = [{"version": newest + ".2", "date": core[0]["date"], "title": "ב", "audience": ["admin"],
              "items": [{"tag": "new", "text": "שני"}]},
             {"version": newest + ".1", "date": core[0]["date"], "title": "א", "audience": ["admin"],
              "items": [{"tag": "new", "text": "ראשון"}]}]
    path = tmp_path / "changelog.product.json"
    path.write_text(json.dumps(extra, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(changelog, "EDITION_PATH", path)
    merged = [e["version"] for e in changelog.entries()]
    assert merged[:3] == [newest + ".2", newest + ".1", newest]
    assert changelog.latest_version() == newest + ".2"
    assert changelog.edition() == "product"  # the dashboard shows "Product"
    assert len(merged) == len(core) + 2
    # a later core version is newer than the edition's entries built on the one before it
    assert changelog.version_key(newest + ".1") < changelog.version_key(newest[:-1] + str(int(newest[-1]) + 1))
    # agents do not see admin-only edition entries
    assert all(e["version"] not in (newest + ".1", newest + ".2") for e in changelog.for_role("agent"))


def test_without_an_edition_file_only_the_core_is_shown(tmp_path, monkeypatch):
    monkeypatch.setattr(changelog, "EDITION_PATH", tmp_path / "missing.json")
    assert changelog.entries() == changelog.core_entries()
    assert changelog.latest_version() == __version__
    assert changelog.edition() == "core"  # the dashboard shows "ליבה"


def test_a_changed_file_shows_without_a_restart(tmp_path, monkeypatch):
    """Seen after a "git pull": a line removed from "what's new" stayed until the server restarted."""
    import json
    import os

    path = tmp_path / "changelog.json"
    rows = changelog.core_entries()[:1]
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(changelog, "PATH", path)
    assert len(changelog.entries()[0]["items"]) == len(rows[0]["items"])
    shorter = [{**rows[0], "items": rows[0]["items"][:1]}]
    path.write_text(json.dumps(shorter, ensure_ascii=False), encoding="utf-8")
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10 ** 9))
    assert len(changelog.entries()[0]["items"]) == 1
