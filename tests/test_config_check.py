"""Start-up checks for .env mistakes (a missing or duplicated model line)."""
from pathlib import Path

import httpx

from app import config_check
from app.config import get_settings


class _Resp:
    status_code = 200

    def json(self):
        return {"data": [{"id": "bge-m3:latest"}, {"id": "aya-expanse:8b"}]}


def test_duplicate_lines_and_missing_ollama_model(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("OPENAI_EMBEDDING_MODEL=bge-m3\nX=1\nOPENAI_EMBEDDING_MODEL=bge-m3\n", encoding="utf-8")
    s = get_settings()
    monkeypatch.setattr(s, "llm_provider", "openai")
    monkeypatch.setattr(s, "openai_base_url", "http://localhost:11434/v1")
    monkeypatch.setattr(s, "embedding_provider", "openai")
    monkeypatch.setattr(s, "embedding_base_url", "http://localhost:11434/v1")
    monkeypatch.setattr(s, "openai_embedding_model", "bge-m3")
    monkeypatch.setattr(s, "openai_model", "gpt-4o-mini")  # what you get when OPENAI_MODEL is missing
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp())
    problems = config_check.check_env(env)
    assert any("appears 2 times" in p for p in problems)
    assert any("OPENAI_MODEL=gpt-4o-mini is not installed" in p for p in problems)
    assert not any("OPENAI_EMBEDDING_MODEL=bge-m3 is not installed" in p for p in problems)
    monkeypatch.setattr(s, "openai_model", "aya-expanse:8b")
    env.write_text("OPENAI_MODEL=aya-expanse:8b\n", encoding="utf-8")
    assert config_check.check_env(env) == [] and config_check.LAST == []


def test_small_context_window_is_reported(monkeypatch, tmp_path):
    class Show:
        status_code = 200

        def __init__(self, params):
            self.params = params

        def json(self):
            return {"parameters": self.params}

    s = get_settings()
    monkeypatch.setattr(s, "llm_provider", "openai")
    monkeypatch.setattr(s, "openai_base_url", "http://localhost:11434/v1")
    monkeypatch.setattr(s, "embedding_provider", "openai")
    monkeypatch.setattr(s, "embedding_base_url", "http://localhost:11434/v1")
    monkeypatch.setattr(s, "openai_embedding_model", "bge-m3")
    monkeypatch.setattr(s, "openai_model", "aya-expanse:8b")
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp())
    monkeypatch.setattr(httpx, "post", lambda *a, **k: Show("temperature 0.3"))  # no num_ctx: default
    env = tmp_path / ".env"
    env.write_text("OPENAI_MODEL=aya-expanse:8b\n", encoding="utf-8")
    assert any("ollama-hebrew.ps1" in p for p in config_check.check_env(env))
    monkeypatch.setattr(httpx, "post", lambda *a, **k: Show("num_ctx 8192\ntemperature 0.2"))
    assert config_check.check_env(env) == []
