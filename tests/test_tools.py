"""Questions a model cannot answer by itself (time, date, sums) and "who are you": answered by code."""
import asyncio
import re

import pytest

from app.chat import tools
from app.chat.service import ChatService
from app.db.session import get_session
from app.nlp.intents import by_pattern


@pytest.mark.parametrize("text,kind", [
    ("מה השעה?", "time"), ("כמה השעה עכשיו", "time"), ("what time is it?", "time"),
    ("מה התאריך היום?", "date"), ("איזה יום היום?", "weekday"), ("מה התאריך העברי?", "hebrew_date"),
    ("מה תפקידך?", "identity"), ("מה התפקיד שלך", "identity"), ("מי אתה?", "identity"),
    ("מה אתה יודע לעשות?", "capabilities"), ("כמה זה 15% מ-200?", "math"), ("12*7", "math"),
])
def test_patterns(text, kind):
    assert by_pattern(text) == kind


@pytest.mark.parametrize("text", ["מה שעות הפתיחה?", "מה השעה שהספרייה נפתחת?", "מה התאריך האחרון להרשמה?",
                                  "מה התפקיד של המזכירות?", "איך יוצרים קשר? 03-5551234", "מתי פתוח ביום שישי?"])
def test_website_questions_are_not_taken(text):
    assert by_pattern(text) is None


def test_math_is_safe():
    assert tools.calculate("כמה זה (3+4)*2") == ("(3+4)*2", "14")
    assert tools.calculate("כמה זה 15% מ-200") == ("15% מ-200", "30")
    assert tools.calculate("__import__('os')") is None
    assert tools.calculate("03-5551234") is None


def test_time_in_the_visitors_zone():
    a = tools.answer("time", "he", tz="America/New_York")
    b = tools.answer("time", "he", tz="Asia/Tokyo")
    assert re.search(r"\d\d:\d\d", a) and a != b
    assert tools.answer("time", "he", tz="Not/AZone")  # unknown zone: the server's default


def test_chat_answers_time_and_role(site, ingested):
    with get_session() as s:
        svc = ChatService(s, site)

        async def run(q):
            return [e async for e in svc.handle(q, tz="Asia/Jerusalem")]

        role = [e for e in asyncio.run(run("מה תפקידך?")) if e["type"] == "final"][-1]
        now = [e for e in asyncio.run(run("מה השעה?")) if e["type"] == "final"][-1]
    assert role["kind"] == "tool" and site.name in role["text"]
    assert now["kind"] == "tool" and re.search(r"\d\d:\d\d", now["text"])


def test_meaning_layer_with_examples():
    """A wording that no pattern lists is matched by meaning; a website question wins over a look-alike."""
    import numpy as np

    from app.nlp import intents

    class Fake:
        name = "fake-embedder"

        def _v(self, t):
            if "יודע" in t and "עושה" in t or "תפקיד" in t and "של" not in t and "תפקידו" not in t or "בעצם" in t or "who" in t.lower():
                return np.array([1.0, 0.0, 0.0])
            if "שעה" in t and "פתיח" not in t or "time" in t.lower():
                return np.array([0.0, 1.0, 0.0])
            return np.array([0.0, 0.0, 1.0])

        def embed_documents(self, texts):
            return np.stack([self._v(t) for t in texts])

        def embed_query(self, t):
            return self._v(t)

    intents._cache.clear()
    assert intents.by_meaning("תגיד, מה אתה עושה פה בעצם", Fake())[0] == "identity"
    assert intents.by_meaning("מה שעות הפתיחה של הספרייה", Fake())[0] is None


@pytest.mark.parametrize("text,kind", [
    ("מה שלומך?", "how_are_you"), ("היי מה נשמע", "how_are_you"), ("איך קוראים לך?", "name"), ("מי בנה אותך?", "creator"),
    ("בן כמה אתה?", "age"), ("אתה מדבר אנגלית?", "languages"), ("תספר לי בדיחה", "joke"), ("אתה תותח", "compliment"),
    ("אתם שומרים את מה שאני כותב?", "privacy"), ("אתה פה?", "are_you_there"), ("רגע", "wait"), ("לא משנה", "never_mind"),
    ("מה מזג האוויר היום?", "weather"), ("איך קוראים לי?", "my_name"), ("תחזור על זה שוב", "repeat"),
    ("יש לך רגשות?", "feelings"), ("איזה מידע נגיד סתם לדוגמה אתה יכול לתת לי?", "capabilities"),
])
def test_human_questions(text, kind):
    assert by_pattern(text) == kind


@pytest.mark.parametrize("text", ["איפה אתם נמצאים?", "איך אתה יכול לעזור לי בהרשמה?", "איך אני יוצר קשר?",
                                  "מה קורה עם הבקשה שלי?", "מה המצב של ההרשמה?", "רגע, כמה עולה שכר לימוד?"])
def test_human_look_alikes_go_to_the_website(text):
    assert by_pattern(text) is None


def test_human_replies_state_no_facts_and_use_context():
    from app.chat import human

    for kind in human.PATTERNS:
        r = human.reply(kind, "he", bot_name="בוטי", site_name="מכללת הדגמה", visitor="מקסים", last_answer="התשובה הקודמת")
        assert r and not re.search(r"\d{3,}|@|https?://", r), kind
    assert "מקסים" in human.reply("my_name", "he", visitor="מקסים")
    assert "התשובה הקודמת" in human.reply("repeat", "he", last_answer="התשובה הקודמת")


def test_topic_requests_get_an_overview():
    from app.chat.service import topic_request
    from app.llm.prompts import GenerationRequest, build_messages

    assert topic_request("תואר במדעי המחשב") and topic_request("ספר לי על המעונות") and topic_request("tell me about parking")
    assert not topic_request("מה שכר הלימוד?") and not topic_request("איך נרשמים")
    system, msgs = build_messages(GenerationRequest("תואר במדעי המחשב", "he", "מכללה", [], style="overview"), "short")
    assert "overview" in system and "bold" in msgs[-1]["content"]


def test_interesting_and_clarify_in_chat(site, ingested):
    with get_session() as s:
        svc = ChatService(s, site)

        async def run(q):
            return [e async for e in svc.handle(q)]

        fun = [e for e in asyncio.run(run("מה עוד אתה יכול לספר לי מעניין")) if e["type"] == "final"][-1]
    assert fun["kind"] in ("answer", "abstain", "clarify") and fun.get("text")
    assert by_pattern("ספר לי משהו מעניין") == "interesting" and by_pattern("תפתיע אותי") == "interesting"




@pytest.mark.parametrize("text,want", [
    ("אני רוצה לדבר עם נציג", True), ("נציג", True), ("תעביר אותי לנציג", True), ("אני יכול לקבל עזרה מאדם?", True),
    ("מה תנאי הקבלה לנציג שירות", False), ("כמה מרוויח נציג מכירות?", False), ("דרושים נציגי שירות", False),
])
def test_asking_for_a_person_vs_asking_about_a_job(text, want):
    from app.handoff.triggers import is_explicit_request

    assert is_explicit_request(text) is want


def test_times_x_and_language_kept():
    from app.chat.tools import calculate
    from app.nlp.text import detect_language

    assert calculate("1983x1758")[1] == "3,486,114"
    assert detect_language("1983x1758", "he") == "he"
    assert detect_language("ok", "he") == "he"
    assert detect_language("how do I apply", "he") == "en"


def test_name_after_bot_asked(site, ingested):
    with get_session() as s:
        svc = ChatService(s, site)

        async def run(q, cid=None):
            return [e async for e in svc.handle(q, conversation_id=cid)]

        ev = asyncio.run(run("איך קוראים לי?"))
        cid = next(e["conversation_id"] for e in ev if e["type"] == "meta")
        ev = asyncio.run(run("מקס", cid))
        assert "מקס" in [e for e in ev if e["type"] == "final"][-1]["text"]
        ev = asyncio.run(run("איך קוראים לי?", cid))
        assert "קוראים לך מקס" in [e for e in ev if e["type"] == "final"][-1]["text"]


def test_rude_words_never_echoed():
    from app.chat.social import acceptable
    from app.nlp.profanity import is_rude

    assert is_rude("שלום! אני הבן זונה שצריך לעזור לך") and is_rude("אמא שך עליי") and is_rude("fuck you")
    assert not is_rude("מה שעות הפתיחה של הספרייה?") and not is_rude("איך מגיעים לכוסות הרוח")
    assert not acceptable("אני הבן זונה שצריך לעזור לך")


def test_rude_message_gets_calm_reply(site, ingested):
    with get_session() as s:
        svc = ChatService(s, site)
        ev = asyncio.run(_collect(svc, "אמא שך עליי יא אידיוט"))
        strong = asyncio.run(_collect(svc, "אמא שך עליי יא בן זונה"))
    final = [e for e in ev if e["type"] == "final"][-1]
    assert final["kind"] == "smalltalk" and "אידיוט" not in final["text"]
    # a strong swear word is stopped before anything else (tests/test_offensive.py)
    final = [e for e in strong if e["type"] == "final"][-1]
    assert final["kind"] == "blocked" and "זונה" not in final["text"]


async def _collect(svc, q):
    return [e async for e in svc.handle(q)]




def test_plural_you_is_the_organisation():
    """"מי אתה?" is about the bot; "מי אתם?" is about the organisation, so it goes to the site."""
    from app.nlp.intents import by_pattern

    assert by_pattern("מי אתה?") == "identity" and by_pattern("כן מי אתם?") is None
