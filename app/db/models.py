"""Database models (SQLAlchemy 2.0). SQLite by default; any SQLAlchemy URL works."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator):
    """Stores times in UTC and always returns timezone-aware values. SQLite keeps no time zone, so
    without this the API would send "12:00" with no offset and browsers would show it as local time."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        return value

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value


SEALED = "v1:"  # the start of a value encrypted with the server key (app/api/mfa.py: seal)


class SealedText(TypeDecorator):
    """A personal detail kept encrypted with the server key (data/access.key) and read back as plain text, so a
    copy of the database alone does not reveal it. Values written by older versions (plain) are read as they are,
    and encrypted at start-up (app/db/session.py). If the server key changed it reads as "" (asked again)."""

    impl = String(200)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if not value or str(value).startswith(SEALED):
            return value
        from app.api.mfa import seal

        return seal(str(value))

    def process_result_value(self, value, dialect):
        if not value or not value.startswith(SEALED):
            return value
        from app.api.mfa import unseal

        return unseal(value) or ""


class ContactJSON(TypeDecorator):
    """A ticket's contact details (JSON) with the ID number in it encrypted the same way (SealedText)."""

    impl = JSON
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if isinstance(value, dict) and value.get("id_number") and not str(value["id_number"]).startswith(SEALED):
            from app.api.mfa import seal

            value = {**value, "id_number": seal(str(value["id_number"]))}
        return value

    def process_result_value(self, value, dialect):
        if isinstance(value, dict) and str(value.get("id_number") or "").startswith(SEALED):
            from app.api.mfa import unseal

            value = {**value, "id_number": unseal(value["id_number"]) or ""}
        return value


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    pass


class Page(Base):
    """A crawled web page or PDF document."""

    __tablename__ = "pages"
    __table_args__ = (Index("ix_pages_site_url", "site_id", "url", unique=True),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    site_id: Mapped[str] = mapped_column(String(64), index=True)
    url: Mapped[str] = mapped_column(String(2048))
    title: Mapped[str] = mapped_column(String(512), default="")
    # html | pdf (crawled) | faq | upload (knowledge base added in the dashboard)
    content_type: Mapped[str] = mapped_column(String(32), default="html")
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    # the learning tried this version of the page and found nothing to ask (a gallery, a list of links, only a
    # widget's text): it does not count as "left to learn" until the page changes
    ai_skipped_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # hash of the text the passages were cut from (the page without the site's repeated menu/footer lines)
    clean_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_modified: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # what the server said about this version of the page, for the next update: "send it only if it changed"
    etag: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    http_last_modified: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    status: Mapped[str] = mapped_column(String(16), default="ok")  # ok | error | removed
    read_mode: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)  # plain | browser
    coverage: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # share of the visible text stored

    chunks: Mapped[list["Chunk"]] = relationship(back_populates="page", cascade="all, delete-orphan")


class Chunk(Base):
    """A passage of a page, with metadata and its embedding."""

    __tablename__ = "chunks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    site_id: Mapped[str] = mapped_column(String(64), index=True)
    page_id: Mapped[str] = mapped_column(ForeignKey("pages.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text)
    heading: Mapped[str] = mapped_column(String(512), default="")
    url: Mapped[str] = mapped_column(String(2048))
    page_title: Mapped[str] = mapped_column(String(512), default="")
    topic: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    audience: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    valid_until: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    language: Mapped[str] = mapped_column(String(8), default="he")
    embedding: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    embedding_model: Mapped[str] = mapped_column(String(128), default="")
    # Contextual retrieval: a sentence the AI wrote that places this passage in its page ("from the history page
    # of X, about its founding years"). Used for searching only (with its own embedding), never shown or quoted.
    context: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ctx_embedding: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    # None: text of the page itself. "ai": questions the page answers, written by the AI during the scan
    # to help search; never shown to visitors or given to the answering model.
    origin: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)

    page: Mapped[Page] = relationship(back_populates="chunks")


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    site_id: Mapped[str] = mapped_column(String(64), index=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    language: Mapped[str] = mapped_column(String(8), default="he")
    page_url: Mapped[str] = mapped_column(String(2048), default="")
    # Hand-over state machine: none -> clarify -> collect -> handed_off
    handoff_state: Mapped[str] = mapped_column(String(16), default="none")
    handoff_reason: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    handoff_department: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    clarify_answer: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    abstentions: Mapped[int] = mapped_column(Integer, default=0)
    answered: Mapped[int] = mapped_column(Integer, default=0)
    csat: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    csat_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Live chat with a human agent: none -> waiting -> live -> ended
    live_state: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    live_agent: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # the person whose chat the visitor's stars at the end rate (the last agent who wrote in this conversation)
    rated_agent: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # the bot's own test question (check questions, the end-to-end report): deleted right after, and never shown
    # in the dashboard or counted, even for the few seconds it exists
    internal: Mapped[bool] = mapped_column(Boolean, default=False)
    live_requested_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    last_activity_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    # Closing: by the visitor, an agent, or automatically after the visitor stopped answering
    closed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True, index=True)
    closed_by: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)  # visitor | agent | auto
    visitor_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)  # "קוראים לי מקסים"
    # organisation bots (access "identify" / "employees"): the ID the visitor gave before the chat opened.
    # Kept encrypted with the server key (SealedText).
    visitor_id_number: Mapped[Optional[str]] = mapped_column(SealedText(), nullable=True)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", order_by="Message.created_at"
    )
    tickets: Mapped[list["Ticket"]] = relationship(back_populates="conversation")

    @property
    def handed_off(self) -> bool:
        return self.handoff_state == "handed_off"


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))  # user | assistant | agent (live chat) | system
    author: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)  # agent messages: who wrote it
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    kind: Mapped[str] = mapped_column(String(16), default="text")  # text | answer | abstain | handoff | clarify
    sources: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    relevance: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    faithfulness: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    is_repeat: Mapped[bool] = mapped_column(Boolean, default=False)
    # user messages: the standalone search query used for retrieval (after rewriting follow-ups)
    search_query: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # bot answers: the "maybe this interests you" questions offered with it, each with the page it came from,
    # so a click on one is recognised by the server (not rewritten, not a repeat, searched on its page first)
    offered: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    # bot answers: visitor feedback (1 = helpful, -1 = not helpful) and response times
    rating: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    rating_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    retrieval_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    generation_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class Ticket(Base):
    """A hand-over ticket sent to a human agent (spec: Lead/Ticket)."""

    __tablename__ = "tickets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    site_id: Mapped[str] = mapped_column(String(64), index=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    department_id: Mapped[str] = mapped_column(String(64), default="")
    reason: Mapped[str] = mapped_column(String(32), default="")  # no_answer | explicit_request | frustration
    contact: Mapped[dict] = mapped_column(ContactJSON(), default=dict)  # the ID number in it is encrypted
    summary: Mapped[str] = mapped_column(Text, default="")
    actions_taken: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | in_progress | resolved
    agent_note: Mapped[str] = mapped_column(Text, default="")
    notified: Mapped[bool] = mapped_column(Boolean, default=False)

    conversation: Mapped[Conversation] = relationship(back_populates="tickets")


class User(Base):
    """A person who signs in to the dashboard. Roles: admin (everything, including users), manager
    (everything for their bots, can add agents), agent (tickets and live chats of their bots)."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(128), default="")
    password_hash: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(16), default="agent")
    bots: Mapped[list] = mapped_column(JSON, default=list)  # site ids; empty = all bots
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_login: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    # the newest "what's new" version this user closed (app/changelog.json): the pop-up shows only what came after
    seen_changelog: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # two-step sign-in (app/api/mfa.py): the secret encrypted with the server key, a new one waiting for its first
    # code, the last step used (no code twice), and the hashes of the unused recovery codes
    totp_secret: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    totp_pending: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_last_step: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    recovery_codes: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)


class BlockedIP(Base):
    """An address (or a range, e.g. 1.2.3.0/24) blocked from the whole server, from the dashboard ("אבטחה")."""

    __tablename__ = "blocked_ips"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    ip: Mapped[str] = mapped_column(String(64), unique=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class UserSession(Base):
    __tablename__ = "user_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    # the last request with this session: none for 2 hours ends it (app/api/auth.py). Sessions from before this
    # column have none, and end at once: everyone signs in again once after the update.
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    # where it was signed in from: shown in "הפרופיל שלי" (the user's devices) and to admins
    ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)


class AuditEvent(Base):
    """One sensitive action in the dashboard (app/api/audit.py)."""

    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    action: Mapped[str] = mapped_column(String(40), index=True)
    actor: Mapped[str] = mapped_column(String(64), default="", index=True)  # user name ("" = not signed in)
    actor_id: Mapped[str] = mapped_column(String(32), default="")
    target: Mapped[str] = mapped_column(String(120), default="")  # a user name, a bot id, an address
    detail: Mapped[str] = mapped_column(String(500), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    device: Mapped[str] = mapped_column(String(80), default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=True)


class LearningReport(Base):
    """What the AI learned about a bot's site and how well the bot answers, measured after learning."""

    __tablename__ = "learning_reports"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    site_id: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)


class SiteSettings(Base):
    """Settings edited in the dashboard (bot persona, topic menu, knowledge source mode).
    The site YAML holds the technical configuration; these values are layered on top of it."""

    __tablename__ = "site_settings"

    site_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    site_id: Mapped[str] = mapped_column(String(64), index=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running | done | failed
    pages_seen: Mapped[int] = mapped_column(Integer, default=0)
    pages_changed: Mapped[int] = mapped_column(Integer, default=0)
    pages_removed: Mapped[int] = mapped_column(Integer, default=0)
    pages_skipped: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # quick update: unchanged, not read
    read_mode: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)  # plain | browser
    pages_browser: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # pages read in the browser
    coverage: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # average share of visible text stored
    chunks_total: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")


class CheckQuestion(Base):
    """A question the bot answered well (👍, or added by hand): asked again after every change, so an
    answer that worked and stopped working is noticed at once."""
    __tablename__ = "check_questions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    site_id: Mapped[str] = mapped_column(String(64), index=True)
    question: Mapped[str] = mapped_column(Text)
    good_answer: Mapped[str] = mapped_column(Text, default="")  # the answer that was approved
    origin: Mapped[str] = mapped_column(String(16), default="like")  # like | manual
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_result: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)  # ok | changed | broken
    last_answer: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)


class CheckRun(Base):
    """One run of all the check questions of a bot."""
    __tablename__ = "check_runs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    site_id: Mapped[str] = mapped_column(String(64), index=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    reason: Mapped[str] = mapped_column(String(32), default="manual")  # manual | scan | learning | new_version
    version: Mapped[str] = mapped_column(String(64), default="")
    total: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[int] = mapped_column(Integer, default=0)
    changed: Mapped[int] = mapped_column(Integer, default=0)
    broken: Mapped[int] = mapped_column(Integer, default=0)
    details: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)


class AllowedPerson(Base):
    """Who may use an organisation bot (access "employees"). Only a keyed hash of the ID number is kept, never
    the number itself: the list can confirm an ID it is given, but cannot be read back as a list of IDs."""
    __tablename__ = "allowed_people"
    __table_args__ = (UniqueConstraint("site_id", "id_hash", name="uq_allowed_person"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site_id: Mapped[str] = mapped_column(String(64), index=True)
    id_hash: Mapped[str] = mapped_column(String(64))
    added_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class SiteFrame(Base):
    """Lines that repeat on most pages of a site (menu, footer, widgets), found by the last scan. Taken out of
    every page before it is cut into passages; kept so a quick update, which reads few pages, still knows them."""
    __tablename__ = "site_frames"

    site_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    lines: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class AgentProfile(Base):
    """How a person who answers live chats appears to visitors: a picture and a short title. Agents sign in by
    name (see app/chat/live.py), so the name is the key."""
    __tablename__ = "agent_profiles"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    # the dashboard account this profile belongs to (None: the built-in ADMIN_TOKEN sign-in, or an older profile)
    user_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    title: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    avatar: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # a small image as a data: URL
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class AgentRating(Base):
    """The visitor's stars for the PERSON who handled the chat, asked right when that person ends it. Kept apart
    from the stars for the bot (Conversation.csat), so one never overwrites or blurs the other."""
    __tablename__ = "agent_ratings"
    __table_args__ = (UniqueConstraint("conversation_id", "agent", name="uq_agent_rating"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(String(32), index=True)
    site_id: Mapped[str] = mapped_column(String(64), index=True)
    agent: Mapped[str] = mapped_column(String(128), index=True)
    rating: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
