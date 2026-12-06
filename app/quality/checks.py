"""Check questions: what the bot already answers well keeps being answered well.

Every answer that gets a 👍 (from a visitor or in the dashboard) becomes a check question, together with
the approved answer. After every change that can move answers (a new version, a scan, AI learning) all
the check questions are asked again, in throw-away conversations that are deleted right away (they do not
count in the statistics), and each new answer is compared with the approved one:
  ok      - answered, with the same numbers and about the same meaning
  changed - answered, but different (worth a look: maybe better, maybe worse)
  broken  - no answer any more (or a hand-over): something that worked stopped working
The dashboard shows the score ("47 of 50") and the questions that broke, like a test suite for the bot.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import delete, select

from app.db.models import CheckQuestion, CheckRun, Conversation, Message
from app.db.session import get_session

log = logging.getLogger(__name__)

SIMILAR = 0.72  # meaning of the new answer vs the approved one (embeddings)
MAX_QUESTIONS = 200
STATUS: dict[str, dict] = {}
_lock: asyncio.Lock | None = None
_lock_loop = None


_CITE = re.compile(r"\[\s*\d+(?:\s*[,\-\u2013]\s*\d+)*\s*\]")
_URL = re.compile(r"https?://\S+")
_MARK = re.compile(r"[*_#`>|]+")


def _plain(text: str) -> str:
    """The answer without what does not change its meaning: source marks [1][2], links, bold and list marks."""
    t = _URL.sub(" ", _CITE.sub(" ", text or ""))
    t = _MARK.sub(" ", t)
    t = re.sub(r"(?m)^\s*(?:[-•]|\d{1,2}[.)])\s+", " ", t)  # "1. " / "- " list marks
    return re.sub(r"\s+", " ", t).strip()


def _numbers(text: str) -> set[str]:
    """The facts written as numbers: years, prices, phones, hours, dates. A phone keeps only its digits, so
    "1-800-50-41-42" and "1800504142" match. Single digits (list steps, "2 options") are not facts to keep."""
    out = set()
    for n in re.findall(r"\d[\d,.:/\-]*\d|\d", _plain(text)):
        digits = re.sub(r"\D", "", n)
        if len(digits) >= 7:
            out.add(digits)
        elif len(digits) >= 2:
            out.add(n.replace(",", "").strip(".-"))
    return out


_YES = re.compile(r"^(?:כן|נכון|בהחלט|yes|yeah|sure)\b", re.I)
_NO = re.compile(r"^(?:לא|אין|ממש לא|no|not)\b", re.I)


def _polarity(text: str) -> str:
    t = _plain(text)
    return "yes" if _YES.match(t) else "no" if _NO.match(t) else ""


def _content_words(text: str) -> set[str]:
    from app.knowledge.enrich import _ASK_WORDS
    from app.nlp.text import tokenize

    return {w for w in tokenize(_plain(text), expand=False) if len(w) > 1 and w not in _ASK_WORDS}


def grade(good: str, new: str, kind: str, embedder) -> str:
    """ok when the new answer says the same as the approved one: the same facts (numbers, names), the same
    yes or no, about the same meaning. The wording, the order, the source marks [1][2] and the formatting may
    differ ("יצחק רבין [1]" and "יו"ר הדירקטוריון הוא יצחק רבין [2]" are the same answer)."""
    if kind != "answer" or not (new or "").strip():
        return "broken"
    if not good:
        return "ok"
    if not _numbers(good) <= _numbers(new):
        return "changed"  # a number of the approved answer is missing (a price, a year, a phone)
    pg, pn = _polarity(good), _polarity(new)
    if pg and pn and pg != pn:
        return "changed"  # "yes" became "no" (or the other way round)
    g_words, n_words = _content_words(good), _content_words(new)
    # A short approved answer is a fact ("יצחק רבין", "ביולי 2009"): the new answer must contain it.
    if g_words and len(g_words) <= 12:
        if _numbers(good):  # "ביולי 2009" / "הוקמה בשנת 2009": the number is the fact, and it is there
            return "ok"
        return "ok" if len(g_words & n_words) / len(g_words) >= 0.5 else "changed"
    try:
        a, b = embedder.embed_documents([_plain(good), _plain(new)])
        sim = float(np.dot(a, b) / ((np.linalg.norm(a) * np.linalg.norm(b)) or 1.0))
    except Exception:  # noqa: BLE001
        sim = None
    if sim is not None and sim >= SIMILAR:
        return "ok"
    # the meaning check missed it, but most of the approved answer's words are there
    return "ok" if g_words and len(g_words & n_words) / len(g_words) >= 0.5 else "changed"


def add(session, site_id: str, question: str, good_answer: str = "", origin: str = "like") -> CheckQuestion | None:
    q = " ".join((question or "").split())
    if len(q) < 3:
        return None
    existing = session.scalars(select(CheckQuestion).where(CheckQuestion.site_id == site_id,
                                                           CheckQuestion.question == q)).first()
    if existing:
        if good_answer:
            existing.good_answer = good_answer
        return existing
    n = len(session.scalars(select(CheckQuestion.id).where(CheckQuestion.site_id == site_id)).all())
    if n >= MAX_QUESTIONS:
        return None
    cq = CheckQuestion(site_id=site_id, question=q, good_answer=good_answer or "", origin=origin)
    session.add(cq)
    return cq


def add_from_liked(session, message: Message) -> CheckQuestion | None:
    """A 👍 on an answer: the visitor's question before it becomes a check question."""
    if message.kind != "answer":
        return None
    conv = message.conversation
    question = None
    for m in conv.messages:
        if m.id == message.id:
            break
        if m.role == "user":
            question = m.search_query or m.text  # a follow-up is kept as the full question it meant
    return add(session, conv.site_id, question or "", message.text, "like") if question else None


async def _ask(site, question: str, embedder) -> tuple[str, str]:
    """The bot's answer now, in a conversation that is deleted afterwards."""
    from app.chat.service import ChatService

    with get_session() as s:
        svc = ChatService(s, site, embedder=embedder, internal=True)
        final, conv_id = None, None
        async for ev in svc.handle(question):
            if ev.get("type") == "meta":
                conv_id = ev.get("conversation_id")
            if ev.get("type") == "final":
                final = ev
        if conv_id:
            s.execute(delete(Message).where(Message.conversation_id == conv_id))
            s.execute(delete(Conversation).where(Conversation.id == conv_id))
            s.commit()
    return (final or {}).get("kind", ""), (final or {}).get("text", "")


async def run(site_id: str, reason: str = "manual") -> dict | None:
    """Asks all the check questions of the bot again. One run at a time (the model is shared)."""
    global _lock, _lock_loop
    from app.knowledge.embeddings import get_embedder
    from app.restart import STARTED_WITH
    from app.sites.registry import get_registry

    site = get_registry().get(site_id)
    if site is None:
        return None
    loop = asyncio.get_running_loop()
    if _lock is None or _lock_loop is not loop:
        _lock, _lock_loop = asyncio.Lock(), loop
    with get_session() as s:
        qs = [(q.id, q.question, q.good_answer) for q in
              s.scalars(select(CheckQuestion).where(CheckQuestion.site_id == site_id).order_by(CheckQuestion.created_at))]
    if not qs:
        return None
    st = STATUS[site_id] = {"state": "running", "done": 0, "total": len(qs), "reason": reason}
    embedder = get_embedder()
    async with _lock:
        results = []
        from app import activity

        for qid, question, good in qs:
            await activity.wait_for_visitors(st)  # a visitor's question first: they share the machine
            try:
                kind, text = await _ask(site, question, embedder)
                result = grade(good, text, kind, embedder)
            except Exception as exc:  # noqa: BLE001  (one question never stops the run)
                log.warning("check question failed: %s", exc)
                kind, text, result = "error", "", "broken"
            results.append({"id": qid, "question": question, "result": result, "answer": text[:1500],
                            "good_answer": (good or "")[:1500]})
            with get_session() as s:
                cq = s.get(CheckQuestion, qid)
                if cq is not None:
                    cq.last_result, cq.last_answer = result, text
                    cq.last_run_at = datetime.now(timezone.utc)
                    s.commit()
            st["done"] += 1
        counts = {k: sum(1 for r in results if r["result"] == k) for k in ("ok", "changed", "broken")}
        with get_session() as s:
            r = CheckRun(site_id=site_id, reason=reason, version=STARTED_WITH[:12], total=len(results),
                         details=[x for x in results if x["result"] != "ok"], **counts)
            s.add(r)
            s.commit()
    st.update(state="done", **counts)
    log.info("check questions of %s (%s): %d ok, %d changed, %d broken of %d", site_id, reason,
             counts["ok"], counts["changed"], counts["broken"], len(results))
    return {"total": len(results), **counts}


def start(site_id: str, reason: str = "manual") -> bool:
    """Runs in the background. Returns False when there is nothing to check or a run is already on."""
    if STATUS.get(site_id, {}).get("state") == "running":
        return False
    with get_session() as s:
        if not s.scalars(select(CheckQuestion.id).where(CheckQuestion.site_id == site_id).limit(1)).first():
            return False
    STATUS[site_id] = {"state": "running", "done": 0, "total": 0, "reason": reason}

    async def _go():
        try:
            await run(site_id, reason)
        except Exception:  # noqa: BLE001
            log.exception("check run of %s failed", site_id)
            STATUS[site_id] = {"state": "failed"}

    asyncio.get_running_loop().create_task(_go())
    return True


def after_new_version() -> None:
    """At start-up: bots whose last check ran on another version are checked again."""
    from app.restart import STARTED_WITH
    from app.sites.registry import get_registry

    from app.ingestion.scheduler import is_running

    for site in get_registry().all():
        if is_running(site.id):
            continue  # the scan starts the checks when it ends
        with get_session() as s:
            last = s.scalars(select(CheckRun).where(CheckRun.site_id == site.id)
                             .order_by(CheckRun.started_at.desc()).limit(1)).first()
        if last is not None and last.version != STARTED_WITH[:12]:
            start(site.id, "new_version")


def summary(session, site_id: str) -> dict:
    qs = session.scalars(select(CheckQuestion).where(CheckQuestion.site_id == site_id)
                         .order_by(CheckQuestion.created_at.desc())).all()
    runs = session.scalars(select(CheckRun).where(CheckRun.site_id == site_id)
                           .order_by(CheckRun.started_at.desc()).limit(10)).all()
    return {
        "status": STATUS.get(site_id, {"state": "idle"}),
        "questions": [{"id": q.id, "question": q.question, "good_answer": q.good_answer, "origin": q.origin,
                       "last_result": q.last_result, "last_answer": q.last_answer, "last_run_at": q.last_run_at}
                      for q in qs],
        "runs": [{"started_at": r.started_at, "reason": r.reason, "total": r.total, "ok": r.ok,
                  "changed": r.changed, "broken": r.broken} for r in runs],
    }
