"""Delivery of hand-over tickets.

* Email notification service (spec): SMTP or console (development).
* Connectors: send every new ticket (and status changes) to another system. `WebhookConnector`
  posts JSON to any URL (WEBHOOK_URL): a CRM, Zapier/Make/n8n, or directly a Slack, Discord or
  Microsoft Teams channel. A specific CRM can implement `CRMConnector` and be added to `get_connectors`.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import smtplib
import ssl
from email.message import EmailMessage
from typing import Protocol

from app.config import get_settings

log = logging.getLogger(__name__)


class TicketChannel(Protocol):
    def deliver(self, to: str, subject: str, body: str) -> bool: ...


class ConsoleEmail:
    def deliver(self, to: str, subject: str, body: str) -> bool:
        log.info("EMAIL (console backend)\nTo: %s\nSubject: %s\n\n%s", to, subject, body)
        return True


class SMTPEmail:
    def __init__(self):
        self.s = get_settings()

    def deliver(self, to: str, subject: str, body: str) -> bool:
        s = self.s
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = s.email_from, to, subject
        msg.set_content(body)
        try:
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as server:
                if s.smtp_use_tls:
                    server.starttls(context=ssl.create_default_context())
                if s.smtp_user:
                    server.login(s.smtp_user, s.smtp_password)
                server.send_message(msg)
            return True
        except (OSError, smtplib.SMTPException) as exc:
            log.error("SMTP delivery to %s failed: %s", to, exc)
            return False


class CRMConnector(Protocol):
    """Receives tickets in another system. `event` is "ticket.created" or "ticket.updated"."""

    def open_case(self, ticket: dict) -> str | None: ...

    def notify(self, event: str, ticket: dict) -> bool: ...


STATUS_HE = {"open": "ממתינה", "in_progress": "בטיפול", "resolved": "טופלה"}


def chat_text(event: str, t: dict) -> str:
    """Short message for chat apps (Slack / Discord / Teams)."""
    c = t.get("contact") or {}
    who = c.get("name") or "פונה"
    reach = c.get("phone") or c.get("email") or ""
    if event == "ticket.updated":
        return f"פנייה של {who} עודכנה: {STATUS_HE.get(t.get('status'), t.get('status'))}. {t.get('link', '')}".strip()
    lines = [f"פנייה חדשה מהבוט של {t.get('site_name') or t.get('site')}",
             f"{who} {reach}".strip(), t.get("summary") or "", t.get("link") or ""]
    return "\n".join(x for x in lines if x)


class WebhookConnector:
    """POSTs each ticket event as JSON. With WEBHOOK_SECRET the body is signed:
    header X-Chatbot-Signature: sha256=<HMAC-SHA256 of the body>, so the receiver can verify it."""

    def __init__(self, url: str, secret: str = ""):
        self.url, self.secret = url, secret

    def _body(self, event: str, ticket: dict) -> dict:
        u = self.url.lower()
        if "hooks.slack.com" in u:
            return {"text": chat_text(event, ticket)}
        if "discord.com/api/webhooks" in u or "discordapp.com/api/webhooks" in u:
            return {"content": chat_text(event, ticket)[:1900]}
        if "webhook.office.com" in u or "logic.azure.com" in u:
            return {"text": chat_text(event, ticket)}
        safe = dict(ticket)
        if safe.get("contact"):
            safe["contact"] = {k: v for k, v in safe["contact"].items() if k != "id_number"}  # never sent out
        return {"event": event, "ticket": safe}

    def notify(self, event: str, ticket: dict) -> bool:
        import httpx

        raw = json.dumps(self._body(event, ticket), ensure_ascii=False, default=str).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": "SmartWebsiteChatBot/1.0",
                   "X-Chatbot-Event": event}
        if self.secret:
            headers["X-Chatbot-Signature"] = "sha256=" + hmac.new(self.secret.encode(), raw, hashlib.sha256).hexdigest()
        try:
            r = httpx.post(self.url, content=raw, headers=headers, timeout=10)
            if r.status_code >= 400:
                log.error("webhook %s answered HTTP %s: %s", event, r.status_code, r.text[:200])
                return False
            log.info("webhook %s sent (HTTP %s)", event, r.status_code)
            return True
        except httpx.HTTPError as exc:
            log.error("webhook %s failed: %s", event, exc)
            return False

    def open_case(self, ticket: dict) -> str | None:
        return ticket.get("id") if self.notify("ticket.created", ticket) else None


def get_email_channel() -> TicketChannel:
    return SMTPEmail() if get_settings().email_backend.lower() == "smtp" else ConsoleEmail()


def get_connectors() -> list[CRMConnector]:
    s = get_settings()
    return [WebhookConnector(s.webhook_url, s.webhook_secret)] if s.webhook_url else []


def send_to_connectors(event: str, ticket: dict) -> None:
    """Delivers a ticket event to every connector; failures are logged, never raised."""
    for connector in get_connectors():
        try:
            if event == "ticket.created":
                connector.open_case(ticket)
            else:
                connector.notify(event, ticket)
        except Exception as exc:  # noqa: BLE001
            log.error("connector %s failed: %s", type(connector).__name__, exc)
