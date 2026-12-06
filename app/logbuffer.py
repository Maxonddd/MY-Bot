"""Keeps the latest server log lines in memory, so the dashboard can show the console
(useful when someone else follows the bot remotely, e.g. through a shared link)."""
from __future__ import annotations

import logging
import threading
from collections import deque

MAX_LINES = 3000
_FORMAT = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")


class RingBufferHandler(logging.Handler):
    def __init__(self, capacity: int = MAX_LINES):
        super().__init__(level=logging.INFO)
        self.lines: deque[dict] = deque(maxlen=capacity)
        self.next_id = 1
        self._lock_lines = threading.Lock()
        self.setFormatter(_FORMAT)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = self.format(record)
        except Exception:  # noqa: BLE001
            return
        if record.name == "uvicorn.access" and "/api/v1/admin/logs" in text:
            return  # the log page's own polling would flood the log
        kind = "http" if record.name in ("uvicorn.access", "httpx", "httpcore") else "app"
        with self._lock_lines:
            self.lines.append({"id": self.next_id, "level": record.levelname, "kind": kind, "text": text})
            self.next_id += 1

    def since(self, after: int, limit: int = 500) -> list[dict]:
        with self._lock_lines:
            rows = [r for r in self.lines if r["id"] > after]
        return rows[-limit:]


buffer = RingBufferHandler()


def install() -> None:
    """Attach to the root logger and to uvicorn's own loggers (which do not propagate)."""
    # "uvicorn.error" propagates to "uvicorn"; "uvicorn" and "uvicorn.access" do not reach the root logger.
    for name in ("", "uvicorn", "uvicorn.access"):
        logger = logging.getLogger(name)
        if buffer not in logger.handlers:
            logger.addHandler(buffer)
