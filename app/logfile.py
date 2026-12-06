"""Everything the server console shows, also saved to a text file: logs/server_<date>_<time>.txt.

A new file for every start of the server (an update or a restart starts a new one), so a problem can be
read later, or sent to someone, even after the console window was closed. Everything is copied: the bot's
log lines, the web requests, printed messages and full error tracebacks. Colour codes are removed, the
file is UTF-8 (Hebrew opens fine in Notepad). The newest KEEP_FILES files are kept, older ones deleted.
"""
from __future__ import annotations

import io
import os
import re
import sys
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = Path(os.getenv("LOG_DIR") or ROOT / "logs")
KEEP_FILES = 30
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_lock = threading.Lock()
current: Path | None = None


class _Tee(io.TextIOBase):
    """Writes to the console as before, and the same text to the log file."""

    def __init__(self, console, file):
        self.console, self.file = console, file

    def write(self, text):
        n = self.console.write(text) if self.console else len(text)
        try:
            with _lock:
                self.file.write(_ANSI.sub("", text))
                if "\n" in text:
                    self.file.flush()
        except Exception:  # noqa: BLE001  (a full disk must never stop the server)
            pass
        return n

    def flush(self):
        try:
            if self.console:
                self.console.flush()
            self.file.flush()
        except Exception:  # noqa: BLE001
            pass

    def isatty(self):
        return bool(self.console and self.console.isatty())

    @property
    def encoding(self):
        return getattr(self.console, "encoding", "utf-8")

    def fileno(self):
        return self.console.fileno()


def start(kind: str = "server") -> Path | None:
    """Call first thing at start-up (before logging is configured), so every line is copied."""
    global current
    if os.getenv("LOG_TO_FILE", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        path = LOG_DIR / f"{kind}_{datetime.now():%Y-%m-%d_%H-%M-%S}.txt"
        f = open(path, "a", encoding="utf-8-sig", buffering=1)  # noqa: SIM115  (open for the whole run)
    except OSError:
        return None
    f.write(f"=== {kind} started {datetime.now():%Y-%m-%d %H:%M:%S} ===\n")
    sys.stdout = _Tee(sys.stdout, f)
    sys.stderr = _Tee(sys.stderr, f)
    current = path
    _cleanup(kind)
    return path


def _cleanup(kind: str) -> None:
    files = sorted(LOG_DIR.glob(f"{kind}_*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[KEEP_FILES:]:
        try:
            old.unlink()
        except OSError:
            pass


def files() -> list[dict]:
    if not LOG_DIR.exists():
        return []
    out = []
    for p in sorted(LOG_DIR.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True):
        st = p.stat()
        out.append({"name": p.name, "size": st.st_size, "modified": datetime.fromtimestamp(st.st_mtime).isoformat(),
                    "current": current is not None and p.name == current.name})
    return out


def path_of(name: str) -> Path | None:
    """A log file by its name, only inside the log folder."""
    if not re.fullmatch(r"[\w\-.]+\.txt", name or ""):
        return None
    p = (LOG_DIR / name).resolve()
    return p if p.parent == LOG_DIR.resolve() and p.exists() else None
