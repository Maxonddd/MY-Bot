"""Ticket creation (spec: "Lead/Ticket") with context transfer to the human agent."""
from __future__ import annotations

import asyncio

import logging
import re

from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Conversation, Ticket
from app.handoff.contact_card import build_contact_card
from app.handoff.notifier import get_email_channel, send_to_connectors
from app.llm.prompts import LANGUAGE_NAMES, SUMMARY_PROMPT
from app.llm.providers import get_llm
from app.sites.schemas import SiteConfig, localize

log = logging.getLogger(__name__)

PHONE_RE = re.compile(r"^\+?[0-9][0-9\- ]{7,15}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def valid_israeli_id(value: str) -> bool:
    digits = value.strip().zfill(9)
    if not digits.isdigit() or len(digits) != 9:
        return False
    total = 0
    for i, ch in enumerate(digits):
        n = int(ch) * (1 if i % 2 == 0 else 2)
        total += n if n < 10 else n - 9
    return total % 10 == 0


class ContactDetails(BaseModel):
    name: str = ""
    phone: str = ""
    email: str = ""
    id_number: str = ""
    preferred_channel: str = ""  # phone | email
    note: str = ""

    @field_validator("name", "note")
    @classmethod
    def _trim(cls, v: str) -> str:
        return v.strip()[:500]

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        v = v.strip()
        if v and not PHONE_RE.match(v):
            raise ValueError("invalid phone number")
        return v

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip()
        if v and not EMAIL_RE.match(v):
            raise ValueError("invalid email address")
        return v

    @field_validator("id_number")
    @classmethod
    def _id(cls, v: str) -> str:
        v = v.strip()
        if v and not valid_israeli_id(v):
            raise ValueError("invalid ID number")
        return v

    def check_required(self, fields: list[str]) -> list[str]:
        missing = [f for f in fields if f != "id_number" and not getattr(self, f)]
        if "phone" in fields and "email" in fields and (self.phone or self.email):
            missing = [m for m in missing if m not in ("phone", "email")]  # one way to reach is enough
        if "id_number" in fields and not self.id_number:
            missing.append("id_number")
        return missing


def transcript(conv: Conversation, limit: int = 40) -> str:
    lines = []
    for m in conv.messages[-limit:]:
        who = {"user": "Visitor", "assistant": "Bot"}.get(m.role, m.role)
        lines.append(f"{who}: {m.text}")
    return "\n".join(lines)


def _extractive_summary(conv: Conversation) -> str:
    user_msgs = [m.text for m in conv.messages if m.role == "user"]
    if not user_msgs:
        return ""
    he = conv.language == "he"
    first, last = user_msgs[0], user_msgs[-1]
    s = (f"הפונה שאל/ה: \"{first[:300]}\"." if he else f"Visitor asked: \"{first[:300]}\".")
    if last != first:
        s += (f" הודעה אחרונה: \"{last[:300]}\"." if he else f" Last message: \"{last[:300]}\".")
    if conv.clarify_answer:
        s += (f" הבהרה: \"{conv.clarify_answer[:300]}\"." if he else f" Clarification: \"{conv.clarify_answer[:300]}\".")
    return s


async def summarize(conv: Conversation) -> str:
    llm = get_llm()
    if llm.name.startswith("offline"):
        return _extractive_summary(conv)
    try:
        text = await llm.complete(
            "You write short, factual hand-over notes for support agents.",
            SUMMARY_PROMPT.format(language_name=LANGUAGE_NAMES.get(conv.language, "English"), transcript=transcript(conv)),
        )
        return text or _extractive_summary(conv)
    except Exception as exc:  # noqa: BLE001
        log.warning("LLM summary failed: %s", exc)
        return _extractive_summary(conv)


ACTION_TEXT = {
    "he": {"answered": "הבוט ענה לפי: {urls}", "site": "תוכן האתר", "abstain": "הבוט לא מצא תשובה באתר",
           "none": "הבוט לא נתן תשובה"},
    "en": {"answered": "Bot answered using: {urls}", "site": "site content", "abstain": "Bot found no answer on the site",
           "none": "No answer was given by the bot"},
}


def actions_taken(conv: Conversation) -> str:
    t = ACTION_TEXT.get(conv.language, ACTION_TEXT["en"])
    parts = []
    for m in conv.messages:
        if m.role != "assistant":
            continue
        if m.kind == "answer":
            urls = ", ".join(dict.fromkeys(s["url"] for s in (m.sources or [])[:3]))
            parts.append("- " + t["answered"].format(urls=urls or t["site"]))
        elif m.kind == "abstain":
            parts.append("- " + t["abstain"])
    return "\n".join(dict.fromkeys(parts)) or "- " + t["none"]


_background: set = set()


def ticket_payload(ticket: Ticket, site_name: str, link: str) -> dict:
    return {"id": ticket.id, "site": ticket.site_id, "site_name": site_name, "department": ticket.department_id,
            "reason": ticket.reason, "status": ticket.status, "contact": ticket.contact, "summary": ticket.summary,
            "actions_taken": ticket.actions_taken,
            "created_at": ticket.created_at.isoformat() if ticket.created_at else None, "link": link}


async def create_ticket(session: Session, site: SiteConfig, conv: Conversation, contact: ContactDetails) -> tuple[Ticket, dict | None]:
    dep = site.department(conv.handoff_department) or site.department(site.handoff.default_department)
    ticket = Ticket(
        site_id=site.id,
        conversation_id=conv.id,
        department_id=dep.id if dep else "",
        reason=conv.handoff_reason or "",
        contact=contact.model_dump(exclude_none=True),
        summary=await summarize(conv),
        actions_taken=actions_taken(conv),
    )
    session.add(ticket)
    session.flush()

    s = get_settings()
    link = f"{s.public_base_url.rstrip('/')}/admin/#ticket/{ticket.id}"
    to = (dep.email if dep and dep.email else "") or (dep.contact_card.email if dep and dep.contact_card else "")
    body = "\n".join([
        f"New hand-over from the {site.name} chatbot",
        f"Department: {localize(dep.name, conv.language) if dep else '-'}",
        f"Reason: {ticket.reason}",
        "",
        f"Name: {contact.name or '-'}",
        f"Phone: {contact.phone or '-'}",
        f"Email: {contact.email or '-'}",
        f"ID number: {'provided' if contact.id_number else '-'}",  # never sent by email
        f"Preferred channel: {contact.preferred_channel or '-'}",
        f"Visitor note: {contact.note or '-'}",
        "",
        "Summary:",
        ticket.summary,
        "",
        "Actions taken by the bot:",
        ticket.actions_taken,
        "",
        f"Full conversation and ticket: {link}",
    ])
    if to:
        ticket.notified = get_email_channel().deliver(to, f"[{site.name}] Chatbot hand-over #{ticket.id[:8]}", body)
    payload = ticket_payload(ticket, site.name, link)
    # In the background: the visitor does not wait for another system to answer.
    task = asyncio.get_running_loop().run_in_executor(None, send_to_connectors, "ticket.created", payload)
    _background.add(task)
    task.add_done_callback(_background.discard)
    conv.handoff_state = "handed_off"
    return ticket, build_contact_card(dep, conv.language)
