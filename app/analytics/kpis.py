"""KPIs (spec section 8):

* Deflection rate  - share of conversations resolved by the bot without a human (target 70%).
                     A conversation counts as deflected if the bot answered at least once and no
                     hand-over ticket was opened.
* CSAT             - average rating (1-5) given at the end of a conversation.
* Usage            - conversations per ISO week.
* Repeated questions - share of user messages that repeat an earlier question in the same
                     conversation (a sign that the previous answer was not good enough).
* Helpful answers  - 👍 / 👎 votes on single answers.
* Response time    - median time to search (incl. rewriting follow-ups) and to write the answer.
"""
from __future__ import annotations

from collections import Counter
from statistics import median
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.models import Conversation, Ticket


def compute_kpis(session: Session, site_id: str, days: int = 30) -> dict:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    convs = session.scalars(
        select(Conversation).where(Conversation.site_id == site_id, Conversation.started_at >= since,
                                   Conversation.internal.isnot(True))
        .options(selectinload(Conversation.messages), selectinload(Conversation.tickets))
    ).all()

    engaged = [c for c in convs if any(m.role == "user" for m in c.messages)]
    with_ticket = [c for c in engaged if c.tickets]
    deflected = [c for c in engaged if c.answered > 0 and not c.tickets]
    ratings = [c.csat for c in engaged if c.csat]
    user_msgs = [m for c in engaged for m in c.messages if m.role == "user"]
    answers = [m for c in engaged for m in c.messages if m.role == "assistant" and m.kind == "answer"]
    abstains = [m for c in engaged for m in c.messages if m.role == "assistant" and m.kind in ("abstain", "clarify_topic")]

    weekly: Counter[str] = Counter()
    for c in engaged:
        y, w, _ = c.started_at.isocalendar()
        weekly[f"{y}-W{w:02d}"] += 1

    votes = [m.rating for m in answers if m.rating]
    replies = answers + abstains

    def med(values: list[int]) -> int | None:
        return int(median(values)) if values else None

    retrieval = [m.retrieval_ms for m in replies if m.retrieval_ms is not None]
    generation = [m.generation_ms for m in replies if m.generation_ms is not None]
    totals = [(m.retrieval_ms or 0) + (m.generation_ms or 0) for m in replies if m.retrieval_ms is not None]

    tickets = session.scalars(select(Ticket).where(Ticket.site_id == site_id, Ticket.created_at >= since)).all()

    def pct(a: int, b: int) -> float | None:
        return round(100.0 * a / b, 1) if b else None

    return {
        "site_id": site_id,
        "period_days": days,
        "conversations": len(engaged),
        "deflection_rate": pct(len(deflected), len(engaged)),
        "deflection_target": 70.0,
        "handoff_rate": pct(len(with_ticket), len(engaged)),
        "csat_average": round(sum(ratings) / len(ratings), 2) if ratings else None,
        "csat_responses": len(ratings),
        "answers": len(answers),
        "abstentions": len(abstains),
        "repeated_question_rate": pct(sum(1 for m in user_msgs if m.is_repeat), len(user_msgs)),
        "weekly_conversations": dict(sorted(weekly.items())),
        "tickets_by_reason": dict(Counter(t.reason for t in tickets)),
        "tickets_by_department": dict(Counter(t.department_id for t in tickets)),
        "tickets_open": sum(1 for t in tickets if t.status != "resolved"),
        "votes_up": sum(1 for v in votes if v > 0),
        "votes_down": sum(1 for v in votes if v < 0),
        "helpful_rate": pct(sum(1 for v in votes if v > 0), len(votes)),
        "followups_rewritten": sum(1 for m in user_msgs if m.search_query),
        "median_retrieval_ms": med(retrieval),
        "median_generation_ms": med(generation),
        "median_response_ms": med(totals),
        "slowest_response_ms": max(totals) if totals else None,
    }
