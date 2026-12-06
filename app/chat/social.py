"""Natural replies to social messages (hello, thanks, "my name is...", "are you a bot?", insults).

Questions about information are answered only from the website, through retrieval and the guardrails.
Social messages carry no facts, so here the AI may write freely and warmly, under one strict rule: it
must not state anything about the organisation. A reply that looks like it does (numbers, addresses,
links, e-mails) or is too long is thrown away, and the fixed polite reply is used instead.
"""
from __future__ import annotations

import asyncio
import logging
import re

from app.chat.guardrails import has_foreign_script
from app.nlp.profanity import is_rude
from app.llm.prompts import LANGUAGE_NAMES, NO_ANSWER

log = logging.getLogger(__name__)

KIND_HINTS = {
    "greeting": "The visitor greeted you.",
    "thanks": "The visitor thanked you.",
    "bye": "The visitor is saying goodbye or has nothing more to ask.",
    "yes": "The visitor said yes: they want to ask something.",
    "intro": "The visitor introduced themselves.",
    "chat": "The visitor just wants to chat with you. Be friendly and a little playful, and gently ask what "
            "they would like to know.",
    "identity": "The visitor asked who or what you are. Say you are a digital assistant that answers from "
                "the website's information, and that they can ask for a person.",
    "insult": "The visitor is annoyed or rude. Stay kind and calm, apologise briefly for not helping well, "
              "and offer to try again or to pass them to a person.",
}

SYSTEM = (
    "You are {bot}, the friendly digital assistant of the website \"{site}\". The visitor's message is "
    "social, not a question about information. {hint}{visitor}\n"
    "Reply in {language}, in one or two short, warm, natural sentences, like a kind person at a front desk. "
    "Never guess what the visitor wants and never suggest a subject (do not ask \"a question about X?\"); "
    "slang or a nickname is not a topic. "
    "Never state any fact about the organisation or anything else: no numbers, dates, hours, prices, "
    "addresses, phone numbers, links or names of services. You may invite them to ask a question about "
    "\"{site}\". Do not use emojis more than once. Write exactly ONE reply, the one you would send: no "
    "options, no alternatives, no \"(or: ...)\", no notes in brackets. Reply with the message only."
)

MAX_CHARS = 280


# "שלום לך! כיצד אוכל לעזור? (או: ברוך הבא! מה מביא אותך לכאן היום?)": a small model sometimes offers
# alternatives, like a draft. Only the first version is sent.
_ALTERNATIVE = re.compile(r"\s*(?:\(|\[)?\s*(?:או|אוֹ|or|alternatively|alternative|option\s*\d*|גרסה\s*\d*|אפשרות\s*\d*)\s*[:：-].*$",
                          re.I | re.S)


def first_version(reply: str) -> str:
    r = re.split(r"\n\s*(?:או|or)\s*[:：]?\s*\n|\n\s*\n", reply or "", maxsplit=1)[0]  # a second paragraph / "or"
    r = _ALTERNATIVE.sub("", r).strip()
    r = re.sub(r"^(?:option|גרסה|אפשרות)\s*\d*\s*[:：]\s*", "", r, flags=re.I).strip()
    return r.strip('"').strip()


def acceptable(reply: str) -> bool:
    r = (reply or "").strip()
    return bool(r) and len(r) <= MAX_CHARS and NO_ANSWER not in r and not re.search(r"\d|@|https?://|www\.|\(\s*(?:או|or)\b", r, re.I) \
        and not has_foreign_script(r) and not is_rude(r)


async def social_reply(llm, kind: str, text: str, lang: str, bot_name: str, site_name: str,
                       visitor: str | None, history: list[dict], timeout: float = 15.0) -> str | None:
    """The AI's reply, or None (offline model, slow, or a reply that breaks the rules)."""
    if llm.name.startswith("offline") or is_rude(text):
        return None  # a rude message gets the calm fixed reply: a small model may echo the words back
    system = SYSTEM.format(bot=bot_name or "the assistant", site=site_name, hint=KIND_HINTS.get(kind, ""),
                           visitor=f" The visitor's name is {visitor}." if visitor else "",
                           language=LANGUAGE_NAMES.get(lang, "the visitor's language"))
    convo = "\n".join(f"{'Visitor' if m['role'] == 'user' else 'You'}: {m['content'][:200]}" for m in history[-4:])
    user = (f"Conversation so far:\n{convo}\n\n" if convo else "") + f"Visitor: {text}"
    try:
        out = await asyncio.wait_for(llm.complete(system, user), timeout=timeout)
    except Exception as exc:  # noqa: BLE001  (the fixed reply is always there)
        log.info("social reply skipped: %s", str(exc)[:120])
        return None
    out = first_version((out or "").replace("\ufffd", "").strip().strip('"').strip())
    if not acceptable(out):
        log.info("social reply rejected, using the fixed one: %r", out[:120])
        return None
    return out
