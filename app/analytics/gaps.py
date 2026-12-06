"""Knowledge gaps: what visitors asked that the bot could not answer, grouped by topic.

Each unanswered question (the bot abstained) is embedded and grouped with similar questions
(greedy clustering on cosine similarity), so the dashboard shows "the topics most missing from
the site" with how often they were asked. Answers that visitors marked 👎 are listed as well.
"""
from __future__ import annotations

import re

from datetime import datetime, timedelta, timezone

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.models import Conversation
from app.knowledge.embeddings import Embedder, get_embedder, to_unit_relevance

MAX_QUESTIONS = 400
SAME_TOPIC = 0.9  # similarity (0..1, after the embedder's rescaling) to join a group: close paraphrases only


def _unanswered_and_disliked(session: Session, site_id: str, days: int) -> tuple[list[dict], list[dict]]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    convs = session.scalars(
        select(Conversation).where(Conversation.site_id == site_id, Conversation.started_at >= since,
                                   Conversation.internal.isnot(True))
        .options(selectinload(Conversation.messages)).order_by(Conversation.started_at.desc())
    ).all()
    unanswered, disliked = [], []
    for c in convs:
        last_user = None
        for m in c.messages:
            if m.role == "user":
                last_user = m
            elif m.role == "assistant" and last_user is not None:
                if m.kind in ("abstain", "clarify_topic"):
                    unanswered.append({"question": last_user.text, "asked_at": last_user.created_at})
                elif m.kind == "answer" and m.rating is not None and m.rating < 0:
                    disliked.append({"question": last_user.text, "answer": m.text, "reason": m.rating_reason or "",
                                     "sources": m.sources or [], "asked_at": last_user.created_at.isoformat()})
                if m.kind in ("abstain", "clarify_topic", "answer"):
                    last_user = None
    return unanswered[:MAX_QUESTIONS], disliked[:100]


def cluster(questions: list[str], embedder: Embedder) -> list[list[int]]:
    if not questions:
        return []
    vecs = embedder.embed_documents(questions)
    groups: list[list[int]] = []
    centroids: list[np.ndarray] = []
    for i, v in enumerate(vecs):
        best, best_sim = -1, 0.0
        for g, cvec in enumerate(centroids):
            sim = float(to_unit_relevance(float(v @ cvec), embedder))
            if sim > best_sim:
                best, best_sim = g, sim
        if best >= 0 and best_sim >= SAME_TOPIC:
            groups[best].append(i)
            c = np.mean(vecs[groups[best]], axis=0)
            centroids[best] = c / (np.linalg.norm(c) or 1.0)
        else:
            groups.append([i])
            centroids.append(v)
    return groups


def knowledge_gaps(session: Session, site_id: str, days: int = 30, embedder: Embedder | None = None) -> dict:
    embedder = embedder or get_embedder()
    unanswered, disliked = _unanswered_and_disliked(session, site_id, days)
    texts = [u["question"] for u in unanswered]
    topics = []
    for idx in cluster(texts, embedder):
        # Representative: the most common wording, else the shortest one.
        wordings = [texts[i] for i in idx]
        rep = max(set(wordings), key=lambda w: (wordings.count(w), -len(w)))
        examples = list(dict.fromkeys(wordings))[:5]
        last = max(unanswered[i]["asked_at"] for i in idx)
        topics.append({"question": rep, "count": len(idx), "examples": examples, "last_asked": last.isoformat()})
    topics.sort(key=lambda t: (t["count"], t["last_asked"]), reverse=True)
    return {"site_id": site_id, "period_days": days, "unanswered_total": len(unanswered),
            "topics": topics[:50], "disliked_answers": disliked}


def agent_answers(session: Session, site_id: str, days: int = 60, limit: int = 50) -> list[dict]:
    """Questions a person answered in live chat: each one is a ready answer the bot can learn
    (one click in the dashboard turns it into a hand-written answer)."""
    from app.knowledge.faq import list_faq

    known = {" ".join((f.get("question") or "").split()) for f in list_faq(session, site_id)}
    since = datetime.now(timezone.utc) - timedelta(days=days)
    convs = session.scalars(
        select(Conversation).where(Conversation.site_id == site_id, Conversation.started_at >= since,
                                   Conversation.internal.isnot(True))
        .options(selectinload(Conversation.messages)).order_by(Conversation.started_at.desc())
    ).all()
    from app.handoff.triggers import is_explicit_request

    def real_question(t: str) -> bool:
        return len(t.split()) >= 3 and not is_explicit_request(t) and not re.search(r"@|\d{7,}", t)

    out = []
    for c in convs:
        best = None
        question = None
        for m in c.messages:
            if m.role == "user" and real_question(m.text):
                question = m.text
            elif m.role == "agent" and question and len(m.text) >= 25 and "?" not in m.text[-3:]:
                if best is None or len(m.text) > len(best[1]):
                    best = (question, m.text)  # the agent's real answer (not "how can I help?")
        if best is None:
            continue
        q = " ".join(best[0].split())
        if q in known:
            continue
        out.append({"question": q, "answer": best[1], "agent": c.live_agent or "", "conversation_id": c.id,
                    "asked_at": c.started_at.isoformat() if c.started_at else ""})
        if len(out) >= limit:
            break
    return out
