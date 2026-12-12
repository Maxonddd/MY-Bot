"""The conversation engine.

For every visitor message:
  1. hand-over state machine (clarify -> collect details -> handed off)
  2. hand-over triggers: explicit request for a human, frustration (sentiment / repeated question)
  3. hybrid retrieval; relevance gate (abstain when the site has no answer)
  4. grounded generation, streamed token by token
  5. guardrails on the result: NO_ANSWER marker and faithfulness check
Events are plain dicts, sent to the widget as Server-Sent Events.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import AsyncIterator

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.chat import live
from app.chat.guardrails import (drop_unsupported_fact_lines, unsupported_facts, visible_answer, cited_numbers, faithfulness, has_foreign_script, remove_invalid_citations, trim_bold,
                                 strip_citations, wrong_language)
from app.config import get_settings
from app.db.models import Chunk, Conversation, Message, Page
from app.handoff.router import route
from app.handoff.tickets import ContactDetails, create_ticket
from app.handoff.triggers import is_explicit_request, is_frustrated
from app.nlp.offensive import is_offensive
from app.knowledge.embeddings import Embedder, get_embedder
from app.llm.prompts import LANGUAGE_NAMES, NO_ANSWER, GenerationRequest, Passage, msg
from app.llm.providers import LLMProvider, get_llm
from app.chat import tools
from app.nlp import intents, smalltalk
from app.nlp.pii import mask_pii, strip_pii_labels
from app.nlp.text import detect_language, split_sentences, tokenize
from app.retrieval.retriever import RetrievedChunk, Retriever
from app.sites.schemas import Department, SiteConfig, localize
from app.sites.settings import get_bot_settings

log = logging.getLogger(__name__)


FIELD_LABELS = {
    "name": {"he": "שם מלא", "en": "Full name"},
    "phone": {"he": "טלפון נייד", "en": "Mobile phone"},
    "email": {"he": "דואר אלקטרוני", "en": "Email"},
    "id_number": {"he": "תעודת זהות", "en": "ID number"},
}


QUESTION_WORDS = {
    "מה", "מהו", "מהי", "מהם", "מהן", "איך", "כיצד", "איפה", "היכן", "מתי", "כמה", "למה", "מדוע", "מי", "האם",
    "איזה", "איזו", "אילו", "יש", "אפשר", "ניתן", "מאיפה", "לאן", "באיזה", "באילו", "לאיזה", "כמה",
    "what", "how", "where", "when", "why", "who", "which", "is", "are", "can", "do", "does",
}


def is_loose_words(text: str) -> bool:
    """One or two words that are not a question ("חדווה", "שכר לימוד"): it takes a stronger match to answer
    them, otherwise the bot asks what they meant."""
    words = re.findall(r"[\w'\u0590-\u05ff]+", text or "")
    return 0 < len(words) <= 2 and not is_full_question(text)


def is_full_question(text: str) -> bool:
    """A complete question ("אפשר להביא כלב למשרדים שלכם?"), not one or two loose words ("חדווה")."""
    words = re.findall(r"[\w'\u0590-\u05ff]+", (text or "").lower())
    if len(words) < 3:
        return False
    stripped = {w[1:] if w[:1] in "ובהלכש" and len(w) > 3 else w for w in words}
    return "?" in text or bool((set(words) | stripped) & QUESTION_WORDS)


_TOPIC_LEAD = re.compile(r"^\s*(?:ספר|ספרי|תספר|תספרי|תן|תני|אני רוצה|רוצה|אשמח ל?)?\s*(?:לי\s*)?(?:קצת\s*)?"
                         r"(?:מידע|פרטים|הכל|את כל המידע|סקירה|הסבר)?\s*(?:על|לגבי|בנושא)\s+", re.I)


def topic_request(text: str) -> bool:
    """A topic rather than a question: "תואר במדעי המחשב", "ספר לי על המעונות", "info about parking".
    Answered with an organised overview, like a knowledgeable person would."""
    t = re.sub(r"[?!.]+$", "", (text or "").strip())
    if not t or len(t) > 80:
        return False
    if _TOPIC_LEAD.match(t) or re.match(r"^\s*(?:tell me about|info(?:rmation)? (?:about|on)|details (?:about|on))\s+", t, re.I):
        return True
    words = re.findall(r"[\w'\u0590-\u05ff]+", t.lower())
    if not 1 <= len(words) <= 6 or "?" in text:
        return False
    stripped = {w[1:] if w[:1] in "ובהלכש" and len(w) > 3 else w for w in words}
    return not (set(words) | stripped) & QUESTION_WORDS


def org_name_words(session, site) -> set[str]:
    """Only the organisation's own name, in its spellings: the configured name, the Hebrew name its page titles
    repeat ("מילגם"), and the name in the bot's name ("בוטי בוט של מילגם"). No description words."""
    from app.nlp.text import tokenize as _tok

    parts = [site.name or "", display_name(session, site, "he")]
    try:
        from app.sites.settings import get_bot_settings

        bot = get_bot_settings(session, site.id).persona.bot_name or ""
        m = re.search(r"של\s+(.{2,30})$", bot.strip())
        if m:
            parts.append(m.group(1))
    except Exception:  # noqa: BLE001
        pass
    return {w for p in parts for w in _tok(p, expand=False) if len(w) >= 4}


def display_name(session, site, lang: str = "he") -> str:
    """The name to write to the visitor: in Hebrew, the Hebrew name the site uses ("מילגם") when the bot
    was configured with an English one ("Milgam"). From the page titles ("אודות - מילגם -"), else from the
    bot's own name ("בוטי בוט של מילגם")."""
    heb = re.compile(r"[\u05d0-\u05ea]")
    if lang != "he" or heb.search(site.name or ""):
        return site.name
    titles = session.scalars(select(Page.title).where(Page.site_id == site.id, Page.content_type == "html")
                             .limit(300)).all()
    counts: dict[str, int] = {}
    for t in titles:
        for part in re.split(r"\s*[|\-–—:•·]\s*", t or ""):
            part = part.strip(" -|:.,")
            if 2 <= len(part) <= 30 and len(part.split()) <= 3 and heb.search(part) and part != "דף הבית":
                counts[part] = counts.get(part, 0) + 1
    best = max(counts.items(), key=lambda kv: kv[1], default=(None, 0))
    if best[0] and len(titles) >= 3 and best[1] >= max(2, 0.2 * len(titles)):
        return best[0]
    try:
        from app.sites.settings import get_bot_settings

        bot = get_bot_settings(session, site.id).persona.bot_name or ""
    except Exception:  # noqa: BLE001
        bot = ""
    title = getattr(site.widget, "title", "") or ""
    if isinstance(title, dict):
        title = title.get("he") or ""
    for text in (bot, title):
        m = re.search(r"של\s+([\u05d0-\u05ea\"'\- ]{2,30})$", (text or "").strip())
        if m:
            return m.group(1).strip()
    return site.name


NO_ANSWER_VARIANTS = {
    "he": ["את זה לא מצאתי באתר, ואני לא רוצה לנחש. אפשר לנסח את השאלה קצת אחרת, או שאעביר אותך לנציג אנושי.",
           "חיפשתי, אבל אין לי תשובה בטוחה לזה מהאתר. רוצה לנסות במילים אחרות, או שאעביר לנציג?",
           "לא מצאתי תשובה לזה באתר. אם תפרט קצת יותר אנסה שוב, או שנציג אנושי יחזור אליך."],
    "en": ["I couldn't find that on the website, and I'd rather not guess. You can rephrase, or I can pass you to a person.",
           "I looked, but I don't have a reliable answer from the website. Try other words, or shall I pass you to a person?"],
}
# One fact is asked: answered in one or two sentences, the figure first (not a list of maybes).
FACT_RE = re.compile(r"^\s*(?:\S+\s+)?(?:כמה|מתי|איפה|היכן|באיזו שעה|באיזה יום|מה\s+(?:הטלפון|מספר|המספר|הכתובת|המייל|כתובת|שעות|השעות|המחיר|העלות))\b"
                     r"|^\s*(?:how\s+(?:many|much)|when|where|what(?:'s| is) the (?:phone|address|price|email))\b", re.I)


class ConversationGone(Exception):
    """The conversation was deleted while it was being answered."""


CLOSED_GRACE_SECONDS = 30  # a message this soon after an agent closed the chat is not a new conversation


class ChatService:
    def __init__(self, session: Session, site: SiteConfig, *, embedder: Embedder | None = None,
                 llm: LLMProvider | None = None, internal: bool = False):
        self.stage = "start"  # the step being done now, for the log when a visitor disconnects (turns.py)
        self.parts: list[str] = []  # the separate questions the last message was split into (evaluation, logs)
        self.language: str | None = None  # the conversation's language, for preferring passages in it
        # what happened to the last message, for the evaluation report: its parts, their search phrases, which
        # parts the site answers, whether the model gave up and was asked again, whether the answer was translated
        self.trace: dict = {}
        self.internal = internal  # a test question of the bot itself (check questions, the end-to-end report)
        self.session = session
        self.site = site
        self.settings = get_settings()
        self.embedder = embedder or get_embedder()
        self.llm = llm or get_llm()
        self.retriever = Retriever(session, self.embedder)
        self.bot = get_bot_settings(session, site.id)  # persona, topic menu, knowledge mode (dashboard)

    # ------------------------------------------------------------------ helpers
    def _site_words(self) -> set[str] | None:
        """The words the site's pages use (for telling "שלום ספרייה" from "שלום מאמי")."""
        try:
            from app.knowledge.index import index_cache

            return set(index_cache.get(self.session, self.site.id, self.embedder).bm25.df)
        except Exception:  # noqa: BLE001
            return None

    def get_conversation(self, conversation_id: str | None, page_url: str = "") -> Conversation:
        conv = self.session.get(Conversation, conversation_id) if conversation_id else None
        if conv is None or conv.site_id != self.site.id or conv.closed_at is not None:
            old = conv if conv is not None and conv.site_id == self.site.id else None
            conv = Conversation(site_id=self.site.id, language=self.site.default_language, page_url=page_url[:2000],
                                internal=self.internal)
            if old is not None and old.visitor_id_number:  # "new chat" in the same window: still identified
                conv.visitor_id_number, conv.visitor_name = old.visitor_id_number, old.visitor_name
            self.session.add(conv)
            self.session.flush()
        return conv

    def _add(self, conv: Conversation, role: str, text: str, kind: str = "text", **kw) -> Message:
        m = Message(conversation_id=conv.id, role=role, text=text, kind=kind, **kw)
        self.session.add(m)
        conv.messages.append(m)
        conv.last_activity_at = live.now()
        self._write(self.session.flush)
        return m

    WRITE_WAITS = (0.3, 0.8, 1.5)  # seconds between tries when the database is busy

    def _write(self, op=None) -> None:
        """A flush or commit that survives a busy database. SQLite waits up to 30 seconds by itself; if the
        database is still locked, the session must be rolled back, which drops everything not yet saved.
        So the new objects (the visitor's message, a new conversation) are put back and the whole write is
        done again, never half of it."""
        from sqlalchemy.exc import OperationalError
        from sqlalchemy.orm.exc import StaleDataError

        op = op or self.session.commit
        for wait in self.WRITE_WAITS + (None,):
            pending = list(self.session.new)
            try:
                op()
                return
            except StaleDataError as exc:
                # The conversation was deleted (or replaced by "new chat") while the model was still answering.
                self.session.rollback()
                raise ConversationGone() from exc
            except OperationalError as exc:
                if "locked" not in str(exc).lower() or wait is None:
                    raise
                log.warning("database busy, trying again in %.1fs", wait)
                self.session.rollback()
                time.sleep(wait)
                for obj in pending:
                    self.session.add(obj)

    def _still_exists(self, conv_id: str | None) -> bool:
        if not conv_id:
            return False
        try:
            return self.session.scalar(select(Conversation.id).where(Conversation.id == conv_id)) is not None
        except Exception:  # noqa: BLE001
            self.session.rollback()
            return False

    def _release(self) -> None:
        """Save before waiting for the model, so the chat never keeps the database locked meanwhile."""
        self._write(self.session.commit)


    def _display_name(self, lang: str = "he") -> str:
        if not hasattr(self, "_names_cache"):
            self._names_cache = {}
        if lang not in self._names_cache:
            try:
                self._names_cache[lang] = display_name(self.session, self.site, lang)
            except Exception:  # noqa: BLE001
                self._names_cache[lang] = self.site.name
        return self._names_cache[lang]

    @staticmethod
    def _repeats_since_handoff(conv: Conversation) -> int:
        """Repeated questions since the last offer of a person. Once a person was offered, the count starts
        again: an old repeat must not send every later question straight to a person ("locked" chat)."""
        count = 0
        for m in reversed(conv.messages):
            if m.role == "assistant" and m.kind == "handoff":
                break
            if m.role == "user" and m.is_repeat:
                count += 1
        return count

    def _is_repeat(self, conv: Conversation, text: str) -> bool:
        """The same question asked again after it was NOT answered (no answer, "did you mean", a hand-over).
        A question similar to one that got an answer is a follow-up on the same subject, not frustration."""
        prev, msgs = [], list(conv.messages)
        for i, m in enumerate(msgs):
            if m.role != "user":
                continue
            reply = next((r for r in msgs[i + 1:] if r.role == "assistant"), None)
            if reply is not None and reply.kind != "answer":
                prev.append(m.text)
        prev = prev[-5:]
        if not prev or len(tokenize(text)) < 2:
            return False
        try:
            q = self.embedder.embed_query(text)
            sims = self.embedder.embed_documents(prev) @ q
        except Exception as exc:  # noqa: BLE001  (a statistic must never cost the visitor's message)
            log.warning("repeat check skipped: %s", exc)
            return False
        return bool(np.max(sims) >= self.settings.repeat_similarity_threshold)

    def _history(self, conv: Conversation, answers_only: bool = False) -> list[dict]:
        """The last turns, so the model remembers what the visitor said (their name, what they asked,
        details they gave) and what the bot answered, including small talk and tool answers.
        answers_only: for writing an answer from the site, only questions and site answers (small talk
        and tool replies would only distract the model from the passages)."""
        hist = []
        for m in conv.messages[:-1][-10:]:
            if m.role == "user":
                hist.append({"role": "user", "content": m.text})
            elif m.role == "assistant" and m.text and (m.kind in ("answer", "abstain") if answers_only
                                                       else m.kind not in ("notice",)):
                hist.append({"role": "assistant", "content": m.text})
        if answers_only:
            # Only whole exchanges: a question whose reply is left out here ("מה התפקיד שלך?", answered by a tool)
            # looked unanswered, and the model answered it again inside the answer to the next question.
            pairs, i = [], 0
            while i < len(hist):
                if hist[i]["role"] == "user" and i + 1 < len(hist) and hist[i + 1]["role"] == "assistant":
                    pairs += hist[i:i + 2]
                    i += 2
                else:
                    i += 1
            return pairs[-6:]
        return hist

    NAME_ASKS = ("איך לפנות אליך", "איך קוראים לך", "what should i call you", "what's your name")
    NOT_A_NAME = {"כן", "לא", "אוקיי", "אוקי", "בסדר", "תודה", "למה", "מה", "ok", "yes", "no", "thanks", "why", "what"}

    def _answer_to_name_question(self, conv: Conversation, text: str) -> str | None:
        """When the bot just asked the visitor's name, a short reply ("מקס") is the name."""
        last = next((m for m in reversed(conv.messages[:-1]) if m.role == "assistant"), None)
        if not last or not any(a in (last.text or "").lower() for a in self.NAME_ASKS):
            return None
        t = re.sub(r"^(?:קוראים לי|שמי|אני|השם שלי|my name is|i'm|i am|call me)\s+", "", text.strip(), flags=re.I)
        t = t.strip(" .!,🙂😊")
        words = t.split()
        if not 1 <= len(words) <= 3 or "?" in t or any(ch.isdigit() for ch in t):
            return None
        if words[0].lower() in self.NOT_A_NAME:
            return None
        return t


    def _department_payload(self, dep: Department | None, lang: str) -> dict | None:
        return {"id": dep.id, "name": localize(dep.name, lang)} if dep else None

    # ------------------------------------------------------------------ hand-over
    def _form_event(self, conv: Conversation) -> dict:
        lang = conv.language
        dep = self.site.department(conv.handoff_department)
        return {
            "type": "handoff_form",
            "department": self._department_payload(dep, lang),
            # name / id_number are required; for phone + email one of the two is enough
            # an ID the visitor already gave when the chat opened (organisation bots) is not asked again
            "fields": [{"name": f, "label": FIELD_LABELS[f].get(lang, FIELD_LABELS[f]["en"]),
                        "required": f in ("name", "id_number")} for f in self.site.handoff.collect_fields
                       if not (f == "id_number" and conv.visitor_id_number)],
            "one_of": [f for f in ("phone", "email") if f in self.site.handoff.collect_fields],
            "text": msg("collect", lang),
        }

    def _contact_events(self, conv: Conversation, intro: str = "") -> list[dict]:
        """ONE step at a time. An agent online: one message with a real choice (chat now / leave a request) and
        nothing else until the visitor picks; the form comes only with "leave a request". No agent: the form
        right away, in the same bubble as the intro."""
        lang = conv.language
        if live.agents_online():
            return [{"type": "handoff_choice", "text": f"{intro}\n{live.text('choice', lang)}".strip(),
                     "live_label": live.text("choice_live", lang), "form_label": live.text("choice_form", lang)}]
        form = self._form_event(conv)
        form["text"] = f"{intro}\n{form['text']}".strip()
        return [form]

    def contact_form(self, conv: Conversation) -> list[dict]:
        """The visitor chose "leave a request" (or no agent took the chat): the form."""
        if conv.handoff_state not in ("collect", "clarify"):
            conv.handoff_state = "collect"
            conv.handoff_reason = conv.handoff_reason or "explicit_request"
        return [self._form_event(conv)]

    def start_handoff(self, conv: Conversation, reason: str, topics: list[str] | None = None, *,
                      department: str | None = None, intro: str | None = None) -> list[dict]:
        lang = conv.language
        user_text = " ".join(m.text for m in conv.messages if m.role == "user")
        dep = self.site.department(department) if department else None
        dep = dep or route(self.site, user_text, topics, self.embedder)
        conv.handoff_department = dep.id if dep else None
        conv.handoff_reason = reason
        dep_name = localize(dep.name, lang) if dep else ("צוות השירות" if lang == "he" else "our service team")
        key = {"frustration": "handoff_frustration", "no_answer": "handoff_no_answer"}.get(reason, "handoff_start")
        intro = intro or msg(key, lang, department=dep_name)

        if dep and dep.clarify_question and not conv.clarify_answer:
            conv.handoff_state = "clarify"
            question = localize(dep.clarify_question, lang)
            text = f"{intro}\n{question}"
            self._add(conv, "assistant", text, kind="clarify")
            return [{"type": "message", "kind": "clarify", "text": text}]

        conv.handoff_state = "collect"
        self._add(conv, "assistant", intro, kind="handoff")
        return self._contact_events(conv, intro)

    async def submit_contact(self, conv: Conversation, details: ContactDetails) -> dict:
        if conv.visitor_id_number and not details.id_number:
            details.id_number = conv.visitor_id_number  # given when the chat opened: on the ticket, not asked again
        missing = details.check_required(self.site.handoff.collect_fields)
        if missing:
            return {"ok": False, "missing": missing}
        if conv.handoff_state not in ("collect", "clarify"):
            # A direct submission (e.g. "talk to a representative" button) still routes the ticket.
            self.start_handoff(conv, conv.handoff_reason or "explicit_request")
        ticket, card = await create_ticket(self.session, self.site, conv, details)
        dep = self.site.department(ticket.department_id)
        dep_name = (localize(dep.name, conv.language) if dep else "").strip()
        if not dep_name:  # never "הפנייה הועברה ל-."
            dep_name = "צוות השירות" if conv.language == "he" else "our service team"
        text = msg("handed_off", conv.language, department=dep_name)
        if card and not any(card.get(k) for k in ("phone", "email", "hours", "address")):
            card = None  # a card with nothing on it is not shown
        if card:
            text += " " + msg("contact_below", conv.language)  # only when there are details to show
        self._add(conv, "assistant", text, kind="handoff")
        self.session.commit()
        return {"ok": True, "ticket_id": ticket.id, "text": text, "contact_card": card}

    def cancel_handoff(self, conv: Conversation) -> None:
        if conv.handoff_state in ("clarify", "collect"):
            conv.handoff_state = "none"
            self.session.commit()

    # ------------------------------------------------------------------ topic menu
    def menu_action(self, item_id: str, conversation_id: str | None = None, page_url: str = "") -> list[dict]:
        """A topic-menu button (configured in the dashboard). "ask" buttons are sent by the widget as
        a normal question; the other actions are handled here and recorded in the conversation."""
        item = next((m for m in self.bot.menu if m.id == item_id and m.enabled), None)
        if item is None or not self.bot.menu_enabled:
            raise KeyError(item_id)
        conv = self.get_conversation(conversation_id, page_url)
        lang = conv.language
        events: list[dict] = [{"type": "meta", "conversation_id": conv.id, "language": lang}]
        self._add(conv, "user", item.label, kind="menu")
        if item.action == "answer":
            buttons = [{"label": item.link_label or ("למידע נוסף" if lang == "he" else "More information"),
                        "url": item.url}] if item.url else []
            m = self._add(conv, "assistant", item.text or item.label, kind="menu_answer")
            events.append({"type": "final", "kind": "menu", "text": m.text, "sources": [], "buttons": buttons,
                           "message_id": m.id, "handoff_offer": False})
        elif item.action in ("handoff", "form"):
            if not self.site.handoff.enabled:
                text = msg("no_answer", lang)
                self._add(conv, "assistant", text, kind="abstain")
                events.append({"type": "final", "kind": "abstain", "text": text, "sources": [], "handoff_offer": False})
            else:
                conv.clarify_answer = conv.clarify_answer or item.label  # the topic is already known
                events += self.start_handoff(conv, "menu", department=item.department or None,
                                             intro=item.text or None)
        else:  # "ask" is normally sent as a question by the widget; answer here for API clients
            raise KeyError(item_id)
        self.session.commit()
        return events

    # ------------------------------------------------------------------ main entry
    async def handle(self, text: str, conversation_id: str | None = None, page_url: str = "",
                     tz: str | None = None) -> AsyncIterator[dict]:
        """Answers one message. While it runs, the background learning waits (visitors get the model first)."""
        from app import activity

        if self.internal:  # the bot's own test questions never make the others wait for them
            async for ev in self._handle(text, conversation_id, page_url, tz):
                yield ev
            return
        with activity.chat_turn():
            async for ev in self._handle(text, conversation_id, page_url, tz):
                yield ev

    async def _handle(self, text: str, conversation_id: str | None = None, page_url: str = "",
                      tz: str | None = None) -> AsyncIterator[dict]:
        text = text.strip()[:2000]
        if self.bot.access != "open" and not self.internal:
            from app import access

            known = self.session.get(Conversation, conversation_id) if conversation_id else None
            if known is not None and known.site_id != self.site.id:
                known = None
            if known is not None and known.closed_at is not None and known.visitor_id_number:
                pass  # a new conversation of the same visitor keeps the ID (get_conversation)
            elif access.needs_identity(self.bot.access, known):
                # an organisation bot: nothing is saved or answered before the visitor identified
                yield {"type": "identify_required", "mode": self.bot.access}
                return
        just_closed = self.session.get(Conversation, conversation_id) if conversation_id else None
        if (just_closed is not None and just_closed.site_id == self.site.id and just_closed.closed_at is not None
                and just_closed.closed_by == "agent" and not self.internal):
            from datetime import datetime, timezone

            at = just_closed.closed_at if just_closed.closed_at.tzinfo else just_closed.closed_at.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - at).total_seconds() < CLOSED_GRACE_SECONDS:
                # Sent the moment the agent closed the chat: not a new conversation behind the visitor's back. They
                # are told it ended, and start a new one with the button.
                lang = just_closed.language or self.site.default_language
                yield {"type": "meta", "conversation_id": just_closed.id, "language": lang}
                yield {"type": "final", "kind": "closed", "text": msg("closed_just_now", lang), "sources": [],
                       "handoff_offer": False, "closed": True}
                return
        conv = self.get_conversation(conversation_id, page_url)
        conv.language = detect_language(text, conv.language or self.site.default_language)
        lang = conv.language
        conv_id, gone, cancelled = conv.id, False, False
        yield {"type": "meta", "conversation_id": conv.id, "language": lang}

        # Sensitive details typed by mistake are hidden before anything is saved or sent to a model.
        text, hidden = mask_pii(text, lang)
        offer = self._clicked_offer(conv, text)
        repeat = False if offer else self._is_repeat(conv, text)  # a click on our own offer is never a repeat
        user_msg = self._add(conv, "user", text, is_repeat=repeat)
        if hidden:
            self._add(conv, "assistant", msg("pii_notice", lang), kind="notice")
        # Save now: writing the answer can take a while (LLM), and an open write would block scans meanwhile.
        self._write()
        if hidden:
            yield {"type": "message", "kind": "notice", "text": msg("pii_notice", lang)}

        try:
            # 0. a person is handling this conversation: the bot stays quiet
            if live.is_live(conv):
                yield {"type": "live_ack"}
                return
            # 0b. slurs, hate speech or strong swear words: one calm fixed reply, before the search, the AI model
            # and any hand-over. It never repeats the visitor's words and shows no sources.
            if is_offensive(text):
                reply = msg("offensive", lang)
                m = self._add(conv, "assistant", reply, kind="blocked")
                yield {"type": "final", "kind": "blocked", "text": reply, "sources": [], "message_id": m.id,
                       "handoff_offer": False}
                return
            # 1. hand-over state machine
            if conv.handoff_state == "clarify":
                conv.clarify_answer = text
                conv.handoff_state = "collect"
                self._add(conv, "assistant", msg("clarify_thanks", lang), kind="handoff")
                for ev in self._contact_events(conv, msg("clarify_thanks", lang)):
                    yield ev
                return
            if conv.handoff_state == "collect":
                # The form is still on screen and is sent through its own button. Typing a new question
                # means the visitor moved on: answer it instead of showing the form again.
                conv.handoff_state = "none"

            # 1b. conversation commands in plain words: end the chat, start a new one, rework the last answer
            from app.nlp import commands

            last_bot = next((m for m in reversed(conv.messages[:-1]) if m.role in ("assistant", "system")), None)
            if commands.is_end(text, after_anything_else=bool(last_bot and last_bot.kind == "idle_check")):
                bye = msg("bye_closed", lang)
                m = self._add(conv, "assistant", bye, kind="closed")
                live.close(self.session, conv, "visitor")  # really closed, like the "end chat" button
                yield {"type": "final", "kind": "closed", "text": bye, "sources": [], "message_id": m.id,
                       "handoff_offer": False, "closed": True}
                return
            if commands.is_new_chat(text):
                live.close(self.session, conv, "visitor")
                yield {"type": "reset"}  # the widget clears the window (and asks for the ID again if it must)
                return
            how = commands.rework(text)
            prev = next((m for m in reversed(conv.messages[:-1]) if m.role == "assistant"), None) if how else None
            if prev is not None and prev.kind == "answer" and prev.sources:
                done = False
                async for ev in self._rework(conv, text, prev, how):
                    done = True
                    yield ev
                if done:
                    return

            # 2. triggers
            repeats = self._repeats_since_handoff(conv) if repeat else 0
            if self.site.handoff.enabled:
                if is_explicit_request(text):
                    for ev in self.start_handoff(conv, "explicit_request"):
                        yield ev
                    return
                # The same question asked again is searched once more first (the visitor may have fixed a typo,
                # or the site may answer the new wording); only if it is still not answered is a person offered.
                # Angry wording is offered a person right away.
                self._offer_person_if_unanswered = repeats >= 2
                if is_frustrated(text, 0, unanswered=conv.abstentions or 0):
                    for ev in self.start_handoff(conv, "frustration"):
                        yield ev
                    return

            # 2b. a click on one of our own "maybe this interests you" questions: a complete question, searched on
            # the page it came from first, with no rewriting (the same way it was checked before it was offered)
            if offer:
                picked = self._offer_results(offer)
                if picked:
                    style = "fact" if FACT_RE.search(text) else ""
                    async for ev in self._generate(conv, text, picked, style=style):
                        yield ev
                    return

            # 3. "hi", "thanks", "bye": a friendly reply, no search and no sources. The message is taken
            # apart first: "קוראים לי מקסים, איך יוצרים קשר?" is a name plus a question.
            core, visitor = smalltalk.take_apart(text)
            if not visitor:
                visitor = self._answer_to_name_question(conv, text)
                if visitor:
                    conv.visitor_name = visitor[:64]
                    reply = (f"נעים מאוד, {visitor}! 😊 במה אפשר לעזור?" if lang == "he"
                             else f"Nice to meet you, {visitor}! 😊 How can I help?")
                    m = self._add(conv, "assistant", reply, kind="tool")
                    yield {"type": "final", "kind": "tool", "text": reply, "sources": [], "message_id": m.id,
                           "handoff_offer": False, "show_menu": False}
                    return
            if visitor:
                conv.visitor_name = visitor[:64]
            # 3-. "שלום מאמי", "אהלן יזלמה": a greeting and a way of calling someone. A short neutral greeting, with no
            # search and no AI (which guessed a subject from the slang: "יזלמה" became a question about building).
            if not visitor and smalltalk.greeting_only(text, self._site_words()):
                reply = smalltalk.reply("greeting", lang, name=self.bot.persona.bot_name, visitor=conv.visitor_name)
                m = self._add(conv, "assistant", reply, kind="smalltalk")
                yield {"type": "final", "kind": "smalltalk", "text": reply, "sources": [], "message_id": m.id,
                       "handoff_offer": False, "show_menu": self.bot.menu_enabled}
                return
            # 3a. what a model cannot know by itself (time, date, a sum) or who the bot is: answered by code,
            # always right. Found by pattern or by meaning (example sentences), before the website search.
            tool_kind = intents.by_pattern(text) or (intents.by_pattern(core) if core and core != text else None) \
                or intents.detect(core or text, self.embedder)
            if tool_kind:
                from app.chat import human

                if tool_kind == "interesting":
                    results = self.interesting_passages()
                    if results:
                        ask = (f"ספר בחום ובקצרה 3 עד 4 דברים מעניינים על {self.site.name}, כרשימה, בלי להזכיר קטעים "
                               "או מקורות, ובסוף שאל אם הגולש רוצה לשמוע עוד על אחד מהם." if lang == "he" else
                               f"Share 3-4 short interesting facts about {self.site.name} from the passages, as a list, "
                               "and ask if the visitor wants to hear more about one of them.")
                        async for ev in self._generate(conv, ask, results):
                            yield ev
                        return
                if tool_kind in human.PATTERNS:
                    last = next((m.text for m in reversed(conv.messages[:-1]) if m.role == "assistant"
                                 and m.kind in ("answer", "tool", "general")), None)
                    reply = human.reply(tool_kind, lang, bot_name=self._bot_name(lang), site_name=self._display_name(lang),
                                        visitor=conv.visitor_name, last_answer=last, handoff=self.site.handoff.enabled)
                else:
                    reply = None
                reply = reply or tools.answer(tool_kind, lang, tz=tz, text=core or text, bot_name=self._bot_name(lang),
                                     site_name=self._display_name(lang), topics=[m.label for m in self.bot.menu if getattr(m, "label", "")],
                                     handoff=self.site.handoff.enabled,
                                     examples=self.example_questions() if tool_kind == "capabilities" else None,
                                     page_topics=self.page_topics(lang=lang) if tool_kind == "capabilities" else None)
                if reply:
                    m = self._add(conv, "assistant", reply, kind="tool")
                    yield {"type": "final", "kind": "tool", "text": reply, "sources": [], "message_id": m.id,
                           "handoff_offer": tool_kind == "you_knew" and self.site.handoff.enabled,
                           "show_menu": tool_kind == "capabilities" and self.bot.menu_enabled}
                    return
            kind = smalltalk.classify(text) or (smalltalk.classify(core) if core != text else None)
            if not kind and visitor and len(core.split()) <= 1 and core.strip(" ,.!") in ("", visitor):
                kind = "intro"
            from app.nlp.profanity import is_rude

            if is_rude(text) and (kind or ("?" not in text and len(text.split()) <= 10)):
                kind = "insult"  # calm fixed reply; the AI is not given swear words to echo back
            if kind:
                reply = None
                if self.bot.persona.social_ai:
                    from app.chat.social import social_reply

                    self._release()
                    reply = await social_reply(self.llm, kind, text, lang, self.bot.persona.bot_name, self._display_name(lang),
                                               conv.visitor_name, self._history(conv))
                reply = reply or smalltalk.reply(kind, lang, name=self.bot.persona.bot_name, visitor=conv.visitor_name)
                m = self._add(conv, "assistant", reply, kind="smalltalk")
                yield {"type": "final", "kind": "smalltalk", "text": reply, "sources": [], "message_id": m.id,
                       "handoff_offer": kind in ("insult", "identity") and self.site.handoff.enabled,
                       "show_menu": kind in ("greeting", "yes", "intro", "chat") and self.bot.menu_enabled}
                return

            # 4a. a button the bot offered in its question back ("ספר לי על X"): that page, for sure
            picked = self._picked_suggestion(conv, text)
            if picked:
                results = self._overview_passages(picked)
                async for ev in self._generate(conv, text, results, style="overview"):
                    yield ev
                return

            # 4. understanding, search, answer (or a question back, or a person)
            async for ev in self._answer(conv, text, core or text, user_msg, hidden):
                yield ev
        except (asyncio.CancelledError, GeneratorExit):
            # Stopped from outside (server shutting down): nothing more is sent. Yielding "done" below would
            # swallow the stop (and Python refuses a yield after GeneratorExit).
            cancelled = True
            raise
        except Exception as exc:  # noqa: BLE001
            # Whatever failed, the session may hold a half-done write: it is rolled back BEFORE anything else is
            # written (otherwise every next write fails with "PendingRollbackError").
            self.session.rollback()
            if isinstance(exc, ConversationGone) or not self._still_exists(conv_id):
                # Deleted from the dashboard (or ended with "new chat") while the answer was being written: nothing
                # to save it into. The visitor is told the chat ended; no error, no traceback.
                gone = True
                log.info("conversation %s was deleted while it was being answered", conv_id)
                yield {"type": "final", "kind": "closed", "text": msg("closed_just_now", lang), "sources": [],
                       "handoff_offer": False, "closed": True}
            else:
                log.exception("chat error")
                try:
                    self._add(conv, "assistant", msg("error", lang), kind="error")
                except Exception:  # noqa: BLE001  (the error reply is shown even if it cannot be saved)
                    self.session.rollback()
                    log.warning("could not save the error reply", exc_info=True)
                yield {"type": "final", "kind": "error", "text": msg("error", lang), "sources": [], "handoff_offer": True}
        finally:
            if not gone:
                try:
                    self._write()
                except Exception:  # noqa: BLE001  (the visitor already has the answer; never fail after it)
                    self.session.rollback()
                    log.warning("could not save the end of the conversation", exc_info=True)
            if not cancelled:
                yield {"type": "done"}

    async def _answer(self, conv: Conversation, text: str, core: str, user_msg: Message,
                      hidden: bool) -> AsyncIterator[dict]:
        """The answering path (see app/chat/understand.py and Retriever.search). Hand-over: an explicit
        request and frustration were handled before (step 2); a wish for a person found here starts the same
        hand-over; a question the site does not answer goes through _abstain (a question back with the
        closest topics first, then a person after repeated misses, with the summary for the agent and the
        contact card). Without a language model (offline) the understanding step is skipped: the message is
        searched as written and the extractive answer is used."""
        from app.chat import understand
        from app.nlp.commands import is_creative_request

        lang = conv.language
        if is_creative_request(core):
            # A poem, a story, a joke: not what this bot is for, and the model would fill it with "facts" about the
            # organisation that the site never wrote. A short polite no, without searching.
            name = self._display_name(lang)
            reply = (f"את זה אני לא יודע לעשות 😊 אני כאן כדי לעזור בנושאים של {name}. אפשר לשאול אותי כל דבר על {name}."
                     if lang == "he" else f"That's not something I can do 😊 I'm here to help with {name}. "
                     f"Ask me anything about {name}.")
            m = self._add(conv, "assistant", reply, kind="smalltalk")
            yield {"type": "final", "kind": "smalltalk", "text": reply, "sources": [], "message_id": m.id,
                   "handoff_offer": False, "show_menu": self.bot.menu_enabled}
            return
        t0 = time.perf_counter()
        self.stage = "understanding"
        self._release()
        # only the organisation's name ("מילגם"), never the bot's full name ("מילגם בוטי בוט של מילגם")
        u = await understand.understand(self.llm, core, site_name=self._display_name(lang), names=self._display_name(lang),
                                         lang=lang, history=self._history(conv), timeout=self.settings.v2_understand_timeout)
        if u.intent == "person" and self.site.handoff.enabled:
            for ev in self.start_handoff(conv, "explicit_request"):
                yield ev
            return
        queries = u.queries(core)
        judge = u.question or core
        if not u.ok:  # the understanding failed: a follow-up ("ואיך מתקבלים אליו") is read with the question before it
            prev = next((m.text for m in reversed(conv.messages[:-1]) if m.role == "user"), "")
            if prev and prev.strip() != core.strip():
                judge = f"{prev.strip()} {core}"
                queries.append(judge)
        if hidden:  # the "[... hidden]" placeholders are not words to search for
            queries = [q for q in (strip_pii_labels(q) for q in queries) if q.strip()]
        user_msg.search_query = u.question if u.ok and u.question.strip() != text.strip() else None
        # Saved before the search: unsaved, the search's first read would open a write that stays open while the
        # re-ranker works (seconds on a CPU, more when the index is built), and a scan's save waited for it until
        # "database is locked".
        self._release()
        self.stage = "search"
        if u.parts and u.intent not in ("chat", "person"):
            # Several separate questions in one message: each is searched on its own, so every one of them gets
            # passages (one search for the whole message gave all its places to the most specific question).
            clean = (lambda q: strip_pii_labels(q) if hidden else q)
            pairs = [(clean(p), clean(s)) for p, s in zip(u.parts, u.part_searches or [""] * len(u.parts))]
            pairs = [(p, s) for p, s in pairs if p.strip()]
            parts = [p for p, _ in pairs]
            self.language = lang
            results, flags = await asyncio.to_thread(self._search_parts, parts, [s for _, s in pairs],
                                                     [clean(q) for q in u.searches])
            log.info("several questions: %d, answered on the site: %s", len(parts),
                     [i + 1 for i, ok in enumerate(flags) if ok])
            self.trace.update(parts=parts, phrases=[s for _, s in pairs], found=flags)
            if any(flags):
                self.parts = parts
                async for ev in self._generate(conv, text, results, int((time.perf_counter() - t0) * 1000),
                                               style="multi", understood=u.question if u.ok else "", parts=parts,
                                               unanswered=[i + 1 for i, ok in enumerate(flags) if not ok]):
                    yield ev
                return
            # none of them is on the site: the message is handled as one question below (a question back, a person)
        # In a worker thread: the re-ranker can take seconds on a CPU, and meanwhile the server (other chats,
        # the dashboard) must keep answering.
        found = await asyncio.to_thread(self.retriever.search, self.site.id, queries, judge_query=judge,
                                        knowledge=self.bot.knowledge_mode, language=lang)
        results, confidence, judged = found.results, found.confidence, found.judged
        offline = self.llm.name.startswith("offline")
        loose = is_loose_words(core) and not (u.ok and u.question.strip() != core.strip() and is_full_question(u.question))
        gate = found.gate(offline, loose=loose)
        retrieval_ms = int((time.perf_counter() - t0) * 1000)
        log.info("search: %d wording(s), confidence %.3f (%s, gate %.2f)", len(queries), confidence,
                 "re-ranker" if judged else "hybrid", gate)
        name = self._display_name(lang)
        offtopic = (f"זו שאלה מעניינת, אבל אני כאן כדי לעזור בנושאים של {name} 😊 אפשר לשאול אותי כל דבר על {name}."
                    if lang == "he" else f"Interesting question, but I'm here to help with {self.site.name} 😊 "
                    f"Ask me anything about {self.site.name}.")
        if found.answers(offline, loose=loose):
            style = "fact" if FACT_RE.search(u.question or core) else ""
            if topic_request(core):
                style = "overview"
                results = self._overview_passages(results)
            # The understanding said this is not about the site: an answer that shares (almost) nothing with the
            # passages came from the model's own knowledge, so it is not given.
            async for ev in self._generate(conv, text, results, retrieval_ms, style=style,
                                           understood=u.question if u.ok else "",
                                           ungrounded_reply=offtopic if u.ok and u.intent != "site" else None):
                yield ev
            return

        # The site does not answer it. What the message is decides what a person at the desk would do.
        if u.intent == "chat":
            from app.chat.social import social_reply
            from app.nlp.profanity import is_rude

            self._release()
            reply = await social_reply(self.llm, "chat", text, lang, self.bot.persona.bot_name, self._display_name(lang),
                                       conv.visitor_name, self._history(conv))
            reply = reply or smalltalk.reply("insult" if is_rude(text) else "chat", lang,
                                             name=self.bot.persona.bot_name, visitor=conv.visitor_name)
            m = self._add(conv, "assistant", reply, kind="smalltalk", retrieval_ms=retrieval_ms)
            yield {"type": "final", "kind": "smalltalk", "text": reply, "sources": [], "message_id": m.id,
                   "handoff_offer": False, "show_menu": self.bot.menu_enabled}
            return
        if u.intent == "other":
            reply = offtopic
            m = self._add(conv, "assistant", reply, kind="smalltalk", retrieval_ms=retrieval_ms)
            yield {"type": "final", "kind": "smalltalk", "text": reply, "sources": [], "message_id": m.id,
                   "handoff_offer": False, "show_menu": self.bot.menu_enabled}
            return
        # "general" (and anything else): the site does not answer it, so the bot says so. It never answers from
        # the model's own knowledge: on another organisation's site that knowledge is about someone else.
        for ev in self._abstain(conv, confidence, results, retrieval_ms=retrieval_ms,
                                near=gate / 3 if judged else None):
            yield ev

    async def _translated(self, answer: str, language: str) -> str:
        """The answer in the conversation's language, its facts and citations kept ("" when that fails)."""
        name = LANGUAGE_NAMES.get(language, language)
        system = (f"You translate a chatbot's answer into {name}. Keep every citation like [1] exactly where it is, "
                  "keep **bold**, bullets, numbers, names, phone numbers and links unchanged. Write only the translation.")
        try:
            out = (await asyncio.wait_for(self.llm.complete(system, answer), timeout=40)).strip()
        except Exception as exc:  # noqa: BLE001
            log.info("translation failed: %s", str(exc)[:120])
            return ""
        if not out or NO_ANSWER in out or has_foreign_script(out) or wrong_language(out, language):
            log.info("translation not used (still not %s)", language)
            return ""
        log.info("the answer was translated into %s", language)
        self.trace["translated"] = True
        return out

    async def _answer_found_parts(self, text: str, language: str, passages, parts: list[str], unanswered: list[int],
                                  understood: str) -> str:
        """A small model sometimes answers "not found" for the whole message because ONE of its questions is not on
        the site. It is asked again with only the questions that are found; the line for each missing one is
        written here, so nothing in the request invites it to give up ("" when it gives up again)."""
        found = [p for i, p in enumerate(parts, 1) if i not in unanswered]
        missing = [p for i, p in enumerate(parts, 1) if i in unanswered]
        if not found:
            return ""
        self.trace["gave_up"] = True
        log.warning("several questions: the model answered none; asking again for the %d found on the site", len(found))
        req = GenerationRequest(question=found[0] if len(found) == 1 else text, language=language,
                                site_name=self._display_name(language), passages=passages, history=[],
                                style="multi" if len(found) > 1 else "", parts=found if len(found) > 1 else [],
                                understood=understood if len(found) > 1 else "")
        try:
            again = "".join([d async for d in self.llm.stream(req)]).strip()
        except Exception as exc:  # noqa: BLE001
            log.info("asking again failed: %s", str(exc)[:120])
            return ""
        if not again or NO_ANSWER in again or has_foreign_script(again):
            return ""
        nothing = "לא מצאתי על זה מידע באתר." if language == "he" else "This is not on the website."
        if len(found) == 1 and not again.lstrip().startswith(("-", "*", "•")):
            again = f"- **{found[0]}** {again}"
        lines = [again] + [f"- **{p}** {nothing}" for p in missing]
        return "\n".join(lines)

    PER_PART = 4  # passages for each separate question of a message
    MAX_PASSAGES_MULTI = 10

    def _search_parts(self, parts: list[str], phrases: list[str] | None = None,
                      general: list[str] | None = None) -> tuple[list[RetrievedChunk], list[bool]]:
        """Each separate question searched on its own, with its own gate: its best passages and whether the site
        answers it. The passages of all of them together, in the order of the questions, without repeats.
        Searched with the question, its own search phrase in the website's words (the model wrote it after the
        PART: "who manages the department" -> "head of the department") and the message's general search phrases
        as more candidates when a re-ranker judges every candidate against this question alone (judge_query), so a
        passage that answers another part does not take its place."""
        phrases = list(phrases or [])
        from app.retrieval.retriever import get_reranker

        # Without a re-ranker the closeness of the best wording decides, so the message's general phrases (which
        # may match another part) would make a part look answered: only the part's own wordings are used then.
        extra = [q for q in (general or []) if q.strip()] if get_reranker() is not None else []
        offline = self.llm.name.startswith("offline")
        results: list[RetrievedChunk] = []
        seen: set[str] = set()
        flags: list[bool] = []
        for i, part in enumerate(parts):
            own = phrases[i].strip() if i < len(phrases) and phrases[i] else ""
            queries = list(dict.fromkeys([part] + ([own] if own else []) + extra))
            found = self.retriever.search(self.site.id, queries, k=self.PER_PART, judge_query=part,
                                          knowledge=self.bot.knowledge_mode, language=self.language)
            ok = found.answers(offline, loose=False)
            flags.append(ok)
            for r in found.results if ok else []:
                if r.chunk.id not in seen:
                    seen.add(r.chunk.id)
                    results.append(r)
        return results[: self.MAX_PASSAGES_MULTI], flags

    REWORK = {
        "shorter": ("fact", "Say your previous answer again, much shorter: only the main point, in one or two sentences."),
        "simpler": ("short", "Explain your previous answer again in simple, everyday words, as to someone new to the "
                             "subject. Keep every fact exactly as it is."),
        "longer": ("overview", "Expand your previous answer with more of the details written in the passages. If the "
                               "passages have nothing more, say so in one sentence."),
    }

    async def _rework(self, conv: Conversation, text: str, prev: Message, how: str) -> AsyncIterator[dict]:
        """"Shorter" / "simpler" / "more details" on the last answer: the same pages it came from, the same
        question, and the instruction. No new search, so the context is never lost. Nothing is yielded when
        the pages of that answer are gone (the message is then handled as a normal question)."""
        from app.knowledge.index import index_cache

        urls = [s_.get("url") for s_ in prev.sources or [] if s_.get("url")]
        index = index_cache.get(self.session, self.site.id, self.embedder)
        own = [c for u in dict.fromkeys(urls) for c in index.chunks if c.origin != "ai" and c.url == u][:8]
        if not own:
            return
        before = conv.messages[:conv.messages.index(prev)]
        asked = next((m.search_query or m.text for m in reversed(before) if m.role == "user"), "")
        style, instruction = self.REWORK[how]
        question = f"{asked}\n\n[The visitor now asks: \"{text}\". {instruction}]\nYour previous answer:\n{prev.text}"
        log.info("rework of the last answer (%s), from %d passages of %d page(s)", how, len(own), len(set(urls)))
        results = [RetrievedChunk(c, 1.0, 1.0, 1.0) for c in own]
        async for ev in self._generate(conv, question, results, 0, style=style):
            yield ev

    def _bot_name(self, lang: str = "he") -> str:
        title = getattr(self.site.widget, "title", "") or ""
        if isinstance(title, dict):
            title = title.get(lang) or title.get("he") or ""
        return self.bot.persona.bot_name or title

    def page_topics(self, n: int = 5, lang: str = "he") -> list[str]:
        """Titles of real pages of the site, when the AI has not written example questions yet."""
        from app.db.models import Page

        rows = self.session.scalars(select(Page.title).where(Page.site_id == self.site.id, Page.content_type == "html",
                                                             Page.status == "ok", ~Page.url.contains("#"))
                                    .order_by(func.random()).limit(20)).all()
        out = []
        for t in rows:
            parts = [p.strip() for p in re.split(r"\s+[|\-–]\s+", t or "") if p.strip() and p.strip() != self.site.name]
            t = parts[0] if parts else ""
            if (lang == "he") != bool(re.search(r"[\u05d0-\u05ea]", t)):
                continue  # topics in the language of the conversation
            if 2 <= len(t) <= 40 and t != self.site.name and t not in out and "דף הבית" not in t:
                out.append(t)
        return out[:n]

    def related_questions(self, question: str, urls: list[str], conv: Conversation, n: int = 3,
                          answer: str = "", titles: list[str] | None = None) -> list[str]:
        return [o["q"] for o in self.related_offers(question, urls, conv, n, answer, titles)]

    # "Maybe this interests you": how close an offered question must be to what the visitor is asking about now
    # (0..1 on the site's scale). Below it nothing is offered: no offer beats an unrelated one.
    OFFER_MIN = 0.45
    OFFER_POOL = 10  # pages (by closeness to the topic) whose questions are considered

    def _offer_candidates(self, topic: str, urls: list[str]) -> list[dict]:
        """Questions the bot can answer that are close to the topic of the conversation, closest first: the AI's
        questions of every page and the knowledge card's questions ("מה שעות הפעילות של X?"). Each with its
        page and its closeness (rel)."""
        from app.knowledge.embeddings import to_unit_relevance
        from app.knowledge.index import index_cache

        index = index_cache.get(self.session, self.site.id, self.embedder)
        pool = [i for i, c in enumerate(index.chunks) if c.origin == "ai" or c.topic == "profile"]
        if not pool or not topic.strip():
            return []
        try:
            tvec = np.asarray(self.embedder.embed_documents([topic])[0], dtype=np.float32)
        except Exception:  # noqa: BLE001
            return []
        scale = index.scale
        chunk_rel = to_unit_relevance(index.matrix[pool] @ tvec, self.embedder, scale)
        order = [pool[i] for i in np.argsort(-chunk_rel)[: self.OFFER_POOL * 2]]
        answered_pages = {u.split("#")[0] if "#profile-" not in u else u for u in urls}
        cands: list[dict] = []
        for i in order:
            c = index.chunks[i]
            if c.topic == "profile":
                qs = [(c.heading or "").split("?")[0].strip() + "?"]
            else:
                qs = [line[2:].strip() for line in c.text.splitlines() if line.startswith("- ")][:4]
            for q in qs:
                if 8 <= len(q) <= 90 and q.endswith("?") and q not in [x["q"] for x in cands]:
                    cands.append({"q": q, "page_id": c.page_id, "url": c.url,
                                  "same_page": c.url.split("#")[0] in answered_pages or c.url in answered_pages})
            if len({x["page_id"] for x in cands}) >= self.OFFER_POOL:
                break
        if not cands:
            return []
        try:
            vecs = np.asarray(self.embedder.embed_documents([x["q"] for x in cands]), dtype=np.float32)
        except Exception:  # noqa: BLE001
            return []
        rel = to_unit_relevance(vecs @ tvec, self.embedder, scale)
        for x, r in zip(cands, rel):
            x["rel"] = float(r)
        cands.sort(key=lambda x: -x["rel"])
        return cands

    def related_offers(self, question: str, urls: list[str], conv: Conversation, n: int = 3,
                       answer: str = "", titles: list[str] | None = None, understood: str = "") -> list[dict]:
        """"Maybe this interests you": what a visitor would naturally ask next about the SAME subject. After "what
        is the phone?" that is the opening hours, the address, the faults line; never a tender of 2026 or a
        thank-you letter. The candidates are the site's own questions (the AI's questions of the pages and the
        knowledge card), ranked by closeness to what the visitor asked and was told; only close ones are offered
        (up to n, and none rather than unrelated ones), each one the bot can answer, not one the answer already
        covered or the visitor already asked."""
        if not urls:
            return []
        asked = [set(tokenize(m.text)) for m in conv.messages if m.role == "user"] + [set(tokenize(question))]
        from app.knowledge.enrich import about_the_page, page_covers

        # What the answer already covered: its words and its sources' titles. The organisation's own name is
        # left out of the comparison (it is in every question). "איזה שירותים מציעה מילגם?" right after an
        # answer that listed all the services is not a new question.
        names = set(tokenize(f"{self.site.name} {self._display_name()}"))
        said = (set(tokenize(answer)) | set(tokenize(" ".join(titles or [])))) - names
        said_vecs = None
        if answer and not self.embedder.name.startswith("hashing"):
            try:
                lines = [l for l in split_sentences(strip_citations(answer)) if len(tokenize(l)) >= 2][:12]
                said_vecs = self.embedder.embed_documents([question] + lines) if lines else None
            except Exception:  # noqa: BLE001
                said_vecs = None

        def already_answered(q: str) -> bool:
            words = set(tokenize(q)) - names
            if words and len(words & said) >= max(1, round(0.67 * len(words))):
                return True
            if said_vecs is not None:
                v = self.embedder.embed_query(q)
                if float(np.max(said_vecs @ v)) >= 0.8:  # (almost) the same meaning as the question or a line
                    return True
            return False

        # The subject now: the question as understood ("מה מספר הטלפון של מי יבנה?") and the start of the answer.
        gist = " ".join(split_sentences(strip_citations(answer or ""))[:2])
        topic = f"{understood or question}\n{gist}".strip()
        known_numbers = set(re.findall(r"\d{2,}", f"{question} {understood} {answer}"))
        strict = not self.embedder.name.startswith("hashing")  # (the tests' word-hash vectors have no meaning)
        page_texts: dict[str, str] = {}
        out = []
        for c in self._offer_candidates(topic, urls):
            q = c["q"]
            if strict and c.get("rel", 0.0) < self.OFFER_MIN:
                break  # sorted: the rest are further away from the subject
            if q in [o["q"] for o in out] or about_the_page(q) or c["page_id"] in [o["page_id"] for o in out]:
                continue  # one question per page, for variety
            if set(re.findall(r"\d{2,}", q)) - known_numbers:
                continue  # a specific tender, date or case ("מכרז 04.2026") the visitor did not ask about
            words = set(tokenize(q))
            if any(len(words & a) >= max(2, int(0.6 * len(words))) for a in asked):
                continue  # (almost) the same as something already asked
            if already_answered(q):
                continue  # the answer just given already covers it
            if not page_covers(q, page_texts.setdefault(c["page_id"], self._page_text(c["page_id"]))):
                continue  # the page does not talk about it (e.g. wages): it could not be answered
            offer = {"q": q, "page_id": c["page_id"], "url": c["url"]}
            found = self._offer_results(offer)
            if not found:
                continue  # never offer a question the bot would then answer "not found"
            # The passage that answers it must itself hold the question's words (not only somewhere on the page),
            # and is kept with the offer: a click is answered from exactly that passage.
            best = next((r for r in found[:3] if page_covers(q, r.chunk.text, need=0.5)), None)
            if best is None:
                continue
            offer["chunk_id"] = best.chunk.id
            out.append(offer)
            if len(out) >= n:
                break
        return out

    def _picked_suggestion(self, conv: Conversation, text: str) -> list[RetrievedChunk] | None:
        """When the visitor clicked (or typed) one of the topics the bot just offered, the passages of that page."""
        from app.knowledge.index import index_cache

        last = next((m for m in reversed(conv.messages[:-1]) if m.role == "assistant"), None)
        if last is None or last.kind != "clarify_topic" or not last.sources:
            return None
        t = text.strip()
        pick = next((p for p in last.sources if p.get("q") == t or p.get("title") == t), None)
        if pick is None:
            return None
        index = index_cache.get(self.session, self.site.id, self.embedder)
        own = [c for c in index.chunks if c.origin != "ai" and (c.page_id == pick.get("page_id") or c.url == pick.get("url"))]
        return [RetrievedChunk(c, 1.0, 1.0, 1.0) for c in own[:8]] or None

    def _overview_passages(self, results: list[RetrievedChunk], limit: int = 8) -> list[RetrievedChunk]:
        """The best page's passages in their order (a whole picture of the topic), then the other results."""
        from app.knowledge.index import index_cache

        if not results:
            return results
        top = results[0]
        index = index_cache.get(self.session, self.site.id, self.embedder)
        same = [c for c in index.chunks if c.page_id and c.page_id == top.chunk.page_id and c.origin != "ai"][:6]
        out, seen = [], set()
        for c in same:
            out.append(RetrievedChunk(c, top.relevance, top.dense, top.sparse))
            seen.add(c.id)
        for r in results:
            if r.chunk.id not in seen:
                out.append(r)
                seen.add(r.chunk.id)
        return out[:limit]

    def _page_text(self, page_id: str) -> str:
        return "\n".join(self.session.scalars(select(Chunk.text).where(Chunk.page_id == page_id,
                                                                        Chunk.origin.is_(None))).all())

    def _offer_results(self, offer: dict) -> list[RetrievedChunk] | None:
        """The passages for an offered question, searched on the page it came from first. Used BOTH to decide
        whether to offer it and to answer it when clicked, so an offered question is one the bot answers."""
        try:
            # the same check as when it was offered (without the re-ranker: quick, and the same verdict)
            found = self.retriever.search(self.site.id, offer["q"], k=20, knowledge=self.bot.knowledge_mode,
                                          rerank=False)
        except Exception:  # noqa: BLE001
            return None
        results = found.results
        own = [r for r in results if r.chunk.page_id == offer.get("page_id") and r.chunk.origin != "ai"]
        if offer.get("chunk_id"):  # the passage it was offered from, first
            own.sort(key=lambda r: r.chunk.id != offer["chunk_id"])
        if not own or own[0].relevance < found.gate(self.llm.name.startswith("offline")):
            return None  # the page it came from must answer it itself
        rest = [r for r in results if r not in own and r.chunk.origin != "ai"]
        return (own + rest)[: self.settings.retrieval_top_k]


    def _clicked_offer(self, conv: Conversation, text: str) -> dict | None:
        """The visitor clicked (or typed exactly) one of the questions offered under the last answer."""
        last = next((m for m in reversed(conv.messages) if m.role == "assistant"), None)
        if last is None or not last.offered:
            return None
        t = " ".join(text.split())
        return next((o for o in last.offered if " ".join(o.get("q", "").split()) == t), None)

    def _can_answer(self, question: str) -> bool:
        """Search only (no AI): would this question pass the relevance gate?"""
        try:
            found = self.retriever.search(self.site.id, question, knowledge=self.bot.knowledge_mode, rerank=False)
        except Exception:  # noqa: BLE001
            return False
        return found.answers(self.llm.name.startswith("offline"))

    def interesting_passages(self, n: int = 4) -> list[RetrievedChunk]:
        """Passages from different pages of the site, news and stories first: material for "tell me something
        interesting". Different pages each time."""
        import random

        from app.knowledge.index import index_cache

        index = index_cache.get(self.session, self.site.id, self.embedder)
        by_page: dict[str, list] = {}
        for c in index.chunks:
            if c.origin == "ai" or c.is_pdf or "#" in c.url or len(c.text) < 120 or c.topic == "profile":
                continue
            by_page.setdefault(c.page_id or c.url, []).append(c)
        if not by_page:
            return []
        story = re.compile(r"חדשות|כתבה|סיפור|בוגר|הישג|פרס|אירוע|news|story|award|event", re.I)
        pages = list(by_page.values())
        random.shuffle(pages)
        pages.sort(key=lambda cs: 0 if story.search(cs[0].page_title + " " + cs[0].url) else 1)
        picks = [max(cs, key=lambda c: len(c.text)) for cs in pages[:n]]
        return [RetrievedChunk(c, 1.0, 1.0, 0.0) for c in picks]

    def example_questions(self, n: int = 4) -> list[str]:
        """Real questions this bot can answer: the ones the AI wrote for the site's pages (one per page)."""
        import random

        rows = self.session.scalars(select(Chunk).where(Chunk.site_id == self.site.id, Chunk.origin == "ai")
                                    .order_by(func.random()).limit(25)).all()
        out, pages = [], set()
        for c in rows:
            if c.page_id in pages:
                continue
            qs = [l[2:].strip() for l in c.text.splitlines() if l.startswith("- ") and 8 <= len(l) <= 80 and l.rstrip().endswith("?")]
            if qs:
                out.append(random.choice(qs))
                pages.add(c.page_id)
            if len(out) >= n:
                break
        return out

    def _abstain(self, conv: Conversation, relevance: float, results: list[RetrievedChunk], *,
                 retrieval_ms: int | None = None, generation_ms: int | None = None,
                 near: float | None = None) -> list[dict]:
        conv.abstentions += 1
        lang = conv.language
        # Said differently each time, like a person would, and never a guess.
        variants = NO_ANSWER_VARIANTS.get(lang) or NO_ANSWER_VARIANTS["en"]
        said = sum(1 for m in conv.messages if m.role == "assistant" and m.kind == "abstain")
        text = variants[said % len(variants)] if said else msg("no_answer", lang)
        # Not sure what was meant: ask, like a person would, with the closest topics as buttons,
        # instead of passing the visitor to a person right away.
        sources, suggest = [], []
        titles, picks = [], []
        offline = self.llm.name.startswith("offline")
        if near is None:  # v2 passes its own (the re-ranker's scale)
            near = (self.settings.min_relevance if offline else self.settings.min_relevance_llm) * 0.7
        for r in results:
            # only pages that almost matched: a question back about unrelated pages would only confuse
            if r.relevance < near or r.dense < self.settings.min_dense_relevance + 0.1 or "#" in r.chunk.url \
                    or not r.chunk.url.startswith("http"):
                continue
            t = (r.citation.get("title") or "").split(" | ")[0].split(" - ")[0].strip()
            generic = {"דף הבית", "בית", "ראשי", "עמוד הבית", "home", "homepage", "home page", "main",
                       self._display_name("he"), "אודות", "about", "צור קשר", "contact"}
            if t and t != self.site.name and t.lower() not in generic and t not in titles and len(t) <= 50:
                titles.append(t)
                picks.append({"url": r.chunk.url, "title": t, "page_id": r.chunk.page_id})
            if len(titles) >= 3:
                break
        asked_before = any(m.role == "assistant" and m.kind == "clarify_topic" for m in conv.messages[-4:])
        last_q = next((m.text for m in reversed(conv.messages) if m.role == "user"), "")
        # a complete question was understood: "I'm not sure I understood" would be odd (and untrue) there
        clear_question = bool(last_q) and is_full_question(last_q)
        if titles and not asked_before and not clear_question:
            text = ("לא בטוח שהבנתי למה התכוונת. אולי זה קשור לאחד מאלה?" if lang == "he" else
                    "I'm not sure I understood. Is it about one of these?")
            suggest = [(f"ספר לי על {t}" if lang == "he" else f"Tell me about {t}") for t in titles]
            for p_, q_ in zip(picks, suggest):
                p_["q"] = q_
            conv.abstentions -= 1  # a question back is not a miss
            m = self._add(conv, "assistant", text, kind="clarify_topic", relevance=relevance, sources=picks,
                          retrieval_ms=retrieval_ms, generation_ms=generation_ms)
            return [{"type": "final", "kind": "clarify", "text": text, "sources": [], "message_id": m.id,
                     "suggest": suggest, "handoff_offer": self.site.handoff.enabled}]
        m = self._add(conv, "assistant", text, kind="abstain", relevance=relevance,
                      retrieval_ms=retrieval_ms, generation_ms=generation_ms)
        events = [{"type": "final", "kind": "abstain", "text": text, "sources": sources, "message_id": m.id,
                   "handoff_offer": self.site.handoff.enabled}]
        if self.site.handoff.enabled and (conv.abstentions >= self.settings.max_abstentions_before_handoff
                                          or getattr(self, "_offer_person_if_unanswered", False)) \
                and conv.handoff_state not in ("collect", "clarify", "handed_off"):
            topics = [r.chunk.topic for r in results[:3] if r.chunk.topic]
            conv.abstentions = 0  # offered once; offered again only after more misses in a row
            events += self.start_handoff(conv, "no_answer", topics)
        return events


    async def _generate(self, conv: Conversation, text: str, results: list[RetrievedChunk],
                        retrieval_ms: int | None = None, style: str = "", understood: str = "",
                        ungrounded_reply: str | None = None, parts: list[str] | None = None,
                        unanswered: list[int] | None = None) -> AsyncIterator[dict]:
        self.stage = "writing the answer"
        passages = [Passage(i + 1, r.citation["title"], r.chunk.url, r.chunk.text) for i, r in enumerate(results)]
        req = GenerationRequest(question=text, language=conv.language, site_name=self._display_name(conv.language),
                                passages=passages, history=self._history(conv, answers_only=True), visitor_name=conv.visitor_name or "",
                                style=style, understood=understood, parts=list(parts or []),
                                unanswered=list(unanswered or []))

        self._release()  # nothing open while the model writes
        answer, held = "", ""
        released = False
        t0 = time.perf_counter()
        async for delta in self.llm.stream(req):
            answer += delta
            if not self.settings.stream_answers:
                continue  # the answer is shown once it is checked: never written and then taken back
            if has_foreign_script(answer):
                continue  # broken output: stop streaming it (retried below)
            if not released:
                held += delta
                # Hold back the beginning until we know it is not the NO_ANSWER marker.
                if NO_ANSWER.startswith(held.strip()) and len(held.strip()) < len(NO_ANSWER):
                    continue
                if held.strip().startswith(NO_ANSWER):
                    continue
                released = True
                yield {"type": "token", "text": held}
            else:
                yield {"type": "token", "text": delta}

        broken = has_foreign_script(answer)
        # A question in English answered in Hebrew (Hebrew passages pull a small model along), or the other way
        # round: asked again once. The offline answerer only quotes the passages, so it is not asked again.
        other_language = (not broken and not self.llm.name.startswith("offline")
                          and wrong_language(answer, conv.language))
        if broken or other_language:
            log.warning("the answer is %s; asking again", "in another script" if broken else
                        f"not in the conversation's language ({conv.language})")
            first = answer
            retry = GenerationRequest(
                question=f"{text}\n(Answer only in {LANGUAGE_NAMES.get(conv.language, 'Hebrew')}, using only the passages.)",
                language=conv.language, site_name=self._display_name(conv.language), passages=passages, history=[],
                style=style, parts=list(parts or []), unanswered=list(unanswered or []))
            try:
                answer = "".join([d async for d in self.llm.stream(retry)])
            except Exception as exc:  # noqa: BLE001
                log.info("retry failed: %s", str(exc)[:120])
                answer = ""
            if has_foreign_script(answer):
                answer = ""  # still broken: treated as "no answer" below
            if other_language and (not answer or wrong_language(answer, conv.language)):
                # Still the other language: a small model translates far better than it answers in another
                # language than its passages. The facts and the [n] citations stay; if this fails too, the facts
                # in the other language beat no answer at all.
                answer = await self._translated(first, conv.language) or first
        if parts and (NO_ANSWER in answer or not answer.strip()):
            answer = await self._answer_found_parts(text, conv.language, passages, parts, unanswered or [],
                                                    understood) or answer
        generation_ms = int((time.perf_counter() - t0) * 1000)
        answer = remove_invalid_citations(answer.strip(), len(passages))
        context = "\n".join(p.text for p in passages)
        if answer and NO_ANSWER not in answer:
            # Facts are checked exactly: every number, time, date, phone and email of the answer must be in
            # the passages. A line with an invented fact is removed; nothing real left -> "not found".
            missing = unsupported_facts(answer, context, text)
            if missing:
                log.info("guardrail: facts that are not in the passages: %s", missing)
                answer = drop_unsupported_fact_lines(answer, context, text) or ""
        answer = visible_answer(answer)  # never an empty bubble, never a "Sources:" line with nothing above it
        answer = trim_bold(answer)  # a whole sentence in bold: only the key facts are bold
        faith = faithfulness(answer, context) if NO_ANSWER not in answer else 0.0
        if ungrounded_reply and answer and NO_ANSWER not in answer and faith < self.settings.v2_min_overlap:
            # the message is not about the site and the answer shares nothing with the passages: it came from
            # the model's own knowledge, so it is not given
            log.info("not a site question and the answer shares nothing with the passages (%.2f): not given. "
                     "The answer was: %s", faith, answer.replace("\n", " | ")[:300])
            m = self._add(conv, "assistant", ungrounded_reply, kind="smalltalk", retrieval_ms=retrieval_ms,
                          generation_ms=generation_ms)
            yield {"type": "final", "kind": "smalltalk", "text": ungrounded_reply, "sources": [],
                   "message_id": m.id, "handoff_offer": False, "show_menu": self.bot.menu_enabled}
            return
        if answer and NO_ANSWER not in answer and not cited_numbers(answer) and faith < self.settings.v2_min_overlap:
            # no source cited and (almost) no word of the passages: not an answer from the site
            log.info("guardrail: an answer without sources that shares nothing with the passages (%.2f): not given. "
                     "The answer was: %s", faith, answer.replace("\n", " | ")[:300])
            answer = NO_ANSWER
        # The wording is not blocked (the facts were checked exactly above); the word overlap is recorded with
        # the answer, so the end-to-end report shows whether answers stay close to the site.
        if answer and NO_ANSWER not in answer and faith < self.settings.min_faithfulness_with_fact_check:
            log.info("low word overlap with the passages (%.2f), kept: facts were checked", faith)
        if NO_ANSWER in answer or not answer:
            log.info("guardrail: abstain (no_answer=%s, faithfulness=%.2f); the answer was: %s",
                     NO_ANSWER in answer, faith, answer.replace("\n", " | ")[:400])
            for ev in self._abstain(conv, results[0].relevance, results, retrieval_ms=retrieval_ms,
                                    generation_ms=generation_ms):
                yield ev
            return

        nums = cited_numbers(answer) or [1]
        sources = []
        for n in nums:
            p = passages[n - 1]
            sources.append({"n": n, "url": p.url, "title": p.title})
        conv.answered += 1
        conv.abstentions = 0  # counts "not found" answers in a row: an answer starts again from zero
        m = self._add(conv, "assistant", answer, kind="answer", sources=sources, relevance=results[0].relevance,
                      faithfulness=faith, retrieval_ms=retrieval_ms, generation_ms=generation_ms)
        self._release()  # the answer is saved before the suggestions are looked up (no write held meanwhile)
        try:  # suggestions are extra: a failure there never costs the visitor the answer
            offers = self.related_offers(text, [s_["url"] for s_ in sources], conv, answer=answer,
                                         titles=[s_["title"] for s_ in sources], understood=understood)
        except Exception:  # noqa: BLE001
            log.exception("could not choose the suggestions")
            offers = []
        m.offered = offers or None
        yield {"type": "final", "kind": "answer", "text": answer, "sources": sources, "message_id": m.id,
               "handoff_offer": False, "related": [o["q"] for o in offers]}
