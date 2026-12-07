"""Ready for git and for a server: .gitignore, the check before `git push`, SITES_DIR, `create-user`, and the share
link offered only where it makes sense."""
import importlib.util
import io
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app import share
from app.config import get_settings

ROOT = Path(__file__).resolve().parent.parent
# Made of parts, so this file itself never looks like it holds a secret (the check reads it too)
FAKE_GOOGLE_KEY = "AI" + "za" + "SyD3x9Kq2mLpQ8vN5tR7wY1zB4cF6hJ0aE2"
FAKE_PRIVATE_KEY = "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nabc"
HAS_GIT = shutil.which("git") is not None


def _check_module():
    spec = importlib.util.spec_from_file_location("check_before_push", ROOT / "tools" / "check_before_push.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------- .gitignore ----------

@pytest.mark.skipif(not HAS_GIT, reason="git is not installed")
def test_gitignore_keeps_secrets_and_customer_bots_out_but_our_scripts_in(tmp_path):
    shutil.copy(ROOT / ".gitignore", tmp_path / ".gitignore")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    ignored = lambda p: subprocess.run(["git", "check-ignore", "-q", p], cwd=tmp_path).returncode == 0
    for path in (".env", ".env.production", "data/chatbot.db", "data/access.key", "data/sites/x.yaml", "logs/server.txt",
                 "config/sites/sce-ac-il.yaml", "tools/cloudflared.exe", "chatbot.db-wal", "evaluation/results/r.json",
                 "compare_results/a.txt", "app/__pycache__/x.pyc", ".venv/bin/python"):
        assert ignored(path), path
    for path in (".env.example", "config/sites/demo-college.yaml", "tools/update.ps1", "tools/reranker.ps1",
                 "tools/ollama-hebrew.ps1", "tools/check_before_push.py", "app/main.py", "README.md"):
        assert not ignored(path), path


# ---------- the check before git push ----------

def test_the_check_finds_private_files_and_secrets(tmp_path):
    mod = _check_module()
    (tmp_path / "config" / "sites").mkdir(parents=True)
    (tmp_path / "tools").mkdir()
    files = {
        ".env": "ADMIN_TOKEN=abc", ".env.example": "ADMIN_TOKEN=change-me\nOPENAI_API_KEY=ollama",
        "config/sites/demo-college.yaml": "id: demo-college", "config/sites/acme.yaml": "id: acme",
        "notes.md": "GEMINI_API_KEY=" + FAKE_GOOGLE_KEY,
        "deploy.md": "ADMIN_TOKEN=Zr8q2LmP0aVx7Qw3Nt5Ke", "readme.md": "OPENAI_API_KEY=המפתח-שקיבלתם\nADMIN_TOKEN=$TOKEN",
        "key.txt": FAKE_PRIVATE_KEY, "tools/cloudflared.exe": "bin", "app.py": "print('ok')",
    }
    for rel, text in files.items():
        (tmp_path / rel).write_text(text, encoding="utf-8")
    found = mod.problems(list(files) + ["data/chatbot.db", "data/access.key"], root=tmp_path)
    flagged = {rel for rel, _ in found}
    assert flagged == {".env", "config/sites/acme.yaml", "notes.md", "deploy.md", "key.txt", "tools/cloudflared.exe",
                       "data/chatbot.db", "data/access.key"}
    # examples, placeholders and the demo bot are fine
    assert not {".env.example", "config/sites/demo-college.yaml", "readme.md", "app.py"} & flagged


@pytest.mark.skipif(not HAS_GIT, reason="git is not installed")
def test_this_project_passes_the_check_as_a_git_repository(tmp_path):
    """The real files, as git would take them (with .gitignore): nothing private, no secret, no false alarm."""
    repo = tmp_path / "repo"
    shutil.copytree(ROOT, repo, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
    (repo / "data").mkdir(exist_ok=True)
    (repo / "data" / "chatbot.db").write_text("x")
    (repo / "config" / "sites" / "customer-bot.yaml").write_text("id: customer-bot")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    out = subprocess.run([sys.executable, "tools/check_before_push.py"], cwd=repo, capture_output=True, text=True)
    assert out.returncode == 0, out.stdout


# ---------- SITES_DIR ----------

def test_bots_created_on_a_server_go_to_sites_dir(tmp_path):
    from app.sites.autoconfig import make_site_config
    from app.sites.registry import SiteRegistry

    reg = SiteRegistry(tmp_path / "data" / "sites")  # SITES_DIR=data/sites
    assert reg.all() == []  # an empty folder (not created yet) is fine
    site, _ = make_site_config("https://www.example.org/", check=False)
    path = reg.add(site)
    assert path.parent == tmp_path / "data" / "sites" and path.exists()
    assert SiteRegistry(tmp_path / "data" / "sites").get(site.id) is not None  # read back after a restart
    assert not (ROOT / "config" / "sites" / f"{site.id}.yaml").exists()  # never into the code's folder
    assert get_settings().sites_dir  # the setting exists (SITES_DIR in .env)


# ---------- create-user ----------

@pytest.fixture
def stdin(monkeypatch):
    def put(text):
        monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    return put


def test_create_the_first_admin_from_the_terminal(ingested, stdin, capsys):
    from sqlalchemy import select

    from app.api import auth
    from app.cli import create_user
    from app.db.models import AuditEvent, User, UserSession
    from app.db.session import get_session

    stdin("Secret1234\n")
    assert create_user("First.Admin", password_stdin=True) == 0
    assert "first.admin" in capsys.readouterr().out
    with get_session() as s:
        u = s.scalars(select(User).where(User.username == "first.admin")).one()
        assert u.role == "admin" and auth.check_password("Secret1234", u.password_hash)
        uid = u.id
        assert s.scalars(select(AuditEvent).where(AuditEvent.actor == "terminal", AuditEvent.target == "first.admin")).first()
    stdin("Secret1234\n")
    assert create_user("first.admin", password_stdin=True) == 1  # exists: --reset is needed
    stdin("short\n")
    assert create_user("other.admin", password_stdin=True) == 1  # the same password rules as the dashboard
    stdin("Secret1234\n")
    assert create_user("bad name!", password_stdin=True) == 2 and create_user("x2", role="owner", password_stdin=True) == 2
    # a way back in: a new password, signed out everywhere, two-step sign-in set up again
    with get_session() as s:
        u = s.get(User, uid)
        u.totp_enabled, u.totp_secret = True, "v1:x"
        s.add(UserSession(token_hash="h" * 64, user_id=uid, expires_at=u.created_at))
        s.commit()
    stdin("NewSecret5678\n")
    assert create_user("first.admin", reset=True, reset_mfa=True, password_stdin=True) == 0
    with get_session() as s:
        u = s.get(User, uid)
        assert auth.check_password("NewSecret5678", u.password_hash) and not u.totp_enabled and u.totp_secret is None
        assert s.get(UserSession, "h" * 64) is None
        s.delete(u)
        s.commit()
    stdin("Secret1234\n")
    assert create_user("nobody", reset=True, password_stdin=True) == 1


# ---------- the share link ----------

def test_the_share_link_is_offered_only_where_it_makes_sense():
    assert share.available("win32", "http://localhost:8080") == (True, "")
    assert share.available("win32", "https://bright-cat.trycloudflare.com")[0]  # its own link
    linux = share.available("linux", "http://localhost:8080")
    assert not linux[0] and "Windows" in linux[1]
    domain = share.available("win32", "https://bot.example.co.il")
    assert not domain[0] and "HTTPS" in domain[1]


def test_the_dashboard_hides_the_switch_and_refuses_it_here(ingested, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.test_bot_features import ADMIN

    monkeypatch.setattr(share, "available", lambda *a, **k: (False, "קישור לשיתוף זמין רק כשהשרת רץ על Windows"))
    with TestClient(app) as c:
        st = c.get("/api/v1/admin/share", headers=ADMIN).json()
        assert st["available"] is False and "Windows" in st["unavailable_reason"]
        r = c.post("/api/v1/admin/share", headers=ADMIN, json={"enabled": True})
        assert r.status_code == 409 and "Windows" in r.json()["detail"]


def test_commit_messages_credit_only_the_projects_authors():
    """The history shows only the project's own authors: no co-author trailers or tool credits in commit messages."""
    from tools import check_before_push as c

    name = "Cl" + "aude"  # built from parts: this file does not carry it either
    bad = [f"Fix\n\nCo-Authored-By: {name} <x@example.com>", "Fix\n\nGenerated with some tool", f"Fix by {name}"]
    for msg in bad:
        assert any(p.search(msg) for p, _ in c.CREDIT_PATTERNS), msg
    for msg in ("Fix the crawler", "Co-authors are listed in the README", "Claudette's café page"):
        assert not any(p.search(msg) for p, _ in c.CREDIT_PATTERNS), msg
    if (c.ROOT / ".git").exists():
        assert c.message_problems(c.git("rev-list", "HEAD")) == []
