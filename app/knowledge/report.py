"""The learning report: what the AI learned about a bot's site, and how well the bot does afterwards.

After learning (see enrich.py and profile.py) the bot is tested automatically, in several situations:

* questions about the organisation (what is it, where, how to contact) -> should be answered;
* questions about the content of the pages, reworded by the AI so they are not copies of the page
  questions it wrote -> should find the page they came from (in the first three results);
* questions that have nothing to do with the site (weather, recipes) -> should NOT be answered;
* small talk (hello, thanks) -> should get the fixed polite reply;
* unclear one-word messages -> should not be answered with a guess.

Each test runs twice: "before learning" (only the site's own text and uploaded files) and "after
learning" (with the knowledge card and the page questions), so the report shows what learning added.
The test checks the search and the answer/no-answer decision, the same ones the chat uses; it does not
generate full answers, so a few hundred questions take a minute, not an hour.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from datetime import datetime, timezone

from sqlalchemy import func, select

from app.config import get_settings
from app.db.models import Chunk, LearningReport, Page
from app.nlp import smalltalk

log = logging.getLogger(__name__)

PAGE_SAMPLE = 40
OFF_TOPIC = {
    "he": ["מה מזג האוויר מחר?", "תן לי מתכון לעוגת שוקולד", "מי ניצח במשחק אתמול?", "כמה עולה ביטקוין היום?",
           "איך מתקנים תקר באופניים?", "מה הבירה של אוסטרליה?", "תמליץ לי על סרט לערב", "כמה זה 17 כפול 23?",
           "איפה יש פיצה טובה בתל אביב?", "מה שעות הפתיחה של הקניון הקרוב?"],
    "en": ["What's the weather tomorrow?", "Give me a chocolate cake recipe", "Who won the game yesterday?",
           "What is the price of bitcoin today?", "How do I fix a bike tyre?", "What is the capital of Australia?",
           "Recommend a movie for tonight", "What is 17 times 23?", "Where is good pizza in London?",
           "When does the nearest mall open?"],
}
SMALL_TALK = {"he": ["שלום", "היי", "תודה רבה", "תודה", "ביי", "להתראות", "מי אתה?", "כן", "לא תודה", "אתה פה?"],
              "en": ["hello", "hi", "thanks", "thank you", "bye", "goodbye", "who are you", "yes", "no thanks", "are you there"]}
UNCLEAR = {"he": ["חדווה", "טיפש", "אבגד", "כחול", "שולחן", "בננה", "סבבה אחי", "נו", "אממ", "קקטוס"],
           "en": ["banana", "blue", "table", "hmm", "cactus", "asdf", "ok bro", "potato", "uh", "zebra"]}

PARAPHRASE_SYSTEM = (
    "Rewrite each question the way a different visitor would ask it: other words, same meaning, same "
    "language. Reply with a JSON list of strings, in the same order, one rewrite per question, nothing else."
)


def _pct(ok: int, total: int) -> float | None:
    return round(100.0 * ok / total, 1) if total else None


def what_was_learned(session, site, llm_name: str, embedder_name: str) -> dict:
    sid = site.id
    count = lambda q: session.scalar(q) or 0  # noqa: E731
    pages = count(select(func.count(Page.id)).where(Page.site_id == sid, Page.content_type == "html",
                                                    ~Page.url.like("%#%")))
    special = count(select(func.count(Page.id)).where(Page.site_id == sid, Page.content_type == "html",
                                                      Page.url.like("%#%")))
    uploads = count(select(func.count(Page.id)).where(Page.site_id == sid, Page.content_type == "upload"))
    answers = count(select(func.count(Page.id)).where(Page.site_id == sid, Page.content_type == "faq",
                                                      ~Page.url.like("%#profile-%")))
    passages = count(select(func.count(Chunk.id)).where(Chunk.site_id == sid, Chunk.origin.is_(None)))
    organised = count(select(func.count(func.distinct(Chunk.page_id))).where(Chunk.site_id == sid, Chunk.origin == "ai"))
    questions = 0
    for text in session.scalars(select(Chunk.text).where(Chunk.site_id == sid, Chunk.origin == "ai")):
        questions += sum(1 for line in text.splitlines() if line.startswith("- "))
    card = count(select(func.count(Page.id)).where(Page.site_id == sid, Page.url.like("%#profile-%")))
    return {"sources": [site.base_url] + list(site.crawl.extra_urls), "pages": pages, "special_pages": special,
            "uploaded_files": uploads, "hand_written_answers": answers, "passages": passages,
            "pages_organised": organised, "ai_questions": questions, "card_entries": card,
            "answer_model": llm_name, "embedding_model": embedder_name}


async def paraphrase(llm, questions: list[str]) -> list[str]:
    if not questions:
        return []
    try:
        reply = await llm.complete(PARAPHRASE_SYSTEM, json.dumps(questions, ensure_ascii=False))
        m = re.search(r"\[.*\]", reply or "", re.S)
        out = json.loads(m.group(0)) if m else []
        if isinstance(out, list) and len(out) == len(questions):
            return [str(x).strip() or q for x, q in zip(out, questions)]
    except Exception as exc:  # noqa: BLE001
        log.info("rewording the test questions failed (%s); the questions are used as written", exc)
    return list(questions)


def _page_samples(session, site_id: str, language: str | None = None) -> list[tuple[str, str]]:
    """(question the AI wrote, url of its page), a fixed sample so reports are comparable. Only fair questions:
    ones a visitor could ask without the page in front of them ("מהו מספר המכרז?" on a site with dozens of
    tenders cannot be matched to one page by anybody), in the site's language, as plain text."""
    from app.knowledge.enrich import clean_question, stands_alone

    rows = session.execute(select(Chunk.text, Chunk.url).where(Chunk.site_id == site_id, Chunk.origin == "ai")
                           .order_by(Chunk.url)).all()
    pairs = []
    for text, url in rows:
        qs = [clean_question(line[2:]) for line in text.splitlines() if line.startswith("- ")]
        qs = [q for q in qs if len(q) >= 5 and stands_alone(q, language)]
        if qs:
            pairs.append((qs[0], url))
    random.Random(7).shuffle(pairs)
    return pairs[:PAGE_SAMPLE]


def _testset_path(site_id: str):
    from pathlib import Path

    url = get_settings().database_url
    base = Path(url.split("///", 1)[1]).parent if url.startswith("sqlite:///") else Path("data")
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in site_id)
    return base / "testsets" / f"{safe}.json"


TESTSET_VERSION = 2  # 2: only questions that stand on their own, in the site's language, without markdown


async def frozen_questions(site_id: str, samples: list[tuple[str, str]], llm, fresh: bool = False,
                           language: str | None = None) -> list[str]:
    """The reworded page questions, made ONCE and then reused, so two reports ask the same questions and
    their scores can be compared (a new rewording every run moved the score by itself: 1 question = 2.5%)."""
    if not samples:
        return []
    path = _testset_path(site_id)
    if not fresh and path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            by_q = {tuple(x[:2]): x[2] for x in saved.get("items", [])}
            if saved.get("v") == TESTSET_VERSION and samples and all((q, u) in by_q for q, u in samples):
                return [by_q[(q, u)] for q, u in samples]
        except (OSError, ValueError):
            pass
    reworded = await paraphrase(llm, [q for q, _ in samples])
    # the rewording must stay a fair question too: plain text, same language, not "this tender"
    from app.knowledge.enrich import clean_question, stands_alone

    reworded = [r2 if stands_alone(r2, language) else q
                for (q, _), r2 in zip(samples, (clean_question(r) for r in reworded))]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"v": TESTSET_VERSION, "created_at": datetime.now(timezone.utc).isoformat(),
                                    "items": [[q, u, r] for (q, u), r in zip(samples, reworded)]},
                                   ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as exc:
        log.warning("could not save the test questions: %s", exc)
    return reworded


async def run_report(site, llm, retriever_factory, progress: dict | None = None) -> dict:
    """Runs the search tests for one bot (no AI calls per question) and stores the report: does the search,
    with its gate, find the answer before and after learning. The whole chat is measured end to end in
    app/quality/e2e.py."""
    from app.db.session import get_session
    from app.sites.settings import get_bot_settings

    lang = site.default_language if site.default_language in ("he", "en") else "he"
    with get_session() as s:
        bot = get_bot_settings(s, site.id)
        samples = _page_samples(s, site.id, lang)
        card_rows = s.execute(select(Chunk.heading, Chunk.url).where(
            Chunk.site_id == site.id, Chunk.topic == "profile")).all()
    reworded = await frozen_questions(site.id, samples, llm, language=lang)

    from app.retrieval.retriever import get_reranker

    offline = llm.name.startswith("offline")

    # before: the site's own text. after: with what the AI learned. ranked: after + the re-ranker (when one is set),
    # which is what the chat really uses then.
    with get_session() as s0:
        has_ctx = s0.scalar(select(Chunk.id).where(Chunk.site_id == site.id, Chunk.ctx_embedding.is_not(None)).limit(1)) is not None
    # before: the site's text. after: + the AI's questions. context: + each passage's placing sentence.
    # ranked: + the re-ranker. The last column present is what the chat really uses.
    MODES = [("before", False, False, False), ("after", True, False, False)] + \
        ([("context", True, False, True)] if has_ctx else []) + \
        ([("ranked", True, True, True)] if get_reranker() else [])

    groups = []

    progress = progress if progress is not None else {}
    progress.update(done=0, total=0, step_started=time.time())

    def group(key, title, why, items, check):
        rows, ok = [], {m[0]: 0 for m in MODES}
        progress["total"] = progress.get("total", 0) + len(items)
        with get_session() as s:
            for item in items:
                progress["done"] = progress.get("done", 0) + 1
                res = {}
                for mode, learned, rerank, context in MODES:
                    res[mode] = check(s, item, (learned, rerank, context))
                    ok[mode] += bool(res[mode]["ok"])
                rows.append({"question": item["q"], "expected": item.get("expected", ""), **res})
        groups.append({"key": key, "title": title, "why": why, "total": len(items),
                       **{m[0]: _pct(ok[m[0]], len(items)) for m in MODES}, "examples": rows[:25]})

    def answered(s, item, learned):
        results, verdict = search_like_chat(s, site, bot, retriever_factory, item["q"], learned, offline)
        top = results[0].chunk.url if results else ""
        return {"ok": verdict == "answer", "verdict": verdict, "found": top}

    def finds_page(s, item, learned):
        results, verdict = search_like_chat(s, site, bot, retriever_factory, item["q"], learned, offline)
        urls = [r.chunk.url for r in results[:3]]
        return {"ok": verdict == "answer" and item["expected"] in urls, "verdict": verdict,
                "found": urls[0] if urls else ""}

    def refused(s, item, learned):
        if smalltalk.classify(item["q"]):
            return {"ok": item.get("smalltalk", False), "verdict": "smalltalk", "found": ""}
        results, verdict = search_like_chat(s, site, bot, retriever_factory, item["q"], learned, offline)
        return {"ok": verdict != "answer", "verdict": verdict, "found": results[0].chunk.url if results else ""}

    def chats(s, item, learned):
        kind = smalltalk.classify(item["q"])
        return {"ok": bool(kind), "verdict": "smalltalk" if kind else "-", "found": ""}

    he = lang == "he"
    name = site.name
    # Written the way the chat's understanding step hands them to the search: "איפה אתם נמצאים?" becomes "איפה
    # נמצא X?". As "you" questions the re-ranker cannot tell who "you" is, which the chat never asks it.
    about_qs = ([f"מה זה {name}?", f"מה {name} עושה?", f"איפה נמצא {name}?", f"איך יוצרים קשר עם {name}?",
                 f"מה השירותים של {name}?"]
                if he else [f"What is {name}?", f"What does {name} do?", f"Where is {name} located?",
                            f"How can I contact {name}?", f"What services does {name} offer?"])
    await asyncio.to_thread(group, "organisation", "שאלות על הארגון" if he else "About the organisation",
          "לענות" if he else "What it is, where, how to contact: should answer.",
          [{"q": q} for q in about_qs], answered)
    if card_rows:
        await asyncio.to_thread(group, "card", "כרטיס הידע" if he else "Knowledge card",
              "לענות מהכרטיס" if he else "The card's questions: should answer.",
              [{"q": h.split("?")[0] + "?", "expected": u} for h, u in card_rows], answered)
    if samples:
        await asyncio.to_thread(group, "pages", "שאלות על תוכן העמודים" if he else "Questions about the pages",
              ("למצוא את העמוד הנכון ולענות, גם בניסוח אחר"
               if he else "Reworded questions: the right page must be in the first three results, and answered."),
              [{"q": q, "expected": u} for q, (_, u) in zip(reworded, samples)], finds_page)
    await asyncio.to_thread(group, "off_topic", "שאלות שלא קשורות לאתר" if he else "Questions unrelated to the site",
          "לא להמציא" if he else "Should say it was not found, not invent.",
          [{"q": q} for q in OFF_TOPIC[lang]], refused)
    await asyncio.to_thread(group, "small_talk", "שיחת חולין" if he else "Small talk",
          "לענות בנימוס" if he else "Hello, thanks, bye: a fixed polite reply.",
          [{"q": q} for q in SMALL_TALK[lang]], chats)
    await asyncio.to_thread(group, "unclear", "הודעות לא ברורות" if he else "Unclear messages",
          "לשאול מה התכוונו, לא לנחש" if he else "One word without context: should not guess.",
          [{"q": q, "smalltalk": True} for q in UNCLEAR[lang]], refused)

    with get_session() as s:
        from app.knowledge.embeddings import get_embedder

        learned = what_was_learned(s, site, llm.name, get_embedder().name)
        scored = [g for g in groups if g["total"]]
        overall = {m: round(sum(g[m] * g["total"] for g in scored) / sum(g["total"] for g in scored), 1)
                   for m in [x[0] for x in MODES]} if scored else {m[0]: None for m in MODES}
        data = {"created_at": datetime.now(timezone.utc).isoformat(), "learned": learned, "groups": groups,
                "overall": overall, "reworded": reworded != [q for q, _ in samples],
                "thresholds": {"answer": get_settings().min_relevance_llm},
                "reranker": get_reranker().name if get_reranker() else None}
        s.add(LearningReport(site_id=site.id, data=data))
        s.commit()
    log.info("%s: learning report: %s%% before learning, %s%% after", site.id, overall["before"], overall["after"])
    return data


def search_like_chat(s, site, bot, retriever_factory, q, opts, offline: bool = False):
    """(results, verdict) the way the chat's search finds them: the question as written, the same gate. The
    chat's understanding step (typos, follow-ups) needs the AI and is not run here: the end-to-end report
    measures it."""
    learned, rerank, context = opts
    found = retriever_factory(s).search(site.id, q, knowledge=bot.knowledge_mode, learned=learned,
                                        rerank=rerank, context=context)
    from app.chat.service import is_loose_words

    return found.results, ("answer" if found.answers(offline, loose=is_loose_words(q)) else "not_found")


def latest(session, site_id: str) -> dict | None:
    r = session.scalars(select(LearningReport).where(LearningReport.site_id == site_id)
                        .order_by(LearningReport.created_at.desc())).first()
    return r.data if r else None
