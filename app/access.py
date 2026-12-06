"""Who may talk to a bot.

  open       anyone (a public website). The default.
  identify   the visitor types an Israeli ID number before the chat opens. It is checked (check digit) and kept
             with the conversation, so a hand-over to a person already has it. This IDENTIFIES the visitor; it
             does not prove who they are (anyone can type a valid number), so it is no protection for
             private information.
  employees  only IDs on the list the organisation uploaded. The list is kept as keyed hashes (HMAC-SHA256
             with a secret of this server), never as numbers. Wrong tries are limited, so the list cannot be
             guessed number by number.
The strong way for an organisation (later): its portal, where the employee is already signed in, passes a
signed identity to the widget.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
from pathlib import Path

from sqlalchemy import delete, func, select

from app.config import get_settings
from app.db.models import AllowedPerson
from app.nlp.pii import valid_israeli_id

log = logging.getLogger(__name__)

MODES = ("open", "identify", "employees")
MAX_FAILS = 5          # wrong IDs ...
FAIL_WINDOW = 600.0    # ... within 10 minutes, from one address to one bot: then a wait
_fails: dict[tuple[str, str], list[float]] = {}
_lock = threading.Lock()
_key: bytes | None = None


def normalize(id_number: str) -> str | None:
    """"012345678", "12345678", "0-1234567-8" -> 9 digits, or None when it is not a valid Israeli ID."""
    digits = re.sub(r"\D", "", id_number or "")
    if not 5 <= len(digits) <= 9:
        return None
    digits = digits.zfill(9)
    return digits if valid_israeli_id(digits) else None


def _secret() -> bytes:
    """A random key made once and kept next to the database (data/access.key)."""
    global _key
    if _key is not None:
        return _key
    url = get_settings().database_url
    base = Path(url.split("///", 1)[1]).parent if url.startswith("sqlite:///") else Path("data")
    path = base / "access.key"
    try:
        if path.exists():
            _key = bytes.fromhex(path.read_text().strip())
        else:
            base.mkdir(parents=True, exist_ok=True)
            _key = secrets.token_bytes(32)
            path.write_text(_key.hex())
    except (OSError, ValueError) as exc:  # never stop the bot over it; the list must then be uploaded again
        log.warning("access key unavailable (%s): using a temporary one", exc)
        _key = secrets.token_bytes(32)
    return _key


def id_hash(site_id: str, id9: str) -> str:
    return hmac.new(_secret(), f"{site_id}:{id9}".encode(), hashlib.sha256).hexdigest()


def set_allowed(session, site_id: str, text: str) -> dict:
    """Replaces the bot's list with the IDs found in the text (a CSV column, one per line, comma separated)."""
    found, bad = set(), 0
    for token in re.findall(r"\d[\d-]{3,11}\d", text or ""):
        id9 = normalize(token)
        if id9:
            found.add(id9)
        else:
            bad += 1
    session.execute(delete(AllowedPerson).where(AllowedPerson.site_id == site_id))
    session.add_all(AllowedPerson(site_id=site_id, id_hash=id_hash(site_id, i)) for i in found)
    session.commit()
    log.info("%s: allowed list replaced: %d IDs (%d not valid, left out)", site_id, len(found), bad)
    return {"count": len(found), "invalid": bad}


def allowed_count(session, site_id: str) -> int:
    return session.scalar(select(func.count(AllowedPerson.id)).where(AllowedPerson.site_id == site_id)) or 0


def clear_allowed(session, site_id: str) -> None:
    session.execute(delete(AllowedPerson).where(AllowedPerson.site_id == site_id))
    session.commit()


def is_allowed(session, site_id: str, id9: str) -> bool:
    return session.scalar(select(AllowedPerson.id).where(AllowedPerson.site_id == site_id,
                                                         AllowedPerson.id_hash == id_hash(site_id, id9))) is not None


def blocked_for(site_id: str, client: str) -> int:
    """Seconds left before this address may try again (0: it may)."""
    now = time.monotonic()
    with _lock:
        tries = [t for t in _fails.get((site_id, client), []) if now - t < FAIL_WINDOW]
        _fails[(site_id, client)] = tries
        return int(FAIL_WINDOW - (now - tries[0])) + 1 if len(tries) >= MAX_FAILS else 0


def failed(site_id: str, client: str) -> None:
    with _lock:
        _fails.setdefault((site_id, client), []).append(time.monotonic())


def needs_identity(mode: str, conv) -> bool:
    return mode in ("identify", "employees") and not (conv is not None and conv.visitor_id_number)
