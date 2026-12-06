"""Pydantic schemas describing a site configuration (config/sites/*.yaml)."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, field_validator

# A localized string: {"he": "...", "en": "..."} or a plain string used for all languages.
Localized = dict[str, str] | str


def localize(value: Localized | None, lang: str, fallback: str = "en") -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return value.get(lang) or value.get(fallback) or next(iter(value.values()), "")


class CrawlConfig(BaseModel):
    start_urls: list[str] = Field(default_factory=list)
    # More addresses for the same bot (another section, or another website): each is scanned under its
    # own address and path, and everything goes into this bot's knowledge.
    extra_urls: list[str] = Field(default_factory=list)
    include_paths: list[str] = Field(default_factory=lambda: ["/"])
    exclude_paths: list[str] = Field(default_factory=list)
    max_pages: Optional[int] = None
    include_pdfs: bool = False  # no longer used: files are never crawled, they are uploaded in the dashboard
    use_sitemap: bool = True
    refresh_interval_hours: float = 24.0
    # Optional per-site User-Agent (default: CRAWLER_USER_AGENT from .env).
    user_agent: Optional[str] = None
    # Skip files larger than this (protects against huge PDFs/videos).
    max_document_mb: float = 15.0
    # How pages are read: "auto" (a hidden browser, Crawl4AI when installed, only when the start page shows
    # more in it), "crawl4ai" / "browser" (always read pages in a hidden browser, like a visitor sees them)
    # or "plain" (download only, fastest).
    renderer: str = "auto"


class MetadataRule(BaseModel):
    """Tags chunks whose URL path starts with `path_prefix` (spec: topic, audience, validity)."""

    path_prefix: str
    topic: Optional[str] = None
    audience: Optional[str] = None
    valid_until: Optional[str] = None  # ISO date; expired chunks are not used for answers


class ContactCard(BaseModel):
    name: str
    role: str = ""
    phone: str = ""
    email: str = ""
    hours: str = ""
    address: str = ""


class Department(BaseModel):
    id: str
    name: Localized
    description: str = ""
    keywords: list[str] = Field(default_factory=list)
    email: str = ""
    clarify_question: Optional[Localized] = None
    contact_card: Optional[ContactCard] = None


class HandoffConfig(BaseModel):
    enabled: bool = True
    # Fields requested from the visitor before the ticket is created.
    collect_fields: list[str] = Field(default_factory=lambda: ["name", "phone", "email"])
    default_department: Optional[str] = None

    @field_validator("collect_fields")
    @classmethod
    def _known_fields(cls, v: list[str]) -> list[str]:
        allowed = {"name", "phone", "email", "id_number"}
        unknown = set(v) - allowed
        if unknown:
            raise ValueError(f"unknown collect_fields: {sorted(unknown)}")
        return v


class WidgetConfig(BaseModel):
    title: Localized = {"he": "עוזר האתר", "en": "Site assistant"}
    welcome: Localized = {
        "he": "שלום! אפשר לשאול אותי כל שאלה על האתר.",
        "en": "Hi! Ask me anything about this website.",
    }
    suggestions: dict[str, list[str]] = Field(default_factory=dict)
    primary_color: str = "#0E7C66"
    position: str = "right"  # right | left


class SiteConfig(BaseModel):
    id: str
    name: str
    public_key: str
    base_url: str
    allowed_origins: list[str] = Field(default_factory=list)
    default_language: str = "he"
    crawl: CrawlConfig = Field(default_factory=CrawlConfig)
    metadata_rules: list[MetadataRule] = Field(default_factory=list)
    widget: WidgetConfig = Field(default_factory=WidgetConfig)
    handoff: HandoffConfig = Field(default_factory=HandoffConfig)
    departments: list[Department] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _slug(cls, v: str) -> str:
        import re

        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,62}", v):
            raise ValueError("site id must be a lowercase slug")
        return v

    def department(self, dep_id: str | None) -> Department | None:
        for d in self.departments:
            if d.id == dep_id:
                return d
        return None
