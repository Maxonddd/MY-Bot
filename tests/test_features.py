"""The switches left (scanning and learning behaviours), and that the answering path has none any more."""
from app import features
from tests.test_new_features import KEY, ORIGIN, client  # noqa: F401


def test_switches_and_env(monkeypatch):
    assert features.on("smart_update") and not features.on("page_covers_filter")
    monkeypatch.setenv("FEATURE_SMART_UPDATE", "0")
    assert not features.on("smart_update")
    with features.override(smart_update=True):
        assert features.on("smart_update")
    assert not features.on("smart_update")


def test_the_answering_path_has_no_switches():
    assert set(features.FEATURES) == {"smart_update", "page_browser", "page_covers_filter"}


def test_learning_keeps_only_questions_that_stand_alone():
    """Mey Yavne: "מהו מספר המכרז?" among dozens of tenders, English questions and **bold** marks."""
    from app.knowledge.enrich import parse

    reply = ("SUMMARY: מכרז לאחזקת מדי מים\nQ: **מהו מספר המכרז?**\nQ: מהי השיטה המתוארת בדף זה?\n"
             "Q: What is the purpose of this tender?\nQ: **מה נושא מכרז 12/2025 של מי יבנה?**\n"
             "Q: עד מתי מגישים הצעות למכרז אחזקת מדי המים?")
    _, qs = parse(reply, "he")
    assert qs == ["מה נושא מכרז 12/2025 של מי יבנה?", "עד מתי מגישים הצעות למכרז אחזקת מדי המים?"]


def test_report_asks_about_the_organisation_by_name():
    import inspect

    from app.knowledge import report

    src = inspect.getsource(report.run_report)
    assert 'f"איפה נמצא {name}?"' in src and '"איפה אתם נמצאים?", ' not in src


def test_greeting_is_one_version_without_alternatives():
    from app.chat.social import acceptable, first_version

    out = first_version("שלום לך! כיצד אוכל לעזור? (או: ברוך הבא! מה מביא אותך לכאן היום?)")
    assert out == "שלום לך! כיצד אוכל לעזור?" and acceptable(out)
    assert first_version("היי! במה אפשר לעזור?\n\nאו: שלום וברכה!") == "היי! במה אפשר לעזור?"


def test_broken_letters_from_the_model_are_never_shown():
    from app.llm.providers import strip_think
    from app.nlp.text import clean_whitespace

    assert "�" not in strip_think("מידע ממ�וני מים חכמים")
    assert "�" not in clean_whitespace("טקסט� שבור")


def test_greeting_with_a_nickname_is_only_a_greeting(client):
    """"שלום מאמי" was searched ("מאמי" ~ "מי יבנה") and answered with a whole page; "אהלן יזלמה" got a guessed
    subject. A short neutral greeting, no search. A greeting with a real question is still answered."""
    from app.nlp.smalltalk import greeting_only

    for t in ("שלום מאמי", "אהלן יזלמה", "אהלן יזלמה חביבי עלמי", "היי אחי", "בוקר טוב נשמה"):
        assert greeting_only(t), t
    assert not greeting_only("שלום, מה שעות הפתיחה?") and not greeting_only("שלום ספרייה", {"ספרייה"})
    out = client.post("/api/v1/chat", headers=ORIGIN, json={"site_key": KEY, "message": "שלום מאמי"}).json()
    final = out["messages"][-1]
    assert final["kind"] == "smalltalk" and not final["sources"]


def test_an_understanding_that_answers_is_not_trusted():
    from app.chat.understand import invented

    assert invented('מאמי" הוא כינוי חיבה בעברית, מה שאומר "אחי". האם אתה מחפש מידע על ארגון בשם "מי יבנה"?',
                    "שלום מאמי", "", "מי יבנה")
    assert not invented("מה שעות הפתיחה של מי יבנה?", "מה שעות פתיחה", "", "מי יבנה")
    assert not invented("איך מגישים בקשה להנחה בחשבון המים?", "ואיך מגישים?", "Visitor: מי זכאי להנחה בחשבון המים", "")


def test_the_models_own_suggested_questions_are_not_in_the_answer():
    from app.chat.guardrails import visible_answer

    out = visible_answer("**שירותים:**\n- חידוש מערכות מים. [1]\n\n**שאלות:**\n\n- **האם יש עוד שירותים?**\n- איך יוצרים קשר?")
    assert "שאלות" not in out and "חידוש מערכות מים" in out
    assert "שאלות ותשובות" in visible_answer("**שאלות ותשובות** הוא עמוד באתר [1]")


def test_the_answer_is_only_about_the_latest_message(site):
    """Mey Yavne: "מה התפקיד שלך", "יש לך שם?" (answered by tools), then "מי יבנה מתעסקת רק ביבנה?" got "answers to
    your questions" with the earlier ones answered again: their replies were missing from the model's history."""
    from app.chat.service import ChatService
    from app.db.models import Conversation, Message
    from app.db.session import get_session
    from app.llm.prompts import GenerationRequest, build_messages

    with get_session() as s:
        conv = Conversation(site_id=site.id, language="he")
        s.add(conv)
        s.flush()
        for role, kind, text in [("user", "text", "מה שעות הספרייה?"), ("assistant", "answer", "8:00-16:00 [1]"),
                                 ("user", "text", "מה התפקיד שלך"), ("assistant", "tool", "אני העוזר"),
                                 ("user", "text", "יש לך שם?"), ("assistant", "tool", "קוראים לי העוזר"),
                                 ("user", "text", "מי יבנה מתעסקת רק ביבנה?")]:
            s.add(Message(conversation_id=conv.id, role=role, kind=kind, text=text))
        s.flush()
        s.refresh(conv)
        hist = ChatService(s, site)._history(conv, answers_only=True)
        s.rollback()
    assert [m["content"] for m in hist] == ["מה שעות הספרייה?", "8:00-16:00 [1]"]
    _, msgs = build_messages(GenerationRequest(question="מי יבנה מתעסקת רק ביבנה?", language="he", site_name="מי יבנה",
                                               passages=[], history=hist))
    assert "Answer ONLY this last message" in msgs[-1]["content"]
