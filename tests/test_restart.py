import asyncio
import json

from app import restart


def test_fingerprint_changes_when_code_changes(tmp_path, monkeypatch):
    (tmp_path / "app").mkdir()
    f = tmp_path / "app" / "x.py"
    f.write_text("a = 1\n")
    (tmp_path / "requirements.txt").write_text("x\n")
    monkeypatch.setattr(restart, "ROOT", tmp_path)
    before = restart.code_fingerprint()
    f.write_text("a = 22\n")
    assert restart.code_fingerprint() != before


def test_resume_file_restarts_learning(tmp_path, monkeypatch):
    started = []
    from app.knowledge import enrich

    monkeypatch.setattr(restart, "RESUME_FILE", tmp_path / "resume.json")
    monkeypatch.setattr(enrich, "start", lambda site_id: started.append(site_id))
    (tmp_path / "resume.json").write_text(json.dumps({"scans": [], "learning": ["demo-college", "gone-bot"]}))

    async def go():
        restart.resume_after_start([])

    asyncio.run(go())
    assert started == ["demo-college"]  # unknown bots are skipped
    assert not (tmp_path / "resume.json").exists()


def test_restart_needs_admin():
    from app.api.auth import Who, allowed

    manager = Who(id="1", username="m", name="m", role="manager")
    assert not allowed(manager, "POST", "/api/v1/admin/restart")
    assert allowed(manager, "GET", "/api/v1/admin/restart")
