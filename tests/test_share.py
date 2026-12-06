"""The partner link: the server opens it itself, shows it, and never leaves the default password."""
import asyncio
import sys
import time

from app import share
from app.config import get_settings


def test_env_values_are_written_and_read(tmp_path, monkeypatch):
    monkeypatch.setattr(share, "ENV_FILE", tmp_path / ".env")
    (tmp_path / ".env").write_text("ADMIN_TOKEN=change-me\nSHARE_LINK=0\n", encoding="utf-8")
    share.set_env_value("SHARE_LINK", "1")
    share.set_env_value("NEW_KEY", "x")
    assert share.env_value("SHARE_LINK") == "1" and share.env_value("NEW_KEY") == "x"
    assert share.enabled_in_env()


def test_default_password_is_replaced(tmp_path, monkeypatch):
    monkeypatch.setattr(share, "ENV_FILE", tmp_path / ".env")
    s = get_settings()
    monkeypatch.setattr(s, "admin_token", "change-me")
    new = share.ensure_strong_password()
    assert new and len(new) >= 12 and s.admin_token == new and share.env_value("ADMIN_TOKEN") == new
    assert share.ensure_strong_password() is None  # a real password is kept


def test_link_is_found_and_closed(tmp_path, monkeypatch):
    fake = tmp_path / "fake_cloudflared.py"
    fake.write_text("import sys, time\n"
                    "sys.stderr.write('INF |  https://quiet-fox-example.trycloudflare.com  |\\n'); sys.stderr.flush()\n"
                    "sys.stderr.write('INF Registered tunnel connection\\n'); sys.stderr.flush()\n"
                    "time.sleep(60)\n", encoding="utf-8")
    monkeypatch.setattr(share, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(share, "LINK_FILE", tmp_path / "share-link.txt")
    monkeypatch.setattr(share, "ensure_strong_password", lambda: None)
    monkeypatch.setattr(share, "_find_cloudflared", lambda: "fake")
    monkeypatch.setattr(share, "available", lambda *a, **k: (True, ""))  # the tunnel itself is tested here, on any system
    real_popen = share.subprocess.Popen
    monkeypatch.setattr(share.subprocess, "Popen", lambda args, **kw: real_popen([sys.executable, str(fake)], **kw))

    async def go():
        share.start()
        for _ in range(100):
            if share.STATE["state"] == "on":
                break
            await asyncio.sleep(0.05)
        got = share.status()
        await share.stop()
        return got

    got = asyncio.run(go())
    assert got["url"] == "https://quiet-fox-example.trycloudflare.com" and got["state"] == "on"
    time.sleep(0.2)
    assert share._proc.poll() is not None  # cloudflared was stopped
    assert not (tmp_path / "share-link.txt").exists()


def test_cloudflare_service_address_is_never_the_link():
    from app.share import _URL, _explain

    err = 'failed to request quick Tunnel: Post "https://api.trycloudflare.com/tunnel": context deadline exceeded'
    assert _URL.search(err) is None
    ok = "|  https://hugo-utility-across-focal.trycloudflare.com   |"
    assert _URL.search(ok).group(0) == "https://hugo-utility-across-focal.trycloudflare.com"
    assert "Cloudflare לא ענה בזמן" in _explain(err)
