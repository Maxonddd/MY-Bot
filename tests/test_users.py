"""Dashboard users: sign-in, roles and per-bot access."""
import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.test_bot_features import ADMIN


@pytest.fixture(scope="module")
def client(ingested):
    with TestClient(app) as c:
        yield c


def _login(client, username, password):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    return r


def test_users_roles_and_bots(client):
    # the admin (ADMIN_TOKEN) creates a manager limited to the demo bot, and the manager creates an agent
    r = client.post("/api/v1/admin/users", headers=ADMIN, json={
        "username": "dana", "display_name": "דנה", "password": "manager123", "role": "manager", "bots": ["demo-college"]})
    assert r.status_code == 200, r.text
    assert client.post("/api/v1/admin/users", headers=ADMIN, json={
        "username": "x", "password": "short", "role": "agent"}).status_code == 422          # weak password
    assert _login(client, "dana", "wrong-pass1").status_code == 401
    mtok = _login(client, "Dana", "manager123").json()["token"]
    M = {"Authorization": f"Bearer {mtok}"}
    assert client.get("/api/v1/admin/me", headers=M).json()["role"] == "manager"
    assert client.post("/api/v1/admin/users", headers=M, json={
        "username": "boss", "password": "admin12345", "role": "admin"}).status_code == 403  # no admins by managers
    agent = client.post("/api/v1/admin/users", headers=M, json={
        "username": "yossi", "display_name": "יוסי", "password": "agent1234", "role": "agent"}).json()
    assert agent["bots"] == ["demo-college"]  # at most the manager's bots
    assert client.get("/api/v1/admin/logs", headers=M).status_code == 403
    assert client.get("/api/v1/admin/sites/demo-college/settings", headers=M).status_code == 200

    atok = _login(client, "yossi", "agent1234").json()["token"]
    A = {"Authorization": f"Bearer {atok}"}
    assert [s["id"] for s in client.get("/api/v1/admin/sites", headers=A).json()] == ["demo-college"]
    assert client.get("/api/v1/admin/tickets", headers=A).status_code == 200
    assert client.get("/api/v1/admin/live", headers=A).status_code == 200
    assert client.get("/api/v1/admin/sites/demo-college/settings", headers=A).status_code == 403  # not for agents
    assert client.get("/api/v1/admin/users", headers=A).status_code == 403

    # deactivating signs the agent out at once
    client.patch(f"/api/v1/admin/users/{agent['id']}", headers=M, json={"active": False})
    assert client.get("/api/v1/admin/me", headers=A).status_code == 401
    assert _login(client, "yossi", "agent1234").status_code == 401
    # clean up
    for u in client.get("/api/v1/admin/users", headers=ADMIN).json():
        client.delete(f"/api/v1/admin/users/{u['id']}", headers=ADMIN)
    assert client.get("/api/v1/admin/me", headers=M).status_code == 401


def test_passwords_are_hashed():
    from app.api.auth import check_password, hash_password

    h = hash_password("secret123")
    assert h.startswith("pbkdf2$") and "secret123" not in h
    assert check_password("secret123", h) and not check_password("secret124", h)


def test_agent_profile_belongs_to_the_account_and_ratings_are_for_admins(client):
    import base64

    pic = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8" + b"0" * 30).decode()
    u = client.post("/api/v1/admin/users", headers=ADMIN, json={
        "username": "rina", "display_name": "רינה", "password": "agent1234", "role": "agent"}).json()
    A = {"Authorization": "Bearer " + _login(client, "rina", "agent1234").json()["token"]}
    # an agent edits only their own picture and title, and never sees the other agents' ratings
    r = client.put("/api/v1/admin/agents/me", headers=A, json={"name": "רינה", "title": "נציגת גבייה", "avatar": pic})
    assert r.status_code == 200 and r.json()["profile"]["user_id"] == u["id"]
    me = client.get("/api/v1/admin/agents/me", headers=A).json()["profile"]
    assert me["title"] == "נציגת גבייה" and me["avatar"] == pic
    assert client.get("/api/v1/admin/agents", headers=A).status_code == 403
    assert client.put("/api/v1/admin/agents/profile", headers=A, json={"user_id": u["id"], "title": "x"}).status_code == 403
    # a new chat name keeps the same profile (picture included)
    client.put("/api/v1/admin/agents/me", headers=A, json={"name": "רינה לוי"})
    assert client.get("/api/v1/admin/agents/me", headers=A).json()["profile"]["avatar"] == pic
    # a manager does not see them either; the system admin sees and edits everyone
    client.post("/api/v1/admin/users", headers=ADMIN, json={
        "username": "moti", "display_name": "מוטי", "password": "manager123", "role": "manager"})
    M = {"Authorization": "Bearer " + _login(client, "moti", "manager123").json()["token"]}
    assert client.get("/api/v1/admin/agents", headers=M).status_code == 403
    assert client.put("/api/v1/admin/agents/profile", headers=ADMIN, json={"user_id": u["id"], "title": "ראש צוות"}).status_code == 200
    rows = {a["name"]: a for a in client.get("/api/v1/admin/agents", headers=ADMIN).json()["agents"]}
    assert rows["רינה לוי"]["title"] == "ראש צוות" and rows["רינה לוי"]["user"] == "rina"
    # another account cannot take a name that belongs to someone
    client.post("/api/v1/admin/users", headers=ADMIN, json={
        "username": "gil", "display_name": "גיל", "password": "agent1234", "role": "agent"})
    G = {"Authorization": "Bearer " + _login(client, "gil", "agent1234").json()["token"]}
    assert client.put("/api/v1/admin/agents/me", headers=G, json={"name": "רינה לוי"}).status_code == 409
