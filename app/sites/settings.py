"""Bot settings edited in the dashboard, per site: persona, topic menu (automations) and which
knowledge the bot answers from. Stored in the `site_settings` table and layered over the YAML.
"""
from __future__ import annotations

import re
import threading
import uuid
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.db.models import SiteSettings
from app.sites.schemas import SiteConfig, localize

KnowledgeMode = Literal["site", "kb", "kb_first"]
MenuAction = Literal["ask", "answer", "handoff", "form"]

KNOWLEDGE_MODES = {
    "site": "רק מהאתר",
    "kb": "רק ממאגר המידע",
    "kb_first": "מאגר המידע קודם, ואז האתר",
}
MAX_AVATAR_CHARS = 300_000  # an uploaded avatar is kept as a data URL (~200 KB image)


class Persona(BaseModel):
    bot_name: str = Field(default="", max_length=60)            # empty = the site's widget title
    subtitle: str = Field(default="הנציג הווירטואלי שלך", max_length=80)
    avatar: str = Field(default="", max_length=MAX_AVATAR_CHARS)  # emoji, https URL or data:image/...
    welcome: str = Field(default="", max_length=1000)           # empty = the site's welcome text
    beta_badge: bool = False
    beta_label: str = Field(default="בהרצה", max_length=20)
    show_times: bool = True
    sound: bool = True  # a soft chime when a reply arrives
    social_ai: bool = True  # natural AI replies to hello / thanks / "my name is" (never facts)
    general_ai: bool = False  # no longer used: the bot answers only from the site (kept so saved settings load)
    primary_color: str = Field(default="", max_length=9)
    position: Literal["", "right", "left"] = ""

    @field_validator("avatar")
    @classmethod
    def _avatar(cls, v: str) -> str:
        v = v.strip()
        if not v or len(v) <= 8 or v.startswith(("https://", "http://", "data:image/")):
            return v  # empty, an emoji (a few characters), a link or an uploaded image
        raise ValueError("avatar must be an emoji, an image link or an uploaded image")

    @field_validator("primary_color")
    @classmethod
    def _color(cls, v: str) -> str:
        if v and not re.fullmatch(r"#[0-9A-Fa-f]{6}", v):
            raise ValueError("colour must look like #0E7C66")
        return v


class MenuItem(BaseModel):
    """One button of the topic menu.
    ask:     sends `question` to the bot as if the visitor typed it
    answer:  replies with a fixed `text`, optionally with a link button (`url`, `link_label`)
    handoff: passes the conversation to a person in `department` (live chat or contact form)
    form:    shows `text`, collects contact details and opens a ticket for `department`"""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    label: str = Field(min_length=1, max_length=60)
    enabled: bool = True
    action: MenuAction = "ask"
    question: str = Field(default="", max_length=300)
    text: str = Field(default="", max_length=2000)
    url: str = Field(default="", max_length=500)
    link_label: str = Field(default="", max_length=40)
    department: str = Field(default="", max_length=64)

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        v = v.strip()
        if v and not v.startswith(("https://", "http://", "tel:", "mailto:")):
            raise ValueError("link must start with https://, http://, tel: or mailto:")
        return v


class BotSettings(BaseModel):
    persona: Persona = Field(default_factory=Persona)
    menu_enabled: bool = False
    menu_prompt: str = Field(default="באיזה נושא תרצו לקבל מידע?", max_length=200)
    menu: list[MenuItem] = Field(default_factory=list, max_length=20)
    knowledge_mode: KnowledgeMode = "kb_first"
    # who may talk to the bot (app/access.py): anyone / an ID number first / only IDs on the uploaded list
    access: Literal["open", "identify", "employees"] = "open"
    ai_enrich: bool = True  # after each scan, the AI learns the site: knowledge card, page questions, report
    # Paths the learning skips (archives, council protocols...): those pages stay searchable, they only get no AI
    # questions and no context sentences. Chosen in the dashboard, often from the suggested areas.
    learn_exclude: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("learn_exclude")
    @classmethod
    def _learn_exclude(cls, v: list[str]) -> list[str]:
        from app.ingestion.crawler import clean_exclude

        return clean_exclude(v)  # "/" alone (the whole site) is refused
    # Pages read in one scan (0 = the server's default, CRAWLER_MAX_PAGES). When it is reached the scan ends, the pages
    # read are kept, and nothing the bot knew is removed.
    max_pages: int = Field(default=0, ge=0, le=50000)
    # Inactivity: ask "anything else?" after idle_ask_minutes of silence, close idle_close_minutes later
    auto_close: bool = True
    idle_ask_minutes: int = Field(default=3, ge=1, le=120)
    idle_close_minutes: int = Field(default=3, ge=1, le=120)
    # Privacy (app/privacy.py): conversations whose last message is older than this are deleted with their tickets
    # (0 = kept forever). One still handled (an open ticket, a live chat) waits until it is done.
    keep_conversations_days: int = Field(default=180, ge=0, le=3650)


_cache: dict[str, BotSettings] = {}
_lock = threading.Lock()


def get_bot_settings(session: Session, site_id: str) -> BotSettings:
    with _lock:
        if site_id in _cache:
            return _cache[site_id]
    row = session.get(SiteSettings, site_id)
    try:
        settings = BotSettings.model_validate(row.data) if row and row.data else BotSettings()
    except Exception:  # noqa: BLE001  (an old or edited value must never break the bot)
        settings = BotSettings()
    with _lock:
        _cache[site_id] = settings
    return settings


def save_bot_settings(session: Session, site_id: str, settings: BotSettings) -> BotSettings:
    row = session.get(SiteSettings, site_id)
    data = settings.model_dump()
    if row is None:
        session.add(SiteSettings(site_id=site_id, data=data))
    else:
        row.data = data
    session.commit()
    with _lock:
        _cache[site_id] = settings
    return settings


def forget(site_id: str) -> None:
    with _lock:
        _cache.pop(site_id, None)


def delete_bot_settings(session: Session, site_id: str) -> None:
    row = session.get(SiteSettings, site_id)
    if row is not None:
        session.delete(row)
        session.commit()
    forget(site_id)


def _rude(text: str) -> bool:
    from app.nlp.profanity import is_rude

    return is_rude(text)


def widget_payload(site: SiteConfig, settings: BotSettings, lang: str) -> dict:
    """What the widget needs: YAML defaults, overridden by the dashboard settings."""
    w, p = site.widget, settings.persona
    title = p.bot_name or localize(w.title, lang)
    return {
        "site_name": site.name,
        "language": lang,
        "title": title,
        "subtitle": p.subtitle,
        "avatar": p.avatar,
        "beta_label": p.beta_label if p.beta_badge else "",
        "show_times": p.show_times,
        "sound": p.sound,
        "welcome": (p.welcome if p.welcome and not _rude(p.welcome) else "") or localize(w.welcome, lang),
        "suggestions": w.suggestions.get(lang, []),
        "primary_color": p.primary_color or w.primary_color,
        "position": p.position or w.position,
        "handoff_enabled": site.handoff.enabled,
        "access": settings.access,
        "menu_prompt": settings.menu_prompt if settings.menu_enabled else "",
        "menu": [{"id": m.id, "label": m.label, "action": m.action, "question": m.question}
                 for m in settings.menu if settings.menu_enabled and m.enabled],
    }
