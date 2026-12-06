"""Engine and session handling."""
from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db.models import Base

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def _make_engine(url: str) -> Engine:
    connect_args = {}
    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
        # Scans, chats and the dashboard write at the same time: wait for the other writer
        # (up to 30 s) instead of failing at once with "database is locked".
        connect_args["timeout"] = 30
        path = url.split("sqlite:///", 1)[-1]
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, connect_args=connect_args, future=True)
    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _pragmas(dbapi_conn, _):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

    return engine


def _sql_default(col) -> str | None:
    """The column's Python default as an SQL literal (True -> 1, 0, 'text'), or None when it has none."""
    d = col.default
    if d is None or not getattr(d, "is_scalar", False):
        return None
    v = d.arg
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return "'" + v.replace("'", "''") + "'"
    return None


def _add_missing_columns(engine: Engine) -> None:
    """Light migration: create_all() makes new tables but does not change existing ones, so columns
    added in newer versions are added here (a required one with its default for the rows already there).
    Existing data is kept."""
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl = col.type.compile(dialect=engine.dialect)
                if col.nullable:
                    conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {ddl}'))
                    continue
                # A required column (e.g. conversations.internal) needs a value for the rows already there: its
                # default. Without one it cannot be added, and the server would fail on every query that uses it.
                value = _sql_default(col)
                if value is None:
                    raise RuntimeError(f"cannot add the required column {table.name}.{col.name} without a default")
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {ddl} NOT NULL DEFAULT {value}'))


def _drop_broken_characters(engine: Engine) -> None:
    """Text stored by older versions with "\ufffd" (a letter the model emitted broken): shown as a black question
    mark in the middle of a word. Removed once; later text never gets it (see providers.py)."""
    if engine.dialect.name != "sqlite":
        return
    try:
        with engine.begin() as conn:
            for table in ("chunks", "messages"):
                conn.execute(text(f"UPDATE {table} SET text = replace(text, char(65533), '') "
                                  "WHERE instr(text, char(65533)) > 0"))
    except Exception:  # noqa: BLE001  (never block start-up over this)
        logging.getLogger(__name__).warning("could not clean broken characters", exc_info=True)


def seal_plain_ids(engine: Engine) -> int:
    """ID numbers stored by versions before 2026.12.06.13 as plain text (conversations, tickets): encrypted once
    with the server key. Returns how many values were encrypted."""
    import json

    from app.api.mfa import seal
    from app.db.models import SEALED

    done = 0
    try:
        with engine.begin() as conn:
            rows = conn.execute(text("SELECT id, visitor_id_number FROM conversations WHERE visitor_id_number IS NOT NULL "
                                     "AND visitor_id_number != '' AND visitor_id_number NOT LIKE :p"),
                                {"p": SEALED + "%"}).all()
            for row_id, value in rows:
                conn.execute(text("UPDATE conversations SET visitor_id_number = :v WHERE id = :id"),
                             {"v": seal(value), "id": row_id})
                done += 1
            for row_id, raw in conn.execute(text("SELECT id, contact FROM tickets WHERE contact LIKE '%id_number%'")).all():
                try:
                    contact = json.loads(raw) if isinstance(raw, str) else raw
                except ValueError:
                    continue
                value = (contact or {}).get("id_number") if isinstance(contact, dict) else None
                if value and not str(value).startswith(SEALED):
                    contact["id_number"] = seal(str(value))
                    conn.execute(text("UPDATE tickets SET contact = :c WHERE id = :id"),
                                 {"c": json.dumps(contact, ensure_ascii=False), "id": row_id})
                    done += 1
    except Exception:  # noqa: BLE001  (never block start-up over this; tried again on the next start)
        logging.getLogger(__name__).warning("could not encrypt the stored ID numbers", exc_info=True)
        return 0
    if done:
        logging.getLogger(__name__).info("encrypted %d stored ID number(s) with the server key", done)
    return done


def init_db(url: str | None = None) -> Engine:
    global _engine, _SessionLocal
    _engine = _make_engine(url or get_settings().database_url)
    Base.metadata.create_all(_engine)
    _add_missing_columns(_engine)
    _drop_broken_characters(_engine)
    seal_plain_ids(_engine)
    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def get_session() -> Session:
    if _SessionLocal is None:
        init_db()
    assert _SessionLocal is not None
    return _SessionLocal()


@contextmanager
def session_scope() -> Iterator[Session]:
    session = get_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
