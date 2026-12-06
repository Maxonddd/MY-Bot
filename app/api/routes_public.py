"""Public endpoints used by the embeddable widget."""
from __future__ import annotations

import re

from pydantic import BaseModel, Field

import uuid

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.api.schemas import (ChatRequest, FeedbackRequest, HandoffRequest, HandoffSubmit, IdentifyRequest,
                             MenuRequest, MessageFeedbackRequest)
from app.api.security import RateLimitDep, resolve_site
from app.chat import live, turns
from app.chat.service import ChatService
from app.db.models import Conversation, Message
from app.db.session import get_session
from app.nlp.pii import mask_pii
from app.sites.schemas import localize
from app.sites.settings import get_bot_settings, widget_payload

router = APIRouter(prefix="/api/v1", tags=["widget"])


def _conversation(session, site_id: str, conversation_id: str, identified: bool = True) -> Conversation:
    conv = session.get(Conversation, conversation_id)
    if conv is None or conv.site_id != site_id:
        raise HTTPException(404, "conversation not found")
    if identified:
        _require_identity(session, site_id, conv)
    return conv


def _require_identity(session, site_id: str, conv: Conversation | None) -> None:
    """An organisation bot (access "identify" / "employees") talks only after the visitor identified."""
    from app import access

    mode = get_bot_settings(session, site_id).access
    if access.needs_identity(mode, conv):
        raise HTTPException(403, {"identify_required": mode})


@router.post("/access/identify", dependencies=[RateLimitDep])
async def identify(body: IdentifyRequest, request: Request):
    """An organisation bot: the visitor's ID number before the chat opens. Returns the conversation to use."""
    from app import access
    from app.api.security import client_ip

    site = resolve_site(body.site_key, request)
    client = client_ip(request)
    with get_session() as session:
        mode = get_bot_settings(session, site.id).access
        if mode == "open":
            return {"ok": True, "conversation_id": body.conversation_id or None}
        wait = access.blocked_for(site.id, client)
        if wait:
            raise HTTPException(429, {"error": "too_many_tries", "retry_after": wait})
        id9 = access.normalize(body.id_number)
        if id9 is None:
            access.failed(site.id, client)
            raise HTTPException(422, {"error": "invalid_id"})
        if mode == "employees" and not access.is_allowed(session, site.id, id9):
            access.failed(site.id, client)
            raise HTTPException(403, {"error": "not_allowed"})
        conv = session.get(Conversation, body.conversation_id) if body.conversation_id else None
        if conv is None or conv.site_id != site.id or conv.closed_at is not None:
            conv = Conversation(site_id=site.id, language=site.default_language, page_url=(body.page_url or "")[:2000])
            session.add(conv)
        conv.visitor_id_number = id9
        if body.name and not conv.visitor_name:
            conv.visitor_name = mask_pii(body.name.strip()[:64])[0]
        session.commit()
        return {"ok": True, "conversation_id": conv.id}


@router.get("/widget-config")
def widget_config(request: Request, key: str = Query(...), lang: str | None = None):
    site = resolve_site(key, request)
    lang = lang if lang in ("he", "en") else site.default_language
    with get_session() as s:
        settings = get_bot_settings(s, site.id)
    return widget_payload(site, settings, lang)


def _lang(site, text: str) -> str:
    from app.nlp.text import detect_language

    try:
        return detect_language(text, site.default_language)
    except Exception:  # noqa: BLE001
        return site.default_language


@router.post("/chat")
async def chat(body: ChatRequest, request: Request):
    """Non-streaming variant (for integrations, bots and tests): returns the final message."""
    from app.api import limits
    from app.api.security import client_ip

    site = resolve_site(body.site_key, request)
    ip = client_ip(request)
    over = limits.check_chat(ip, site.id, body.conversation_id)
    if over:
        raise HTTPException(429, limits.polite(over, _lang(site, body.message))["text"],
                            headers={"Retry-After": "60" if over in ("minute", "conversation") else "3600"})
    session = get_session()
    try:
        handle = ChatService(session, site).handle(body.message, body.conversation_id, body.page_url, body.tz or None)
        events = [ev async for ev in limits.queued(handle, site.id, ip, _lang(site, body.message))]
    finally:
        session.close()
    busy = next((e for e in events if e.get("kind") == "limited"), None)
    if busy:
        raise HTTPException(503, busy["text"], headers={"Retry-After": "30"})
    gate = next((e for e in events if e["type"] == "identify_required"), None)
    if gate:
        raise HTTPException(403, {"identify_required": gate["mode"]})
    meta = next(e for e in events if e["type"] == "meta")
    # the hand-over step (its text is in the form or the choice bubble) is listed as a message too, for clients
    # that read only the messages
    messages = [e if e["type"] in ("final", "message") else {"type": "message", "kind": "handoff", "text": e["text"]}
                for e in events if e["type"] in ("final", "message", "handoff_form", "handoff_choice")]
    form = next((e for e in events if e["type"] == "handoff_form"), None)
    choice = next((e for e in events if e["type"] == "handoff_choice"), None)
    return {"conversation_id": meta["conversation_id"], "language": meta["language"],
            "messages": messages, "handoff_form": form, "handoff_choice": choice}


@router.post("/chat/stream")
async def chat_stream(body: ChatRequest, request: Request):
    """Server-Sent Events: meta, token*, final | message, handoff_form, done."""
    site = resolve_site(body.site_key, request)

    # The answer is written by a task of its own (app/chat/turns.py): a connection cut on the way (a phone, a
    # tunnel) no longer throws it away, and the widget fetches it with /chat/result.
    from app.api import limits
    from app.api.security import client_ip

    key = body.request_id or uuid.uuid4().hex
    turn = turns.get(key, site.id)  # sent again with the same id: join the running answer, never answer twice
    if turn is None:
        ip, lang = client_ip(request), _lang(site, body.message)
        over = limits.check_chat(ip, site.id, body.conversation_id)
        if over:  # a polite answer in the chat, not an error
            ev = limits.polite(over, lang, site.handoff.enabled)

            async def once():
                yield turns.sse(ev)
                yield turns.sse({"type": "done"})

            return StreamingResponse(once(), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

        def run():
            session = get_session()
            svc = ChatService(session, site)
            events = svc.handle(body.message, body.conversation_id, body.page_url, body.tz or None)
            return svc, limits.queued(events, site.id, ip, lang), session.close  # waits its turn for the model

        turn = turns.start(key, site.id, run)
    return StreamingResponse(turns.stream(turn, key), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/chat/result")
def chat_result(request: Request, site_key: str = Query(...), request_id: str = Query(..., max_length=64)):
    """The widget lost its connection while the answer was written: "pending", "done" with the events (the
    final event holds the whole answer), or "unknown" (the message never reached the server: send it again)."""
    site = resolve_site(site_key, request)
    turn = turns.get(request_id, site.id)
    if turn is None:
        return {"status": "unknown"}
    if not turn.done:
        return {"status": "pending", "stage": turn.stage}
    return {"status": "done", "events": turn.events}


@router.post("/handoff/request", dependencies=[RateLimitDep])
async def handoff_request(body: HandoffRequest, request: Request):
    """The visitor pressed "talk to a representative"."""
    site = resolve_site(body.site_key, request)
    if not site.handoff.enabled:
        raise HTTPException(400, "hand-over is disabled for this site")
    session = get_session()
    try:
        svc = ChatService(session, site)
        conv = _conversation(session, site.id, body.conversation_id)
        events = svc.start_handoff(conv, "explicit_request")
        session.commit()
        return {"events": events}
    finally:
        session.close()


@router.post("/handoff/form", dependencies=[RateLimitDep])
async def handoff_form(body: HandoffRequest, request: Request):
    """The visitor chose "leave a request" (or no agent took the chat): the contact form."""
    site = resolve_site(body.site_key, request)
    if not site.handoff.enabled:
        raise HTTPException(400, "hand-over is disabled for this site")
    session = get_session()
    try:
        conv = _conversation(session, site.id, body.conversation_id)
        events = ChatService(session, site).contact_form(conv)
        session.commit()
        return {"events": events}
    finally:
        session.close()


@router.post("/menu", dependencies=[RateLimitDep])
async def menu(body: MenuRequest, request: Request):
    """A topic-menu button (answer, hand-over or form); returns the same shape as /chat."""
    site = resolve_site(body.site_key, request)
    session = get_session()
    try:
        _require_identity(session, site.id, session.get(Conversation, body.conversation_id) if body.conversation_id else None)
        try:
            events = ChatService(session, site).menu_action(body.item_id, body.conversation_id, body.page_url)
        except KeyError as exc:
            raise HTTPException(404, "menu item not found or turned off") from exc
    finally:
        session.close()
    meta = events[0]
    return {"conversation_id": meta["conversation_id"], "language": meta["language"],
            "messages": [e for e in events if e["type"] in ("final", "message")],
            "live_offer": next((e for e in events if e["type"] == "live_offer"), None),
            "handoff_choice": next((e for e in events if e["type"] == "handoff_choice"), None),
            "handoff_form": next((e for e in events if e["type"] == "handoff_form"), None)}


# ---------------------------------------------------------------- live chat (visitor side)
@router.post("/live/request", dependencies=[RateLimitDep])
async def live_request(body: HandoffRequest, request: Request):
    site = resolve_site(body.site_key, request)
    if not live.agents_online():
        raise HTTPException(409, "no agent is available right now")
    with get_session() as session:
        conv = _conversation(session, site.id, body.conversation_id)
        m = live.request_live(session, conv)
        return {"state": conv.live_state, "message": live.message_dict(m)}


@router.get("/live/poll")
def live_poll(request: Request, site_key: str = Query(...), conversation_id: str = Query(...), after: str = ""):
    """New agent / system messages since `after` (ISO time of the last message the widget has)."""
    site = resolve_site(site_key, request)
    with get_session() as session:
        conv = _conversation(session, site.id, conversation_id)
        msgs = live.newer_than([m for m in conv.messages if m.role in ("agent", "system")
                                or m.kind == "idle_check"], after)
        return {"state": conv.live_state or "none", "agent": conv.live_agent,
                # while a person handles the chat, and right after (the widget asks to rate them then)
                "agent_profile": live.profile(session, conv.live_agent) if conv.live_state in ("live", "ended") else None,
                "closed": conv.closed_at is not None,
                "agents_online": bool(live.agents_online()), "messages": [live.message_dict(m) for m in msgs]}


@router.post("/live/end", dependencies=[RateLimitDep])
async def live_end(body: HandoffRequest, request: Request):
    site = resolve_site(body.site_key, request)
    with get_session() as session:
        conv = _conversation(session, site.id, body.conversation_id, identified=False)
        if live.is_live(conv):
            live.end(session, conv, by_visitor=True)
        return {"state": conv.live_state or "none"}


@router.post("/chat/close", dependencies=[RateLimitDep])
async def chat_close(body: HandoffRequest, request: Request):
    """The visitor ends the conversation ("end chat" or "new chat")."""
    site = resolve_site(body.site_key, request)
    with get_session() as session:
        conv = _conversation(session, site.id, body.conversation_id, identified=False)
        live.close(session, conv, "visitor")
        return {"closed": True}


@router.post("/handoff/submit", dependencies=[RateLimitDep])
async def handoff_submit(body: HandoffSubmit, request: Request):
    site = resolve_site(body.site_key, request)
    session = get_session()
    try:
        svc = ChatService(session, site)
        conv = _conversation(session, site.id, body.conversation_id)
        result = await svc.submit_contact(conv, body.contact)
        if not result["ok"]:
            raise HTTPException(422, {"missing": result["missing"]})
        return result
    finally:
        session.close()


@router.post("/handoff/cancel")
async def handoff_cancel(body: HandoffRequest, request: Request):
    site = resolve_site(body.site_key, request)
    session = get_session()
    try:
        ChatService(session, site).cancel_handoff(_conversation(session, site.id, body.conversation_id))
        return {"ok": True}
    finally:
        session.close()


@router.post("/feedback/message")
async def message_feedback(body: MessageFeedbackRequest, request: Request):
    """👍 / 👎 on one bot answer (with an optional reason)."""
    site = resolve_site(body.site_key, request)
    session = get_session()
    try:
        conv = _conversation(session, site.id, body.conversation_id)
        m = session.get(Message, body.message_id)
        if m is None or m.conversation_id != conv.id or m.role != "assistant":
            raise HTTPException(404, "message not found")
        m.rating = 1 if body.helpful else -1
        m.rating_reason = mask_pii(body.reason.strip(), conv.language)[0] or None
        if body.helpful:  # a liked answer becomes a check question: it must keep working
            from app.quality import checks

            try:
                checks.add_from_liked(session, m)
            except Exception:  # noqa: BLE001  (never lose the rating over this)
                pass
        session.commit()
        return {"ok": True}
    finally:
        session.close()


@router.post("/feedback")
async def feedback(body: FeedbackRequest, request: Request):
    site = resolve_site(body.site_key, request)
    session = get_session()
    try:
        conv = _conversation(session, site.id, body.conversation_id)
        conv.csat = body.rating
        conv.csat_comment = body.comment or None
        session.commit()
        return {"ok": True}
    finally:
        session.close()


@router.get("/agents/{profile_id}/avatar")
def agent_avatar(profile_id: str):
    """An agent's picture (shown to visitors next to the agent's messages and in the chat header)."""
    import base64

    from fastapi import Response

    from app.db.models import AgentProfile

    with get_session() as session:
        p = session.get(AgentProfile, profile_id)
        data = p.avatar if p else None
    m = re.match(r"data:(image/(?:png|jpeg|webp));base64,(.+)$", data or "", re.S)
    if not m:
        raise HTTPException(404, "no picture")
    return Response(base64.b64decode(m.group(2)), media_type=m.group(1),
                    headers={"Cache-Control": "public, max-age=86400"})


class AgentFeedbackRequest(BaseModel):
    site_key: str
    conversation_id: str
    agent: str
    rating: int = Field(ge=1, le=5)


@router.post("/feedback/agent")
async def agent_feedback(body: AgentFeedbackRequest, request: Request):
    """Stars for the person who handled the chat (asked when they end it). Only for a person who really wrote or
    joined in this conversation; a second rating of the same person in the same chat replaces the first."""
    from sqlalchemy import select as _select

    from app.db.models import AgentRating

    site = resolve_site(body.site_key, request)
    session = get_session()
    try:
        conv = _conversation(session, site.id, body.conversation_id)
        took_part = {m.author for m in conv.messages if m.author}
        if body.agent not in took_part:
            raise HTTPException(404, "this person did not take part in the conversation")
        r = session.scalars(_select(AgentRating).where(AgentRating.conversation_id == conv.id,
                                                       AgentRating.agent == body.agent)).first()
        if r is None:
            r = AgentRating(conversation_id=conv.id, site_id=site.id, agent=body.agent, rating=body.rating)
            session.add(r)
        r.rating = body.rating
        session.commit()
        return {"ok": True}
    finally:
        session.close()
