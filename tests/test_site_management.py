"""Deleting scans from the dashboard: reset a site (delete scans + scan again) and delete a site."""
import asyncio
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api import routes_admin
from app.db.models import Chunk, IngestionRun, Page
from app.db.session import get_session, init_db
from app.ingestion import scheduler
from app.main import app
from app.sites.autoconfig import make_site_config
from app.sites.registry import SiteRegistry, get_registry, set_registry

ADMIN = {"Authorization": "Bearer test-admin-token"}


def _count(model, site_id):
    with get_session() as s:
        return s.scalar(select(func.count()).select_from(model).where(model.site_id == site_id))


def _fake_scan(site_id):
    with get_session() as s:
        page = Page(site_id=site_id, url="https://www.example.org/a")
        s.add(page)
        s.flush()
        s.add(Chunk(site_id=site_id, page_id=page.id, text="טקסט", url=page.url))
        s.add(IngestionRun(site_id=site_id, status="done"))
        s.commit()


@pytest.fixture()
def temp_site(tmp_path, monkeypatch):
    init_db()
    original = get_registry()
    reg = SiteRegistry(tmp_path)
    site, _ = make_site_config("example.org", name="אתר לבדיקה", site_id="to-delete", check=False)
    path = reg.add(site)
    set_registry(reg)
    started = []

    async def fake_ingestion(site_id, force=False):
        started.append(site_id)

    monkeypatch.setattr(routes_admin, "run_ingestion", fake_ingestion)
    _fake_scan("to-delete")
    with TestClient(app) as client:
        yield client, path, started
    set_registry(original)


def test_reset_deletes_scans_and_scans_again(temp_site):
    client, path, started = temp_site
    assert _count(Page, "to-delete") == 1
    r = client.post("/api/v1/admin/sites/to-delete/reset", headers=ADMIN).json()
    assert r["deleted"] == {"pages": 1, "chunks": 1, "runs": 1}
    assert _count(Page, "to-delete") == 0 and _count(Chunk, "to-delete") == 0 and _count(IngestionRun, "to-delete") == 0
    # the new scan is started in the background: give it a moment to begin
    for _ in range(50):
        if started:
            break
        client.get("/health")
        time.sleep(0.02)
    assert started == ["to-delete"] and path.exists()


def test_delete_site_removes_config_and_scans(temp_site):
    client, path, _ = temp_site
    assert client.delete("/api/v1/admin/sites/to-delete").status_code == 401
    assert client.delete("/api/v1/admin/sites/to-delete", headers=ADMIN).json()["ok"] is True
    assert not path.exists() and _count(Chunk, "to-delete") == 0
    assert "to-delete" not in [s["id"] for s in client.get("/api/v1/admin/sites", headers=ADMIN).json()]
    assert client.delete("/api/v1/admin/sites/to-delete", headers=ADMIN).status_code == 404


def test_stop_running_crawl():
    async def scenario():
        async def endless_crawl():
            scheduler._running["busy"] = asyncio.current_task()
            try:
                await asyncio.sleep(60)
            finally:
                scheduler._running.pop("busy", None)

        task = asyncio.create_task(endless_crawl())
        await asyncio.sleep(0)
        assert scheduler.is_running("busy")
        assert await scheduler.stop_ingestion("busy") is True
        assert task.cancelled() and not scheduler.is_running("busy")
        assert await scheduler.stop_ingestion("busy") is False

    asyncio.run(scenario())
