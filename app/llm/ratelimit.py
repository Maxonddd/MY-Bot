"""Shared handling of API rate limits (HTTP 429) for free tiers such as Gemini and Groq.

Short waits ("try again in 12s") are retried automatically. A long wait usually means the
daily quota is used up: then a clear QuotaExhausted error is raised instead of hanging.
"""
from __future__ import annotations

import re

import httpx

RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_WAIT_SECONDS = 90
MAX_ATTEMPTS = 8


class QuotaExhausted(RuntimeError):
    pass


def retry_delay(resp: httpx.Response, attempt: int) -> float:
    """Seconds to wait before retrying, from Retry-After / the error body, else exponential backoff."""
    header = resp.headers.get("retry-after")
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    try:
        body = resp.text
    except Exception:  # noqa: BLE001  (streamed response not read yet)
        body = ""
    m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', body) or \
        re.search(r"(?:try again|retry) in (\d+(?:\.\d+)?)\s*s", body, re.I)
    if m:
        return float(m.group(1)) + 1
    return min(5 * 2 ** attempt, 60)


def quota_message(service: str, resp: httpx.Response) -> str:
    if resp.status_code == 429:
        return (f"{service} quota exhausted (HTTP 429). On a free tier this usually means the daily "
                f"limit was reached; it resets once a day. Details: {resp.text[:300]}")
    return (f"{service} is temporarily unavailable (HTTP {resp.status_code}): the provider is overloaded. "
            f"This is on the provider's side and usually passes within minutes. Details: {resp.text[:300]}")
