"""Start-up checks for mistakes in .env that otherwise only show up as "a temporary error" in the chat."""
from __future__ import annotations

import logging
from pathlib import Path

import httpx

from app.config import get_settings

log = logging.getLogger("app.config")
LAST: list[str] = []  # problems found at start-up, shown in the dashboard


def duplicate_keys(path: Path) -> dict[str, list[int]]:
    seen: dict[str, list[int]] = {}
    try:
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return {}
    for i, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        seen.setdefault(line.split("=", 1)[0].strip(), []).append(i)
    return {k: v for k, v in seen.items() if len(v) > 1}


def ollama_context(base_url: str, model: str) -> int | None:
    """The model's context window as Ollama runs it (num_ctx), or None if it cannot be read."""
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        r = httpx.post(root + "/api/show", json={"model": model}, timeout=3)
        if r.status_code != 200:
            return None
        params = r.json().get("parameters") or ""
    except Exception:  # noqa: BLE001
        return None
    for line in params.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "num_ctx":
            try:
                return int(parts[1])
            except ValueError:
                return None
    return 2048  # not set in the model: Ollama's (small) default applies


def check_env(path: Path = Path(".env")) -> list[str]:
    """Returns the problems found (also written to the log as errors)."""
    s = get_settings()
    problems: list[str] = []
    from app.api.auth import admin_token_is_weak

    if admin_token_is_weak(s.admin_token):
        problems.append("ADMIN_TOKEN in .env is weak (change-me, or shorter than 16 characters). It signs in only on "
                        "this computer, but replace it with a long random value and restart the server. PowerShell: "
                        "-join ((48..57)+(65..90)+(97..122) | Get-Random -Count 32 | % {[char]$_})")
    for key, lines in duplicate_keys(path).items():
        problems.append(f".env: {key} appears {len(lines)} times (lines {', '.join(map(str, lines))}); "
                        "only the last one counts. Keep one line.")
    if s.reranker_model:
        try:
            import sentence_transformers  # noqa: F401
        except ImportError:
            problems.append(f"RERANKER_MODEL={s.reranker_model} is set but sentence-transformers is not installed, so the "
                            "re-ranker is off (the bot still answers, without it). Run tools\\reranker.ps1 (or empty RERANKER_MODEL in .env).")
    ollama = "11434" in (s.openai_base_url or "") or "11434" in (s.embedding_base_url or "")
    if ollama:
        base = (s.embedding_base_url or s.openai_base_url).rstrip("/")
        try:
            r = httpx.get(base + "/models", timeout=3)
            names = {m.get("id", "") for m in r.json().get("data", [])} if r.status_code == 200 else set()
        except Exception:  # noqa: BLE001
            names = set()
            problems.append(f"Ollama does not answer at {base}. Start Ollama (or check the address in .env).")
        def installed(model: str) -> bool:
            return model in names or f"{model}:latest" in names or model.removesuffix(":latest") in names
        if names:
            if s.llm_provider == "openai" and "11434" in (s.openai_base_url or "") and not installed(s.openai_model):
                problems.append(f"OPENAI_MODEL={s.openai_model} is not installed in Ollama, so every answer will fail. "
                                f"Installed: {', '.join(sorted(names))}. Fix OPENAI_MODEL in .env "
                                f"(e.g. OPENAI_MODEL=aya-expanse:8b) or run: ollama pull {s.openai_model}")
            if s.embedding_provider == "openai" and "11434" in (s.embedding_base_url or s.openai_base_url or "") \
                    and not installed(s.openai_embedding_model):
                problems.append(f"OPENAI_EMBEDDING_MODEL={s.openai_embedding_model} is not installed in Ollama, so the "
                                f"bot cannot search. Fix it in .env (usually OPENAI_EMBEDDING_MODEL=bge-m3).")
    if ollama and s.llm_provider == "openai" and "11434" in (s.openai_base_url or ""):
        ctx = ollama_context(s.openai_base_url, s.openai_model)
        if ctx is not None and ctx < 8192:
            problems.append(f"The answering model {s.openai_model} reads only {ctx} tokens at a time. With Hebrew, the "
                            "rules and the website passages often do not fit, and Ollama silently drops the "
                            "beginning, so the bot misses answers. Run tools\\ollama-hebrew.ps1 to create "
                            "chatbot-he with a larger window, then restart the bot.")
    for p in problems:
        log.error("SETTINGS PROBLEM: %s", p)
    LAST[:] = problems
    return problems
