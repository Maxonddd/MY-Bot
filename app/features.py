"""Switches for behaviours that can be turned off in .env (FEATURE_SMART_UPDATE=0 etc.).

The answering path itself has no switches any more: it is one path (understanding, fused search, the
re-ranker as the judge, the persona prompt, the fact check), measured end to end in the dashboard.
What is left are choices about scanning and learning, where a site may need the other behaviour.
"""
from __future__ import annotations

import os
from contextlib import contextmanager

# name -> (default, Hebrew description for the dashboard)
FEATURES: dict[str, tuple[bool, str]] = {
    "smart_update": (True, "עדכון: עמוד בלי תאריך עדכון נקרא שוב (קודם דולג), ואם לא השתנה לא מעובד שוב"),
    "page_browser": (True, "דפדפן לפי עמוד: עמוד שבהורדה רגילה נראה ריק או חסר נקרא שוב בדפדפן"),
    "page_covers_filter": (False, "סינון שאלות AI שהמילים שלהן לא בעמוד (כבוי: פוגע במילים נרדפות)"),
}
_override: dict[str, bool] = {}


def on(name: str) -> bool:
    if name in _override:
        return _override[name]
    default = FEATURES[name][0]
    env = os.getenv(f"FEATURE_{name.upper()}")
    if env is None or env.strip() == "":
        return default
    return env.strip().lower() not in ("0", "false", "no", "off")


@contextmanager
def override(**switches: bool):
    """Temporarily set switches (tests)."""
    old = dict(_override)
    _override.update(switches)
    try:
        yield
    finally:
        _override.clear()
        _override.update(old)


def state() -> dict[str, bool]:
    return {k: on(k) for k in FEATURES}
