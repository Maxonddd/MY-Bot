"""Access control for the API.

Public (widget) endpoints: the site's public key must be valid and the request's Origin must be
one of the site's `allowed_origins` (empty list = any origin, for local development only).
Admin endpoints: `Authorization: Bearer <ADMIN_TOKEN>`.
A small in-memory rate limiter protects the chat endpoint from abuse.
"""
from __future__ import annotations

import hmac
import time
from collections import defaultdict, deque
from urllib.parse import urlparse

from fastapi import Depends, Header, HTTPException, Request, status

from app.config import get_settings
from app.sites.registry import get_registry
from app.sites.schemas import SiteConfig


def require_admin(authorization: str = Header(default="")) -> None:
    token = authorization.removeprefix("Bearer ").strip()
    expected = get_settings().admin_token
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid admin token")


def _same_origin(request: Request, origin: str) -> bool:
    """Pages served by this server itself (demo, "try the bot") are always allowed, whatever address
    the server is reached by: localhost, a LAN address or a shared tunnel link."""
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip().lower()
    return bool(host) and urlparse(origin).netloc.lower() == host


def resolve_site(site_key: str, request: Request) -> SiteConfig:
    site = get_registry().by_public_key(site_key)
    if site is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown site key")
    origin = request.headers.get("origin")
    if (site.allowed_origins and origin and not _same_origin(request, origin)
            and origin.rstrip("/") not in {o.rstrip("/") for o in site.allowed_origins}):
        from app.api.limits import event

        # Another website tried to use this bot's key: written to the log and to "אבטחה" (once in 10 minutes)
        event("origin_not_allowed", client_ip(request), site.id, origin[:120])
        raise HTTPException(status.HTTP_403_FORBIDDEN, "origin not allowed for this site")
    return site


class RateLimiter:
    def __init__(self):
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, window: float = 60.0) -> None:
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many requests, please slow down")
        q.append(now)


limiter = RateLimiter()


def client_ip(request: Request) -> str:
    client = request.client.host if request.client else "unknown"
    # Behind a tunnel/proxy on this machine every request comes from localhost: use the real visitor IP.
    if client in ("127.0.0.1", "::1"):
        forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return client


def rate_limit(request: Request) -> None:
    client = client_ip(request)
    limiter.check(client, get_settings().rate_limit_per_minute)


def _require_user(request: Request, authorization: str = Header(default="")):
    from app.api.auth import require_user

    return require_user(request, authorization)


AdminDep = Depends(_require_user)  # a dashboard user (or ADMIN_TOKEN), with role permissions
RateLimitDep = Depends(rate_limit)
