"""\"What's new\" in the dashboard: the entries in changelog.json, newest first.

Every meaningful improvement gets an entry, in plain words for agents and managers (what changed for them,
not how it was built), and app.__version__ is set to its version. tests/test_changelog.py fails when they
differ, so a new version cannot ship without its entry.

Two files, so two lines of development never edit the same one:
* changelog.json: the core. Its newest version is app.__version__.
* changelog.product.json: optional, only where an edition adds its own improvements on top of the core. Its
  versions are the core version they build on plus one more number ("2026.12.07.14.1"): newer than .14, older
  than the next core version. When the file is missing (the core alone) only the core entries are shown.

An entry: {"version": "2026.12.06.2", "date": "2026-12-06", "title": "...", "audience": ["admin", "manager",
"agent"], "items": [{"tag": "new" | "improved" | "fix", "text": "...", "audience": [...] (optional)}]}
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

PATH = Path(__file__).with_name("changelog.json")
EDITION_PATH = Path(__file__).with_name("changelog.product.json")
ROLES = ("admin", "manager", "agent")
TAGS = ("new", "improved", "fix")


def version_key(version: str | None) -> tuple[int, ...]:
    """'2026.12.06.2' -> (2026, 12, 6, 2). Compares versions by number, never as text."""
    try:
        return tuple(int(p) for p in str(version or "").split("."))
    except ValueError:
        return ()


@lru_cache(maxsize=8)
def _load(path: str, stamp: int) -> list[dict]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _read(path: Path) -> list[dict]:
    """The file's entries, read again whenever the file changes (a "git pull" shows at once, no restart)."""
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return []
    return _load(str(path), stamp)


def core_entries() -> list[dict]:
    return _read(PATH)


def edition_entries() -> list[dict]:
    """The edition's own entries ([] when there is no such file)."""
    return _read(EDITION_PATH)


def entries() -> list[dict]:
    """Both files together, newest first."""
    return sorted(core_entries() + edition_entries(), key=lambda e: version_key(e.get("version")), reverse=True)


def edition() -> str:
    """"product" where the product edition's own changelog file exists, else "core" (the core alone)."""
    return "product" if EDITION_PATH.exists() else "core"


def latest_version() -> str:
    """What the dashboard shows as the version: the newest entry of either file."""
    rows = entries()
    return rows[0]["version"] if rows else ""


def for_role(role: str) -> list[dict]:
    """The entries (and the items in them) meant for this role; entries left with no item are dropped."""
    out = []
    for e in entries():
        if role not in e.get("audience", ROLES):
            continue
        items = [i for i in e["items"] if role in i.get("audience", e.get("audience", ROLES))]
        if items:
            out.append({k: v for k, v in e.items() if k != "items"} | {"items": items})
    return out


def newer_than(rows: list[dict], seen: str | None) -> list[dict]:
    """What to show in the pop-up: the entries after the version the user saw last. Never seen anything (a new
    account, or the first time this feature runs): only the newest entry, not the whole history."""
    if not rows:
        return []
    if not seen or not version_key(seen):
        return rows[:1]
    return [e for e in rows if version_key(e["version"]) > version_key(seen)]
