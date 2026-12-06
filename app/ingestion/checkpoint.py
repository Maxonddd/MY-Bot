"""Where a scan stopped, so it can continue from the same place.

After every page the scan saves its place (the pages still waiting, the pages already read) in a small
file next to the database. A scan that is paused from the dashboard, cut by an update/restart, or stopped
by an error continues from there: pages already read are not read again, and the scan goes on to the
pages it had not reached yet. A scan that finished deletes the file.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from app.config import get_settings


def _dir() -> Path:
    url = get_settings().database_url
    base = Path(url.split("///", 1)[1]).parent if url.startswith("sqlite:///") else Path("data")
    return base / "scan_state"


def _path(site_id: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in site_id)
    return _dir() / f"{safe}.json"


def load(site_id: str) -> dict | None:
    p = _path(site_id)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except (OSError, ValueError):
        return None


def save(site_id: str, state: dict) -> None:
    p = _path(site_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({**state, "saved_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False),
                   encoding="utf-8")
    os.replace(tmp, p)  # never a half-written file, even if the server stops right now


def clear(site_id: str) -> None:
    try:
        _path(site_id).unlink()
    except OSError:
        pass


def mark_paused(site_id: str, paused: bool = True) -> None:
    st = load(site_id)
    if st is not None:
        st["paused"] = paused
        save(site_id, st)


def info(site_id: str) -> dict | None:
    """For the dashboard: a scan that stopped in the middle and can continue."""
    st = load(site_id)
    if not st:
        return None
    crawlers = (st.get("crawlers") or {}).values()
    return {"paused": bool(st.get("paused")), "pages_done": sum(c.get("fetched", 0) for c in crawlers),
            "pages_waiting": sum(len(c.get("queue") or []) for c in (st.get("crawlers") or {}).values()),
            "saved_at": st.get("saved_at")}
