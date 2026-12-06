"""Test setup: isolated database, offline models, and a mock HTTP transport serving the demo site."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="chatbot-test-")
os.environ.update({
    "DATABASE_URL": f"sqlite:///{_tmp}/test.db",
    "PUBLIC_BASE_URL": "http://localhost:8000",
    "SITES_DIR": str(ROOT / "config" / "sites"),
    "ADMIN_TOKEN": "test-admin-token",
    "ADMIN_TOKEN_ANYWHERE": "1",
    "MFA_REQUIRED_ROLES": "",  # tests/test_mfa.py checks the real rule  # TestClient is not "this computer"; tests/test_security.py checks the real rule
    "LLM_PROVIDER": "offline",
    "EMBEDDING_PROVIDER": "hashing",
    "EMAIL_BACKEND": "console",
    "DISABLE_SCHEDULER": "1",
    "CRAWLER_DELAY_SECONDS": "0",
    "RATE_LIMIT_PER_MINUTE": "1000",
    "RATE_LIMIT_PER_HOUR": "100000",
    "RATE_LIMIT_PER_CONVERSATION": "1000",
    "DAILY_MESSAGES_PER_BOT": "0",
    "DISABLE_IDLE_CLOSE": "1",
})

import httpx  # noqa: E402

from app.db.session import get_session, init_db  # noqa: E402
from app.sites.registry import get_registry  # noqa: E402

DEMO = ROOT / "demo" / "site"
HOST = "http://localhost:8000"


def demo_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/robots.txt":
        return httpx.Response(200, text=f"User-agent: *\nDisallow: /demo/site/private/\nSitemap: {HOST}/demo/site/sitemap.xml\n")
    if path.startswith("/demo/site/"):
        f = DEMO / path.removeprefix("/demo/site/")
        if f.is_file():
            ctype = {".pdf": "application/pdf", ".xml": "application/xml", ".css": "text/css"}.get(f.suffix, "text/html; charset=utf-8")
            return httpx.Response(200, content=f.read_bytes(), headers={"content-type": ctype})
    return httpx.Response(404, text="not found")


def mock_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(demo_handler), base_url=HOST)


@pytest.fixture(scope="session")
def site():
    init_db()
    return get_registry().get("demo-college")


@pytest.fixture(scope="session")
def ingested(site):
    import asyncio

    from app.ingestion.pipeline import ingest_site

    session = get_session()
    try:
        run = asyncio.run(ingest_site(session, site, client=mock_client()))
    finally:
        session.close()
    assert run.status == "done", run.error
    return run
