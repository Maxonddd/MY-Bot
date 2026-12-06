"""FastAPI application factory.

Run:  uvicorn app.main:app --reload
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from app import __version__, logbuffer
from app.api.routes_admin import router as admin_router
from app.api.routes_public import router as public_router
from app.config import get_settings
from app.db.session import init_db
from app.ingestion.scheduler import refresh_loop
from app.sites.registry import get_registry

ROOT = Path(__file__).resolve().parent.parent
WIDGET_JS = ROOT / "widget" / "chat-widget.js"
ADMIN_DIR = ROOT / "admin"
DEMO_DIR = ROOT / "demo"

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _close_interrupted_scans() -> list[str]:
    """A scan that was running when the server stopped stays "running" in the database: mark it stopped.
    Returns the sites, so their scans can continue."""
    from sqlalchemy import select, update

    from app.db.models import IngestionRun
    from app.db.session import get_session

    with get_session() as s:
        sites = list(s.scalars(select(IngestionRun.site_id).where(IngestionRun.status == "running")).unique())
        n = s.execute(update(IngestionRun).where(IngestionRun.status == "running")
                      .values(status="stopped", error="הסריקה נקטעה כשהשרת הופעל מחדש, והמשיכה אוטומטית")).rowcount
        s.commit()
    if n:
        logging.getLogger(__name__).info("%d scan(s) were interrupted when the server stopped; they continue now", n)
    return sites


@asynccontextmanager
async def lifespan(app: FastAPI):
    logbuffer.install()
    init_db()
    interrupted = _close_interrupted_scans()
    from app import restart as _restart  # noqa: F401  (remembers the code version this server started with)
    get_registry()
    if os.getenv("DISABLE_SCHEDULER", "").lower() not in ("1", "true", "yes"):  # not in tests
        from app.config_check import check_env

        await asyncio.to_thread(check_env)
    s = get_settings()
    if s.admin_token in ("", "change-me"):
        logging.getLogger(__name__).warning("ADMIN_TOKEN is not set: change it before exposing the server")
    if s.app_env == "production" and s.admin_token in ("", "change-me"):
        raise RuntimeError("Refusing to start in production with the default ADMIN_TOKEN")
    task = None
    if os.getenv("DISABLE_SCHEDULER", "").lower() not in ("1", "true", "yes"):
        task = asyncio.create_task(refresh_loop())
        from app import share

        share.start_if_enabled()
        from app.restart import resume_after_start

        try:
            resume_after_start(interrupted)
        except Exception:  # noqa: BLE001  (never block start-up)
            logging.getLogger(__name__).exception("could not continue the interrupted work")

        async def _checks_later():  # a new version: ask the check questions again (after start-up settles)
            await asyncio.sleep(60)
            from app.quality import checks

            checks.after_new_version()

        asyncio.create_task(_checks_later())
    from app.chat.live import idle_loop

    idle = asyncio.create_task(idle_loop()) if os.getenv("DISABLE_IDLE_CLOSE", "").lower() not in ("1", "true", "yes") else None
    privacy = None
    if os.getenv("DISABLE_SCHEDULER", "").lower() not in ("1", "true", "yes"):
        from app.privacy import privacy_loop

        privacy = asyncio.create_task(privacy_loop())  # old conversations are deleted (each bot's own setting)
    yield
    from app import share

    share.STATE["enabled"] = False  # the server is stopping: close the partner link with it
    share.kill()
    if task:
        task.cancel()
    if idle:
        idle.cancel()
    if privacy:
        privacy.cancel()


UPLOAD_PATH = re.compile(r"^/api/v1/admin/sites/[^/]+/documents$")


class BodyLimit:
    """Request bodies over the limit are refused (413) before anything reads them: MAX_REQUEST_MB for every
    request, MAX_UPLOAD_MB for a file added to a bot's knowledge base."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS", "DELETE"):
            return await self.app(scope, receive, send)
        s = get_settings()
        limit = int((s.max_upload_mb if UPLOAD_PATH.match(scope.get("path", "")) else s.max_request_mb) * 1024 * 1024)
        length = dict(scope.get("headers") or []).get(b"content-length")
        if length is not None:
            try:
                too_big = int(length) > limit
            except ValueError:
                too_big = True
            if too_big:
                return await self._refuse(scope, receive, send, limit)
            return await self.app(scope, receive, send)
        # no length given (sent in pieces): read it here, up to the limit, then hand it on
        chunks, size, more = [], 0, True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > limit:
                return await self._refuse(scope, receive, send, limit)
            chunks.append(chunk)
            more = message.get("more_body", False)
        body, sent = b"".join(chunks), False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)

    @staticmethod
    async def _refuse(scope, receive, send, limit):
        mb = limit / 1024 / 1024
        response = JSONResponse({"detail": f"הבקשה גדולה מדי (עד {mb:g}MB)"}, status_code=413)
        await response(scope, receive, send)


def create_app() -> FastAPI:
    app = FastAPI(title="Smart Website ChatBot", version=__version__, lifespan=lifespan)
    # The widget runs on other sites: CORS is open for its API (access is enforced per site: key + Origin
    # check). The dashboard's API (/api/v1/admin, /api/v1/auth) gets no CORS at all: only pages of this server
    # may call it from a browser.
    class WidgetOnlyCORS(CORSMiddleware):
        async def __call__(self, scope, receive, send):
            path = scope.get("path", "") if scope["type"] == "http" else ""
            if path.startswith(("/api/v1/admin", "/api/v1/auth")):
                return await self.app(scope, receive, send)
            return await super().__call__(scope, receive, send)

    app.add_middleware(BodyLimit)
    app.add_middleware(WidgetOnlyCORS, allow_origins=["*"], allow_methods=["GET", "POST", "PATCH"],
                       allow_headers=["*"])
    from starlette.responses import PlainTextResponse

    from app.api.auth import is_local

    @app.middleware("http")
    async def security_headers(request, call_next):
        path = request.url.path
        # Addresses blocked in the dashboard ("אבטחה"): nothing at all. Never the server's own computer.
        from app.api import limits
        from app.api.security import client_ip

        if not is_local(request):
            ip = client_ip(request)
            if limits.is_blocked(ip):
                limits.event("blocked_ip", ip, "", path[:80])
                return JSONResponse({"detail": "הגישה מהכתובת הזו נחסמה"}, status_code=403)
        # The API's own documentation lists every endpoint: only on the server's computer, never through the
        # share link or the local network.
        if (path in ("/docs", "/redoc", "/openapi.json") or path.startswith("/docs/")) and not (
                is_local(request) or get_settings().admin_token_anywhere):
            return PlainTextResponse("Not Found", status_code=404)
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if path.startswith("/admin"):
            # The dashboard is never shown inside another site's frame (clickjacking), and loads nothing
            # from other sites (except the Rubik font from Google Fonts).
            h["X-Frame-Options"] = "DENY"
            h["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "img-src 'self' data: blob:; connect-src 'self'; frame-src 'self'; "
                "font-src 'self' data: https://fonts.gstatic.com; "
                "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'")
            h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
            h["Cache-Control"] = "no-store"
        elif path.startswith("/api/v1/admin") or path.startswith("/api/v1/auth"):
            h["Cache-Control"] = "no-store"  # users, tickets, conversations: never kept by a browser or proxy
        return response

    from app.api import audit

    app.middleware("http")(audit.middleware)  # the dashboard's sensitive requests, into the audit log

    app.include_router(public_router)
    app.include_router(admin_router)
    from app.api.routes_auth import public as auth_router, users as users_router

    app.include_router(auth_router)
    app.include_router(users_router)

    @app.get("/health")
    def health():
        s = get_settings()
        return {"status": "ok", "version": __version__, "llm": s.llm_provider, "embeddings": s.embedding_provider,
                "sites": len(get_registry().all())}

    @app.get("/widget.js", include_in_schema=False)
    def widget():
        return FileResponse(WIDGET_JS, media_type="application/javascript",
                            headers={"Cache-Control": "no-cache"})  # checked on every load: an update shows at once

    @app.get("/robots.txt", include_in_schema=False)
    def robots():
        base = get_settings().public_base_url.rstrip("/")
        return PlainTextResponse(f"User-agent: *\nDisallow: /api/\nDisallow: /admin/\n"
                                 f"Disallow: /demo/site/private/\nSitemap: {base}/demo/site/sitemap.xml\n")

    @app.get("/demo/site/sitemap.xml", include_in_schema=False)
    def demo_sitemap():
        base = get_settings().public_base_url.rstrip("/") + "/demo/site/"
        site_dir = DEMO_DIR / "site"
        files = sorted(p.relative_to(site_dir).as_posix() for p in site_dir.rglob("*")
                       if p.suffix in (".html", ".pdf") and "private" not in p.parts)
        urls = "".join(f"  <url><loc>{base}{f}</loc></url>\n" for f in files)
        xml = f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{urls}</urlset>\n'
        return Response(xml, media_type="application/xml")

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/demo/")

    @app.get("/admin", include_in_schema=False)
    def admin_redirect():
        return RedirectResponse("/admin/")

    if ADMIN_DIR.exists():
        app.mount("/admin", StaticFiles(directory=ADMIN_DIR, html=True), name="admin")
    if DEMO_DIR.exists():
        app.mount("/demo", StaticFiles(directory=DEMO_DIR, html=True), name="demo")
    return app


app = create_app()
