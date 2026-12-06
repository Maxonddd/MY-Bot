"""Request / response models for the HTTP API."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from app.handoff.tickets import ContactDetails


class ChatRequest(BaseModel):
    site_key: str
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: Optional[str] = None
    page_url: str = ""
    tz: str = Field(default="", max_length=64)  # the visitor's time zone name, e.g. "Asia/Jerusalem"
    # the widget's id for this message: a connection that was cut fetches the answer by it (app/chat/turns.py)
    request_id: Optional[str] = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class HandoffRequest(BaseModel):
    site_key: str
    conversation_id: str


class IdentifyRequest(BaseModel):
    site_key: str
    id_number: str = Field(min_length=1, max_length=20)
    name: str = Field(default="", max_length=64)
    conversation_id: Optional[str] = None
    page_url: str = Field(default="", max_length=2000)


class MenuRequest(BaseModel):
    site_key: str
    item_id: str = Field(min_length=1, max_length=32)
    conversation_id: Optional[str] = None
    page_url: str = Field(default="", max_length=2000)


class LiveSend(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    text: str = Field(default="", max_length=4000)


class AgentHeartbeat(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    available: bool = True


class HandoffSubmit(BaseModel):
    site_key: str
    conversation_id: str
    contact: ContactDetails


class FeedbackRequest(BaseModel):
    site_key: str
    conversation_id: str
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=1000)


class DocumentUpload(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=1, max_length=28_000_000)  # about 20 MB of file


class ProbeRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)


class FaqCreate(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    answer: str = Field(min_length=2, max_length=4000)


class MessageFeedbackRequest(BaseModel):
    site_key: str
    conversation_id: str
    message_id: str
    helpful: bool
    reason: str = Field(default="", max_length=1000)


class TicketDelete(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=1000)


class TicketUpdate(BaseModel):
    status: Optional[str] = Field(default=None, pattern="^(open|in_progress|resolved)$")
    agent_note: Optional[str] = Field(default=None, max_length=5000)


class IngestRequest(BaseModel):
    force: bool = False
    full: bool = False  # read every page again (default: quick update, only new and changed pages)


class QuickSiteRequest(BaseModel):
    url: str = Field(min_length=4, max_length=2000)
    name: Optional[str] = None
    max_pages: Optional[int] = Field(default=None, ge=1)  # empty = the whole site
    language: Optional[str] = Field(default=None, pattern="^(he|en)$")
    ingest: bool = True
