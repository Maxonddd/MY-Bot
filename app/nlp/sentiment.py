"""Optional Hebrew sentiment model (HeBERT, Chriqui & Yahav 2021) for the frustration trigger.

Off unless SENTIMENT_MODEL is set in .env (e.g. SENTIMENT_MODEL=avichr/heBERT_sentiment_analysis) and the
`transformers` and `torch` packages are installed. Without it, the word list in handoff/triggers.py is used.
"""
from __future__ import annotations

import logging
import threading

from app.config import get_settings

log = logging.getLogger(__name__)
_pipe = None
_failed = False
_lock = threading.Lock()


def negative_score(text: str) -> float | None:
    """Probability that the message is negative (0..1), or None when no model is configured."""
    global _pipe, _failed
    name = get_settings().sentiment_model
    if not name or _failed or not text.strip():
        return None
    with _lock:
        if _pipe is None:
            try:
                from transformers import pipeline

                _pipe = pipeline("sentiment-analysis", model=name, tokenizer=name, top_k=None)
                log.info("sentiment model loaded: %s", name)
            except Exception as exc:  # noqa: BLE001
                _failed = True
                log.warning("sentiment model %s not available (%s); using the word list", name, exc)
                return None
    try:
        out = _pipe(text[:512])
        rows = out[0] if out and isinstance(out[0], list) else out
        return max((r["score"] for r in rows if "neg" in r["label"].lower()), default=0.0)
    except Exception as exc:  # noqa: BLE001
        log.info("sentiment model failed on a message: %s", exc)
        return None
