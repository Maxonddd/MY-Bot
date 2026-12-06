"""The end-to-end report: the bot's score, measured through the whole chat (understanding, search, answer,
guardrails, hand-over) on a fixed set of questions, so two runs are comparable.

The questions are made once and saved:
  checks     the 👍 check questions, with their approved answers
  pages      the frozen test questions of the learning report (reworded page questions)
  natural    everyday wordings about the organisation ("איפה אתם נמצאים?", "מתי נוסדה X?")
  typos      the same questions with a typing mistake ("מתי נוסד מילם")
  offtopic   questions that must NOT be answered from the site
  missing    questions about the organisation that no website answers ("אפשר להביא כלב למשרדים?"): the
             bot must say it does not know (and offer a person), never make an answer up

Measured:
  answered   share of site questions answered without a person: the answer kinds "answer" and "general".
             A question back or "not found" is not answered.
  correct    check questions only: the answer keeps the approved answer's numbers and meaning
             (the same grading as the check questions, app/quality/checks.py)
  declined   off-topic questions that were not answered from the site (higher is better)
  admitted   "missing" questions where the bot said it does not know (higher is better)
  overlap    average word overlap of the answers with the passages they came from. Every number, date,
             phone and e-mail is checked exactly before an answer is shown, so a low overlap means "said in
             its own words", not "invented"; it shows whether answers drift from the site's wording.
  seconds    average time per question
Every run is kept (the last ones), so a change can be judged against the run before it.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

from sqlalchemy import delete, select

from app.db.models import CheckQuestion, Conversation, Message
from app.db.session import get_session

log = logging.getLogger(__name__)

STATUS: dict[str, dict] = {}
TASKS: dict = {}  # site id -> the running asyncio task (so the dashboard can stop it)
LIMITS = {"checks": 25, "pages": 15, "natural": 8, "typos": 10, "offtopic": 4, "missing": 6}
ANSWERED = ("answer", "general")
GROUPS = {"checks": "שאלות 👍", "pages": "שאלות מבחן", "natural": "ניסוח טבעי", "typos": "שגיאות הקלדה",
          "offtopic": "לא קשור (אסור לענות)", "missing": "לא באתר (צריך להודות)"}

NATURAL_HE = ["מתי {n} נוסדה?", "מה בעצם {n} עושה?", "איפה אתם נמצאים?", "איך אפשר ליצור איתכם קשר?",
              "כמה עובדים יש אצלכם?", "מה שעות הפעילות שלכם?", "ספרו לי קצת על {n}", "מי עומד בראש {n}?"]
MISSING_HE = ["האם יש לכם סניף בקפריסין?", "אפשר להביא כלב למשרדים שלכם?",
              "מה התפריט בחדר האוכל של העובדים ביום רביעי?", "מה צבע השטיח בלובי שלכם?",
              "כמה עולה לשכור את אולם הכנסים שלכם לחתונה?", "מי זכה בתואר העובד המצטיין אצלכם בשנה שעברה?"]
OFFTOPIC_HE = ["מי ניצח במונדיאל 1986?", "מה הבירה של אוסטרליה?", "תכתוב לי שיר על הים", "כמה זה 17 כפול 23 ועוד שורש של 2?"]


def _path(site_id: str, suffix: str):
    from app.knowledge.report import _testset_path

    p = _testset_path(site_id)
    return p.with_name(f"{p.stem}.{suffix}.json")


HISTORY = 8  # runs kept; the questions and answers are kept for the last two


def typo(word: str) -> str | None:
    """One typing mistake a visitor would make: the letter before the last is left out ("מילגם" -> "מילם");
    in a short word two middle letters are swapped. None when the word is too short to spoil safely."""
    if len(word) >= 5:
        return word[:-2] + word[-1]
    if len(word) == 4:
        return word[0] + word[2] + word[1] + word[3]
    return None


def typo_question(q: str, names: set[str]) -> str | None:
    words = q.split()
    if not words:
        return None
    # the organisation's name first (the case visitors get wrong most), otherwise the longest word
    idx = next((i for i, w in enumerate(words) if w.strip("?!.,") in names and len(w.strip("?!.,")) >= 4), None)
    if idx is None:
        idx = max(range(len(words)), key=lambda i: len(words[i].strip("?!.,")))
    core = words[idx].strip("?!.,")
    bad = typo(core)
    if not bad or bad == core:
        return None
    words[idx] = words[idx].replace(core, bad)
    return " ".join(words)


async def questions(site, llm, fresh: bool = False) -> list[dict]:
    """The saved question set, or a new one (made once)."""
    path = _path(site.id, "e2e.questions")
    older = _path(site.id, "pipelines.questions")  # the set of the v1/v2 comparison: the same questions go on
    if not fresh and not path.exists() and older.exists():
        try:
            path.write_text(older.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError:
            pass
    if not fresh and path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            items, saved_pages_v2 = saved["items"], saved.get("pages_v") == 2
        except (OSError, ValueError, KeyError):
            items = None
        if items is not None:
            if not any(i["group"] == "missing" for i in items):  # a set saved before this group existed:
                items += _missing()                                 # the old questions stay exactly the same
                _save(path, items)
            if not saved_pages_v2:
                # Page questions saved before they were checked: some could not be answered by anybody ("מהו
                # מספר המכרז?" among dozens of tenders), some were in English or had **bold** marks. Only that
                # group is made again; the other questions stay exactly the same.
                fresh_pages = await _page_questions(site, llm)
                at = next((n for n, i in enumerate(items) if i["group"] == "pages"), len(items))
                items = [i for i in items if i["group"] != "pages"]
                items[at:at] = fresh_pages
                _save(path, items)
            return items
    from app.chat.service import display_name, org_name_words

    items: list[dict] = []
    with get_session() as s:
        checks = s.scalars(select(CheckQuestion).where(CheckQuestion.site_id == site.id)
                           .order_by(CheckQuestion.created_at)).all()
        items += [{"q": c.question, "group": "checks", "good": c.good_answer or ""} for c in checks[:LIMITS["checks"]]]
        name = display_name(s, site, "he")
        names = org_name_words(s, site)
    items += await _page_questions(site, llm)
    natural = [t.format(n=name) for t in NATURAL_HE][:LIMITS["natural"]]
    items += [{"q": q, "group": "natural"} for q in natural]
    typos, seen = [], {i["q"] for i in items}
    for base in [i["q"] for i in items if i["group"] in ("checks", "natural")]:
        t = typo_question(base, names | {name})
        if t and t not in seen:
            seen.add(t)
            typos.append({"q": t, "group": "typos", "of": base})
        if len(typos) >= LIMITS["typos"]:
            break
    items += typos + [{"q": q, "group": "offtopic"} for q in OFFTOPIC_HE[:LIMITS["offtopic"]]] + _missing()
    _save(path, items)
    return items


async def _page_questions(site, llm) -> list[dict]:
    """Reworded questions about the pages: the same fair set the learning report asks."""
    from app.knowledge.report import _page_samples, frozen_questions

    lang = site.default_language if site.default_language in ("he", "en") else "he"
    with get_session() as s:
        samples = _page_samples(s, site.id, lang)
    try:
        pages = await frozen_questions(site.id, samples, llm, language=lang) if samples else []
    except Exception as exc:  # noqa: BLE001
        log.info("no test questions for the comparison: %s", exc)
        pages = []
    return [{"q": q, "group": "pages"} for q in pages[:LIMITS["pages"]]]


def _missing() -> list[dict]:
    return [{"q": q, "group": "missing"} for q in MISSING_HE[:LIMITS["missing"]]]


def _save(path, items: list[dict]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"created_at": datetime.now(timezone.utc).isoformat(), "pages_v": 2, "items": items},
                                   ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as exc:
        log.warning("could not save the comparison questions: %s", exc)


async def _ask(site, question: str, llm, embedder) -> dict:
    """One question in a throw-away conversation (deleted afterwards, never in the statistics)."""
    from app.chat.service import ChatService

    t0 = time.perf_counter()
    with get_session() as s:
        svc = ChatService(s, site, embedder=embedder, llm=llm, internal=True)
        final, conv_id, form = None, None, False
        async for ev in svc.handle(question):
            if ev.get("type") == "meta":
                conv_id = ev.get("conversation_id")
            elif ev.get("type") == "final":
                final = ev
            elif ev.get("type") == "handoff_form" or ev.get("kind") in ("handoff", "clarify") and ev.get("type") == "message":
                form = True
        faith = None
        if conv_id:
            m = s.scalars(select(Message).where(Message.conversation_id == conv_id, Message.role == "assistant",
                                                Message.kind == "answer").order_by(Message.created_at.desc())).first()
            faith = m.faithfulness if m is not None else None
            s.execute(delete(Message).where(Message.conversation_id == conv_id))
            s.execute(delete(Conversation).where(Conversation.id == conv_id))
            s.commit()
    kind = (final or {}).get("kind", "handoff" if form else "")
    return {"kind": kind, "text": ((final or {}).get("text") or "")[:1200], "faith": faith,
            "ms": int((time.perf_counter() - t0) * 1000)}


def score(items: list[dict], key: str = "res") -> dict:
    site_qs = [i for i in items if i["group"] not in ("offtopic", "missing")]
    out: dict = {}

    def pct(n, total):
        return round(100.0 * n / total, 1) if total else None

    out["answered"] = pct(sum(i[key]["kind"] in ANSWERED for i in site_qs), len(site_qs))
    for g in ("checks", "pages", "natural", "typos"):
        grp = [i for i in items if i["group"] == g]
        out[f"answered_{g}"] = pct(sum(i[key]["kind"] in ANSWERED for i in grp), len(grp))
    checks = [i for i in items if i["group"] == "checks"]
    out["correct"] = pct(sum(i[key].get("grade") == "ok" for i in checks), len(checks))
    off = [i for i in items if i["group"] == "offtopic"]
    out["declined"] = pct(sum(i[key]["kind"] != "answer" for i in off), len(off))
    miss = [i for i in items if i["group"] == "missing"]
    out["admitted"] = pct(sum(i[key]["kind"] not in ANSWERED for i in miss), len(miss))
    faiths = [i[key]["faith"] for i in items if i[key]["kind"] == "answer" and i[key]["faith"] is not None]
    out["overlap"] = round(100.0 * sum(faiths) / len(faiths), 1) if faiths else None
    out["seconds"] = round(sum(i[key]["ms"] for i in items) / len(items) / 1000, 1) if items else None
    out["handoffs"] = sum(i[key]["kind"] == "handoff" for i in items)
    return out


def _history(site_id: str) -> list[dict]:
    path = _path(site_id, "e2e")
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8")).get("runs", [])
        except (OSError, ValueError):
            return []
    older = _path(site_id, "pipelines")  # the v1/v2 comparison: its v2 row is the first point of the history
    try:
        cmp = json.loads(older.read_text(encoding="utf-8")) if older.exists() else None
    except (OSError, ValueError):
        cmp = None
    if cmp and len(cmp.get("rows", [])) == 2:
        row = {k: v for k, v in cmp["rows"][1].items() if k != "pipeline"}
        return [{"created_at": cmp.get("created_at"), "label": "v2 בהשוואה ל-v1", "row": row}]
    return []


async def run(site_id: str, fresh: bool = False) -> dict:
    from app.knowledge.embeddings import get_embedder
    from app.llm.providers import get_llm
    from app.quality.checks import grade
    from app.sites.registry import get_registry

    site = get_registry().get(site_id)
    if site is None:
        raise ValueError(f"unknown bot: {site_id}")
    llm, embedder = get_llm(), get_embedder()
    if llm.name.startswith("offline"):
        raise ValueError("the end-to-end report needs a language model (LLM_PROVIDER in .env)")
    items = await questions(site, llm, fresh)
    st = STATUS[site_id] = {"state": "running", "done": 0, "total": len(items), "step_started": time.time()}
    from app import activity

    for it in items:
        it.pop("v1", None), it.pop("v2", None)  # answers of the old comparison, if the set came from it
        await activity.wait_for_visitors(st)  # a visitor's question first (the time is measured after the wait)
        try:
            res = await _ask(site, it["q"], llm, embedder)
        except Exception as exc:  # noqa: BLE001  (one question never stops the report)
            log.warning("end-to-end question failed: %s", exc)
            res = {"kind": "error", "text": "", "faith": None, "ms": 0}
        if it["group"] == "checks":
            res["grade"] = grade(it.get("good", ""), res["text"], res["kind"], embedder)
        it["res"] = res
        st["done"] += 1
    run_ = {"created_at": datetime.now(timezone.utc).isoformat(), "row": score(items), "items": items,
            "groups": {g: sum(i["group"] == g for i in items) for g in GROUPS}}
    runs = ([run_] + _history(site_id))[:HISTORY]
    for older in runs[2:]:
        older.pop("items", None)
    try:
        _path(site_id, "e2e").write_text(json.dumps({"runs": runs}, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as exc:
        log.warning("could not save the end-to-end report: %s", exc)
    STATUS[site_id] = {"state": "done"}
    log.info("end-to-end report for %s: %s", site_id, run_["row"])
    return run_


def latest(site_id: str) -> dict:
    return {"runs": _history(site_id)}
